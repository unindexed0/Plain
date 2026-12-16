"""Run the real local-registry 09.10 scenario: python3 tests/dependency_audit_cli.py /path/to/plain."""
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "tests/fixtures/dependency_audit"
AFFECTED = {
    "ok": False, "status": "affected",
    "findings": [{"id": "MOCK-0910-0001", "package": "demo-route", "version": "1.0.0",
                  "path": ["main.eng", "helper.eng", "demo-dispatch@1.0.0", "demo-route@1.0.0"],
                  "fixed_version": "1.0.1"}],
}


@contextmanager
def registry():
    bodies = {}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            if self.path not in bodies:
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(bodies[self.path])

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        index = {"packages": {}}

        def put(name, version, body):
            address = f"/{name}/{version}/{name}.eng"
            bodies[address] = body
            entry = index["packages"].setdefault(name, {"description": "Mock only.", "versions": {}})
            entry["versions"][version] = {"url": base + address, "sha256": sha256(body).hexdigest()}
            bodies["/index.json"] = json.dumps(index).encode()

        t = Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            yield base + "/index.json", put, calls
        finally:
            server.shutdown()
            t.join()


def main(rust):
    tools = [[sys.executable, str(ROOT / "engc.py")], [str(Path(rust).resolve())]]
    with registry() as (index, put, calls), TemporaryDirectory() as temp:
        place = Path(temp)
        env = dict(os.environ, PLAIN_REGISTRY=index, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
        put("demo-dispatch", "1.0.0", b'use the package "demo-route" version "1.0".\n')
        put("demo-route", "1.0.0", b"Note: mock package 1.0.0.\n")
        lanes = []
        for i, tool in enumerate(tools):
            cwd = place / str(i)
            cwd.mkdir()
            for filename in ("main.eng", "helper.eng", "advisories.json"):
                (cwd / filename).write_bytes((EXAMPLE / filename).read_bytes())

            def run(*args, tool=tool, cwd=cwd):
                p = subprocess.run([*tool, *args], cwd=cwd, env=env, capture_output=True, timeout=20)
                assert not p.stderr, p
                return p

            lock = cwd / "plain.lock"
            p = run("get", "main.eng")
            assert p.returncode == 0 and p.stdout == b"got 2 packages; wrote plain.lock\n", p
            lanes.append((cwd, lock, run))

        def lock_identity():
            left, right = (lock.read_bytes() for _, lock, _ in lanes)
            assert left == right
            return sha256(left).hexdigest()

        def verify(label, args, status, expected):
            count = len(calls)
            outputs = []
            for _, lock, run in lanes:
                before = lock.read_bytes() if lock.exists() else None
                p = run("audit", *args, "--json")
                assert p.returncode == status and json.loads(p.stdout) == expected, p
                assert (lock.read_bytes() if lock.exists() else None) == before
                outputs.append(p.stdout)
            assert outputs[0] == outputs[1], outputs
            assert len(calls) == count, (count, calls)
            print(f"{label}: exit={status} {outputs[0].decode().strip()}")

        def error(message):
            return {"ok": False, "status": "error", "message": message}

        args = ["main.eng", "--advisories", "advisories.json"]
        print("affected lock SHA-256:", lock_identity())
        verify("locked transitive package", args, 1, AFFECTED)
        texts = [run("audit", *args) for _, _, run in lanes]
        assert texts[0].stdout == texts[1].stdout == (
            b"MOCK-0910-0001: demo-route 1.0.0 is affected; path: main.eng -> helper.eng -> "
            b"demo-dispatch@1.0.0 -> demo-route@1.0.0; fixed: 1.0.1.\n"
        )
        for invalid in (
            b'{"schema":1,"schema":1,"advisories":[]}',
            b'{"schema":1,"advisories":[{"id":"MOCK","package":"demo-route","affected_versions":["1.0.0"]',
            b'[]',
        ):
            for cwd, _, _ in lanes:
                (cwd / "bad.json").write_bytes(invalid)
            verify("malformed advisory input", ["main.eng", "--advisories", "bad.json"], 2,
                   error("Invalid or unreadable advisory file." if invalid != b"[]" else "Invalid advisory file schema."))
        verify("missing advisory", ["main.eng", "--advisories", "missing.json"], 2,
               error("Invalid or unreadable advisory file."))
        for _, lock, _ in lanes:
            lock.rename(lock.with_suffix(".save"))
        verify("missing lock", args, 2, error("Invalid or unreadable plain.lock."))
        for _, lock, _ in lanes:
            lock.with_suffix(".save").rename(lock)
        for _, lock, _ in lanes:
            lock.with_suffix(".save").write_bytes(lock.read_bytes())
            lock.write_bytes(b'{"edition":"2026","packages":{},"names":[]}')
        verify("malformed lock shape", args, 2, error("Invalid plain.lock package inventory."))
        for _, lock, _ in lanes:
            lock.with_suffix(".save").replace(lock)
        for cwd, lock, _ in lanes:
            lock.with_suffix(".save").write_bytes(lock.read_bytes())
            data = json.loads(lock.read_bytes())
            data["names"].pop("demo-route")
            lock.write_text(json.dumps(data))
        verify("unsupported unversioned address-only lock", args, 2,
               error("Audit requires named packages; the lock contains a URL-only package."))
        for _, lock, _ in lanes:
            lock.with_suffix(".save").replace(lock)
        corrupt = []
        for cwd, _, _ in lanes:
            p, = list((cwd / "plain-packages").glob("*/demo-route/1.0.0/demo-route.eng"))
            corrupt.append((p, p.read_bytes()))
            p.write_bytes(b"Note: changed bytes.\n")
        verify("cached content digest mismatch", args, 2, error("A cached package does not match plain.lock."))
        for path, data in corrupt:
            path.write_bytes(data)
        for cwd, _, _ in lanes:
            (cwd / "helper.eng").write_text("Note: no imports.\n")
        verify("stale unreachable lock", args, 2,
               error("plain.lock has packages not reachable from this program. Run plain get again."))
        for cwd, _, _ in lanes:
            (cwd / "helper.eng").write_bytes((EXAMPLE / "helper.eng").read_bytes())
        for _, lock, _ in lanes:
            lock.with_suffix(".save").write_bytes(lock.read_bytes())
            data = json.loads(lock.read_bytes())
            route = data["names"]["demo-route"]
            alias = route["url"].replace("http:", "https:", 1)
            data["packages"][alias] = data["packages"][route["url"]]
            data["names"]["other-demo-route"] = {"url": alias, "version": "1.0.0"}
            lock.write_text(json.dumps(data))
        verify("two URLs alias one cache slot", args, 2, error("Invalid plain.lock package inventory."))
        for _, lock, _ in lanes:
            lock.with_suffix(".save").replace(lock)
        if sys.platform.startswith("linux"):
            for cwd, _, _ in lanes:
                (cwd / "outer/inner").mkdir(parents=True)
                (cwd / "outer/helper.eng").write_text("Note: a different fixture file.\n")
                (cwd / "alias").symlink_to("outer/inner")
                (cwd / "main.eng").write_text('use "alias/../helper.eng".\n')
            verify("ambiguous lexical path through symlink parent", args, 2,
                   error("Audit cannot normalize a local import through a symbolic-link parent."))
            for cwd, _, _ in lanes:
                (cwd / "main.eng").write_bytes((EXAMPLE / "main.eng").read_bytes())
        put("demo-route", "1.0.1", b"Note: mock package 1.0.1.\n")
        verify("new registry content does not silently upgrade installed lock", args, 1, AFFECTED)
        for _, _, run in lanes:
            assert run("get", "main.eng").returncode == 0
        print("explicit upgraded lock SHA-256:", lock_identity())
        assert all(json.loads(lock.read_bytes())["names"]["demo-route"]["version"] == "1.0.1" for _, lock, _ in lanes)
        verify("upgraded", args, 0, {"ok": True, "status": "clean", "findings": []})
        for cmd in ("check", "core", "ir", "explain", "fmt"):
            left, right = [run(cmd, "main.eng") for _, _, run in lanes]
            assert left.returncode == right.returncode == 0 and left.stdout == right.stdout, (left, right)
        reference_run = lanes[0][2]("run", "main.eng")
        assert reference_run.returncode == 0 and reference_run.stdout == (EXAMPLE / "main.expected").read_bytes()
        print("check/core/ir/explain/fmt match; example output is unchanged; no audit contacted the registry or wrote the lock.")


if __name__ == "__main__":
    main(sys.argv[1])
