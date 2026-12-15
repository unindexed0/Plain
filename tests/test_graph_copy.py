"""Independent mutable copies preserve internal graph relationships."""
import io
import unittest

import engc
from plainc.errors import EngError


class GraphCopy(unittest.TestCase):
    def check_output(self, source, expected):
        out = io.StringIO()
        engc.run(engc.compile_source(source), (), out, io.StringIO())
        self.assertEqual(out.getvalue(), expected)

    def test_pair(self):
        source = """a pair has a left (a list of numbers) and a right (a list of numbers).
set numbers to 1 and 2.
set original to a new pair with left numbers and right numbers.
set (copy) draft to original.
set other to the left of draft.
add 3 to other.
say the right of draft.
say the left of original.
"""
        self.check_output(source, '1, 2 and 3\n1 and 2\n')

    def test_cycle(self):
        source = """a node has a value (number) and a next (node).
set root to a new node with value 1.
set the next of root to root.
set (copy) draft to root.
set the value of the next of draft to 7.
say the value of draft.
say the value of root.
"""
        self.check_output(source, '7\n1\n')

    def test_map(self):
        source = """a pair has a left (a table of numbers) and a right (a table of numbers).
set scores to an empty table.
the scores of "Sam" is 4.
set original to a new pair with left scores and right scores.
set (copy) draft to original.
set updated to the left of draft.
set mirror to the right of draft.
set the updated of "Sam" to 9.
say the mirror of "Sam".
say the scores of "Sam".
"""
        self.check_output(source, '9\n4\n')

    def test_listcycle(self):
        source = """a node has a links (a list of nodes).
set root to a new node.
set nodes to root and root.
set the links of root to nodes.
set (copy) draft to nodes.
set branch to the links of (item 1 of draft).
remove item 1 from branch.
say the number of items in draft.
say the number of items in nodes.
"""
        self.check_output(source, '1\n2\n')

    def test_function(self):
        source = """a box has a callback.
set doubler to a function that turns x into x plus x.
say doubler applied to 3.
set original to a new box with callback doubler.
set (copy) draft to original.
"""
        with self.assertRaisesRegex(EngError, "A copy can only contain data"):
            engc.compile_source(source)

    def test_nested(self):
        source = """set numbers to 1 and 2.
set matrix to numbers and numbers.
set (copy) draft to matrix.
set row to item 1 of draft.
add 5 to row.
say item 2 of draft.
say item 2 of matrix.
"""
        self.check_output(source, '1, 2 and 5\n1 and 2\n')

    def test_derived_kind_may_hide_a_function(self):
        source = """a base has a label (text).
a member is a kind of base that has a callback.
set doubler to a function that turns x into x plus x.
say doubler applied to 3.
set itemx to a new member with callback doubler.
set original to a new base with label "A".
set (copy) draft to original.
"""
        with self.assertRaisesRegex(EngError, "A copy can only contain data"):
            engc.compile_source(source)

    def test_background_handle(self):
        with self.assertRaisesRegex(EngError, "A copy can only contain data"):
            engc.compile_source("set total to 1 plus 2, in the background.\nset (copy) draft to total.\n")

    def test_new_name_required(self):
        with self.assertRaisesRegex(EngError, "A copy needs a new name"):
            engc.compile_source("set score to 1.\nset (copy) score to 2.\n")

    def test_ordinary_assignment_still_aliases(self):
        self.check_output("set numbers to 1 and 2.\nset copy to numbers.\nadd 3 to copy.\nsay numbers.\n",
                          "1, 2 and 3\n")
