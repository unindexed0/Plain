"""Run two gated HTTP fixtures on loopback only; no sleeps or external traffic.

From the repository root on Linux with libcurl development headers:
  cc -ffunction-sections -fdata-sections -Wl,--gc-sections \
    tools/curl-response-seam.c tools/curl-response-seam-bridge.c -lcurl -o /tmp/plain-curl-probe
  python3 tools/check-curl-response-seam.py /tmp/plain-curl-probe

This tests the real preparation and result ownership helpers, not Plain
worker scheduling. Each HTTP fixture runs in a separate server thread.
"""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from queue import Queue
import subprocess
import sys
import threading


def fixture(stack, label):
    arrived, release = threading.Event(), threading.Event()
    errors = Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("X-Fixture") != "yes":
                errors.put("missing custom header")
                self.send_error(400)
                return
            arrived.set()
            if not release.wait(4):
                errors.put("fixture timed out")
                return
            payload = label.encode("ascii")
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    server = stack.enter_context(HTTPServer(("127.0.0.1", 0), Handler))
    server.timeout = 4
    worker = threading.Thread(target=server.handle_request, daemon=True)
    worker.start()
    stack.callback(worker.join, 5)
    stack.callback(release.set)
    return f"http://127.0.0.1:{server.server_port}/", arrived, release, errors


def run(executable, first):
    with ExitStack() as stack:
        fixtures = {label: fixture(stack, label) for label in "AB"}
        proc = stack.enter_context(subprocess.Popen(
            [executable, *(fixtures[k][0] for k in "AB")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ))
        stack.callback(lambda: proc.kill() if proc.poll() is None else None)
        observed = Queue()
        def read_completions():
            for line in proc.stdout:
                observed.put(line.strip())

        reader = threading.Thread(target=read_completions, daemon=True)
        reader.start()
        assert fixtures["A"][1].wait(2), "A did not arrive"
        proc.stdin.write("B")
        proc.stdin.flush()
        assert fixtures["B"][1].wait(2), "B could not start while A was parked"
        second = "A" if first == "B" else "B"
        for label in first, second:
            fixtures[label][2].set()
            assert observed.get(timeout=2) == label
        assert proc.wait(timeout=2) == 0
        reader.join(timeout=2)
        assert not reader.is_alive() and observed.empty()
        assert all(f[3].empty() for f in fixtures.values())


if __name__ == "__main__":
    executable = str(Path(sys.argv[1]).resolve())
    for first in "BA":
        run(executable, first)
        print(f"{first} completed first while other response was held")
