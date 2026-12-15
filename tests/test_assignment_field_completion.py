"""Typed field completion with a bounded edit that preserves the row suffix."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_assignment_completion import ROOT, RUST, frame


class AssignmentFieldCompletion(unittest.TestCase):
    def test_partial_field_edit_keeps_receiver_and_right_hand_side(self):
        prefix = ("a parcel has a contact name (text) and a count (a number).\n"
                  "a customer has a contact number (text).\n"
                  'set delivery to a new parcel with contact name "old" and count 2.\n'
                  'set buyer to a new customer with contact number "555".\n')
        head = "set the contact n"
        unknown = "set the nonexistent f"
        tail = ' of delivery to "new \U0001f680".'
        line = prefix.count("\n")
        with tempfile.TemporaryDirectory(prefix="plain-field-completion-") as folder:
            uri = (Path(folder) / "parcel.eng").as_uri()
            text = prefix + head + tail + '\nsay ( .'
            tools = [[sys.executable, "-B", str(ROOT / "engc.py")]]
            if RUST.is_file():
                tools.append([str(RUST.resolve())])
            for tool in tools:
                with self.subTest(backend=Path(tool[0]).name):
                    stream = b"".join(frame(msg) for msg in [
                        {"method": "initialize", "params": {}, "id": 1},
                        {"method": "textDocument/didOpen", "params": {
                            "textDocument": {"uri": uri, "languageId": "plain", "version": 1, "text": text}}},
                        {"method": "textDocument/completion", "params": {
                            "textDocument": {"uri": uri}, "position": {"line": line, "character": len(head)}}, "id": 2},
                        {"method": "textDocument/didChange", "params": {
                            "textDocument": {"uri": uri, "version": 2},
                            "contentChanges": [{"text": prefix + unknown + tail}]}},
                        {"method": "textDocument/completion", "params": {
                            "textDocument": {"uri": uri}, "position": {"line": line, "character": len(unknown)}}, "id": 4},
                        {"method": "shutdown", "id": 3},
                        {"method": "exit"},
                    ])
                    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
                    p = subprocess.run([*tool, "lsp"], input=stream, capture_output=True, timeout=15, env=env)
                    self.assertEqual((p.returncode, p.stderr), (0, b""))
                    out = p.stdout
                    replies = {}
                    while out:
                        header, _, body = out.partition(b"\r\n\r\n")
                        end = int(header.split(b":")[1])
                        reply, out = json.loads(body[:end]), body[end:]
                        if "id" in reply:
                            replies[reply["id"]] = reply["result"]
                    self.assertEqual(replies[4]["items"], [])
                    items = replies[2]["items"]
                    self.assertEqual(items, [{
                        "label": "contact name", "kind": 5, "detail": "text",
                        "textEdit": {"range": {"start": {"line": line, "character": 8},
                                               "end": {"line": line, "character": len(head)}},
                                     "newText": "contact name"},
                    }])
                    edit = items[0]["textEdit"]
                    row = head + tail
                    left = edit["range"]["start"]["character"]
                    right = edit["range"]["end"]["character"]
                    edited = row[:left] + edit["newText"] + row[right:]
                    self.assertEqual(edited, "set the contact name" + tail)
                    path = Path(folder) / "parcel.eng"
                    path.write_text(prefix + edited + "\n", encoding="utf-8")
                    check = subprocess.run([*tool, "check", str(path)], capture_output=True, timeout=15, env=env)
                    self.assertEqual((check.returncode, check.stderr), (0, b""))
                    path.write_text(prefix + unknown + tail + "\n", encoding="utf-8")
                    rejected = subprocess.run([*tool, "check", str(path)], capture_output=True, timeout=15, env=env)
                    self.assertEqual(rejected.returncode, 1)
                    self.assertEqual(rejected.stderr, b"parcel.eng, line 5:\nWrite it like: set age to 18.\n")
