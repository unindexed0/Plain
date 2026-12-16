"""Paired native and reference SQLite relationships through the public Plain CLI."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
from queue import Empty, Queue
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "examples/web/relational-dispatch.eng"
PY = [sys.executable, str(ROOT / "engc.py")]
RS = [os.environ.get("PLAIN_RELATIONS_RUST", str(ROOT / "compiler-rs/target/release/plain"))]
ENV = dict(os.environ, PORT="0", PLAIN_NO_UPDATE_CHECK="1", PLAIN_LOG_LEVEL="off")
EXPECTED = json.loads(APP.with_suffix(".expected.json").read_text(encoding="utf-8"))


def cli(command, *args, cwd, failure=None):
    run = subprocess.run([*command, *args], cwd=cwd, env=ENV, capture_output=True,
                         text=True, timeout=180)
    if failure is None:
        assert run.returncode == 0, (run.stdout, run.stderr)
    else:
        assert run.returncode and failure in run.stdout + run.stderr, run
    return run.stdout


def launch(command, wd, expected):
    ports = Queue()
    errors = []
    with subprocess.Popen(command, cwd=wd, env=ENV, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, text=True) as app:
        def consume():
            for line in app.stderr:
                errors.append(line)
                if line.startswith("The site is running at http://localhost:"):
                    ports.put(int(line.strip().rsplit(":", 1)[1]))
        reader = Thread(target=consume, daemon=True)
        reader.start()
        try:
            try:
                port = ports.get(timeout=30)
            except Empty as exc:
                raise AssertionError(errors) from exc
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as c:
                c.request("GET", "/relationships")
                res = c.getresponse()
                body = res.read()
                assert res.status == 200 and json.loads(body) == expected, (body, errors)
                return body
        finally:
            if app.poll() is None:
                app.terminate()
            try:
                app.wait(timeout=5)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait(timeout=5)
            reader.join(timeout=5)
            assert not reader.is_alive()


def scenario(launcher, compiler, wd, *, native=False):
    wd.mkdir()
    launch(launcher, wd, [])
    db = wd / "relational-dispatch.db"
    script = wd / "change.eng"

    def write(statements, failure=None):
        script.write_text("".join(f'run the query "{sql}" on "{db.name}"{bindings}.\n'
                                  for sql, bindings in statements), encoding="utf-8")
        if native:
            executable = wd / "change"
            cli(compiler, "build", str(script), "-o", str(executable), cwd=wd)
            cli([str(executable)], cwd=wd, failure=failure)
        else:
            cli(compiler, "run", str(script), cwd=wd, failure=failure)

    write([
        ("INSERT INTO couriers VALUES (?, ?)", ' with 1 and "Amara"'),
        ("INSERT INTO orders VALUES (2, 1), (3, 1)", ""),
        ("INSERT INTO collections VALUES (4, 'Central'), (5, 'Morning')", ""),
        ("INSERT INTO memberships VALUES (2, 4), (2, 5), (3, 4)", ""),
    ])
    body = launch(launcher, wd, EXPECTED)
    for sql, diagnostic in [
        ("INSERT INTO orders VALUES (6, 99)", "missing couriers reference"),
        ("UPDATE orders SET courier=99", "missing couriers reference"),
        ("UPDATE couriers SET id=42 WHERE id=1", "couriers record is still referenced"),
        ("DELETE FROM couriers WHERE id=1", "couriers record is still referenced"),
        ("INSERT INTO memberships VALUES (99, 4)", "missing orders reference"),
        ("UPDATE memberships SET order_id=99", "missing orders reference"),
        ("DELETE FROM orders WHERE id=2", "orders record is still referenced"),
        ("INSERT INTO memberships VALUES (2, 99)", "missing collections reference"),
        ("DELETE FROM collections WHERE id=4", "collections record is still referenced"),
        ("INSERT INTO memberships VALUES (2, 4)", "UNIQUE constraint failed"),
        ("INSERT INTO memberships VALUES (3,5),(3,99)", "missing collections reference"),
    ]:
        write([(sql, "")], diagnostic)
    assert launch(launcher, wd, EXPECTED) == body
    with closing(sqlite3.connect(db)) as read:
        assert read.execute("PRAGMA foreign_key_check").fetchall() == []
        assert {row[2] for row in read.execute("PRAGMA foreign_key_list(memberships)")} == {
            "orders", "collections"
        }
        assert read.execute("SELECT count(*) FROM orders").fetchone() == (2,)
    write([("DELETE FROM memberships WHERE order_id=2", ""),
           ("DELETE FROM orders WHERE id=2", "")])
    launch(launcher, wd, EXPECTED[-1:])
    return body


def main():
    with tempfile.TemporaryDirectory(prefix="plain-relations-") as tmp:
        root = Path(tmp)
        py = cli(PY, "explain", str(APP), cwd=root)
        assert cli(RS, "explain", str(APP), cwd=root) == py
        assert cli(PY, "fmt", str(APP), cwd=root) == cli(RS, "fmt", str(APP), cwd=root)
        assert cli(PY, "core", str(APP), cwd=root) == cli(RS, "core", str(APP), cwd=root)
        assert cli(PY, "ir", str(APP), cwd=root) == cli(RS, "ir", str(APP), cwd=root)
        print("PASS Core/LLVM/Explain/fmt parity", flush=True)
        for label, command in [("Python native", PY), ("Rust native", RS)]:
            executable = root / ("app-python" if command == PY else "app-rust")
            cli(command, "build", str(APP), "-o", str(executable), cwd=root)
            assert scenario([str(executable)], command, root / executable.name.replace("app", "data"), native=True) == body
            print(f"PASS {label}: restart, missing keys, RESTRICT, duplicate link, statement rollback, unlink then delete")
        assert not list(root.rglob("plain.lock"))


if __name__ == "__main__":
    # The Python reference interpreter is a separate execution path from native build.
    with tempfile.TemporaryDirectory(prefix="plain-relations-reference-") as tmp:
        body = scenario([*PY, "run", str(APP)], PY, Path(tmp) / "reference")
        print("PASS reference interpreter: both relationships persisted; rejection and delete policy verified", flush=True)
    main()
