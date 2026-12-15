import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_return_coverage_preview import ENGC, FIRST, MODULE, SECOND


class StatementPreview(unittest.TestCase):
    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE.replace('say "give back text".',
                'say "α". say "β" if 1 is 2. say "γ".'), encoding="utf-8")
            path = root / "main.eng"
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)
            flag = "--statement-coverage-preview"

            def run(source, *flags, code=0):
                path.write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", str(path), *flags],
                                        env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                return result

            def point(span, arm, hit):
                return dict(file="local.eng", span=span, kind="statement", statement=arm, hit=hit)

            prints = [point([3, 3, 3, 10], "print", True),
                      point([3, 12, 3, 19], "print", False),
                      point([3, 31, 3, 38], "print", True)]
            returns = [point([4, 3, 4, 19], "return", True),
                       point([4, 53, 4, 68], "return", False)]
            missed_fail = dict(point([3, 24, 3, 67], "fail", False), file="main.eng")
            result = run(FIRST, flag)
            self.assertEqual(json.loads(result.stderr),
                dict(version=2, format="plain-statement-coverage-preview", complete=True, points=prints + returns + [missed_fail]))
            self.assertIn("3/6 authored statements.", result.stdout)
            self.assertIn("not covered: local.eng:3:12 (print)", result.stdout)
            self.assertEqual(json.loads(run(FIRST + SECOND, flag).stderr)["points"],
                             prints + returns[:1] + [dict(returns[1], hit=True), missed_fail])
            self.assertEqual(json.loads(run(FIRST, "--return-coverage-preview").stderr)["points"], returns)
            early = FIRST.replace('test "High"', 'fail with (score of 7).\ntest "High"')
            self.assertEqual(json.loads(run(early, flag, code=1).stderr),
                dict(version=2, format="plain-statement-coverage-preview", complete=False, points=[]))
            self.assertIn("by itself", run(FIRST, flag, "--return-coverage-preview", code=1).stderr)
            env["PLAIN_UNIT_COVERAGE"] = str(root / "v1.json")
            self.assertIn("PLAIN_UNIT_COVERAGE unset", run(FIRST, flag, code=1).stderr)
            self.assertFalse((root / "v1.json").exists())

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    def test_native(self):
        binary = os.getenv("PLAIN_STATEMENT_PREVIEW_BINARY")
        if not binary:
            self.skipTest("set PLAIN_STATEMENT_PREVIEW_BINARY for native parity")
        self.exercise([str(Path(binary).resolve())])
