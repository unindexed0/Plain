"""Drive the real stdio adapter as an IDE would, through both CLI launchers."""
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/debug_adapter"


class Client:
    def __init__(self, driver):
        self.process = subprocess.Popen(driver, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.queue = Queue()
        self.saved = []
        self.seq = 0
        Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            while True:
                size = None
                while True:
                    header = self.process.stdout.readline()
                    if not header:
                        self.queue.put(EOFError("Adapter closed stdout."))
                        return
                    if header == b"\r\n":
                        break
                    if header.startswith(b"Content-Length: "):
                        size = int(header[16:].strip())
                if size is None:
                    raise ValueError("Missing adapter response length.")
                self.queue.put(json.loads(self.process.stdout.read(size)))
        except Exception as error:
            self.queue.put(error)

    def receive(self, predicate):
        for i, msg in enumerate(self.saved):
            if predicate(msg):
                return self.saved.pop(i)
        while True:
            try:
                msg = self.queue.get(timeout=8)
            except Empty:
                raise AssertionError(f"Adapter timed out: {self.saved}") from None
            if isinstance(msg, Exception):
                raise msg
            if predicate(msg):
                return msg
            self.saved.append(msg)

    def request(self, command, arguments=None, *, ok=True):
        self.seq += 1
        seq = self.seq
        raw = json.dumps({"type": "request", "seq": seq, "command": command, "arguments": arguments or {}}).encode()
        self.process.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
        self.process.stdin.flush()
        response = self.receive(lambda msg: msg.get("request_seq") == seq)
        assert response["success"] == ok, response
        return response.get("body", {}) if ok else response["message"]

    def event(self, name):
        return self.receive(lambda msg: msg.get("event") == name)["body"]

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
            if not pipe.closed:
                pipe.close()


def drivers():
    yield [sys.executable, str(ROOT / "engc.py"), "dap"]
    path = Path(os.environ.get("PLAIN_RUST", ROOT / "compiler-rs/target/release/plain"))
    if path.is_file() or "PLAIN_RUST" in os.environ:
        yield [str(path.resolve()), "dap"]


class DebugAdapter(unittest.TestCase):
    def connect(self, driver, main):
        client = Client(driver)
        self.addCleanup(client.close)
        caps = client.request("initialize", {"adapterID": "plain", "linesStartAt1": True})
        self.assertTrue(caps["supportsConfigurationDoneRequest"])
        client.request("launch", {"program": str(main)})
        client.event("initialized")
        return client

    def break_at(self, client, path, lines):
        return client.request("setBreakpoints", {"source": {"path": str(path)},
                                                 "breakpoints": [{"line": n} for n in lines]})["breakpoints"]

    def test_import_break_step_stack_locals_and_continue(self):
        for driver in drivers():
            with self.subTest(driver=driver):
                client = self.connect(driver, FIXTURE / "main.eng")
                self.assertTrue(self.break_at(client, FIXTURE / "main.eng", [2])[0]["verified"])
                accepted = self.break_at(client, FIXTURE / "leaf.eng", [3, 1, 900])
                self.assertEqual([row["verified"] for row in accepted], [True, False, False])
                self.assertFalse(self.break_at(client, ROOT / "not-in-program.eng", [1])[0]["verified"])
                client.request("configurationDone")
                self.assertEqual(client.event("stopped")["reason"], "breakpoint")
                client.request("stepIn", {"threadId": 1})
                self.assertEqual(client.event("stopped")["reason"], "step")
                frame = client.request("stackTrace", {"threadId": 1})["stackFrames"][0]
                self.assertEqual((frame["source"]["name"], frame["line"]), ("outer.eng", 3))

                client.request("continue", {"threadId": 1})
                self.assertEqual(client.event("stopped")["reason"], "breakpoint")
                stack = client.request("stackTrace", {"threadId": 1})["stackFrames"]
                self.assertEqual([(f["source"]["name"], f["line"]) for f in stack],
                                 [("leaf.eng", 3), ("outer.eng", 3), ("main.eng", 2)])
                self.assertIn("bumped", stack[0]["name"])
                self.assertIn("wrapped", stack[1]["name"])
                leaf = client.request("scopes", {"frameId": stack[0]["id"]})["scopes"][0]["variablesReference"]
                outer = client.request("scopes", {"frameId": stack[1]["id"]})["scopes"][0]["variablesReference"]
                row = {v["name"]: v["value"] for v in client.request("variables", {"variablesReference": leaf})["variables"]}
                self.assertEqual(row["number"], "6")
                self.assertEqual(row["subtotal"], "9")
                caller_row = {v["name"]: v["value"] for v in client.request("variables", {"variablesReference": outer})["variables"]}
                self.assertEqual(caller_row["number"], "6")
                self.assertNotIn("subtotal", caller_row)
                self.assertIn("Unsupported", client.request("evaluate", {"expression": "1 + 1"}, ok=False))

                client.request("next", {"threadId": 1})
                self.assertEqual(client.event("stopped")["reason"], "step")
                frame = client.request("stackTrace", {"threadId": 1})["stackFrames"][0]
                self.assertEqual(frame["line"], 4)
                self.assertIn("not available", client.request("variables", {"variablesReference": leaf}, ok=False))
                new = client.request("scopes", {"frameId": frame["id"]})["scopes"][0]["variablesReference"]
                rows = {v["name"]: v["value"] for v in client.request("variables", {"variablesReference": new})["variables"]}
                self.assertEqual(rows["doubled"], "18")
                client.request("stepOut", {"threadId": 1})
                client.event("stopped")
                self.assertEqual(client.request("stackTrace")["stackFrames"][0]["source"]["name"], "outer.eng")
                client.request("continue", {"threadId": 1})
                self.assertEqual(client.event("output"), {"category": "stdout", "output": "19\n"})
                self.assertEqual(client.event("exited")["exitCode"], 0)
                client.event("terminated")
                client.request("disconnect")
                self.assertEqual(client.process.wait(timeout=5), 0)

    def test_uncaught_error_keeps_imported_frame_and_locals(self):
        for driver in drivers():
            with self.subTest(driver=driver), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                for name in ("main.eng", "outer.eng", "leaf.eng"):
                    shutil.copy(FIXTURE / name, work / name)
                leaf = work / "leaf.eng"
                leaf.write_text(leaf.read_text().replace("subtotal times 2", "subtotal divided by 0"), encoding="utf-8")
                client = self.connect(driver, work / "main.eng")
                client.request("setExceptionBreakpoints", {"filters": ["uncaught"]})
                client.request("configurationDone")
                self.assertEqual(client.event("stopped")["reason"], "exception")
                stack = client.request("stackTrace")["stackFrames"]
                self.assertEqual([(f["source"]["name"], f["line"]) for f in stack],
                                 [("leaf.eng", 3), ("outer.eng", 3), ("main.eng", 2)])
                scope = client.request("scopes", {"frameId": stack[0]["id"]})["scopes"][0]["variablesReference"]
                values = {v["name"]: v["value"] for v in client.request("variables", {"variablesReference": scope})["variables"]}
                self.assertEqual(values["subtotal"], "9")
                self.assertEqual(client.request("exceptionInfo")["exceptionId"], "math")
                client.request("continue")
                self.assertEqual(client.event("exited")["exitCode"], 1)
                client.event("terminated")
                client.request("disconnect")
                self.assertEqual(client.process.wait(timeout=5), 0)

    def test_terminate_at_entry_does_not_execute_authored_statements(self):
        for driver in drivers():
            with self.subTest(driver=driver), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                source = work / "never.eng"
                source.write_text('write "unexpected" to the file "did-run.txt".\n', encoding="utf-8")
                client = Client(driver)
                self.addCleanup(client.close)
                client.request("initialize")
                client.request("launch", {"program": str(source), "stopOnEntry": True})
                client.event("initialized")
                client.request("configurationDone")
                self.assertEqual(client.event("stopped")["reason"], "entry")
                client.request("terminate")
                client.event("terminated")
                self.assertEqual(client.process.wait(timeout=5), 0)
                self.assertFalse((work / "did-run.txt").exists())

    def test_malformed_lengths_are_bounded_and_never_become_commands(self):
        duplicate = b'{"seq":1,"type":"request","command":"initialize","command":"launch"}'
        patterns = (b"Content-Length: 1048577\r\n\r\n",
                    b"Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}",
                    b"Content-Length: 8\r\n\r\n{}",
                    f"Content-Length: {len(duplicate)}\r\n\r\n".encode() + duplicate)
        for driver in drivers():
            for bad in patterns:
                with self.subTest(driver=driver, bad=bad):
                    result = subprocess.run(driver, input=bad, capture_output=True, timeout=6)
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, b"")
                    self.assertIn(b"DAP", result.stderr)


if __name__ == "__main__":
    unittest.main()
