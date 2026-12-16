"""Actual language-server rename and output/conflict proof."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from test_lsp_definition import decode, message

ROOT = Path(__file__).resolve().parents[1]

class Rename(unittest.TestCase):
    def test_apply_and_conflict(self):
        tools = [[sys.executable,str(ROOT/"engc.py")]]
        if os.environ.get("PLAIN_BIN"):
            tools.append([os.environ["PLAIN_BIN"]])
        for tool in tools:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as d:
                root=Path(d).resolve()
                main, second, decl = (root/f"{n}.eng" for n in ("main","second","math"))
                main.write_text('Use "math.eng".\nSet freight to 2.\nSay parcel score of freight.\n')
                second.write_text('Use "math.eng".\nSay "parcel". Say parcel score of 8.\n')
                decl.write_text('To find parcel score of a number, give back the number plus 5.\n')
                paths=(main,second,decl)
                def output():
                    return subprocess.check_output([sys.executable,str(ROOT/"engc.py"),"run",str(main)], timeout=10)
                self.assertEqual(output(),b"7\n")
                def ask(name, unsaved=None):
                    uri=main.as_uri()
                    data=message("initialize",{"rootUri":root.as_uri()},1)
                    data+=message("textDocument/didOpen",{"textDocument":{"uri":uri,"text":main.read_text()}})
                    if unsaved is not None:
                        data+=message("textDocument/didOpen",{"textDocument":{"uri":second.as_uri(),"text":unsaved}})
                    data+=message("textDocument/rename",{"textDocument":{"uri":uri},"position":{"line":2,"character":6},"newName":name},2)
                    data+=message("exit",{})
                    child=subprocess.run([*tool,"lsp"],input=data,capture_output=True,timeout=12,check=True,
                                         env={**os.environ,"PLAIN_NO_UPDATE_CHECK":"1"})
                    replies={m["id"]:m for m in decode(child.stdout) if "id" in m}
                    self.assertTrue(replies[1]["result"]["capabilities"]["renameProvider"])
                    return replies[2]
                before=[p.read_bytes() for p in paths]
                denied=ask("freight")
                self.assertIn("new word already occurs",denied["error"]["message"])
                self.assertIn("project would no longer check", ask("print")["error"]["message"])
                self.assertEqual(before,[p.read_bytes() for p in paths])
                overlay='Note: parcel is not code.\n'+second.read_text()
                changes=ask("cargo",overlay)["result"]["changes"]
                self.assertEqual(set(changes),{p.as_uri() for p in paths})
                self.assertEqual(changes[second.as_uri()][0]["range"]["start"]["line"],2)
                self.assertEqual(before,[p.read_bytes() for p in paths])
                for p in paths:
                    rows=(overlay if p==second else p.read_text()).split("\n")
                    for edit in reversed(changes[p.as_uri()]):
                        r=edit["range"]
                        line,lo,hi=r["start"]["line"],r["start"]["character"],r["end"]["character"]
                        rows[line]=rows[line][:lo]+edit["newText"]+rows[line][hi:]
                    p.write_text("\n".join(rows))
                self.assertEqual(output(),b"7\n")
                self.assertIn('Say "parcel". Say cargo score',second.read_text())
