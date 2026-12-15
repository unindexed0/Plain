"""Private RETURN trace across real local HTTP scenarios and worker shutdown."""
import os
from pathlib import Path
import tempfile
import unittest

import engc
from plainc.app_tests import run_tests

SOURCE = """use "local.eng".
on the "Home" screen
  say "Home".
  show a button "Mark".
that's all.
when someone taps "Mark", show a popup (score of 7).
test "Idle": expect the screen to show "Home".
test "Tapped":
  tap "Mark" and expect the popup "yes".
  tap "Mark" and expect the popup "yes".
that's all.
"""
MODULE = """to find score of a number
  give back "big" if the number is greater than 10. give back "yes" if the number is greater than 5.
  give back "no".
that's all.
"""


@unittest.skipUnless(os.name == "posix", "internal harness uses POSIX process shutdown")
class ReturnTrace(unittest.TestCase):
    def test_imported_same_line_and_repeated_tap(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.eng"
            path.write_text(SOURCE, encoding="utf-8")
            path.with_name("local.eng").write_text(MODULE, encoding="utf-8")
            cases = []
            status = run_tests(SOURCE, str(path), engc.compile_source,
                               return_trace=lambda name, points: cases.append((name, points)))
            self.assertEqual(status, 0)
            high = ("local.eng", (2, 3, 2, 18), "return")
            mid = ("local.eng", (2, 53, 2, 68), "return")
            low = ("local.eng", (3, 3, 3, 17), "return")
            self.assertEqual(cases, [
                ("Idle", {high: False, mid: False, low: False}),
                ("Tapped", {high: False, mid: True, low: False}),
            ])
