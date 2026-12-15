"""Conservative, read-only snapshot access and independent mutable copies."""
import io
from pathlib import Path
import unittest

import engc
from plainc.errors import EngError


class Snapshots(unittest.TestCase):
    EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
    SOURCE = (EXAMPLES / "snapshot.eng").read_text(encoding="utf-8")
    PAIR = """a pair has a left (a list of numbers) and a right (a list of numbers).
set items to 1 and 2.
set original to a new pair with left items and right items.
set (snapshot) archive to original.
set alias to the left of archive.
"""
    TABLE = """set numbers to 1 and 2.
set scores to an empty table.
the scores of "Sam" is numbers.
set (snapshot) archive to scores.
set alias to the archive of "Sam".
"""
    CYCLE = """a node has a value (number) and a next (node).
set root to a new node with value 1.
set the next of root to root.
set (snapshot) archive to root.
set link to the next of archive.
set the value of root to 2.
set (copy) draft to link.
set the value of the next of draft to 3.
say the value of link.
say the value of draft.
say the value of root.
"""

    def check_output(self, source, expected):
        out = io.StringIO()
        engc.run(engc.compile_source(source), (), out, io.StringIO())
        self.assertEqual(out.getvalue(), expected)

    def test_isolated_and_copyable(self):
        self.check_output(self.SOURCE, (self.EXAMPLES / "snapshot.expected").read_text(encoding="utf-8"))
        self.check_output(self.CYCLE, "1\n3\n2\n")
        self.check_output(self.PAIR + "add 4 to items.\nsay the number of items in alias.\n", "2\n")
        self.check_output(self.TABLE + "add 4 to numbers.\nsay alias.\n", "1 and 2\n")

    def test_alias_writes_and_escapes(self):
        for statement in [
                "set archive to matrix.", "set row to numbers.", "set item 1 of alias to 9.",
                "add 4 to alias.", "remove item 1 from alias.", "reverse row.", "sort alias.",
                "set wrapper to alias and alias.", "set bag to matrix.\nadd alias to bag.",
                "if 1 is 1, set backup to row.", "for every r in archive, say r.",
                "set fn to a function that turns x into item x of alias.",
                "to alter some items\nset item 1 of items to 8.\nthat's all.\nalter alias.",
                "to change\nset item 1 of row to 8.\nthat's all.\nchange."]:
            with self.subTest(statement=statement), self.assertRaisesRegex(EngError, "snapshot is read-only"):
                engc.compile_source(self.SOURCE + statement + "\n")

    def test_nested_writes(self):
        for source in [self.PAIR + "set the left of archive to items.",
                       self.TABLE + 'set the archive of "Sam" to numbers.',
                       self.TABLE + "add 9 to alias.", self.CYCLE + "set the value of link to 9."]:
            with self.subTest(source=source), self.assertRaisesRegex(EngError, "snapshot is read-only"):
                engc.compile_source(source + "\n")

    def test_top_level_only(self):
        with self.assertRaisesRegex(EngError, "top level"):
            engc.compile_source("if 1 is 1, set (snapshot) backup to 1.\n")

    def test_snapshot_not_reserved(self):
        self.check_output("set snapshot to 1.\nadd 1 to snapshot.\nsay snapshot.\n", "2\n")
