"""Counted INLINE FAIL gets physical entry without acquiring legacy RETURN arms."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  try the following
    say "α". repeat 0 times, fail with "never". repeat the number times, fail with "β".
  if something goes wrong
    give back 9.
  that's all.
  if the number is 2, say "unused".
  give back 4.
that's all.
to find early of a number
  repeat the number times, give back 11.
  give back 7.
that's all.
'''
FIRST = 'use "local.eng".\ntest "Zero": expect score of 0 to be 4.\n'
SECOND = ('test "Caught": expect score of 1 to be 9.\n'
          'test "Early": expect early of 1 to be 11.\n')
FAILS = ([3, 30, 3, 47], [3, 74, 3, 87])
NATIVE = Path(os.getenv("PLAIN_INLINE_REPEAT_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class InlineRepeatErrorPreview(unittest.TestCase):
    maxDiff = None

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="2")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(extra, *flags, chosen_env=None):
                (root / "main.eng").write_text(FIRST + extra, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=chosen_env or env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result

            self.assertIn("PASS Early", run(SECOND).stdout)
            for extra, caught in (("", False), (SECOND, True)):
                for mode in ("source", "statement"):
                    result = run(extra, f"--{mode}-coverage-preview")
                    report = json.loads(result.stderr)
                    self.assertTrue(report["complete"])
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "fail"], [
                        dict(file="local.eng", span=span, kind="statement", statement="fail", hit=hit)
                        for span, hit in zip(FAILS, (False, caught))
                    ])
                    if caught:
                        self.assertIn("PASS Caught", result.stdout)
                result = run(extra, "--return-coverage-preview")
                self.assertFalse(any(p["span"][0] == 11 for p in json.loads(result.stderr)["points"]))

            run(SECOND, chosen_env=dict(env, PLAIN_UNIT_COVERAGE="v1.json"))
            expected = [
                dict(file="local.eng", span=[7, 3, 7, 21], kind="branch", arm=arm, hit=hit)
                for arm, hit in (("else", True), ("then", False))
            ]
            self.assertEqual(json.loads((root / "v1.json").read_bytes()), dict(version=1, points=expected))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_INLINE_REPEAT_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
