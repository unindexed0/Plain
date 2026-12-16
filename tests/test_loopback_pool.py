"""Protocol and concurrency controls; the real PostgreSQL stress test is scale.py."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
import unittest

from tools.loopback_pool import HOST, Pool, serving


class State:
    def __init__(self, name, ready=True):
        self.name = name
        self.ready = ready
        self.writes = 0
        self.reads = 0
        self.drop = False
        self.entered = Event()
        self.release = Event()


@contextmanager
def backend(state):
    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, status, body):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                self.send(200 if state.ready else 503, b"ok\n" if state.ready else b"not ready\n")
            else:
                state.reads += 1
                self.send(200, state.name.encode())

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            state.writes += 1
            state.entered.set()
            if state.drop:
                return  # a committed but unacknowledged request must never be replayed
            if state.release.wait(timeout=4):
                self.send(200, state.name.encode())
            else:
                self.send(503, b"test stall")

    with ThreadingHTTPServer((HOST, 0), Stub) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_port
        finally:
            state.release.set()
            server.shutdown()
            thread.join(timeout=3)


def request(port, method, path, body=None):
    conn = HTTPConnection(HOST, port, timeout=6)
    try:
        conn.request(method, path, body)
        with conn.getresponse() as response:
            return response.status, response.getheader("X-Plain-Lab-Backend"), response.read()
    finally:
        conn.close()


class LoopbackPoolTests(unittest.TestCase):
    def test_unready_never_receives_admissions_and_drain_keeps_active_post(self):
        a, b = State("alpha"), State("beta", ready=False)
        pool = Pool()
        with backend(a) as aa, backend(b) as bb, serving(pool) as port:
            pool.add("alpha", aa)
            pool.add("beta", bb)
            pool.wait(lambda n: n["alpha"]["ready"] and n["beta"]["last_health_status"] == 503)
            self.assertEqual(request(port, "GET", "/app"), (200, "alpha", b"alpha"))
            self.assertEqual((b.reads, b.writes, pool.inspect()["beta"]["admitted"]), (0, 0, 0))
            b.ready = True
            pool.wait(lambda n: n["beta"]["ready"])
            with ThreadPoolExecutor(max_workers=1) as workers:
                pending = workers.submit(request, port, "POST", "/app", b"work")
                try:
                    self.assertTrue(b.entered.wait(3))
                    pool.wait(lambda n: n["beta"]["sent_writes"] == 1)
                    cutoff = pool.drain(["beta"])
                    self.assertEqual(request(port, "GET", "/app"), (200, "alpha", b"alpha"))
                    self.assertFalse(pending.done())
                finally:
                    b.release.set()
                self.assertEqual(pending.result(timeout=5), (200, "beta", b"beta"))
            pool.wait(lambda n: n["beta"]["active"] == 0)
            self.assertEqual(pool.inspect()["beta"]["admitted"], cutoff["beta"])

    def test_ambiguous_post_is_never_retried(self):
        a, b = State("alpha"), State("beta")
        a.drop = True
        pool = Pool()
        with backend(a) as aa, backend(b) as bb, serving(pool) as port:
            pool.add("alpha", aa)
            pool.add("beta", bb)
            pool.wait(lambda n: n["alpha"]["ready"] and n["beta"]["ready"])
            status, _, body = request(port, "POST", "/app", b"committed before disconnect")
            self.assertEqual(status, 502)
            self.assertIn(b"not retried", body)
            self.assertEqual((a.writes, b.writes), (1, 0))

    def test_empty_pool_and_ambiguous_body_framing(self):
        pool = Pool()
        with serving(pool) as port:
            self.assertEqual(request(port, "GET", "/app")[0], 503)
            self.assertEqual(request(port, "GET", "/metrics")[0], 404)
            conn = HTTPConnection(HOST, port, timeout=3)
            try:
                conn.putrequest("POST", "/app")
                conn.putheader("Content-Length", "0")
                conn.putheader("Content-Length", "0")
                conn.endheaders()
                with conn.getresponse() as result:
                    self.assertEqual(result.status, 400)
            finally:
                conn.close()
            self.assertEqual(pool.unavailable, 1)
