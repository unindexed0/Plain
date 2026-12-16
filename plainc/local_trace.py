"""Value-free OpenTelemetry-compatible JSON Lines, for a private Linux file."""
import contextvars
from contextlib import contextmanager
import json
import os
import re
import secrets
import stat
import sys
import time

_TRACE = contextvars.ContextVar("plain_trace", default="")
_TRACE_PATTERN = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")
_TRACE_OPS = {
    "http.server": 2, "http.client": 3, "db.query": 3, "db.load": 3, "db.keep": 3,
    "job.run": 5, "queue.enqueue": 4, "queue.run": 5, "queue.db.commit": 3,
}


def traceparent(value):
    match = _TRACE_PATTERN.fullmatch(value) if isinstance(value, str) else None
    return value if match and int(match[1], 16) and int(match[2], 16) else ""


def current_trace():
    return _TRACE.get()


def trace_enabled():
    path = os.environ.get("PLAIN_TRACE_FILE")
    if not sys.platform.startswith("linux") or not path:
        return False
    try:
        info = os.lstat(path)
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077 and info.st_nlink == 1)
    except (OSError, ValueError):
        return False


def _append_span(span):
    import fcntl
    # Never create a path, follow a symlink, block opening a FIFO, or use an unsafe mode.
    path = os.environ["PLAIN_TRACE_FILE"]
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
                return
            line = json.dumps({"resourceSpans": [{
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "plain.reference"}}]},
                "scopeSpans": [{"scope": {"name": "plain"}, "spans": [span]}],
            }]}, separators=(",", ":")).encode("ascii") + b"\n"
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass  # telemetry cannot change the application result


def _trace_id(count):
    while True:
        value = secrets.token_hex(count)
        if int(value, 16):
            return value


@contextmanager
def trace_span(name, incoming=None):
    """None inherits within the worker; an explicit invalid header starts a new trace."""
    outcome = {"error": False}
    parent = current_trace() if incoming is None else traceparent(incoming)
    if not trace_enabled() or (not parent and incoming is None):
        yield outcome
        return
    # All names come from fixed call sites, never incoming app values.
    kind = _TRACE_OPS[name]
    trace = parent[3:35] if parent else _trace_id(16)
    span = _trace_id(8)
    start, mono = time.time_ns(), time.monotonic_ns()
    token = _TRACE.set(f"00-{trace}-{span}-01")
    try:
        yield outcome
    except BaseException:
        outcome["error"] = True
        raise
    finally:
        _TRACE.reset(token)
        end = start + time.monotonic_ns() - mono
        _append_span({
            "traceId": trace, "spanId": span, "parentSpanId": parent[36:52],
            "name": name, "kind": kind, "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
            "events": [{"name": "plain.operation.complete", "timeUnixNano": str(end)}],
            "status": {"code": 2 if outcome["error"] else 0},
        })
