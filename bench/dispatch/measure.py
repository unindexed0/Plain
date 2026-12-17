"""A fixed two-client exercise of the synthetic Dispatch app. No target arguments."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import http.client
import json
import math
import os
from pathlib import Path
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier, Timer
from time import monotonic, perf_counter_ns

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from plainc.app_tests import Visitor, form_values, site_address  # noqa: E402

ASSIGN = {"D01": "Courier A", "D02": "Courier B"}
READS = 12
LIMIT = 30


def verified_port(child, notice):
    """Accept only the loopback listener owned by this child, or fail closed."""
    match = re.fullmatch(r"The site is running at http://localhost:([1-9][0-9]{0,4})", notice)
    if not match or child.poll() is not None:
        raise RuntimeError("The local fixture did not announce its listener.")
    port = int(match[1])
    proc = Path("/proc") / str(child.pid)
    sockets = set()
    for fd in (proc / "fd").iterdir():
        try:
            sockets.add(os.readlink(fd))
        except FileNotFoundError:
            # A descriptor can close after the directory has been read.
            continue
    with (proc / "net/tcp").open() as table:
        for line in table:
            row = line.split()
            if (len(row) >= 10 and f"socket:[{row[9]}]" in sockets and row[3] == "0A"
                    and row[1] == f"0100007F:{port:04X}" and child.poll() is None):
                return port
    raise RuntimeError("No verified child-owned IPv4 loopback listener. No requests sent.")


@contextmanager
def fixture(folder):
    deadline = monotonic() + LIMIT
    exe = folder / "fixture"
    subprocess.run([sys.executable, "-B", str(ROOT / "engc.py"), "build",
                    str(HERE / "fixture.eng"), "-o", str(exe)], cwd=folder,
                   stdout=subprocess.DEVNULL, check=True, timeout=LIMIT - 5)
    # A positive request cap also forces INADDR_LOOPBACK in runtime/web.c.
    env = {"PORT": "0", "PLAIN_WEB_EXIT_AFTER": "48", "PLAIN_WEB_THREADS": "2",
           "PLAIN_LOG_LEVEL": "off"}
    with subprocess.Popen([exe], cwd=folder, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) as child:
        timer = Timer(max(0, deadline - monotonic()), child.kill)
        timer.start()
        ready, reader = site_address(child)
        try:
            port = verified_port(child, ready.get(timeout=4))
            yield child, port
        finally:
            timer.cancel()
            timer.join()
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            reader.join(timeout=1)


def ledger(folder):
    uri = (folder / "dispatch.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as con:
        rows = con.execute("SELECT reference, courier, status FROM deliveries").fetchall()
    result = {ref: (courier, status) for ref, courier, status in rows}
    if len(rows) != 8 or set(result) != {f"D{i:02}" for i in range(1, 9)}:
        raise ValueError("Expected eight distinct seeded orders.")
    return result


def verify(before, after, confirmed):
    expected = before.copy()
    for ref in confirmed:
        expected[ref] = (ASSIGN[ref], "Assigned")
    count = lambda rows: sum(status == "Assigned" for _, status in rows.values())
    if count(before) != 2 or any(before[r] != ("Unassigned", "Unassigned") for r in ASSIGN):
        raise ValueError("Unexpected initial assignment state.")
    changed = sorted(r for r in expected if after.get(r) != expected[r])
    return {"assigned_before": count(before), "assigned_expected": count(before) + len(confirmed),
            "assigned_after": count(after), "unexpected_orders": changed, "ok": after == expected}


def metrics(samples, seconds):
    times = sorted(dt for dt, ok in samples)
    n = len(times)
    errors = sum(not ok for dt, ok in samples)
    return {"attempts": n, "errors": errors, "error_rate": errors / n,
            "successes_per_second": (n - errors) / seconds,
            "latency_ms": {f"p{p}": times[math.ceil(p * n / 100) - 1] / 1e6 for p in (50, 95, 99)}}


def board(visitor, _):
    visitor.open("/board")
    return "Dispatch board" in visitor.page and all(ref in visitor.page for ref in ASSIGN)


def assign(visitor, ref):
    path = "/delivery/" + ref
    visitor.open(path)
    if visitor.path != path or 'formaction="/tap/assign-courier"' not in visitor.page:
        return False
    fields = form_values(visitor.page)
    fields.update({"_back": path, "f-chosen": ASSIGN[ref]})
    visitor.open("/tap/assign-courier", fields)
    return "Courier assigned" in visitor.page


def exercise(folder, child, port):
    reader, writer = Visitor(port), Visitor(port)
    for visitor in (reader, writer):
        if not board(visitor, None):
            raise ValueError("The fixture did not render the seeded board.")
    before = ledger(folder)
    gate = Barrier(3, timeout=3)

    def client(visitor, action, cases):
        samples, successes = [], []
        gate.wait()
        for case in cases:
            if child.poll() is not None:
                raise RuntimeError("The fixture stopped before completing the run.")
            started = perf_counter_ns()
            try:
                ok = action(visitor, case)
            except (OSError, ValueError, http.client.HTTPException):
                ok = False
            samples.append((perf_counter_ns() - started, ok))
            if ok:
                successes.append(case)
        return samples, successes

    with ThreadPoolExecutor(max_workers=2) as pool:
        reads = pool.submit(client, reader, board, range(READS))
        writes = pool.submit(client, writer, assign, ASSIGN)
        start = perf_counter_ns()
        gate.wait()
        r, _ = reads.result()
        w, confirmed = writes.result()
        seconds = (perf_counter_ns() - start) / 1e9
    return {"clients": 2, "server_threads": 2, "orders": len(before), "seconds": seconds,
            "read": metrics(r, seconds), "assign": metrics(w, seconds),
            "overall": metrics(r + w, seconds), "ledger": verify(before, ledger(folder), confirmed),
            "note": "Tiny synthetic sample; p95 and p99 are maxima, not reliable tail estimates."}


def main():
    if len(sys.argv) != 1 or not sys.platform.startswith("linux"):
        raise SystemExit("Run on Linux without arguments. Only the built-in fixture is supported.")
    try:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with fixture(folder) as (child, port):
                report = exercise(folder, child, port)
    except (OSError, ValueError, RuntimeError, queue.Empty, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"Dispatch fixture failed: {exc or type(exc).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return int(not report["ledger"]["ok"] or bool(report["overall"]["errors"]))


if __name__ == "__main__":
    sys.exit(main())
