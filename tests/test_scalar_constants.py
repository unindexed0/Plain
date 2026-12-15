"""Only explicitly marked top-level scalar names are constant."""
import io
import unittest
import engc
from plainc.errors import EngError


class ScalarConstants(unittest.TestCase):
    DECL = 'set (constant) limit to 10.\n'
    CHANGES = ['set limit to 3.', 'add 1 to it.', 'limit is 5.', 'if limit is 10, increase limit.',
               'for every limit from 1 to 3, say limit.',
               'to change\nset limit to 2.\nthat\'s all.\nchange.',
               'set numbers to 1 and 2.\nset result to every limit in numbers where limit is more than 1.']
    LEGACY = 'set constant to 1.\nset constant to 2.\nset constant limit to 5.\nsay constant limit.\n'

    def test_scalars(self):
        for value in ('10', '1.5', '"Tea"', '1 is 1'):
            with self.subTest(value=value):
                engc.compile_source(f'set (constant) limit to {value}.\nsay limit.\n')

    def test_write_paths(self):
        for change in self.CHANGES:
            with self.subTest(change=change), self.assertRaisesRegex(EngError, 'cannot change the constant "limit"'):
                engc.compile_source(self.DECL + change + '\n')

    def test_copy_is_independent(self):
        out = io.StringIO()
        engc.run(engc.compile_source(self.DECL + 'set score to limit.\nadd 1 to score.\nsay limit.\nsay score.\n'),
                 (), out, io.StringIO())
        self.assertEqual(out.getvalue(), '10\n11\n')

    def test_no_collections(self):
        with self.assertRaisesRegex(EngError, 'A constant must hold'):
            engc.compile_source('set (constant) limit to 1 and 2.\n')

    def test_no_redeclaration(self):
        with self.assertRaisesRegex(EngError, 'new top-level name'):
            engc.compile_source(self.DECL * 2)

    def test_no_conditional_declaration(self):
        with self.assertRaisesRegex(EngError, 'top level'):
            engc.compile_source('if 1 is 1, ' + self.DECL)

    def test_constant_is_not_reserved(self):
        engc.compile_source(self.LEGACY)
