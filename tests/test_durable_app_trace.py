"""The opt-in app trace survives normal local scenario teardown."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import unittest

import engc
from plainc.app_tests import run_tests

APP = """to find score of a number
  if the number is greater than 0, give back "marked".
  give back "not marked".
that's all.
on the "Home" screen
  say "Home".
  show a button "Mark".
that's all.
when someone taps "Mark", show a popup (score of 1).
test "Never tapped": expect the screen to show "Home".
test "Tapped":
  tap "Mark" and expect the popup "marked".
  tap "Mark" and expect the popup "marked".
that's all.
"""


@unittest.skipUnless(os.name == "posix", "internal harness uses POSIX process shutdown")
class DurableAppTrace(unittest.TestCase):
    def scenario(self, source):
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()) as output:
            path = Path(directory) / "app.eng"
            path.write_text(source, encoding="utf-8")
            cases = []
            status = run_tests(path.read_text(encoding="utf-8"), str(path), engc.compile_source,
                               app_trace=lambda name, points: cases.append((name, points)))
            return status, cases, output.getvalue()

    def test_hit_survives_controlled_shutdown_and_repeated_tap(self):
        once, twice = ("app.eng", (2, 3, 2, 34), "then"), ("app.eng", (2, 3, 2, 34), "else")
        status, cases, output = self.scenario(APP)
        self.assertEqual(status, 0, output)
        self.assertEqual(cases, [("Never tapped", {once: False, twice: False}),
                                 ("Tapped", {once: True, twice: False})])

    def test_early_worker_exit_does_not_publish_complete_points(self):
        status, cases, output = self.scenario('fail with "early".\n' + APP)
        self.assertEqual(status, 1, output)
        self.assertIn("I couldn't start the test app over HTTP.", output)
        self.assertEqual(cases, [("Never tapped", None), ("Tapped", None)])

    def test_missing_manifest_terminator_is_incomplete(self):
        import json
        import sys
        from contextlib import redirect_stderr
        from unittest.mock import patch
        from plainc.app_coverage_trace import read_points

        if not sys.platform.startswith("linux"):
            self.skipTest("Linux preview only")

        def truncate_manifest(path):
            trace = Path(path)
            data = trace.read_bytes()
            if data.count(b"\n") == 1:  # No hit records in the first scenario.
                trace.write_bytes(data[:-1])
            return read_points(path)

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, PLAIN_UNIT_COVERAGE=""):
            path = Path(directory) / "app.eng"
            path.write_text(APP, encoding="utf-8")
            with patch("plainc.app_coverage_trace.read_points", truncate_manifest), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                status = engc.main(["test", str(path), "--app-coverage"])
            report = json.loads(errors.getvalue().splitlines()[-1])
            self.assertFalse(report["complete"], (status, report))
            self.assertEqual(status, 1)
            self.assertIsNone(report["cases"][0]["points"])
            self.assertTrue(any(p["hit"] for p in report["cases"][1]["points"]))
