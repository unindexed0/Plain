"""Real stdio LSP diagnostics use physical UTF-16 offsets, unlike legacy CLI output."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_assignment_completion import ROOT, RUST, frame


def replies(stream):
    while stream:
        header, end, body = stream.partition(b"\r\n\r\n")
        assert end
        length = int(header.split(b":", 1)[1].strip())
        yield json.loads(body[:length])
        stream = body[length:]


def span(line, start, end):
    return {"start": {"line": line, "character": start},
            "end": {"line": line, "character": end}}


class TokenDiagnostics(unittest.TestCase):
    def test_physical_utf16_unknown_words_and_legacy_fallback(self):
        cases = [
            ('say "\u041f\u0440\u0438\u0432\u0435\u0442 \U0001f680". sya "A". sya "B".\r\n',
             [span(0, 17, 20), span(0, 26, 29)], 1, ['I don\'t know the word "sya".'] * 2),
            ('if "\u041f\u0440\u0438\u0432\u0435\u0442 \U0001f680" is "\u041f\u0440\u0438\u0432\u0435\u0442 \U0001f680",\n  sya "ok".\n',
             [span(1, 2, 5)], 1, ['I don\'t know the word "sya".']),
            ('set amount to .\n',
             [span(0, 0, 15)], 1,
             ['Expected a value after "to" (character 14 of this sentence). Write it like: set age to 18.']),
        ]
        tools = [[sys.executable, "-B", str(ROOT / "engc.py")]]
        if RUST.is_file():
            tools.append([str(RUST.resolve())])
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        with tempfile.TemporaryDirectory(prefix="plain-diagnostic-spans-") as folder:
            path = Path(folder) / "example.eng"
            doc = {"uri": path.as_uri()}
            for tool in tools:
                with self.subTest(backend=Path(tool[0]).name):
                    messages = [
                        {"method": "initialize", "id": 1, "params": {"capabilities": {
                            "general": {"positionEncodings": ["utf-8", "utf-16"]}}}},
                        {"method": "textDocument/didOpen", "params": {
                            "textDocument": dict(doc, text=cases[0][0], languageId="plain", version=1)}},
                    ]
                    for i, case in enumerate(cases[1:], 2):
                        messages.append({"method": "textDocument/didChange", "params": {
                            "textDocument": dict(doc, version=i), "contentChanges": [{"text": case[0]}]}})
                    messages += [{"method": "shutdown", "id": 2}, {"method": "exit"}]
                    proc = subprocess.run([*tool, "lsp"], input=b"".join(map(frame, messages)),
                                          capture_output=True, timeout=15, env=env)
                    self.assertEqual((proc.returncode, proc.stderr), (0, b""))
                    out = list(replies(proc.stdout))
                    self.assertEqual(out[0]["result"]["capabilities"]["positionEncoding"], "utf-16")
                    notices = [r["params"]["diagnostics"] for r in out
                               if r.get("method") == "textDocument/publishDiagnostics"]
                    self.assertEqual(len(notices), len(cases))
                    for (text, ranges, cli_line, errors), diagnostics in zip(cases, notices):
                        self.assertEqual([d["range"] for d in diagnostics], ranges)
                        self.assertEqual([d["message"] for d in diagnostics], errors)
                        for xs, msg in zip(ranges, errors):
                            if '"sya"' in msg:
                                physical = text.splitlines()[xs["start"]["line"]].encode("utf-16-le")
                                lo, hi = (xs[k]["character"] * 2 for k in ("start", "end"))
                                self.assertEqual(physical[lo:hi].decode("utf-16-le"), "sya")
                        path.write_bytes(text.encode("utf-8"))
                        plain = subprocess.run([*tool, "check", str(path)], capture_output=True,
                                               timeout=15, env=env)
                        expected = "\n\n".join(f"example.eng, line {cli_line}:\n{msg}" for msg in errors)
                        self.assertEqual((plain.returncode, plain.stderr.decode()), (1, expected + "\n"))
                        structured = subprocess.run([*tool, "check", "--json", str(path)], capture_output=True,
                                                    timeout=15, env=env)
                        self.assertEqual((structured.returncode, structured.stderr), (1, b""))
                        items = [{"file": "example.eng", "line": cli_line, "message": m, "ambiguous": False}
                                 for m in errors]
                        self.assertEqual(json.loads(structured.stdout), {"ok": False, **items[0], **({"errors": items} if len(items) > 1 else {})})
