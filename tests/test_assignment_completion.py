"""Typed completion on an unfinished line in both Plain language servers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))


def frame(message):
    body = json.dumps({"jsonrpc": "2.0", **message}).encode()
    return f"Content-Length: {len(body)}\r\n\r\n".encode() + body


class AssignmentCompletion(unittest.TestCase):
    def test_cursor_limits_types_and_visibility(self):
        source = ('a driver has a name (text).\na shipment has a courier (a driver).\n'
                  'set rider to a new driver with name "Ada".\n'
                  'set delivery to a new shipment with courier rider.\nset count to 3.\n')
        doc = {"uri": "file:///flags.eng"}
        tools = [[sys.executable, "-B", str(ROOT / "engc.py"), "lsp"]]
        if RUST.is_file():
            tools.append([str(RUST), "lsp"])
        for head, expected in [
                ("set the courier of delivery to", [{"label": "rider", "kind": 6, "detail": "a driver"}]),
                ("set count to ", [{"label": "count", "kind": 6, "detail": "a whole number"}]),
                ("set the missing of delivery to ", []),
            ]:
            text = source + head + '\nsay ( .\nset future to a new driver with name "Grace".'
            stream = b"".join(frame(m) for m in [
                {"method": "initialize", "id": 1, "params": {}},
                {"method": "textDocument/didOpen", "params": {"textDocument": dict(doc, text=text)}},
                {"method": "textDocument/completion", "id": 2, "params": {
                    "textDocument": doc, "position": {"line": 5, "character": len(head)}}},
                {"method": "shutdown", "id": 3}, {"method": "exit"}])
            for tool in tools:
                with self.subTest(tool=tool, head=head):
                    out = subprocess.check_output(tool, input=stream, timeout=20)
                    replies = {}
                    while out:
                        header, _, body = out.partition(b"\r\n\r\n")
                        n = int(header.split(b":")[1])
                        message, out = json.loads(body[:n]), body[n:]
                        if "id" in message:
                            replies[message["id"]] = message["result"]
                    self.assertEqual(replies[2]["items"], expected)
