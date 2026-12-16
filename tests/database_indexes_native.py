"""05.06 Linux acceptance: actual public builds, loopback taps and isolated SQLite."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bench.dispatch.measure import verified_port
from plainc.app_tests import Visitor

SOURCE = ROOT / "examples/database_indexes/orders.eng"
EXPECTED = (SOURCE.parent / "orders.api.expected.json").read_text(encoding="utf-8")
ENV = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PORT="0", PLAIN_WEB_EXIT_AFTER="48",
           PLAIN_WEB_THREADS="2", PLAIN_LOG_LEVEL="off")
for key in tuple(ENV):
    if key.startswith("PLAIN_EXPERIMENTAL_") or key == "PLAIN_OBJECT_CACHE":
        ENV.pop(key, None)


def command(cli, verb, source, cwd, *args, env=ENV):
    return subprocess.run([*cli, verb, str(source), *args], cwd=cwd, env=env,
                          text=True, capture_output=True, timeout=90)


@contextmanager
def serve(exe, cwd):
    import queue
    import threading
    ready = queue.Queue()
    lines = []
    with subprocess.Popen(exe, cwd=cwd, env=ENV, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) as child:
        def collect():
            for line in child.stderr:
                lines.append(line)
                if line.startswith("The site is running at "):
                    ready.put(line.strip())
            ready.put("")
        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            yield verified_port(child, ready.get(timeout=10)), lines
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)
            reader.join(timeout=3)


def tap(port, organization):
    v = Visitor(port)
    v.open("/orders")
    try:
        v.open("/tap/add-" + organization.lower(), {"_back": "/orders"})
        return "accepted"
    except ValueError as e:
        assert "HTTP 500" in str(e), e
        return "rejected"


def read(port):
    v = Visitor(port)
    _, records = v.request("/api/orders")
    return json.dumps(sorted(json.loads(records), key=lambda row: row["organization"]),
                      ensure_ascii=False, separators=(",", ":")) + "\n"


def schema(folder):
    with closing(sqlite3.connect(folder / "orders.db")) as con:
        indexes = sorted((bool(unique), con.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno",
                                                   (name,)).fetchall())
                         for _, name, unique, *_ in con.execute("PRAGMA index_list(orders)"))
        rows = con.execute("SELECT organization, number FROM orders ORDER BY organization").fetchall()
    return indexes, rows


def seed(folder, rows):
    folder.mkdir()
    with closing(sqlite3.connect(folder / "orders.db")) as con:
        con.execute('CREATE TABLE orders (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL, organization, number)')
        for n, org, num in rows:
            con.execute('INSERT INTO orders VALUES (?, ?, ?, ?)', (n, n, org, num))
        con.commit()


def check_fixture(clis, work):
    for verb, args in (("check", ("--json",)), ("core", ()), ("ir", ()), ("explain", ()), ("fmt", ("--check",))):
        a, b = (command(cli, verb, SOURCE, work, *args) for cli in clis)
        assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr), (verb, a, b)
        assert a.returncode == 0, (verb, a)
    for label, wrong, phrase in [
        ("unknown", '"organization" and "number"', '"organization" and "missing"'),
        ("repeat", '"organization" and "number"', '"number" and "number"'),
        ("not-stored", 'for "orders" on "organization"', 'for "other" on "organization"'),
    ]:
        source = work / f"{label}.eng"
        source.write_text(SOURCE.read_text(encoding="utf-8").replace(wrong, phrase), encoding="utf-8")
        a, b = (command(cli, "check", source, work, "--json") for cli in clis)
        assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr), (label, a, b)
        assert a.returncode != 0 and json.loads(a.stdout)["line"] == 4, (label, a)
    for switch in ("PLAIN_EXPERIMENTAL_ATOMIC_KEPT", "PLAIN_EXPERIMENTAL_OIDC"):
        # OIDC admits only the native IR/build front door; `check` would reject
        # the OIDC flag independently of the index declaration.
        data = [command(cli, "ir", SOURCE, work, env=dict(ENV, **{switch: "1"})) for cli in clis]
        a, b = data
        assert a.returncode and (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr), data
        assert "not combined" in a.stdout + a.stderr, data
    checked = work / "checked-with-index.eng"
    checked.write_text(SOURCE.read_text(encoding="utf-8") +
                       '\nThe app checks "/api/orders" with path "" query "" and body "order".\n')
    a, b = (command(cli, "check", checked, work, "--json") for cli in clis)
    assert a.returncode and (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr)
    assert "not combined" in a.stdout + a.stderr
    pg = work / "wrong-backend.eng"
    pg.write_text(SOURCE.read_text(encoding="utf-8").replace('"orders.db"', '"postgresql:///orders"'))
    a, b = (command(cli, "check", pg, work, "--json") for cli in clis)
    assert a.returncode and b.returncode and a.stdout == b.stdout and "SQLite database filename" in a.stdout
    assert not (work / "plain.lock").exists()
    print("Python/Rust: check, Core, LLVM, explain, fmt and error equality; no lock")


def indexed_query_plan(folder):
    with closing(sqlite3.connect(folder / "orders.db")) as con:
        names = {bool(unique): name for _, name, unique, *_ in con.execute("PRAGMA index_list(orders)")}
        for query, params, result, unique in (
                ("SELECT organization FROM orders WHERE number=?", (7,), [("A",), ("B",)], False),
                ("SELECT number FROM orders WHERE organization=? AND number=?", ("A", 7), [(7,)], True)):
            plan = " ".join(row[3] for row in con.execute("EXPLAIN QUERY PLAN " + query, params))
            assert "SEARCH" in plan and names[unique] in plan, plan
            assert sorted(con.execute(query, params).fetchall()) == result
        from plainc.db_migrations import journal
        assert journal(con) == [(1, "orders", "number"), (2, "orders", "organization")]


def collision(exe, work):
    folder = work / "conflicting"
    folder.mkdir()
    db = folder / "orders.db"
    with closing(sqlite3.connect(db)) as con:
        con.execute('CREATE TABLE orders (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL)')
        con.execute('CREATE INDEX plain_i_6f7264657273_6e756d626572 ON orders("_order")')
        con.commit()
        before = con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
    denied = subprocess.run(exe, cwd=folder, env=ENV, capture_output=True, text=True, timeout=5)
    assert denied.returncode and "A declared index name is already used by a different schema" in denied.stderr, denied
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall() == before


def other_shapes(cli, folder, reference=False):
    src = folder / "alternate.eng"
    source = SOURCE.read_text(encoding="utf-8").splitlines()
    assert 'declares an index' in source[2] and 'declares a unique index' in source[3]
    source[2] = 'the app declares an index for "orders" on "organization" and "number".'
    source[3] = 'the app declares a unique index for "orders" on "organization".'
    src.write_text("\n".join(source) + "\n", encoding="utf-8")
    if reference:
        command_line = [*cli, "run", str(src)]
    else:
        binary = folder / "alt"
        result = command(cli, "build", src, folder, "-o", str(binary))
        assert result.returncode == 0, result
        command_line = [str(binary)]
    alt = folder / "alt-data"
    alt.mkdir()
    with serve(command_line, alt):
        pass
    assert schema(alt)[0] == [(False, [("organization",), ("number",)]), (True, [("organization",)])]
    with closing(sqlite3.connect(alt / "orders.db")) as con:
        sql = 'INSERT INTO orders ("_order", organization, number) VALUES (?, ?, ?)'
        con.execute(sql, (1, "A", 7))
        con.execute(sql, (2, "B", 7))
        try:
            con.execute(sql, (3, "A", 8))
        except sqlite3.IntegrityError as err:
            assert "UNIQUE constraint failed: orders.organization" in str(err), err
        else:
            raise AssertionError("SQLite failed to enforce the single-field index")


def indexed_rename(cli, exe, folder, reference=False):
    # Existing declarative indexes must not hide the kept model from the
    # migration manifest reader or escape SQLite's retired-field receipts.
    db_folder = folder / "fresh"
    db = db_folder / "orders.db"
    before = db.read_bytes()
    preview = command(cli, "migration-preview", SOURCE, db_folder)
    assert preview.returncode == 0, preview
    model = json.loads(preview.stdout)
    assert len(model) == 1 and model[0]["table"] == "orders" and model[0]["add"] == []
    assert db.read_bytes() == before

    source = folder / "orders-renamed.eng"
    source.write_text(SOURCE.read_text(encoding="utf-8").replace("organization", "company"), encoding="utf-8")
    renamed = command(cli, "migration-rename", source, db_folder, "orders", "organization", "company")
    assert renamed.returncode == 0 and json.loads(renamed.stdout)["status"] == "applied", renamed
    renamed_bytes = db.read_bytes()
    old = subprocess.run(exe, cwd=db_folder, env=ENV, capture_output=True, text=True, timeout=5)
    assert old.returncode and "Cannot re-add a renamed column" in old.stderr, old
    assert db.read_bytes() == renamed_bytes

    if reference:
        now = [*cli, "run", str(source)]
    else:
        binary = folder / "orders-renamed"
        result = command(cli, "build", source, folder, "-o", str(binary))
        assert result.returncode == 0, result
        now = [str(binary)]
    with serve(now, db_folder) as (port, _):
        _, live = Visitor(port).request("/api/orders")
        assert sorted(json.loads(live), key=lambda x: x["company"]) == [
            {"company": "A", "number": 7}, {"company": "B", "number": 7}]
    with closing(sqlite3.connect(db)) as con:
        keys = [tuple(y[0] for y in con.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno", (name,)))
                for _, name, unique, *_ in con.execute("PRAGMA index_list(orders)") if unique]
        assert keys == [("company", "number"), ("company", "number")]
        try:
            con.execute('INSERT INTO orders ("_order", company, number) VALUES (10, ?, ?)', ("A", 7))
        except sqlite3.IntegrityError as err:
            assert "UNIQUE constraint failed: orders.company, orders.number" in str(err), err
        else:
            raise AssertionError("The rename lost the unique key")


def exercise(exe, work):
    fresh = work / "fresh"
    fresh.mkdir()
    with serve(exe, fresh) as (port, lines):
        assert read(port) == "[]\n"
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(lambda org: tap(port, org), ["A", "A"])) == ["accepted", "rejected"]
        assert read(port) == '[{"organization":"A","number":7}]\n'
        assert tap(port, "B") == "accepted"
        assert read(port) == EXPECTED
    assert any("UNIQUE constraint failed: orders.organization, orders.number" in line for line in lines), lines
    want = [(False, [("number",)]), (True, [("organization",), ("number",)])], [("A", 7), ("B", 7)]
    assert schema(fresh) == want
    indexed_query_plan(fresh)
    with closing(sqlite3.connect(fresh / "orders.db")) as con:
        try:
            con.execute('INSERT INTO orders ("_order", organization, number) VALUES (10, ?, ?)', ("A", 7))
        except sqlite3.IntegrityError as err:
            assert "orders.organization, orders.number" in str(err), err
        else:
            raise AssertionError("SQLite itself did not enforce the declared key")
    with serve(exe, fresh) as (port, _):
        assert read(port) == EXPECTED
        assert tap(port, "A") == "rejected"
        assert read(port) == EXPECTED
    assert schema(fresh) == want
    old = work / "legacy"
    seed(old, [(1, "A", 7), (2, "B", 7)])
    with serve(exe, old) as (port, _):
        assert read(port) == EXPECTED
    assert schema(old) == want
    bad = work / "dirty"
    seed(bad, [(1, "A", 7), (2, "A", 7)])
    failed = subprocess.run(exe, cwd=bad, env=ENV, capture_output=True, text=True, timeout=5)
    assert failed.returncode != 0 and "UNIQUE constraint failed: orders.organization, orders.number" in failed.stderr, failed
    assert schema(bad) == ([], [("A", 7), ("A", 7)])
    collision(exe, work)
    print("real SQLite: concurrent duplicate rejected with no live ghost; B accepted; actual query planner use; restart; migration journaling and schema rollback; clean and dirty legacy")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust", type=Path)
    args = parser.parse_args()
    py = [sys.executable, "-B", str(ROOT / "engc.py")]
    clis = (py, [str(args.rust.resolve())]) if args.rust else (py,)
    with TemporaryDirectory(prefix="plain-model-indexes-") as name:
        work = Path(name)
        if args.rust:
            check_fixture(clis, work)
        reference = work / "Python interpreter"
        reference.mkdir()
        print("Python interpreter", end=": ", flush=True)
        exercise([*clis[0], "run", str(SOURCE)], reference)
        other_shapes(py, reference, reference=True)
        indexed_rename(py, [*py, "run", str(SOURCE)], reference, reference=True)
        for name, cli in zip(("Python native", "Rust native"), clis):
            folder = work / name
            folder.mkdir()
            exe = folder / "orders"
            built = command(cli, "build", SOURCE, folder, "-o", str(exe))
            assert built.returncode == 0, built
            print(name, end=": ", flush=True)
            exercise([str(exe)], folder)
            other_shapes(cli, folder)
            indexed_rename(cli, [str(exe)], folder)
        print("Ordinary composite and unique single-field index plus managed rename verified on every tested path.")


if __name__ == "__main__":
    main()
