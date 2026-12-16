import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples/type-errors"
TWO = (FIXTURES / "two.eng").read_text(encoding="utf-8").replace("@@", "\U0001f4e6")
EXPECTED = json.loads((FIXTURES / "two.expected").read_text(encoding="utf-8"))
FIXED = (FIXTURES / "fixed.eng").read_text(encoding="utf-8").replace("@@", "\U0001f4e6")


def encode(message):
    payload = json.dumps(message).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n" % len(payload) + payload


def decode(output):
    found = []
    while output:
        header, output = output.split(b"\r\n\r\n", 1)
        size = int(next(x for x in header.splitlines() if x.lower().startswith(b"content-length:")).split(b":")[1])
        found.append(json.loads(output[:size]))
        output = output[size:]
    return found


class IndependentTypeErrors(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "two.eng"
        self.compilers = [[sys.executable, str(ROOT / "engc.py")]]
        if os.getenv("PLAIN_BIN"):
            self.compilers.append([os.environ["PLAIN_BIN"]])

    def check(self, cmd, source, *flags):
        self.file.write_text(source, encoding="utf-8")
        return subprocess.run(cmd + ["check", str(self.file), *flags],
                              capture_output=True, text=True, timeout=20)

    def test_public_cli_and_legacy_shape(self):
        for cmd in self.compilers:
            with self.subTest(cmd=cmd):
                text = self.check(cmd, TWO)
                self.assertEqual(text.returncode, 1)
                self.assertEqual(text.stderr, 'two.eng, line 3:\n"stock" holds a whole number, so it can\'t become text.\n')
                legacy = json.loads(self.check(cmd, TWO, "--json").stdout)
                self.assertNotIn("errors", legacy)
                self.assertNotIn("range", legacy)
                all_errors = self.check(cmd, TWO, "--json", "--all-type-errors")
                self.assertEqual(all_errors.returncode, 1)
                self.assertEqual(json.loads(all_errors.stdout), EXPECTED)
                texts = self.check(cmd, TWO, "--all-type-errors").stderr
                self.assertIn(EXPECTED["errors"][0]["message"], texts)
                self.assertIn(EXPECTED["errors"][1]["message"], texts)
                for wrong, right, remaining in (
                    ('set stock to "none"', 'set stock to 123456', EXPECTED["errors"][1]),
                    ('set ready to 3', 'set ready to "Shipped"', EXPECTED["errors"][0]),
                ):
                    result = self.check(cmd, TWO.replace(wrong, right), "--all-type-errors", "--json")
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(json.loads(result.stdout), {"ok": False, **remaining})
                a = self.check(cmd, FIXED, "--json")
                b = self.check(cmd, FIXED, "--json", "--all-type-errors")
                self.assertEqual(a.stdout, b.stdout)
                self.assertEqual(b.returncode, 0)
                self.assertEqual(subprocess.check_output(cmd + ["run", str(self.file)], text=True),
                                 (FIXTURES / "fixed.expected").read_text(encoding="utf-8").replace("@@", "\U0001f4e6"))

    def test_suppresses_connected_and_declines_opaque_scope(self):
        for cmd in self.compilers:
            source = TWO.replace('set ready to 3.', 'set stock to "bad again". set ready to 3.')
            result = json.loads(self.check(cmd, source, "--all-type-errors", "--json").stdout)
            self.assertEqual([e["message"] for e in result["errors"]], [e["message"] for e in EXPECTED["errors"]])
            source = TWO + 'if stock is 0, say "Not reached".\n'
            result = json.loads(self.check(cmd, source, "--all-type-errors", "--json").stdout)
            self.assertEqual(result["message"], EXPECTED["message"])
            self.assertNotIn("errors", result)
            self.assertNotIn("range", result)

    def test_active_lsp_edit_and_utf16(self):
        uri = self.file.as_uri()
        messages = [
            {"method": "initialize", "id": 1, "params": {"capabilities": {}}},
            {"method": "textDocument/didOpen", "params": {
                "textDocument": {"uri": uri, "languageId": "plain", "version": 1, "text": TWO}}},
            {"method": "textDocument/didChange", "params": {
                "textDocument": {"uri": uri, "version": 2},
                "contentChanges": [{"text": TWO.replace('set stock to "none"', "set stock to 123456")}] }},
            {"method": "textDocument/didChange", "params": {
                "textDocument": {"uri": uri, "version": 3}, "contentChanges": [{"text": FIXED}]}},
            {"method": "shutdown", "id": 2},
            {"method": "exit"},
        ]
        wire = b"".join(encode({"jsonrpc": "2.0", **m}) for m in messages)
        expected = [{"range": e["range"], "message": e["message"], "severity": 1, "source": "plain"}
                    for e in EXPECTED["errors"]]
        for cmd in self.compilers:
            output = subprocess.run(cmd + ["lsp"], input=wire, capture_output=True, timeout=20)
            self.assertEqual(output.returncode, 0, output.stderr)
            notes = [r["params"]["diagnostics"] for r in decode(output.stdout)
                     if r.get("method") == "textDocument/publishDiagnostics"]
            self.assertEqual(notes, [expected, [expected[1]], []])
        raw = TWO.splitlines()[2]
        for i, sentence in enumerate(('set stock to "none"', 'set ready to 3')):
            col = len(raw[:raw.index(sentence)].encode("utf-16-le")) // 2
            self.assertEqual(expected[i]["range"]["start"]["character"], col)
            self.assertEqual(expected[i]["range"]["end"]["character"], col + len(sentence))
