"""Loopback acceptance using the public Python and Rust native CLIs."""

import contextlib
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = """to find the page at an address
  fetch the address into page.
  give back page.
that's all.
"""


def listen(stack):
    server = stack.enter_context(socket.socket())
    server.bind(("127.0.0.1", 0))
    server.listen()
    server.settimeout(5)
    return server


def accept(stack, server, route):
    conn = stack.enter_context(server.accept()[0])
    conn.settimeout(5)
    request = bytearray()
    while b"\r\n\r\n" not in request:
        chunk = conn.recv(1024)
        assert chunk and len(request) < 8192, request
        request.extend(chunk)
    assert request.split()[1] == route, request
    return conn


def reply(conn, body, size=4, status="200 OK"):
    head = f"HTTP/1.1 {status}\r\nContent-Length: {size}\r\nConnection: close\r\n\r\n"
    conn.sendall(head.encode() + body)


def read_line(proc):
    assert select.select([proc.stdout], [], [], 5)[0], "expected output before slow response"
    return proc.stdout.readline()


def case(frontend, mode):
    with contextlib.ExitStack() as stack:
        slow = listen(stack)
        fast = listen(stack)
        a = f"http://127.0.0.1:{slow.getsockname()[1]}/slow"
        b = f"http://127.0.0.1:{fast.getsockname()[1]}/fast"
        source = WRAPPER + (
            f'set slowjob to the page at "{a}", in the background.\n'
            f'set fastjob to the page at "{b}", in the background.\n'
        )
        if mode == "error":
            source += ("try the following\n  wait for fastjob.\non error\n"
                       "  say the error kind.\n  say the error.\nthat's all.\n")
        else:
            source += "say the result of fastjob.\n"
        source += "say the result of slowjob.\n"
        temp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        entry = temp / "case.eng"
        exe = temp / "case"
        entry.write_text(source, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not (
            k.startswith("PLAIN_EXPERIMENTAL_") or k == "PLAIN_QUEUE_LIMIT"
        )}
        env.update(PLAIN_WORKERS="1", PLAIN_NO_UPDATE_CHECK="1", NO_PROXY="*", no_proxy="*")
        if mode != "stock":
            env["PLAIN_EXPERIMENTAL_HTTP"] = "1"
        subprocess.run([*frontend, "build", str(entry), "-o", str(exe)],
                       cwd=ROOT, check=True, env=env, timeout=180)
        proc = subprocess.Popen(["stdbuf", "-oL", str(exe)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, bufsize=0)
        try:
            first = accept(stack, slow, b"/slow")
            reply(first, b"S")
            prefix = b""
            if mode == "stock":
                assert not select.select([fast, proc.stdout], [], [], 0.15)[0]
                first.sendall(b"low")
                assert first.recv(1) == b""
            second = accept(stack, fast, b"/fast")
            if mode == "error":
                reply(second, b"Fail", status="503 Service Unavailable")
                prefix = read_line(proc) + read_line(proc)
                assert prefix == f"network\nThe request to {b} failed with status 503.\n".encode()
            else:
                reply(second, b"Fast")
                if mode == "preview":
                    prefix = read_line(proc)
                    assert prefix == b"Fast\n", prefix
            assert second.recv(1) == b""
            if mode != "stock":
                first.sendall(b"low")
                assert first.recv(1) == b""
            tail, err = proc.communicate(timeout=5)
            expected = prefix + b"Slow\n" if mode == "error" else b"Fast\nSlow\n"
            assert proc.returncode == 0 and prefix + tail == expected and not err, (prefix, tail, err)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)
        print(f"{mode}: OK", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/http_preview_native.py PATH_TO_RUST_PLAIN")
    frontends = ([sys.executable, str(ROOT / "engc.py")], [str(Path(sys.argv[1]).resolve())])
    for frontend in frontends:
        print("Testing", *frontend, flush=True)
        for mode in ("stock", "preview", "error"):
            case(frontend, mode)
