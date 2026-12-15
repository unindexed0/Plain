"""Compare the real internal local app runners on one physical file.

Build the Rust test executable with cargo test --no-run and point
PLAIN_APP_TRACE_TEST_BINARY at that executable (not the public plain CLI).
"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.app_tests import run_tests
from test_durable_app_trace import APP

RUST = os.getenv("PLAIN_APP_TRACE_TEST_BINARY")
RUST_FIXTURE_TEST = "app_tests::durable_app_trace_tests::write_fixture_trace"


@unittest.skipUnless(RUST and sys.platform.startswith("linux") and shutil.which("clang"),
                     "requires instrumented Rust test executable and clang")
class InternalAppTraceParity(unittest.TestCase):
    def fixture(self, source, *, early=False):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / "app.eng"
            app.write_text(source, encoding="utf-8")
            native = Path(directory) / "trace.json"
            python_cases = []

            def append(name, points):
                if points is not None:
                    points = [dict(file=file, span=list(span), arm=arm, hit=hit)
                              for (file, span, arm), hit in sorted(points.items())]
                python_cases.append(dict(name=name, points=points))

            with redirect_stdout(io.StringIO()) as python_output:
                python_status = run_tests(app.read_text(encoding="utf-8"), str(app), engc.compile_source,
                                          app_trace=append)
            result = subprocess.run([str(Path(RUST).resolve()), "--ignored", "--nocapture", "--exact", RUST_FIXTURE_TEST],
                                    env=dict(os.environ, PLAIN_APP_TRACE_FIXTURE=str(app),
                                             PLAIN_APP_TRACE_OUTPUT=str(native)),
                                    capture_output=True, text=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(native.is_file(), result.stdout + result.stderr)
            if early:
                for output in (python_output.getvalue(), result.stdout):
                    self.assertIn("I couldn't start the test app over HTTP.", output)
            actual = json.loads(native.read_bytes())
            self.assertEqual(actual, dict(passed=python_status == 0, cases=python_cases))
            return actual

    def test_no_tap_repeated_tap_and_early_exit(self):
        point = dict(file="app.eng", span=[2, 3, 2, 34])
        self.assertEqual(self.fixture(APP), dict(passed=True, cases=[
            dict(name="Never tapped", points=[dict(point, arm="else", hit=False),
                                             dict(point, arm="then", hit=False)]),
            dict(name="Tapped", points=[dict(point, arm="else", hit=False),
                                       dict(point, arm="then", hit=True)]),
        ]))
        self.assertEqual(self.fixture('fail with "early".\n' + APP, early=True), dict(passed=False, cases=[
            dict(name="Never tapped", points=None), dict(name="Tapped", points=None),
        ]))
