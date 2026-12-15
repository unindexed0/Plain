import unittest

from plainc.parser import parse_program
from plainc.core import walk_stmts, Builtin
src = '''the app is called "Desk".
a driver has a name and a zone.
a delivery has a reference and a zone.
the app keeps drivers in the database "desk.db".
the app keeps deliveries in the database "desk.db".
on the "Board" screen:
    show a title "Board".
'''


class KeptLocations(unittest.TestCase):
    def test_each_table_keeps_its_declaration(self):
        prog, _ = parse_program(src, "desk.eng")
        found = {"drivers": [], "deliveries": []}
        for stmt in walk_stmts(prog):
            expr = getattr(stmt, "expr", None)
            if isinstance(expr, Builtin) and expr.name in ("db_rows", "db_keep"):
                table = expr.args[1].value
                found[table].append(expr.name)
                self.assertEqual((stmt.file, stmt.line), ("desk.eng", src.splitlines().index(
                    f'the app keeps {table} in the database "desk.db".') + 1))
        for ops in found.values():
            self.assertEqual(ops.count("db_rows"), 1)
            self.assertGreaterEqual(ops.count("db_keep"), 2)
