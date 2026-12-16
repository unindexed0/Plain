"""Managed SQLite additive migration receipts and read-only preview."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

TABLE = "__plain_schema_migrations_v1"
DDL = (f'CREATE TABLE "{TABLE}" (version INTEGER PRIMARY KEY, table_name TEXT NOT NULL COLLATE NOCASE, '
       "column_name TEXT NOT NULL COLLATE NOCASE, UNIQUE(table_name, column_name))")
ASCII = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
CONFLICT = "The migration journal has an incompatible schema or versions"


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def journal(con, create=False):
    records = con.execute(
        "SELECT type,sql FROM main.sqlite_master WHERE name=? COLLATE NOCASE "
        "OR (tbl_name=? COLLATE NOCASE AND sql IS NOT NULL)", (TABLE, TABLE)
    ).fetchall()
    if not records:
        if create:
            con.execute(DDL)
        return []
    if records != [("table", DDL)]:
        raise sqlite3.OperationalError(CONFLICT)
    rows = con.execute(f'SELECT version,table_name,column_name FROM "{TABLE}" ORDER BY version').fetchall()
    if any(version != i for i, (version, _, _) in enumerate(rows, 1)):
        raise sqlite3.OperationalError(CONFLICT)
    return rows


def apply_columns(con, table, columns):
    # The persistence writer owns the transaction and re-plans under its write
    # lock. No journal row is visible if ALTER, row writes or COMMIT fail.
    if not columns:
        return
    journal(con, create=True)
    for column in columns:
        con.execute(f"ALTER TABLE {quoted(table)} ADD COLUMN {quoted(column)}")
        con.execute(f'INSERT INTO "{TABLE}" (version,table_name,column_name) '
                    f'SELECT COALESCE(MAX(version),0)+1,?,? FROM "{TABLE}"', (table, column))


def preview(specs):
    plans = []
    for file, table, declared in specs:
        if file.startswith(("postgresql://", "postgres://")):
            raise ValueError("Migration preview requires SQLite")
        path = Path(file)
        if not file or file == ":memory:" or file.startswith("file:"):
            raise ValueError("Migration preview needs a regular database pathname.")
        if path.exists() and not path.is_file():
            raise ValueError("Migration preview needs a regular database file.")
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
                con.execute("BEGIN")
                rows = journal(con)
                kind = con.execute("SELECT type FROM main.sqlite_master WHERE name=? COLLATE NOCASE "
                                   "AND type IN ('table','view')", (table,)).fetchone()
                if kind is not None and kind != ("table",):
                    raise sqlite3.OperationalError("The managed storage name is not a table")
                cols = con.execute(f"PRAGMA main.table_info({quoted(table)})").fetchall()
                if cols and not {"_id", "_order"} <= {c[1].translate(ASCII) for c in cols}:
                    raise sqlite3.OperationalError("The table does not have managed storage metadata")
        else:
            rows, cols = [], []
        have = {c[1].translate(ASCII) for c in cols} | {"_id", "_order"}
        applied = [[version, column] for version, target, column in rows
                   if target.translate(ASCII) == table.translate(ASCII)]
        if any(column.translate(ASCII) not in have for _, column in applied):
            raise sqlite3.OperationalError("A recorded migration column is missing")
        adds = []
        for name in declared:
            folded = name.translate(ASCII)
            if folded not in have:
                have.add(folded)
                adds.append(name)
        plans.append(dict(database=file, table=table, create_table=not cols, applied=applied, add=adds))
    return plans


def manifest(program):
    from .core import Assign, Builtin, FromJson, If, Text
    specs = []
    for rod, check in zip(program.prog, program.prog[1:]):
        if not (isinstance(rod, Assign) and isinstance(rod.expr, Builtin) and rod.expr.name == "db_rows"):
            continue
        if not (len(rod.expr.args) == 2 and all(isinstance(a, Text) for a in rod.expr.args)
                and isinstance(check, If) and len(check.then) == 1 and isinstance(check.then[0], Assign)
                and isinstance(check.then[0].expr, FromJson)):
            raise ValueError("Unsupported managed database declaration.")
        file, table = [a.value for a in rod.expr.args]
        tag, item = check.then[0].expr.spec
        if tag != "list" or item[0] != "kind":
            raise ValueError("Unsupported managed database type.")
        kind = item[1]
        specs.append([file, table, kind.fields])
    return specs


def print_preview(specs):
    print(json.dumps(preview(specs), ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    # Native source-checkout CLI passes its checked declaration plan on stdin;
    # this process never compiles or runs authored app statements.
    import sys

    try:
        print_preview(json.load(sys.stdin))
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Migration preview: {exc}.", file=sys.stderr)
        sys.exit(1)
