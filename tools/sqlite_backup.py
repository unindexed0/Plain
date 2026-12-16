#!/usr/bin/env python3
"""Make or verify a standalone SQLite snapshot for a trusted local Plain app."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plainc.db_migrations import ASCII, journal, quoted

SIDECARS = ("-wal", "-shm", "-journal")
HEADER = b"SQLite format 3\0"


def sidecars(path):
    return any(os.path.lexists(str(path) + suffix) for suffix in SIDECARS)


def source_file(path, standalone):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("source must be a regular file, not a symlink")
    if standalone and sidecars(path):
        raise ValueError("backup must be a standalone file without SQLite sidecars")
    # An empty file is accepted by sqlite3 as a fresh database, not a backup.
    with path.open("rb") as source:
        if len(head := source.read(100)) != 100 or not head.startswith(HEADER):
            raise ValueError("source does not have a complete SQLite database header")
    if standalone and head[18:20] != b"\x01\x01":
        raise ValueError("backup must use a standalone rollback-mode database header")
    return path.resolve(strict=True)


def read_db(path, standalone=False):
    flags = "?mode=ro&immutable=1" if standalone else "?mode=ro"
    con = sqlite3.connect(path.as_uri() + flags, uri=True, timeout=1)
    try:
        con.execute("PRAGMA trusted_schema=OFF")
        con.execute("PRAGMA query_only=ON")
    except BaseException:
        con.close()
        raise
    return con


def report(con):
    if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed")
    if con.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite foreign-key check failed")
    rows = journal(con)
    columns = {}
    for _, table, column in rows:
        if not isinstance(table, str) or not isinstance(column, str):
            raise ValueError("a migration receipt has a non-text table or column")
        if table not in columns:
            columns[table] = {row[1].translate(ASCII) for row in con.execute(
                f"PRAGMA main.table_info({quoted(table)})")}
        if column.translate(ASCII) not in columns[table]:
            raise ValueError("a recorded migration column is missing")
    return {
        "integrity": "ok",
        "foreign_keys": "ok",
        "user_version": con.execute("PRAGMA user_version").fetchone()[0],
        "managed_version": len(rows),
        "migrations": rows,
    }


def verify(source):
    with closing(read_db(source_file(source, standalone=True), standalone=True)) as con:
        con.execute("BEGIN")
        return report(con)


def output_absent(dest):
    if os.path.lexists(dest) or sidecars(dest):
        raise FileExistsError("destination or a SQLite sidecar already exists")


def transfer(source, out, *, restore):
    source = source_file(source, standalone=restore)
    dest = out.parent.resolve(strict=True) / out.name
    output_absent(dest)
    with tempfile.TemporaryDirectory(prefix=".plain-sqlite-", dir=dest.parent) as work:
        stage = Path(work) / "snapshot.sqlite"
        stage.touch(mode=0o600, exist_ok=False)
        with closing(read_db(source, standalone=restore)) as src, closing(sqlite3.connect(stage, timeout=1)) as target:
            # Pin one committed read snapshot. Later WAL writes do not move this
            # snapshot or leak uncommitted data into the backup.
            src.execute("BEGIN")
            src.execute("SELECT count(*) FROM main.sqlite_schema").fetchone()
            deadline = time.monotonic() + 30

            def progress(status, remaining, total):
                if status != sqlite3.SQLITE_DONE and time.monotonic() >= deadline:
                    raise TimeoutError("SQLite backup did not finish within 30 seconds")

            src.backup(target, pages=128, progress=progress, sleep=0.025)
            target.execute("PRAGMA trusted_schema=OFF")
            # The artifact is a single file, independent of the source's WAL
            # and not dependent on temporary files alongside the destination.
            if target.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ValueError("could not normalize snapshot journal mode")
            target.execute("BEGIN")
            facts = report(target)
        if sidecars(stage):
            raise ValueError("the snapshot unexpectedly has SQLite sidecars")
        with stage.open("rb") as handle:
            os.fsync(handle.fileno())
        output_absent(dest)
        # The stage is on the same filesystem. Hard-link publish is atomic
        # and refuses to replace even a destination appearing after our check.
        os.link(stage, dest)
        return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    for name in ("backup", "verify", "restore"):
        p = sub.add_parser(name)
        p.add_argument("source", type=Path)
        if name != "verify":
            p.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        result = (verify(args.source) if args.operation == "verify" else
                  transfer(args.source, args.output, restore=args.operation == "restore"))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"SQLite {args.operation}: {exc}\n")
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
