"""Real slow-query acceptance for the interpreter and both compiler CLIs."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import quote

from postgresql_native import postgres, postgres_server

ROOT = Path(__file__).resolve().parents[1]
PY = [sys.executable, "-B", str(ROOT / "engc.py")]
SETTING = "PLAIN_SLOW_QUERY_MS"
DB = "database-credential-canary.db"
SECRET = "bound-secret-canary"
SQL = "statement-private-canary"
TAG = b"plain_slow_query "
RECORD = re.compile(rb"plain_slow_query elapsed_ns=([0-9]+) file=([A-Za-z0-9_.-]+) line=(\d+) outcome=(ok|error)")
CTE = "WITH RECURSIVE t(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM t WHERE n<2000000) "


def authored(db, fast, write, fail):
    return f'''to find the payload of a number
  give back "{SECRET}".
that's all.
run the query "{fast}" on "{db}".
run the query "{write}" on "{db}" with the payload of 1.
try the following.
  run the query "{fail}" on "{db}" with the payload of 1.
on error
  say the error kind.
  say the error.
that's all.
say "Finished.".
'''


def run(command, folder, limit=None):
    env = {**os.environ, "PLAIN_NO_UPDATE_CHECK":"1"}
    env.pop(SETTING, None)
    if limit is not None:
        env[SETTING] = limit
    return subprocess.run(command, cwd=folder, env=env, capture_output=True, timeout=75)


def observe(args, root, label, cli, ref, postgres_uri=None):
    folder = root / label
    folder.mkdir()
    source = folder / "query site.eng"
    read = folder / "restart.eng"
    missing = folder / "uncaught.eng"
    # The two expensive SQLite statements scan the recursive CTE before constructing the row.
    if postgres_uri:
        postgres.query(postgres_uri,"CREATE TABLE records(id integer primary key,payload text)",[])
        pg_fast, pg_slow = "SELECT 1", f"INSERT INTO records SELECT 1, $1 FROM pg_sleep(0.180) /* {SQL} */"
        statements = (pg_fast, pg_slow, pg_slow)
        db, expected_error = postgres_uri, b"duplicate key"
        def reset():
            postgres.query(db,"DELETE FROM records",[])
        def persisted():
            return json.loads(postgres.query(db,"SELECT id,payload FROM records",[]))
    else:
        db, expected_error = DB, b"UNIQUE constraint failed"
        fast = "SELECT 1"
        slow = CTE + f"INSERT INTO records SELECT 1, ? WHERE (SELECT sum(n) FROM t)>0 /* {SQL} */"
        statements = (fast, slow, slow)
        with sqlite3.connect(folder / db) as connection:
            connection.execute("CREATE TABLE records(id integer primary key,payload text)")
        def reset():
            with sqlite3.connect(folder / db) as connection:
                connection.execute("DELETE FROM records")
        def persisted():
            with sqlite3.connect(folder / db) as connection:
                return connection.execute("SELECT id,payload FROM records").fetchall()
    source.write_text(authored(db, *statements))
    read.write_text(f'run the query "SELECT count(*) AS kept FROM records" on "{db}" and remember the rows as rows.\nsay rows.\n')
    missing.write_text(f'run the query "SELECT * FROM plain_missing_table" on "{db}".\n')
    commands = []
    for path in (source, read, missing):
        if ref:
            commands.append([*cli, "run", path])
        else:
            exe = path.with_suffix(".out")
            b = run([*cli, "build", path, "-o", exe], folder)
            assert b.returncode == 0, b.stderr
            commands.append([exe])
    off = run(commands[0], folder)
    assert off.returncode == 0 and expected_error in off.stdout and off.stdout.endswith(b"Finished.\n"), off
    assert off.stderr == b"", off.stderr
    reset()
    on = run(commands[0], folder, "65")
    assert (on.returncode, on.stdout) == (off.returncode, off.stdout), on
    out = on.stderr.splitlines()
    rows = [RECORD.fullmatch(line) for line in out]
    assert len(rows)==2 and all(rows), (label,on.stderr)
    assert [(file,int(line),outcome) for _,file,line,outcome in [row.groups() for row in rows]] == [
        (b"query_site.eng",5,b"ok"), (b"query_site.eng",7,b"error")], on.stderr
    assert all(int(row[1])>=65_000_000 for row in rows)
    assert all(k.encode() not in on.stderr for k in (db, SECRET, SQL, "SELECT", "password", "://")), on.stderr
    if postgres_uri:
        assert persisted() == [{"id":1,"payload":SECRET}]
    else:
        assert persisted() == [(1,SECRET)]
    restart = run(commands[1], folder, "2147483647")
    assert restart.returncode == 0 and restart.stderr == b"" and json.loads(restart.stdout) == [{"kept":1}], restart
    for invalid in ("", "-1", "+1", "1.5", "2147483648"):
        probe = run(commands[1], folder, invalid)
        assert probe.stdout == restart.stdout and probe.stderr == b"", probe
    baseline = run(commands[2], folder)
    failed = run(commands[2], folder, "0")
    assert baseline.returncode == failed.returncode != 0
    assert b"plain_missing_table" in baseline.stderr and b"uncaught.eng, line 1:" in baseline.stderr
    event, sep, diagnostic = failed.stderr.partition(b"\n")
    assert sep and diagnostic == baseline.stderr, failed.stderr
    assert RECORD.fullmatch(event).groups()[1:] == (b"uncaught.eng", b"1", b"error"), event
    print(f"{label}: fast omitted, slow success/error source lines and redaction, restart, original exact diagnostic")
    for line in out:
        print(line.decode("ascii"))
    return off.stdout


def parity(rust, folder):
    source = ROOT / "examples/slow_query.eng"
    for action in ("check", "core", "ir", "explain", "fmt"):
        opt = ["--check"] if action == "fmt" else []
        a, b = [run([*cli, action, source, *opt], folder) for cli in (PY,[rust])]
        assert (a.returncode,a.stdout,a.stderr)==(b.returncode,b.stdout,b.stderr), (action,a,b)
        assert a.returncode == 0, a
    assert not (folder / "plain.lock").exists()
    print("Compiler parity: Core, LLVM, explain, fmt, check; no lockfile change")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rust", required=True, type=lambda x: Path(x).resolve())
    p.add_argument("--pg-bin", type=lambda x: Path(x).resolve())
    p.add_argument("--pg-share", type=lambda x: Path(x).resolve())
    p.add_argument("--python-only", action="store_true")
    args = p.parse_args()
    modes = [("reference",PY,True),("python_native",PY,False)]
    if not args.python_only:
        modes.append(("rust_native",[args.rust],False))
    with tempfile.TemporaryDirectory(prefix="plain-query-trace-") as tmp:
        root=Path(tmp)
        if not args.python_only:
            parity(args.rust,root)
        outputs=[observe(args,root,label,cli,ref) for label,cli,ref in modes]
        assert all(x==outputs[0] for x in outputs)
        if args.pg_bin:
            with postgres_server(args,root) as uri:
                cmds = []
                for label,cli,ref in modes:
                    name = "trace_"+label
                    postgres.query(uri+"postgres","CREATE DATABASE "+name,[])
                    test_uri=uri.replace("://", "://"+quote(getpass.getuser(), safe="")+":password-canary@",1)+name
                    cmds.append(observe(args,root,name,cli,ref,test_uri))
                assert all(x==cmds[0] for x in cmds)


if __name__ == "__main__":
    main()
