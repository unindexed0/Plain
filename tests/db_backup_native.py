"""05.11: real authored migrations, online WAL copy and restored app restart."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import queue
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plainc.app_tests import Visitor, form_values
from plainc.db_migrations import TABLE

PYTHON = [sys.executable, "-B", str(ROOT / "engc.py")]
TOOL = [sys.executable, "-B", str(ROOT / "tools/sqlite_backup.py")]
FIXTURE = ROOT / "tests/fixtures/migration_notes.eng"
ENV = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PORT="0", PLAIN_WORKERS="1",
           GC_MARKERS="1", PLAIN_LOG_LEVEL="off", PLAIN_WEB_EXIT_AFTER="20")


def command(args, where, expect=True):
    proc = subprocess.run(args, cwd=where, env=ENV, text=True, capture_output=True, timeout=50)
    if expect is None:
        return proc
    assert (proc.returncode == 0) == expect, (args, proc.returncode, proc.stdout, proc.stderr)
    if not expect:
        assert not proc.stdout and "SQLite " in proc.stderr, (args, proc.stdout, proc.stderr)
    return proc.stdout


@contextmanager
def launch(args, where):
    with subprocess.Popen(args, cwd=where, env=ENV, text=True,
                          stderr=subprocess.PIPE, stdout=subprocess.DEVNULL) as proc:
        port, errors = queue.Queue(), []

        def drain():
            for line in proc.stderr:
                errors.append(line)
                if line.startswith("The site is running at http://localhost:"):
                    port.put(int(line.strip().rsplit(":", 1)[-1]))

        reader = Thread(target=drain, daemon=True)
        reader.start()
        try:
            try:
                v = Visitor(port.get(timeout=15))
            except queue.Empty:
                raise AssertionError(errors) from None
            v.open("/")
            yield v
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)
            reader.join(timeout=10)


def db_rows(path, sql):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql).fetchall()


def run_case(name, app, compilers, work):
    live, recovered, backup, damaged = [work / p for p in ("live", "recovered", "copies", "damage")]
    for d in (live, recovered, backup, damaged):
        d.mkdir(parents=True)

    source, target, artifact = live / "notes.db", recovered / "notes.db", backup / "snapshot.sqlite"
    with closing(sqlite3.connect(source)) as seed, seed:
        seed.execute('CREATE TABLE notes (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL, name TEXT)')
        seed.execute("INSERT INTO notes VALUES(19,2,'Old')")
    with launch(app, live) as v:
        assert "Old" in v.page and "New" not in v.page
        fields = form_values(v.page)
        fields["_back"] = v.path
        v.open("/tap/add", fields)
        assert "New" in v.page

    # These SQLite rows relate to the independently authored managed notes.
    # Keep the writer and uncheckpointed WAL open while the tool makes a copy.
    with closing(sqlite3.connect(source)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("PRAGMA foreign_keys=ON")
        writer.execute("PRAGMA user_version=27")
        writer.execute("CREATE TABLE comments(id INTEGER PRIMARY KEY, note INTEGER NOT NULL REFERENCES notes(_id), body TEXT)")
        writer.execute("INSERT INTO comments VALUES(1,20,'committed in WAL')")
        writer.commit()
        assert (live / "notes.db-wal").stat().st_size > 32
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO comments VALUES(2,20,'not committed')")
        facts = json.loads(command([*TOOL, "backup", str(source), str(artifact)], work))
        assert facts == {"integrity": "ok", "foreign_keys": "ok", "user_version": 27,
                         "managed_version": 2, "migrations": [[1, "notes", "tier"], [2, "notes", "code"]]}
        assert list(backup.iterdir()) == [artifact]
        assert db_rows(artifact, "SELECT * FROM comments") == [(1, 20, "committed in WAL")]
        writer.rollback()

    source_bytes, artifact_bytes = source.read_bytes(), artifact.read_bytes()
    assert json.loads(command([*TOOL, "verify", str(artifact)], work)) == facts
    assert json.loads(command([*TOOL, "restore", str(artifact), str(target)], work)) == facts
    for action, origin, dest in (("restore", artifact, source), ("restore", artifact, target),
                                 ("backup", source, source), ("backup", source, artifact)):
        before = dest.read_bytes()
        command([*TOOL, action, str(origin), str(dest)], work, expect=False)
        assert dest.read_bytes() == before

    contested = recovered / "contested.sqlite"
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(command, [*TOOL, "restore", str(artifact), str(contested)], work, None)
                for _ in range(2)]
        results = [job.result() for job in jobs]
    assert sorted(p.returncode for p in results) == [0, 1], results
    assert json.loads(command([*TOOL, "verify", str(contested)], work)) == facts

    old_target = target.read_bytes()
    sidecar = damaged / "unused.sqlite-wal"
    sidecar.write_bytes(b"owner sentinel")
    unused = damaged / "unused.sqlite"
    command([*TOOL, "restore", str(artifact), str(unused)], work, expect=False)
    assert not unused.exists() and sidecar.read_bytes() == b"owner sentinel"
    symlink = damaged / "alias.sqlite"
    symlink.symlink_to(target)
    command([*TOOL, "restore", str(artifact), str(symlink)], work, expect=False)
    command([*TOOL, "verify", str(symlink)], work, expect=False)
    assert symlink.is_symlink() and target.read_bytes() == old_target

    for kind in ("short", "truncated", "orphan", "ledger", "ledger-types", "sidecar"):
        broken = damaged / f"{kind}.sqlite"
        shutil.copyfile(artifact, broken)
        if kind == "short":
            broken.write_bytes(artifact_bytes[:31])
        elif kind == "truncated":
            broken.write_bytes(artifact_bytes[:len(artifact_bytes) // 2])
        elif kind == "sidecar":
            (damaged / f"{broken.name}-wal").write_bytes(b"external sidecar")
        else:
            with closing(sqlite3.connect(broken)) as db, db:
                db.execute("PRAGMA foreign_keys=OFF")
                if kind == "orphan":
                    db.execute("UPDATE comments SET note=999")
                elif kind == "ledger":
                    db.execute(f'DELETE FROM "{TABLE}" WHERE version=1')
                else:
                    db.execute(f"UPDATE {TABLE} SET table_name=x'6e6f746573' WHERE version=1")
        before = broken.read_bytes()
        command([*TOOL, "verify", str(broken)], work, expect=False)
        rejected = damaged / f"rejected-{kind}.sqlite"
        command([*TOOL, "restore", str(broken), str(rejected)], work, expect=False)
        assert not rejected.exists() and before == broken.read_bytes()
    assert source.read_bytes() == source_bytes and artifact.read_bytes() == artifact_bytes
    assert db_rows(source, "SELECT * FROM comments") == [(1, 20, "committed in WAL")]

    expect_preview = [{"database": "notes.db", "table": "notes", "create_table": False,
                       "applied": [[1, "tier"], [2, "code"]], "add": []}]
    for compiler in compilers:
        result = command([*compiler, "migration-preview", str(FIXTURE)], recovered)
        assert json.loads(result) == expect_preview, result
    assert db_rows(target, "PRAGMA user_version") == [(27,)]
    assert db_rows(target, "PRAGMA foreign_key_list(comments)")[0][2:5] == ("notes", "note", "_id")
    assert db_rows(target, "SELECT name, body FROM notes JOIN comments ON notes._id=comments.note") == [
        ("New", "committed in WAL")]
    for folder in (recovered, live):
        with launch(app, folder) as v:
            assert "Old" in v.page and "New" in v.page
    assert db_rows(target, f'SELECT * FROM "{TABLE}" ORDER BY version') == [(1, "notes", "tier"), (2, "notes", "code")]
    assert not list(work.rglob(".plain-sqlite-*"))
    print(f"{name}: committed WAL only; restored join and versions; restarted; corrupt/no-clobber checks passed")


def main():
    rust = [str(Path(sys.argv[1]).resolve())]
    compilers = [PYTHON, rust]
    with tempfile.TemporaryDirectory(prefix="plain-backup-test-") as root:
        base = Path(root)
        for name, compiler in (("reference", PYTHON), ("python-native", PYTHON), ("rust-native", rust)):
            work = base / name
            work.mkdir()
            if name == "reference":
                app = [*compiler, "run", str(FIXTURE)]
            else:
                executable = work / "app"
                command([*compiler, "build", str(FIXTURE), "-o", str(executable)], work)
                app = [str(executable)]
            run_case(name, app, compilers, work)


if __name__ == "__main__":
    main()
