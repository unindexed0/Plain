"""A saved ordinary HTTP error survives unrelated full-queue errors.

Run from the checkout root: python3 -m unittest discover -s tests -p test_http_queue_error.py
Uses both native compilers; PLAIN_TEST_BINARY can name an existing Rust CLI.
Unlike the GET timeout/repeat-join tests, this couples one occupied worker
and one occupied queue slot with an unrelated error *between* joins.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
import unittest

ROOT = Path(__file__).resolve().parents[1]
WAIT = 10       # Watchdog only; phase events, not clock delays, order the fixture.
HTTP_WAIT = 3 * WAIT

SOURCE = """to find the page at an address
  fetch the address into body.
  give back body.
that's all.
set failed to the page at "{url}/failed", in the background.
ask "starting" and remember the answer as begin.
set blocker to the page at "{url}/blocker", in the background.
ask "submitted" and remember the answer as start.
set spare to the page at "{url}/spare", in the background.
try the following.
  say the result of failed.
on error
  say the error kind.
  say the error.
that's all.
try the following.
  set rejected to the page at "{url}/rejected", in the background.
on error
  say the error kind.
  say the error.
that's all.
try the following.
  say the result of failed.
on error
  say the error kind.
  say the error.
that's all.
try the following.
  set rejectedagain to the page at "{url}/rejected-again", in the background.
on error
  say the error kind.
  say the error.
that's all.
ask "checked" and remember the answer as finish.
say the result of blocker.
say the result of spare.
"""


@unittest.skipUnless(os.name == "posix", "requires the ordinary POSIX native pool")
class HTTPQueueError(unittest.TestCase):
    def test_full_queue_does_not_overwrite_or_replay_saved_http_failure(self):
        rust = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()
        self.assertTrue(rust.is_file() and os.access(rust, os.X_OK), f"missing Rust CLI: {rust}")
        compilers = ([sys.executable, ROOT / "engc.py"], [rust])
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env.update(PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="1", PLAIN_NO_UPDATE_CHECK="1")
        for compiler in compilers:
            with self.subTest(compiler=compiler), tempfile.TemporaryDirectory() as folder:
                # The first two submissions need separate synchronization:
                # wait for the failed request to start before enqueuing blocker.
                self.run_case(compiler, env, Path(folder))

    def run_case(self, compiler, env, folder):
        paths, lock = [], Lock()
        first, let_first_fail, blocked, release = Event(), Event(), Event(), Event()

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(HTTP_WAIT)

            def do_GET(self):
                with lock:
                    paths.append(self.path)
                if self.path == "/failed":
                    first.set()
                    self.send_error(503 if let_first_fail.wait(HTTP_WAIT) else 504)
                elif self.path in ("/blocker", "/spare"):
                    if self.path == "/blocker":
                        blocked.set()
                        if not release.wait(HTTP_WAIT):
                            self.send_error(504)
                            return
                    body = self.path[1:].encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(404)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            url = f"http://127.0.0.1:{server.server_port}"
            source, binary = folder / "queue-http.eng", folder / "queue-http"
            source.write_text(SOURCE.format(url=url), encoding="utf-8")
            built = subprocess.run([*compiler, "build", source, "-o", binary], cwd=folder, env=env,
                                   timeout=60, capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            peer = Thread(target=server.serve_forever)
            peer.start()
            try:
                self.verify_native(binary, env, url, first, let_first_fail, blocked, release, paths, lock)
            finally:
                let_first_fail.set()
                release.set()
                server.shutdown()
                peer.join(timeout=WAIT)
                self.assertFalse(peer.is_alive(), "loopback listener did not exit")

    def verify_native(self, binary, env, url, first, let_first_fail, blocked, release, paths, lock):
        network = f"network\nThe request to {url}/failed failed with status 503.\n"
        overload = "overload\nThe background queue is full.\n"
        milestones = (b"starting ", b"submitted ", ((network + overload) * 2 + "checked ").encode())
        found = Queue()
        with subprocess.Popen([binary], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            def read_milestones():
                for mark in milestones:
                    found.put(proc.stdout.read(len(mark)))

            def milestone(index, phase):
                try:
                    actual = found.get(timeout=WAIT)
                except Empty:
                    with lock:
                        seen = paths.copy()
                    self.fail(f"{phase}: no complete transcript; child={proc.poll()}, requests={seen}")
                self.assertEqual(actual, milestones[index], phase)

            def proceed():
                proc.stdin.write(b"go\n")
                proc.stdin.flush()

            reader = Thread(target=read_milestones, daemon=True)
            reader.start()
            try:
                milestone(0, "first job submitted")
                self.assertTrue(first.wait(WAIT), "first GET did not reach loopback")
                proceed()
                milestone(1, "blocker submitted")
                let_first_fail.set()
                self.assertTrue(blocked.wait(WAIT), "blocker GET did not take over sole worker")
                proceed()
                milestone(2, "repeat joins under confirmed overload")
                with lock:
                    self.assertEqual(paths, ["/failed", "/blocker"])
                reader.join(timeout=WAIT)
                self.assertFalse(reader.is_alive())
                release.set()
                out, err = proc.communicate(input=b"go\n", timeout=WAIT)
                self.assertEqual((proc.returncode, out, err), (0, b"blocker\nspare\n", b""))
                with lock:
                    self.assertEqual(paths, ["/failed", "/blocker", "/spare"])
            finally:
                let_first_fail.set()
                release.set()
                if proc.poll() is None:
                    proc.kill()
                reader.join(timeout=WAIT)
                proc.wait(timeout=WAIT)
