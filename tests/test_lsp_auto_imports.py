"""Exercise confirmation-only versioned edits through each public Plain LSP."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_lsp_definition import decode, message, region

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).with_name("lsp_auto_imports")


class AutoImports(unittest.TestCase):
    def test_paired_editor_choices_and_real_execution(self):
        cli = [[sys.executable, str(ROOT / "engc.py")]]
        if os.getenv("PLAIN_BIN"):
            cli.append([os.environ["PLAIN_BIN"]])
        for frontend in cli:
            with self.subTest(frontend=frontend), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                main = root / "main.eng"
                local = root / "nearby.eng"
                local.write_bytes((FIXTURE / "nearby.eng").read_bytes())
                package = root / "plain-packages/registry.invalid/scorebook/1.0.0/scorebook.eng"
                package.parent.mkdir(parents=True)
                package.write_bytes((FIXTURE / "scorebook.eng").read_bytes())
                url = "https://registry.invalid/scorebook/1.0.0/scorebook.eng"
                lock = root / "plain.lock"
                lock.write_text(json.dumps({"edition": "2026", "packages": {url: hashlib.sha256(package.read_bytes()).hexdigest()},
                                            "names": {"scorebook": {"version": "1.0.0", "url": url}}}))
                locked = lock.read_bytes()
                source = (FIXTURE / "main.eng").read_text().replace("@@", "\U0001f4da")
                main.write_text(source)
                doc = {"uri": main.as_uri()}

                def lsp(src, word, *, changed=None, dirty=False):
                    offset = src.index(word)
                    line = src[:offset].count("\n")
                    col = len(src[:offset].rsplit("\n", 1)[-1].encode("utf-16-le")) // 2
                    request = message("initialize", {"capabilities": {"workspace": {"workspaceEdit":
                        {"documentChanges": True}}}}, 1)
                    request += message("textDocument/didOpen", {"textDocument": {**doc, "version": 1, "text": src}})
                    if dirty:
                        request += message("textDocument/didOpen", {"textDocument": {
                            "uri": local.as_uri(), "version": 1, "text": "# unsaved\n" + local.read_text()}})
                    if changed is not None:
                        request += message("textDocument/didChange", {"textDocument": {**doc, "version": 2},
                                                                    "contentChanges": [{"text": changed}]})
                        line += 1
                    request += message("textDocument/codeAction", {"textDocument": doc, "range": region(line, col, col),
                                                                  "context": {"diagnostics": []}}, 2)
                    p = subprocess.run(frontend + ["lsp"], input=request + message("exit", {}), capture_output=True, timeout=15)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    return {m["id"]: m["result"] for m in decode(p.stdout) if "id" in m}[2]

                choices = lsp(source, "score")
                self.assertEqual([a["title"] for a in choices], [
                    "Import score from nearby.eng", "Import score from scorebook 1.0.0 (installed package)"])
                self.assertEqual(main.read_text(), source)
                self.assertEqual(lock.read_bytes(), locked)
                self.assertEqual(len(lsp(source, "score", dirty=True)), 1)
                expected_outputs = [(FIXTURE / f"{name}.expected").read_text().replace("@@", "\U0001f4da") for name in ("local", "package")]
                for action, expected in zip(choices, expected_outputs, strict=True):
                    change, = action["edit"]["documentChanges"]
                    self.assertEqual(change["textDocument"], {**doc, "version": 1})
                    edit, = change["edits"]
                    self.assertEqual(edit["range"], region(0, 0, 0))
                    fixed = edit["newText"] + source  # Simulates the editor's explicit selection.
                    self.assertEqual(lsp(source, "score", changed=fixed), [])
                    main.write_text(fixed)
                    p = subprocess.run(frontend + ["run", str(main)], capture_output=True, text=True, timeout=30)
                    self.assertEqual((p.returncode, p.stdout), (0, expected), p.stderr)
                    self.assertEqual(lock.read_bytes(), locked)
                private = "say helper of 7.\n"
                self.assertEqual(lsp(private, "helper"), [])
                command = "record 7.\n"
                action, = lsp(command, "record")
                fixed = action["edit"]["documentChanges"][0]["edits"][0]["newText"] + command
                self.assertEqual(lsp(command, "record", changed=fixed), [])
                main.write_text(fixed)
                p = subprocess.run(frontend + ["run", str(main)], capture_output=True, text=True, timeout=30)
                self.assertEqual((p.returncode, p.stdout), (0, "7\n"), p.stderr)
                package.write_text(package.read_text() + "# cache bytes changed\n")
                self.assertEqual([a["title"] for a in lsp(source, "score")], ["Import score from nearby.eng"])
