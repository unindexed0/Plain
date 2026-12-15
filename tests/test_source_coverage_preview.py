"""Opt-in schema 2 co-reports source branches and statements."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_return_coverage_preview import ENGC

MODULE = '''to find score of a number
  set xs to "α" and "β".
  say "setup".
  remove item 1 from xs if the number is greater than 5.
  give back the number.
that's all.
'''
MAIN = 'use "local.eng".\ntest "High": expect score of 7 to be 7.\n'
LOW = 'test "Low": expect score of 2 to be 2.\n'
FLAG = "--source-coverage-preview"


class SourceCoveragePreview(unittest.TestCase):
    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="2")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, *flags, code=0):
                (root / "main.eng").write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags],
                                        cwd=root, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                return result

            def statement(span, label):
                return dict(file="local.eng", span=span, kind="statement", statement=label, hit=True)

            statements = [
                statement([2, 3, 2, 24], "assign"),
                statement([3, 3, 3, 14], "print"),
                statement([4, 3, 4, 24], "remove"),
                statement([5, 3, 5, 23], "return"),
            ]
            branches = [dict(file="local.eng", span=[4, 25, 4, 56], kind="branch", arm=arm, hit=hit)
                        for arm, hit in [("else", False), ("then", True)]]
            report = dict(version=2, format="plain-source-coverage-preview", complete=True,
                          points=statements[:3] + branches + statements[3:])
            result = run(MAIN, FLAG)
            self.assertEqual(json.loads(result.stderr), report)
            self.assertIn("5/6 authored points.", result.stdout)
            self.assertIn("not covered: local.eng:4:25 (else)", result.stdout)
            complete = dict(report, points=[dict(p, hit=True) for p in report["points"]])
            self.assertEqual(json.loads(run(MAIN + LOW, FLAG).stderr), complete)
            early = MAIN.replace('test "High"', 'fail with (score of 7).\ntest "High"')
            self.assertEqual(json.loads(run(early, FLAG, code=1).stderr),
                             dict(report, complete=False, points=[]))
            self.assertEqual(json.loads(run(MAIN, "--statement-coverage-preview").stderr)["points"], statements)
            self.assertEqual(json.loads(run(MAIN, "--return-coverage-preview").stderr)["points"], statements[3:])
            env["PLAIN_UNIT_COVERAGE"] = "v1.json"
            self.assertIn("by itself", run(MAIN, FLAG, code=1).stderr)
            run(MAIN)
            self.assertEqual(json.loads((root / "v1.json").read_text()), dict(version=1, points=branches))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    def test_native(self):
        binary = os.getenv("PLAIN_SOURCE_PREVIEW_BINARY")
        if not binary:
            self.skipTest("set PLAIN_SOURCE_PREVIEW_BINARY for native parity")
        self.exercise([str(Path(binary).resolve())])
