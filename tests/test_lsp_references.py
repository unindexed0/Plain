"""Real stdio LSP references without an editor account."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from test_lsp_definition import message, decode, region

ROOT = Path(__file__).resolve().parents[1]


class References(unittest.TestCase):
    def test_uses_unsaved_and_removed_modules(self):
        tools = [[sys.executable, str(ROOT / "engc.py")]]
        if os.environ.get("PLAIN_BIN"):
            tools.append([os.environ["PLAIN_BIN"]])
        for cli in tools:
            with self.subTest(cli=cli), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                definition, a, b, decoy = (root / f"{n}.eng" for n in ("math", "first", "second", "other"))
                definition.write_text('Use export score.\nTo find score plus bonus for a number, give back the number.\n')
                a.write_text('Use "math.eng" only score as points.\nSay points plus bonus for 3.\n')
                b.write_text('Use "math.eng" only score as amount.\nSay 0.\n')
                decoy.write_text('Use export score.\nTo find score plus bonus for a number, give back the number plus 90.\nSay score plus bonus for 2.\n')
                source = 'Use "math.eng" only score as amount.\nNote: amount plus bonus for 1.\nSay "amount plus bonus for 2".\nSay "\U0001f4e6". Say amount plus bonus for 4.\n'
                process = subprocess.Popen([*cli,"lsp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, env={**os.environ,"PLAIN_NO_UPDATE_CHECK":"1"})
                self.addCleanup(lambda: process.kill() if process.poll() is None else None)
                import json
                def send(method, params, id=None):
                    process.stdin.write(message(method,params,id))
                    process.stdin.flush()
                    if id is None: return
                    while True:
                        header = process.stdout.readline()
                        self.assertTrue(header)
                        self.assertEqual(process.stdout.readline(), b"\r\n")
                        reply = json.loads(process.stdout.read(int(header.split(b":")[1])))
                        if reply.get("id") == id: return reply["result"]

                def doc(path): return {"uri": path.as_uri()}
                def opened(path):
                    send("textDocument/didOpen", {"textDocument":{**doc(path),"text":path.read_text()}})
                def ref(id, path=a, line=1, col=6, include=False):
                    return send("textDocument/references", {"textDocument":doc(path),
                                "position":{"line":line,"character":col},"context":{"includeDeclaration":include}},id)
                self.assertTrue(send("initialize",{"rootUri":root.as_uri()},1)["capabilities"]["referencesProvider"])
                opened(a)
                opened(b)
                hit_a = {"uri":a.as_uri(),"range":region(1,4,25)}
                hit_b = {"uri":b.as_uri(),"range":region(3,14,35)}
                self.assertEqual(ref(2), [hit_a])
                send("textDocument/didChange",{"textDocument":doc(b),"contentChanges":[{"text":source}]})
                self.assertEqual(ref(3), [hit_a, hit_b])
                opened(definition)
                declared = ref(4, definition, 1, 15, True)
                self.assertEqual([x["uri"] for x in declared], [a.as_uri(), definition.as_uri(), b.as_uri()])
                send("textDocument/didChange", {"textDocument":doc(definition),
                      "contentChanges":[{"text":"Note: unsaved declaration move.\n" + definition.read_text()}]})
                moved = ref(40, include=True)
                self.assertEqual(moved[1]["uri"], definition.as_uri())
                self.assertEqual(moved[1]["range"]["start"]["line"], 2)
                send("textDocument/didClose",{"textDocument":doc(b)})
                self.assertEqual(ref(5), [hit_a])
                b.write_text(source, encoding="utf-8")
                self.assertEqual(ref(6), [hit_a, hit_b])
                opened(b)
                b.unlink()
                self.assertEqual(ref(7), [hit_a])
                send("exit",{})
                _, err = process.communicate(timeout=10)
                self.assertEqual(process.returncode,0,err)
