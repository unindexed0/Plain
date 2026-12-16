from pathlib import Path
import tempfile
import unittest

import engc
from plainc.llvm import emit, emit_with_function_ownership


def inspect(program):
    args = (program.prog, program.funcs, program.types, program.file)
    normal = emit(*args)
    with_records, records = emit_with_function_ownership(*args)
    assert normal == with_records
    return records


class OwnershipTests(unittest.TestCase):
    def test_resolved_alias_and_tls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "leaf.eng").write_text(
                'use export score.\n\nto find score of a value, give back the value divided by 0.\n')
            main = root / "caller.eng"
            main.write_text('use "leaf.eng" only score as points.\n'
                            'to find total of a value, give back points of the value.\nsay total of 1.\n')
            records = inspect(engc.compile_file(str(main)))
            caller = next(record for name, record in records.items() if name.startswith("plain.total_"))
            leaf = next(record for name, record in records.items() if name.startswith("plain.score_"))
            self.assertIsNotNone(leaf)
            self.assertEqual(caller.imports, ((leaf.symbol, ("i64", ("i64",))),))
            self.assertEqual(leaf.imports, ())
            self.assertIn("caller.eng", dict(caller.module_private_strings).values())
            self.assertIn("leaf.eng", dict(leaf.module_private_strings).values())
            self.assertEqual(dict(leaf.runtime_symbols), {
                "pl_line": ("diagnostic-tls", "i32"), "pl_file": ("diagnostic-tls", "ptr"),
                "pl_div": ("runtime-function", ("i64", ("i64", "i64")))})
            self.assertNotIn("pl_div", dict(caller.runtime_symbols))

    def test_private_text_and_unsupported_side_effect(self):
        source = ('to find greeting, give back "hello".\n'
                  'to find noisy\nsay "side effect".\ngive back 1.\nthat\'s all.\n'
                  'say greeting.\nsay noisy.\n')
        records = inspect(engc.compile_source(source, "main.eng"))
        greeting = next(record for name, record in records.items() if name.startswith("plain.greeting_"))
        self.assertIn("hello", dict(greeting.module_private_strings).values())
        self.assertNotIn("pl_file", dict(greeting.runtime_symbols))  # inherited entry setup
        self.assertIsNone(next(record for name, record in records.items() if name.startswith("plain.noisy_")))
