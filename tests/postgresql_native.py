"""Optional real loopback PostgreSQL acceptance; no configured/external database."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plainc import postgres
from plainc.app_tests import Visitor, form_values, site_address
from bench.dispatch.measure import verified_port


def control(argv, cwd, env=None):
    return subprocess.check_output(list(map(str, argv)), cwd=cwd, env=env, timeout=120)


ENV = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
for option in tuple(ENV):
    if option.startswith(("PG", "PLAIN_EXPERIMENTAL_")) or option in ("PLAIN_OBJECT_CACHE", "PLAIN_LIST_PROFILE_LINE"):
        ENV.pop(option, None)


@contextmanager
def postgres_server(args, folder):
    data = folder / "cluster"
    setup = [args.pg_bin / "initdb", "-D", data, "--no-locale", "--encoding=UTF8", "--auth=trust"]
    if args.pg_share:
        setup += ["-L", args.pg_share]
    control(setup, folder, ENV)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    pg_env = dict(ENV, PGCONNECT_TIMEOUT="1")
    with (folder / "postgres.log").open("w") as log:
        with subprocess.Popen([str(args.pg_bin / "postgres"), "-D", str(data), "-c", "listen_addresses=127.0.0.1",
                               "-c", "unix_socket_directories=", "-c", f"port={port}"],
                              cwd=folder, env=pg_env, stdin=subprocess.DEVNULL, stdout=log, stderr=log) as server:
            # On any failure, stop before leaving Popen's waiting context.
            try:
                uri = f"postgresql://127.0.0.1:{port}/"
                for _ in range(120):
                    if server.poll() is not None:
                        raise RuntimeError((folder / "postgres.log").read_text())
                    if postgres.healthy(uri + "postgres"):
                        break
                    time.sleep(0.05)
                else:
                    raise RuntimeError("The private loopback PostgreSQL server did not start.")
                print(postgres.query(uri + "postgres", "SELECT version()", []), flush=True)
                yield uri
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()


def query_test(folder, compiler, uri, direct=False):
    with (folder / "query.eng").open("w", encoding="utf-8") as f:
        f.write(f'''run the query "create table items (id bigint primary key, note text, done boolean)" on "{uri}".
set ready to 1 is 1.
run the query "insert into items (id, note, done) values ($1, $2, $3)" on "{uri}" with 7 and "O'Reilly" and ready.
run the query "select note, id, done from items where id = $1" on "{uri}" with 7 and remember the rows as rows.
say rows.
try the following.
  run the query "select 1 / 0" on "{uri}".
on error
  say the error kind.
  say the error.
that's all.
''')
    if direct:
        out = control(compiler + ["run", "query.eng"], folder, ENV)
    else:
        control(compiler + ["build", "query.eng", "-o", "query"], folder, ENV)
        out = control([folder / "query"], folder, ENV)
    assert out == b'''[{"note": "O'Reilly", "id": 7, "done": true}]\ndatabase\nThe database said: division by zero.\n''', out


@contextmanager
def dispatch(folder, command):
    env = dict(ENV, PORT="0", PLAIN_WEB_EXIT_AFTER="32", PLAIN_WEB_THREADS="2", PLAIN_LOG_LEVEL="off")
    with subprocess.Popen(list(map(str, command)), cwd=folder, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) as child:
        ready, reader = site_address(child)
        try:
            yield Visitor(verified_port(child, ready.get(timeout=10)))
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            reader.join(timeout=2)


def tap(visitor, name, fields):
    assert f'formaction="/tap/{name}"' in visitor.page, (name, visitor.path)
    visitor.open(f"/tap/{name}", dict(form_values(visitor.page), _back=visitor.path) | fields)


def sign_in(visitor, signup):
    email = "dispatcher@example.invalid"
    password = "local test only"
    if signup:
        visitor.open("/sign-up")
        tap(visitor, "create-account", {"f-newemail": email, "f-newpassword": password})
    else:
        visitor.open("/sign-in")
        tap(visitor, "sign-in", {"f-login": email, "f-password": password})


def dispatch_test(folder, compiler, uri):
    template = (ROOT / "examples/apps/dispatch.eng").read_text(encoding="utf-8")
    declaration = 'the app keeps deliveries in the database "dispatch.db".'
    assert template.count(declaration) == 1
    source = template.replace(declaration, f'the app keeps deliveries in the database "{uri}".')
    (folder / "dispatch.eng").write_text(source, encoding="utf-8")
    sqlite_only = subprocess.run([*compiler,"migration-preview","dispatch.eng"], cwd=folder,
                                 env=ENV, capture_output=True, text=True, timeout=30)
    assert sqlite_only.returncode != 0 and "Migration preview requires SQLite" in sqlite_only.stderr, sqlite_only
    assert not (folder / "postgresql:").exists()
    control(compiler + ["build", "dispatch.eng", "-o", "dispatch"], folder, ENV)
    exe = folder / "dispatch"
    target = "/delivery/DLV-1048"

    def stored():
        sql = "SELECT _plain_row AS delivery FROM deliveries ORDER BY _order"
        return {r["delivery"]["reference"]: r["delivery"] for r in json.loads(postgres.query(uri, sql, []))}

    with dispatch(folder, [exe]) as visitor:
        sign_in(visitor, signup=True)
        visitor.open(target)
        assert visitor.path == target and "Fable Pharmacy" in visitor.page
        before = stored()
        assert len(before) == 8 and before["DLV-1048"]["courier"] == "Unassigned"
        tap(visitor, "assign-courier", {"f-central": "Eli Novak"})
        assert "Courier assigned" in visitor.page and "Eli Novak" in visitor.page
    after = stored()
    expected = before["DLV-1048"] | {"courier": "Eli Novak", "status": "Assigned"}
    assert after == (before | {"DLV-1048": expected}), after
    with dispatch(folder, [exe]) as visitor:
        sign_in(visitor, signup=False)
        visitor.open(target)
        assert visitor.path == target and "Fable Pharmacy" in visitor.page and "Eli Novak" in visitor.page
        assert 'formaction="/tap/assign-courier"' not in visitor.page
    assert stored() == after
    assert not (folder / "dispatch.db").exists()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--pg-share", type=lambda value: Path(value).resolve())
    parser.add_argument("--rust", type=lambda value: Path(value).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="plain-postgres-") as temp:
        folder = Path(temp)
        with postgres_server(args, folder) as root_uri:
            python = [sys.executable, str(ROOT / "engc.py")]
            for name, frontend, direct in (
                    ("reference_query", python, True), ("python_native", python, False),
                    ("rust_native", [str(args.rust)], False)):
                work = folder / name
                work.mkdir()
                postgres.query(root_uri + "postgres", "CREATE DATABASE " + name, [])
                query_test(work, frontend, root_uri + name, direct)
                if not direct:
                    dispatch_test(work, frontend, root_uri + name)
                print(f"{name}: parameter bindings and database errors; "
                      + ("interpreter" if direct else "Dispatch assignment and restart"), flush=True)
