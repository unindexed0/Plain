"""Private RETURN trace across isolated screenless unit probes."""
from pathlib import Path
import tempfile
import unittest

import engc
from plainc.app_tests import split_tests
from plainc.syntax import split_sentences
from plainc.unit_tests import run_units
from test_app_return_trace import MODULE


class UnitReturnTrace(unittest.TestCase):
    def test_imported_returns_are_per_case(self):
        source = """use "local.eng".
test "High": expect score of 11 to be "big".
test "Mid": expect score of 7 to be "yes".
test "Low": expect score of 0 to be "no".
test "Mismatch": expect score of 0 to be "big".
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "main.eng"
            path.with_name("local.eng").write_text(MODULE, encoding="utf-8")

            def run(src):
                path.write_text(src, encoding="utf-8")
                _, cases = split_tests(split_sentences(src, str(path)))
                points, outcomes = [], []
                status = run_units(src, str(path), cases, engc.compile_source,
                                   outcomes=outcomes, return_trace=lambda n, p: points.append((n, p)))
                return status, points

            high = ("local.eng", (2, 3, 2, 18), "return")
            mid = ("local.eng", (2, 53, 2, 68), "return")
            low = ("local.eng", (3, 3, 3, 17), "return")
            self.assertEqual(run(source), (1, [
                ("High", {high: True, mid: False, low: False}),
                ("Mid", {high: False, mid: True, low: False}),
                ("Low", {high: False, mid: False, low: True}),
                ("Mismatch", {high: False, mid: False, low: True}),
            ]))
            early = source.replace('test "High"', 'fail with (score of 11).\ntest "High"')
            self.assertEqual(run(early), (1, [(name, None) for name in ("High", "Mid", "Low", "Mismatch")]))
