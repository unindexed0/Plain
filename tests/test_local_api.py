"""Harness-level HTTP assertions, not new Plain syntax or external API access."""
from contextlib import closing
from email.parser import BytesHeaderParser
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures/local_api"
TEMPLATE = (FIX / "client.eng.in").read_text(encoding="utf-8")


class Items(BaseHTTPRequestHandler):
    timeout = 4

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/items":
            return self.send_error(404)
        with closing(sqlite3.connect(self.server.database)) as db:
            rows = db.execute("SELECT score FROM items ORDER BY id").fetchall()
        self.reply(200, [{"score": score} for (score,) in rows])

    def do_POST(self):
        if self.path != "/items":
            return self.send_error(404)
        if self.headers.get("Content-Type") != "application/json" or not 0 < int(self.headers.get("Content-Length", 0)) < 128:
            return self.send_error(400)
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not isinstance(value, dict) or set(value) != {"score"} or type(value["score"]) is not int:
            return self.send_error(400)
        with closing(sqlite3.connect(self.server.database)) as db:
            db.execute("INSERT INTO items(score) VALUES (?)", (value["score"],))
            db.commit()
        self.reply(201, value)

    def reply(self, status, result):
        # Capture the exact outbound HTTP bytes before sending them to Plain.
        body = json.dumps(result, separators=(",", ":")).encode()
        wire = self.wfile
        self.wfile = io.BytesIO()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            packet = self.wfile.getvalue()
        finally:
            self.wfile = wire
        self.server.events.append((self.command, packet))
        wire.write(packet)


class LocalAPI(unittest.TestCase):
    def round_trip(self, compiler, negative):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db = root / "items.sqlite"
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, score INTEGER NOT NULL)")
                conn.commit()
            with HTTPServer(("127.0.0.1", 0), Items) as server:
                server.database, server.events = db, []
                source = TEMPLATE.replace(":PORT/", f":{server.server_port}/")
                if negative:
                    source = source.replace("in result to be 9.", "in result to be 8.")
                (root / "main.eng").write_text(source, encoding="utf-8")
                shutil.copyfile(FIX / "library.eng", root / "library.eng")
                thread = threading.Thread(target=server.serve_forever, args=(0.02,))
                thread.start()
                try:
                    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", NO_PROXY="*", no_proxy="*")
                    proc = subprocess.run([*compiler, "test", "main.eng"], env=env, cwd=root,
                                          text=True, capture_output=True, timeout=90)
                finally:
                    server.shutdown()
                    thread.join()
            self.assertEqual(proc.returncode, int(negative), proc.stdout + proc.stderr)
            self.assertEqual(proc.stderr, "")
            self.assertEqual([method for method, _ in server.events], ["GET", "POST", "GET"])
            expected = [(200, []), (201, {"score": 9}), (200, [{"score": 9}])]
            for (method, raw), (status, body) in zip(server.events, expected):
                self.assert_response(raw, status, body, method)
            return proc.stdout

    def assert_response(self, packet, status, body, method):
        first, payload = packet.split(b"\r\n", 1)
        headers, actual = payload.split(b"\r\n\r\n", 1)
        fields = BytesHeaderParser().parsebytes(headers)
        self.assertEqual(int(first.split()[1]), status, f"{method} response status")
        self.assertEqual(fields.get_all("Content-Type"), ["application/json; charset=utf-8"],
                         f"{method} response Content-Type")
        self.assertEqual(fields.get_all("Cache-Control"), ["no-store"], f"{method} response Cache-Control")
        self.assertEqual(fields.get_all("Content-Length"), [str(len(actual))], f"{method} response Content-Length")
        try:
            parsed = json.loads(actual.decode("utf-8"))
        except ValueError as error:
            self.fail(f"{method} response JSON: {error}")
        # Canonicalize before comparing so JSON numbers and booleans stay distinct.
        self.assertEqual(json.dumps(parsed, sort_keys=True), json.dumps(body, sort_keys=True),
                         f"{method} response JSON")

    def test_response_diagnostics(self):
        def response(status, content_type, body):
            headers = (f"HTTP/1.0 {status} Test\r\nContent-Type: {content_type}\r\n"
                       f"Cache-Control: no-store\r\nContent-Length: {len(body)}\r\n\r\n")
            return headers.encode("ascii") + body

        content_type = "application/json; charset=utf-8"
        self.assert_response(response(201, content_type, b'{ "score": 9 }'), 201, {"score": 9}, "POST")
        for packet, field in [
            (response(200, content_type, b'{"score":9}'), "status"),
            (response(201, "text/plain", b'{"score":9}'), "Content-Type"),
            (response(201, content_type, b'{"score":8}'), "JSON"),
            (response(201, content_type, b'{"score":'), "JSON"),
        ]:
            with self.subTest(field=field):
                with self.assertRaisesRegex(AssertionError, f"POST response {field}"):
                    self.assert_response(packet, 201, {"score": 9}, "POST")

    def test_repeat_and_mismatch(self):
        commands = [[sys.executable, "-B", str(ROOT / "engc.py")]]
        if os.environ.get("PLAIN_TEST_BINARY"):
            commands.append([str(Path(os.environ["PLAIN_TEST_BINARY"]).resolve())])
        for command in commands:
            with self.subTest(compiler=Path(command[0]).name):
                for _ in range(2):
                    self.assertEqual(self.round_trip(command, False),
                                     "PASS Local library round trip\n1 tests, 1 passed, 0 failed.\n")
                self.assertEqual(self.round_trip(command, True),
                                 "FAIL Local library round trip\n  line 11: Expected 8, got 9.\n"
                                 "1 tests, 0 passed, 1 failed.\n")
