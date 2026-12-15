"""The direct numeric FOR body contributes its original statement span."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set total to 0.
  for every item from 1 to the number, set total to total plus item.
  give back total.
that's all.
'''
EMPTY = 'use "local.eng".\ntest "Empty": expect score of 0 to be 0.\n'
LIVE = 'test "Live": expect score of 2 to be 3.\n'
NATIVE = Path(os.getenv("PLAIN_FOR_RANGE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class InlineRangeOriginGolden(unittest.TestCase):
    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "local.eng").write_text(MODULE, encoding="ascii")
            env = dict(os.environ, PLAIN_TEST_WORKERS="1", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)
            for extra, hit in (("", False), (LIVE, True)):
                (root / "main.eng").write_text(EMPTY + extra, encoding="ascii")
                result = subprocess.run([*compiler, "test", "main.eng", "--source-coverage-preview"],
                                        cwd=root, env=env, capture_output=True, timeout=35)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertEqual(json.loads(result.stderr), dict(
                    version=2, format="plain-source-coverage-preview", complete=True, points=[
                        dict(file="local.eng", span=span, kind="statement", statement=role, hit=entered)
                        for span, role, entered in (
                            ([2, 3, 2, 17], "assign", True),
                            ([3, 3, 3, 38], "for_range", True),
                            ([3, 40, 3, 68], "assign", hit),
                            ([4, 3, 4, 18], "return", True),
                        )
                    ]))

    def test_reference(self):
        self.exercise([sys.executable, "-B", str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_FOR_RANGE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
