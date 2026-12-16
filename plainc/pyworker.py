"""Bounded optional Python worker transport. Reuse is not a sandbox."""
import json
import os
import selectors
import subprocess
import sys
import threading
import time

LIMIT = 1024 * 1024
TIMEOUT = 5
FAILED = "Python worker stopped, timed out or returned an invalid response; call was not retried."
TOO_LARGE = "Python worker request exceeds the 1 MiB limit."

# Native builds embed this same source (tools/make_python_worker.py).
WORKER = r'''import importlib, json, os, sys, traceback

LIMIT = 1048576
ITEMS = 256
proto = os.fdopen(os.dup(1), "wb", buffering=0)
os.dup2(2, 1)
sys.stdout = sys.stderr
requests = sys.stdin.buffer
for _ in range(1024):
    line = requests.readline(LIMIT + 1)
    if not line or len(line) > LIMIT or not line.endswith(b"\n"):
        break
    try:
        name, args = json.loads(line)
        if any(isinstance(x, list) and len(x) > ITEMS for x in args):
            raise ValueError("Python batch arguments are limited to 256 items")
        parts, err = name.split("."), None
        for k in range(len(parts) - 1, -1, -1):
            try:
                f = importlib.import_module(".".join(parts[:k]) or "builtins")
                break
            except ImportError as e:
                err = err or e
        for p in parts[k:]:
            if err and not hasattr(f, p):
                raise err
            f = getattr(f, p)
        value = f(*args)
        if isinstance(value, list) and len(value) > ITEMS:
            raise ValueError("Python batch results are limited to 256 items")
        payload = ["ok", json.dumps(value)]
    except Exception as e:
        payload = ["error", traceback.format_exception_only(type(e), e)[-1].strip().splitlines()[-1][:4096]]
    reply = json.dumps(payload).encode("ascii") + b"\n"
    if len(reply) > LIMIT:
        reply = b'["error", "Python worker response exceeds the 1 MiB limit."]\n'
    while reply:
        n = proto.write(reply)
        if not n:
            raise BrokenPipeError()
        reply = reply[n:]
'''


class PythonWorker:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.calls = 0

    def _stop(self):
        if self.process is not None:
            p, self.process = self.process, None
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()

    def close(self):
        with self.lock:
            self._stop()

    def __del__(self):
        self.close()

    def call(self, symbol, data):
        packet = ('[' + json.dumps(symbol) + ',' + data + ']\n').encode("utf-8")
        if len(packet) > LIMIT:
            return "error", TOO_LARGE
        with self.lock:
            try:
                if self.process is None:
                    self.process = subprocess.Popen(
                        [os.getenv("PLAIN_PYTHON") or "python3", "-c", WORKER],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                    )
                    for stream in (self.process.stdin, self.process.stdout):
                        os.set_blocking(stream.fileno(), False)
                    self.calls = 0
                source, target = self.process.stdout.fileno(), self.process.stdin.fileno()
                deadline = time.monotonic() + TIMEOUT
                pending = memoryview(packet)
                with selectors.DefaultSelector() as ready:
                    ready.register(target, selectors.EVENT_WRITE)
                    while pending:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not ready.select(remaining):
                            raise TimeoutError()
                        pending = pending[os.write(target, pending):]
                    ready.unregister(target)
                    ready.register(source, selectors.EVENT_READ)
                    buffer = bytearray()
                    while len(buffer) <= LIMIT:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not ready.select(remaining):
                            raise TimeoutError()
                        block = os.read(source, min(8192, LIMIT + 1 - len(buffer)))
                        if not block:
                            raise EOFError()
                        buffer.extend(block)
                        if buffer.endswith(b"\n"):
                            break
                if len(buffer) > LIMIT:
                    raise ValueError("oversized response")
                reply = json.loads(buffer)
                if (type(reply) is not list or len(reply) != 2 or
                        reply[0] not in ("ok", "error") or type(reply[1]) is not str):
                    raise ValueError("invalid response")
                self.calls += 1
                if self.calls == 1024:
                    self._stop()
                return reply
            except (OSError, EOFError, ValueError):
                self._stop()
                return "error", FAILED


def reuse_enabled():
    return os.getenv("PLAIN_PYTHON_MODE") == "reuse"
