"""Real authored client + server, loopback only, with native and reference backends."""
from contextlib import contextmanager
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Thread
import time

ROOT = Path(__file__).resolve().parents[1]
PY = [sys.executable, "-B", str(ROOT/"engc.py")]
EX = ROOT/"examples/web"
ENV = {**os.environ, "PLAIN_EXPERIMENTAL_SOCKETS":"1", "PLAIN_NO_UPDATE_CHECK":"1", "PYTHONUNBUFFERED":"1"}
CHURN = '''set initial to socket udp 0.
set chosen to socket port initial.
set closed to socket close initial.
say "before".
wait 400 milliseconds.
repeat 96 times
  set temporary to socket udp chosen.
  set closed to socket close temporary.
  set listener to socket listen 0.
  set closed to socket close listener.
that's all.
try to say socket listen -1, and if that fails, say the error kind and then the error.
set local to socket udp chosen.
set payload to a byte buffer of size 3.
set sent to socket datagram local, chosen, payload, 200.
try to set too narrow to socket receive local, 2, 200, and if that fails, say the error kind and then the error.
set sent to socket datagram local, chosen, payload, 200.
set allowed to socket receive local, 3, 200.
say byte 2 of allowed.
set closed to socket close local.
say "after".
wait 400 milliseconds.
'''


@contextmanager
def child(command, cwd):
    p = subprocess.Popen(["stdbuf", "-oL", *command], cwd=cwd, env=ENV,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    q = Queue()
    def output():
        for line in p.stdout:
            q.put((time.monotonic(), line.rstrip("\n")))
        q.put((time.monotonic(), None))
    thread = Thread(target=output, daemon=True)
    thread.start()
    try:
        yield p, q
    finally:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=5)
        thread.join(timeout=5)
        p.stdout.close()
        p.stderr.close()


def line(q, value=None):
    at, got = q.get(timeout=12)
    assert got is not None and (value is None or got == value), (value, got)
    return at, got


def ok(p):
    assert p.wait(timeout=5) == 0, p.stderr.read()
    assert not p.stderr.read()


def check(label, cli, folder, ref):
    folder.mkdir()
    churn = folder/"churn.eng"
    churn.write_text(CHURN)

    def compile(source, name):
        if ref:
            return [*cli, "run", str(source)]
        exe = folder/name
        result = subprocess.run([*cli, "build", str(source), "-o", str(exe)], cwd=folder,
                                env=ENV, capture_output=True, text=True, timeout=90)
        assert result.returncode == 0, result.stderr
        return [str(exe)]

    server = compile(EX/"loopback-socket-server.eng", "server")
    client = compile(EX/"loopback-socket-client.eng", "client")
    with child(server, folder) as (serv, sout):
        tp, up = line(sout)[1], line(sout)[1]
        assert 0 < int(tp) < 65536 and 0 < int(up) < 65536
        with child([*client, tp, up], folder) as (cl, cout):
            line(cout, "7 0 255")
            start_tcp, _ = line(cout, "waiting tcp")
            end_tcp, _ = line(cout, "socket Loopback socket timed out.")
            assert .095 <= end_tcp-start_tcp <= 2, end_tcp-start_tcp
            line(cout, "7 0 255")
            start, _ = line(cout, "waiting udp")
            end, _ = line(cout, "socket Loopback socket timed out.")
            assert .12 <= end-start <= 2, end-start
            line(cout, "socket Socket handle is closed, invalid or of the wrong kind.")
            line(cout, "port reused")
            ok(cl)
        line(sout, "7 0 255")
        line(sout, "7 0 255")
        ok(serv)
    with child(compile(churn, "churn"), folder) as (proc, out):
        line(out, "before")
        before = len(list(Path(f"/proc/{proc.pid}/fd").iterdir()))
        line(out, "socket Invalid loopback socket port.")
        line(out, "socket UDP datagram exceeds the receive buffer.")
        line(out, "0")
        line(out, "after")
        after = len(list(Path(f"/proc/{proc.pid}/fd").iterdir()))
        assert after == before, (before, after)
        ok(proc)
    print(f"{label}: authored TCP and UDP echo 7,0,255; TCP timeout {(end_tcp-start_tcp)*1000:.1f} ms, UDP {(end-start)*1000:.1f} ms; "
          f"stale handle rejected, port reused, 192 open/close cycles with {before} to {after} descriptors", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="plain-socket-test-") as work:
        root = Path(work)
        check("Interpreter", PY, root/"reference", True)
        check("Python native", PY, root/"python", False)
        if len(sys.argv) > 1:
            check("Rust native", [str(Path(sys.argv[1]).resolve())], root/"rust", False)
