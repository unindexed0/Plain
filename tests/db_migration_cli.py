"""05.07 paired public preview and real managed-row SQLite migration."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from threading import Thread
from queue import Empty, Queue

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plainc.app_tests import Visitor, form_values

JOURNAL = "__plain_schema_migrations_v1"
fixture = ROOT / "tests" / "fixtures" / "migration_notes.eng"
reference = [sys.executable, str(ROOT / "engc.py")]
rust = [os.getenv("PLAIN_MIGRATION_RUST", str(ROOT / "target-fast" / "debug" / "plain"))]
compiler_env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")


def command(compiler, args, cwd):
    return subprocess.run([*compiler, *args], cwd=cwd, env=compiler_env, capture_output=True,
                          text=True, timeout=180)


def query(path, sql):
    with closing(sqlite3.connect(path)) as db, db:
        return db.execute(sql).fetchall()


def snapshot(root):
    return {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}


def click(executable, folder, *, fail=None, startup_only=False, interrupt=False):
    env = dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="20", PLAIN_WORKERS="1",
               GC_MARKERS="1", PLAIN_LOG_LEVEL="off")
    with subprocess.Popen(executable, cwd=folder, env=env, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, text=True) as child:
        ready, errors = Queue(), []

        def drain():
            for line in child.stderr:
                errors.append(line)
                if line.startswith("The site is running at http://localhost:"):
                    ready.put(int(line.strip().rsplit(":", 1)[1]))

        reader = Thread(target=drain, daemon=True)
        reader.start()
        try:
            try:
                port = ready.get(timeout=20)
            except Empty:
                raise AssertionError(("app startup",child.poll(),errors)) from None
            visitor = Visitor(port)
            visitor.open("/")
            assert "Old" in visitor.page
            if not startup_only:
                fields = form_values(visitor.page)
                fields["_back"] = visitor.path
                if interrupt:
                    request_finished = Queue()

                    def write_while_running():
                        try:
                            visitor.open("/tap/add", fields)
                        except (OSError, ValueError, http.client.HTTPException):
                            request_finished.put("interrupted")
                        else:
                            request_finished.put("returned")

                    writer = Thread(target=write_while_running, daemon=True)
                    writer.start()
                    journal = folder / "notes.db-journal"
                    until = time.monotonic() + 8
                    while time.monotonic() < until and child.poll() is None:
                        try:
                            if journal.stat().st_size > 0:
                                break
                        except FileNotFoundError:
                            pass
                        time.sleep(0.01)
                    else:
                        raise AssertionError(("no active SQLite writer", child.poll(), errors))
                    child.kill()
                    assert child.wait(timeout=10) < 0
                    writer.join(timeout=10)
                    assert not writer.is_alive() and request_finished.get_nowait() == "interrupted"
                else:
                    try:
                        visitor.open("/tap/add", fields)
                    except (OSError, ValueError, http.client.HTTPException):
                        assert fail, errors
                    else:
                        assert not fail and "New" in visitor.page, errors
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
            reader.join(timeout=10)
            assert not reader.is_alive()
            if fail:
                assert fail in "".join(errors),errors


def exercise(native_command, base):
    with tempfile.TemporaryDirectory(dir=base) as folder:
        root = Path(folder)
        file = root / "notes.db"
        args = ["migration-preview", str(fixture)]
        before = snapshot(root)
        pending = [{"database":"notes.db","table":"notes","create_table":True,
                    "applied":[],"add":["name","tier","code"]}]
        for compiler in [reference, rust]:
            p = command(compiler, args, root)
            assert p.returncode == 0 and json.loads(p.stdout) == pending, (p.stdout, p.stderr)
        assert snapshot(root) == before
        query(file, 'CREATE TABLE notes (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL, name TEXT)')
        query(file, "INSERT INTO notes VALUES(19,2,'Old')")
        original = snapshot(root)
        pending[0].update(create_table=False, add=["tier","code"])
        previews = [command(compiler, args, root) for compiler in [reference,rust]]
        assert all(p.returncode == 0 and json.loads(p.stdout) == pending for p in previews)
        assert previews[0].stdout == previews[1].stdout and snapshot(root) == original
        query(file, "CREATE TRIGGER slow_write BEFORE INSERT ON notes WHEN new.name='New' "
                    "BEGIN SELECT sum(x) FROM (WITH RECURSIVE seq(x) AS "
                    "(VALUES(0) UNION ALL SELECT x+1 FROM seq WHERE x<20000000) SELECT x FROM seq); END")
        click(native_command, root, interrupt=True)
        assert query(file, "SELECT * FROM notes") == [(19,2,"Old")]
        assert not query(file, f"SELECT name FROM sqlite_schema WHERE name='{JOURNAL}'")
        query(file, "DROP TRIGGER slow_write")
        query(file, "CREATE TRIGGER veto BEFORE INSERT ON notes WHEN new.name='New' "
                    "BEGIN SELECT raise(ABORT,'migration veto'); END")
        click(native_command, root, fail="migration veto")
        assert query(file, "SELECT * FROM notes") == [(19,2,"Old")]
        assert not query(file, f"SELECT name FROM sqlite_schema WHERE name='{JOURNAL}'")
        assert not (root / "notes.db-journal").exists()
        query(file, "DROP TRIGGER veto")
        assert json.loads(command(reference,args,root).stdout) == pending
        click(native_command, root)
        expected = [(1,"notes","tier"),(2,"notes","code")]
        assert query(file, f'SELECT * FROM "{JOURNAL}" ORDER BY version') == expected
        assert query(file, "SELECT * FROM notes ORDER BY _order,_id") == [
            (19,2,"Old",None,None),(20,3,"New","gold","A")]
        pending[0].update(applied=[[1,"tier"],[2,"code"]],add=[])
        original = snapshot(root)
        click(native_command, root, startup_only=True)
        for compiler in [reference,rust]:
            p = command(compiler,args,root)
            assert p.returncode == 0 and json.loads(p.stdout) == pending
        assert snapshot(root) == original   # no startup ALTER or receipt rewrite
        click(native_command, root)
        assert query(file, f'SELECT * FROM "{JOURNAL}" ORDER BY version') == expected
        assert query(file, "SELECT _id,name FROM notes ORDER BY _order,_id") == [(19,"Old"),(20,"New"),(21,"New")]


    # Existing case-insensitive columns are not re-added or logged as new, and
    # a same-named user table is never silently adopted as the journal.
    with tempfile.TemporaryDirectory(dir=base) as folder:
        root = Path(folder)
        file = root / "notes.db"
        query(file, 'CREATE TABLE notes (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL, name TEXT, "TiEr" TEXT)')
        query(file, "INSERT INTO notes VALUES(19,2,'Old','silver')")
        query(file, f'CREATE TABLE "{JOURNAL}" (other TEXT)')
        before = snapshot(root)
        for compiler in [reference, rust]:
            p = command(compiler, args, root)
            assert p.returncode != 0 and "incompatible schema" in p.stderr,p.stderr
        assert snapshot(root) == before
        click(native_command, root, fail="migration journal has an incompatible schema")
        assert query(file, "SELECT * FROM notes") == [(19,2,"Old","silver")]
        assert [c[1] for c in query(file, "PRAGMA table_info(notes)")] == ["_id","_order","name","TiEr"]
        query(file, f'DROP TABLE "{JOURNAL}"')
        click(native_command, root)
        assert query(file, f'SELECT * FROM "{JOURNAL}"') == [(1,"notes","code")]
        assert query(file, "SELECT * FROM notes ORDER BY _order,_id") == [
            (19,2,"Old","silver",None),(20,3,"New","gold","A")]


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    exercise([*reference,"run",str(fixture)], root)
    print("PASS managed reference interpreter, paired preview", flush=True)
    for name, compiler in (("python",reference),("rust",rust)):
        binary = root / f"{name}-app"
        p = command(compiler, ["build",str(fixture),"-o",str(binary)], root)
        assert p.returncode == 0, (p.stdout,p.stderr)
        exercise([str(binary)],root)
        print(f"PASS managed {name} native build, paired preview", flush=True)
