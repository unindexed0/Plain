"""Bounded readiness-aware HTTP request pool for the local Plain deployment lab."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
from threading import BoundedSemaphore, Condition, Event, Thread
from time import monotonic


HOST = "127.0.0.1"
MAX_NODES = 8
MAX_BODY = 64 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
       "te", "trailer", "transfer-encoding", "upgrade", "proxy-connection"}
LENGTH = re.compile(r"[0-9]{1,6}\Z")
NODE = re.compile(r"[a-z][a-z0-9-]{0,23}\Z")


@dataclass(eq=False)
class Backend:
    name: str
    port: int
    draining: bool = False
    fresh_until: float = 0.0
    active: int = 0
    writes: int = 0
    sent_writes: int = 0
    admitted: int = 0
    probes: int = 0
    last_status: int = 0


def probe_port(port):
    conn = HTTPConnection(HOST, port, timeout=0.4)
    try:
        conn.request("GET", "/health", headers={"Connection": "close"})
        with conn.getresponse() as answer:
            status = answer.status
            return status if status != 200 or answer.read(4) == b"ok\n" else 0
    except (OSError, HTTPException):
        return 0
    finally:
        conn.close()


class Pool:
    """Readiness and draining share one lock with request admission."""
    def __init__(self):
        self.changed = Condition()
        self.stopped = Event()
        self.nodes = {}
        self.cursor = 0
        self.unavailable = 0

    def add(self, name, port):
        if not NODE.fullmatch(name) or type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Use a short lowercase node name and a nonprivileged loopback port.")
        with self.changed:
            if self.stopped.is_set() or name in self.nodes or len(self.nodes) >= MAX_NODES:
                raise ValueError("Closed, duplicate, or full loopback pool.")
            if any(n.port == port for n in self.nodes.values()):
                raise ValueError("A loopback port can belong to just one node.")
            self.nodes[name] = Backend(name, port)
            self.changed.notify_all()

    @staticmethod
    def ready(node, now):
        return not node.draining and node.fresh_until > now

    def inspect(self):
        with self.changed:
            now = monotonic()
            return {n.name: {
                "ready": self.ready(n, now), "draining": n.draining,
                "active": n.active, "active_writes": n.writes, "sent_writes": n.sent_writes, "admitted": n.admitted,
                "probes": n.probes, "last_health_status": n.last_status,
            } for n in self.nodes.values()}

    def wait(self, condition, timeout=10):
        with self.changed:
            # Condition uses an RLock; inspect() can take the same lock.
            if not self.changed.wait_for(lambda: condition(self.inspect()), timeout):
                raise TimeoutError("Loopback rollout condition did not arrive in time.")

    def drain(self, names):
        """Stop admissions immediately, but keep the leases already held."""
        with self.changed:
            nodes = [self.nodes[name] for name in names]
            for n in nodes:
                n.draining = True
                n.fresh_until = 0.0
            self.changed.notify_all()
            return {n.name: n.admitted for n in nodes}

    def take(self, write):
        with self.changed:
            candidates = [] if self.stopped.is_set() else [
                n for n in self.nodes.values() if self.ready(n, monotonic())]
            if not candidates:
                self.unavailable += 1
                return None
            n = candidates[self.cursor % len(candidates)]
            self.cursor += 1
            n.active += 1
            n.writes += int(write)
            n.admitted += 1
            self.changed.notify_all()
            return n

    def sent(self, node):
        with self.changed:
            node.sent_writes += 1
            self.changed.notify_all()

    def release(self, node, write, sent, failed):
        with self.changed:
            if failed:
                node.fresh_until = 0.0
            node.active -= 1
            node.writes -= int(write)
            node.sent_writes -= int(sent)
            self.changed.notify_all()

    def monitor(self):
        def check(node):
            result = probe_port(node.port)
            with self.changed:
                if not node.draining:
                    node.probes += 1
                    node.last_status = result
                    node.fresh_until = monotonic() + 1 if result == 200 else 0.0
                    self.changed.notify_all()

        with ThreadPoolExecutor(max_workers=MAX_NODES) as workers:
            while not self.stopped.is_set():
                with self.changed:
                    batch = [n for n in self.nodes.values() if not n.draining]
                list(workers.map(check, batch))
                self.stopped.wait(0.15)


def connection_tokens(headers):
    return {x.strip().lower() for v in headers.get_all("Connection", []) for x in v.split(",")}


class Proxy(ThreadingHTTPServer):
    daemon_threads = False
    request_queue_size = 32

    def __init__(self, pool):
        self.pool = pool
        self.slots = BoundedSemaphore(32)
        super().__init__((HOST, 0), Forward)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Forward(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(6)
        super().setup()

    def log_message(self, *_):
        pass  # no request metadata, cookie or body in the harness logs

    def finish(self):
        try:
            super().finish()
        except OSError:
            pass

    def do_GET(self):
        self.forward()

    do_HEAD = do_POST = do_GET

    def answer(self, status, data, headers=(), node=None, length=None):
        self.send_response_only(status)
        for k, v in headers:
            self.send_header(k, v)
        if node:
            self.send_header("X-Plain-Lab-Backend", node)
        self.send_header("Content-Length", str(len(data) if length is None else length))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and data:
            self.wfile.write(data)

    def reject(self, status, message):
        self.answer(status, message, [("Content-Type", "text/plain; charset=utf-8")])

    def forward(self):
        path = self.path
        if (not path.startswith("/") or path.startswith("//") or "\\" in path or len(path) > 4096
                or any(ord(c) < 33 or ord(c) > 126 for c in path)):
            return self.reject(400, b"Expected an origin-form local request.\n")
        if path.partition("?")[0] in ("/events", "/metrics"):
            return self.reject(404, b"This lab does not proxy metrics or streams.\n")
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Expect"):
            return self.reject(400, b"Use a bounded Content-Length request.\n")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) > 1 or (lengths and not LENGTH.fullmatch(lengths[0])):
            return self.reject(400, b"Invalid Content-Length.\n")
        size = int(lengths[0]) if lengths else 0
        write = self.command == "POST"
        if size > MAX_BODY:
            return self.reject(413, b"Request too large.\n")
        if size and not write:
            return self.reject(400, b"Unexpected request body.\n")
        try:
            payload = self.rfile.read(size) if size else b""
        except OSError:
            return self.reject(400, b"Incomplete request body.\n")
        if len(payload) != size:
            return self.reject(400, b"Incomplete request body.\n")

        skip = HOP | connection_tokens(self.headers) | {"host", "content-length", "x-plain-lab-backend"}
        skip |= {k.lower() for k in self.headers.keys()
                 if k.lower().startswith("x-forwarded-") or k.lower() == "forwarded"}
        # Do not fold duplicate input fields with special cookie or token semantics.
        heads = {}
        for key, value in self.headers.items():
            low = key.lower()
            if low in skip:
                continue
            if low in heads or any(ord(c) < 32 and c != "\t" for c in value):
                return self.reject(400, b"Ambiguous request header.\n")
            heads[low] = value
        heads["connection"] = "close"
        heads["host"] = f"{HOST}:{self.server.server_port}"

        pool = self.server.pool
        node = pool.take(write)
        if node is None:
            return self.reject(503, b"No ready replica.\n")
        failed = sent = False
        conn = HTTPConnection(HOST, node.port, timeout=8)
        try:
            conn.request(self.command, path, payload if write else None, heads)
            if write:
                pool.sent(node)
                sent = True
            with conn.getresponse() as response:
                status = response.status
                data = response.read(MAX_RESPONSE + 1)
                skip = HOP | connection_tokens(response.headers) | {"content-length", "x-plain-lab-backend"}
                headers = [(k, v) for k, v in response.getheaders() if k.lower() not in skip]
                if (len(data) > MAX_RESPONSE or any("\r" in v or "\n" in v for _, v in headers)
                        or any(k.lower() == "location" and (not v.startswith("/") or v.startswith("//") or "\\" in v)
                               for k, v in headers)):
                    failed = True
                    return self.reject(502, b"Unsupported upstream response; not retried.\n")
                length = response.getheader("Content-Length") if self.command == "HEAD" else None
                length = int(length) if length and LENGTH.fullmatch(length) else None
        except (OSError, HTTPException, ValueError):
            failed = True
            try:
                self.reject(502, b"Upstream request failed; not retried.\n")
            except OSError:
                pass
        else:
            try:
                self.answer(status, data, headers, node.name, length)
            except OSError:
                pass  # Client disconnect after a possible commit; never retry.
        finally:
            conn.close()
            pool.release(node, write, sent, failed)


@contextmanager
def serving(pool):
    with Proxy(pool) as proxy:
        monitor = Thread(target=pool.monitor, name="plain-lab-health")
        front = Thread(target=proxy.serve_forever, name="plain-lab-front")
        monitor.start()
        front.start()
        try:
            yield proxy.server_port
        finally:
            pool.stopped.set()
            proxy.shutdown()
            monitor.join()
            front.join()
