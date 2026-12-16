"""Run actual Plain language servers; set PLAIN_BIN to exercise the Rust CLI too."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "tests/lsp_definition/main.eng"


def message(method, params, id=None):
    msg = {"jsonrpc": "2.0", "method": method, "params": params}
    if id is not None:
        msg["id"] = id
    content = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(content)}\r\n\r\n".encode() + content


def decode(blob):
    while blob:
        header, blob = blob.split(b"\r\n\r\n", 1)
        n = int(header.split(b":", 1)[1])
        yield json.loads(blob[:n])
        blob = blob[n:]


def region(line, left, right):
    return {"start": {"line": line, "character": left}, "end": {"line": line, "character": right}}


def link(path, origin, full, selection):
    return [{"targetUri": path.as_uri(), "originSelectionRange": region(*origin),
             "targetRange": region(*full), "targetSelectionRange": region(*selection)}]


class GoToDefinition(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "fixture"
        shutil.copytree(MAIN.parent, root)
        for source in root.rglob("*.eng"):
            source.write_text(source.read_text().replace("@@", "\U0001f4e6"))
        self.main = root / "main.eng"

    def servers(self):
        yield [sys.executable, str(ROOT / "engc.py"), "lsp"]
        if os.environ.get("PLAIN_BIN"):
            yield [os.environ["PLAIN_BIN"], "lsp"]

    def run_lsp(self, cli, links, positions, changed=False, dirty_import=False):
        uri = self.main.as_uri()
        doc = {"uri": uri}
        source = self.main.read_text(encoding="utf-8")
        capabilities = {"textDocument": {"definition": {"linkSupport": links}}}
        request = message("initialize", {"capabilities": capabilities}, 1)
        request += message("textDocument/didOpen", {"textDocument": {**doc, "text": source}})

        def definition(id, line, col):
            return message("textDocument/definition",
                           {"textDocument": doc, "position": {"line": line, "character": col}}, id)

        if dirty_import:
            module = self.main.parent / "one module/score.eng"
            request += message("textDocument/didOpen", {"textDocument": {
                "uri": module.as_uri(), "text": "\n" + module.read_text(encoding="utf-8")}})
        for id, (line, col) in enumerate(positions, 2):
            request += definition(id, line, col)
        if changed:
            bad = source.replace("points plus bonus", "unknown plus bonus")
            request += message("textDocument/didChange", {"textDocument": doc, "contentChanges": [{"text": bad}]})
            request += definition(90, 4, 17)
        request += message("exit", {})
        with tempfile.TemporaryDirectory() as cwd:
            p = subprocess.run(cli, input=request, capture_output=True, cwd=cwd,
                               env={**os.environ, "PLAIN_NO_UPDATE_CHECK": "1"}, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr.decode(errors="replace"))
        stream = list(decode(p.stdout))
        responses = {msg["id"]: msg["result"] for msg in stream if "id" in msg}
        self.assertIs(responses[1]["capabilities"]["definitionProvider"], True)
        diagnostics = [m["params"]["diagnostics"] for m in stream if m.get("method") == "textDocument/publishDiagnostics"]
        self.assertEqual(diagnostics[0], [])
        if changed:
            self.assertTrue(diagnostics[-1])
            self.assertIsNone(responses[90])
        return [responses[i] for i in range(2, len(positions) + 2)]

    def test_exact_utf16_resolved_module_field_name_and_command(self):
        focus = self.main.parent / "one module/score.eng"
        decoy = self.main.parent / "other/score.eng"
        wanted = link(focus, (4, 14, 35), (1, 22, 60), (1, 25, 60))
        other = link(decoy, (5, 4, 24), (1, 0, 38), (1, 3, 38))
        field = link(self.main, (6, 8, 21), (2, 0, 35), (2, 15, 28))
        name = link(self.main, (6, 25, 31), (3, 0, 51), (3, 4, 10))
        command = link(self.main, (8, 0, 24), (7, 0, 35), (7, 3, 35))
        positions = [(4, 16), (4, 28), (5, 6), (6, 10), (6, 27), (8, 10), (4, 6), (4, 36)]
        for cli in self.servers():
            with self.subTest(cli=cli):
                self.assertEqual(self.run_lsp(cli, True, positions, changed=True),
                                 [wanted, wanted, other, field, name, command, None, None])

    def test_location_fallback_and_parameter(self):
        for cli in self.servers():
            with self.subTest(cli=cli):
                self.assertEqual(self.run_lsp(cli, False, [(4, 20), (7, 47)]), [
                    [{"uri": (self.main.parent / "one module/score.eng").as_uri(), "range": region(1, 25, 60)}],
                    [{"uri": self.main.as_uri(), "range": region(7, 30, 35)}],
                ])

    def test_unsaved_import_cannot_produce_stale_target(self):
        for cli in self.servers():
            with self.subTest(cli=cli):
                self.assertEqual(self.run_lsp(cli, True, [(4, 18)], dirty_import=True), [None])
