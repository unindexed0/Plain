"""Native HTTP setup and sequential retry behavior."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux and cc")
class HttpRequestSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = Path(__file__).with_name("http_request_setup.c")
        runtime = fixture.parents[1] / "runtime"
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = temp.name
        cls.exe = Path(cls.folder) / "http_request_setup"
        subprocess.run(["cc", "-O2", "-ffunction-sections", "-fdata-sections",
                        "-Wl,--gc-sections", fixture, runtime / "crypto.c",
                        "-pthread", "-lgc", "-lm", "-ldl", "-o", cls.exe],
                       check=True, timeout=60)

    def run_fixture(self, *args):
        env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        result = subprocess.run([self.exe, *args], timeout=8, cwd=self.folder, env=env)
        if result.returncode == 77:
            self.skipTest("libcurl unavailable")
        result.check_returncode()

    def test_header_and_option_failures(self):
        self.run_fixture()

    def test_retry_discards_old_body_but_does_not_retry_404(self):
        paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                paths.append((self.path, self.headers["Content-Type"], self.headers["X-Probe"], body))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"posted")

            def do_GET(self):
                paths.append(self.path)
                if self.path == "/recover":
                    status, body = (503, b"stale") if paths.count(self.path) == 1 else (200, b"fresh")
                else:
                    status, body = 404, b"missing"
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.run_fixture(base + "/recover", base + "/missing", base + "/submit")
            finally:
                server.shutdown()
                thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(paths, [("/submit", "application/json", "test", b"{}"),
                                     "/recover", "/recover", "/missing"])
