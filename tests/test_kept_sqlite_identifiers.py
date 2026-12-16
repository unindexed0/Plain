"""Keep SQLite identifier semantics when planning reference schema changes."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from engc import compile_source
from plainc.interpreter import Interpreter


class KeptSQLiteIdentifiers(unittest.TestCase):
    def test_existing_ascii_column_and_distinct_unicode_columns(self):
        app = compile_source("say 1.\n", "case.eng")
        vm = Interpreter(app.prog, app.types)
        upper, lower = "\u00c5", "\u00e5"
        with tempfile.TemporaryDirectory() as directory:
            file = str(Path(directory) / "items.db")
            with closing(sqlite3.connect(file, isolation_level=None)) as db:
                db.execute(f'CREATE TABLE items (_id INTEGER PRIMARY KEY, _order REAL, TIER, "{upper}")')
                db.execute("INSERT INTO items VALUES (7, 1, 'old', 'legacy')")
                vm.db_keep(file, "items", vm.db_rows(file, "items"))
                same = {"TIER": "same", upper: "legacy", lower: "distinct", "extra": 42}
                vm.db_keep(file, "items", json.dumps([same], ensure_ascii=False))
                self.assertEqual(db.execute("SELECT TIER FROM items").fetchone(), ("same",))
                vm.db_keep(file, "items", '[{"tier":"new"}]')
                row = db.execute(f'SELECT _id,tier,"{upper}","{lower}",extra FROM items').fetchone()
                self.assertEqual(row, (7, "new", "legacy", "distinct", 42))
                names = [item[1] for item in db.execute("PRAGMA table_info(items)")]
                self.assertEqual(names, ["_id", "_order", "TIER", upper, lower, "extra"])
