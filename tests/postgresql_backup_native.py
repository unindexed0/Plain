"""Real loopback backup and separate restore using PostgreSQL's own tools."""
import argparse
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile

from postgresql_native import ENV, ROOT, control, postgres_server


def verify(args, directory, base):
    bin_dir = args.pg_bin

    def tool(name, *argv):
        return control([bin_dir / name, *argv], directory, ENV)

    def sql(db, statement):
        return tool("psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", statement)

    def restore(db, archive):
        return [bin_dir / "pg_restore", "--exit-on-error", "--single-transaction",
                "--no-owner", "--no-privileges", "--dbname", db, archive]

    admin = base + "postgres"
    for name in ("source_db", "restore_db", "damaged_db"):
        sql(admin, "CREATE DATABASE " + name)
    source, target, damaged = (base + n for n in ("source_db", "restore_db", "damaged_db"))
    sql(source, """
        CREATE TABLE orders (id integer PRIMARY KEY, district text NOT NULL);
        CREATE TABLE comments (order_id integer REFERENCES orders(id), body text NOT NULL);
        CREATE TABLE schema_history (version integer PRIMARY KEY);
        INSERT INTO orders VALUES (19, 'North');
        INSERT INTO comments VALUES (19, 'saved');
        INSERT INTO schema_history VALUES (1), (2);
    """)
    joined = ("SELECT o.id, o.district, c.body FROM orders o JOIN comments c "
              "ON c.order_id=o.id ORDER BY o.id, c.body")
    archive = directory / "app.dump"
    with subprocess.Popen([bin_dir / "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", source],
                          cwd=directory, env=ENV, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as writer:
        try:
            writer.stdin.write("BEGIN; INSERT INTO comments VALUES (19, 'uncommitted');\n")
            writer.stdin.write("\\echo ready\n")
            writer.stdin.flush()
            with selectors.DefaultSelector() as ready:
                ready.register(writer.stdout, selectors.EVENT_READ)
                assert ready.select(10), "PostgreSQL fixture writer did not start"
            assert writer.stdout.readline().strip() == "ready"
            tool("pg_dump", "--format=custom", "--file", archive, source)
        finally:
            try:
                writer.communicate("ROLLBACK;\n\\q\n", timeout=10)
            except subprocess.TimeoutExpired:
                writer.kill()
                writer.communicate()
                raise
            assert writer.returncode == 0
    original = archive.read_bytes()
    assert original.startswith(b"PGDMP")
    control(restore(target, archive), directory, ENV)
    assert sql(target, joined) == b"19|North|saved\n"
    assert sql(target, "SELECT version FROM schema_history ORDER BY version") == b"1\n2\n"
    assert sql(target, "SELECT count(*) FROM pg_constraint "
                       "WHERE conrelid='comments'::regclass AND contype='f'") == b"1\n"
    corrupt = directory / "damaged.dump"
    corrupt.write_bytes(original[:len(original)//2])
    rejected = subprocess.run(restore(damaged, corrupt), cwd=directory, env=ENV,
                              capture_output=True, timeout=30)
    assert rejected.returncode != 0 and b"error:" in rejected.stderr, rejected
    assert sql(damaged, "SELECT to_regclass('orders') IS NULL") == b"t\n"
    assert sql(source, joined) == b"19|North|saved\n"
    assert sql(source, "SELECT version FROM schema_history ORDER BY version") == b"1\n2\n"
    assert archive.read_bytes() == original
    app = directory / "read-restored.eng"
    app.write_text(f'run the query "select district from orders where id = 19" '
                   f'on "{target}" and remember the rows as rows.\nsay rows.\n',
                   encoding="utf-8")
    expected = b'[{"district": "North"}]\n'
    python_cli = [sys.executable, ROOT / "engc.py"]
    assert control([*python_cli, "run", app], directory, ENV) == expected
    if args.rust:
        for name, cli in (("python", python_cli), ("rust", [args.rust])):
            executable = directory / (name + "-restored")
            control([*cli, "build", app, "-o", executable], directory, ENV)
            assert control([executable], directory, ENV) == expected
        print("PASS the reference and both native Plain readers open the restored database")
    print("PASS PostgreSQL separate restore, data, foreign key, schema history, damage rejection, source intact")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=lambda p: Path(p).resolve())
    parser.add_argument("--pg-share", type=lambda p: Path(p).resolve())
    parser.add_argument("--rust", type=lambda p: Path(p).resolve(),
                        help="Also build and run the restored database reader with both native compilers")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="plain-pg-backup-") as tmp:
        folder = Path(tmp)
        with postgres_server(options, folder) as uri:
            verify(options, folder, uri)
