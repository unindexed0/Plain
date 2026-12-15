"""Executable 11.05 source-span contract for the two screenless backends."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()
LOCAL = """to find score of a number
  if the number is greater than 0
    give back 2 if the number is greater than 10. give back 1 if the number is greater than 5.
  that's all.
  give back 0.
that's all.
"""
MAIN = 'use "local.eng".\ntest "Seven": expect score of 7 to be 1.\n'
EXTRA = ('test "High": expect score of 17 to be 2.\n'
         'test "Low": expect score of 3 to be 0.\n'
         'test "Negative": expect score of -1 to be 0.\n')


def expected(full=False):
    points = []
    for span, taken in [([2, 3, 2, 34], True), ([3, 17, 3, 49], False), ([3, 63, 3, 94], True)]:
        for arm in ("else", "then"):
            points.append(dict(file="local.eng", span=span, kind="branch", arm=arm,
                               hit=full or taken == (arm == "then")))
    return dict(version=1, points=points)


@unittest.skipUnless(sys.platform.startswith("linux") and RUST.is_file() and shutil.which("clang"),
                     "requires Linux, a span-aware native CLI, and clang")
class NativeBranchParity(unittest.TestCase):
    def test_real_unit_cli_reports_identical_imported_source_branches(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source = folder / "main.eng"
            (folder / "local.eng").write_text(LOCAL, encoding="utf-8")
            report = folder / "coverage.json"
            for cli in ([sys.executable, "-B", str(ROOT / "engc.py")], [str(RUST)]):
                with self.subTest(cli=cli):
                    env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
                    env.pop("PLAIN_UNIT_COVERAGE", None)

                    def run():
                        result = subprocess.run([*cli, "test", "main.eng"], cwd=folder, env=env, capture_output=True,
                                                text=True, timeout=50)
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        return result.stdout

                    source.write_text(MAIN, encoding="utf-8")
                    ordinary = run()
                    self.assertFalse(report.exists())
                    env["PLAIN_UNIT_COVERAGE"] = report.name
                    output = run()
                    self.assertTrue(output.startswith(ordinary))
                    self.assertIn("not covered: local.eng:3:17 (then)", output)
                    self.assertEqual(json.loads(report.read_bytes()), expected())
                    original = report.read_bytes()
                    run()
                    self.assertEqual(report.read_bytes(), original)
                    source.write_text(MAIN + EXTRA, encoding="utf-8")
                    self.assertIn("Coverage: 6/6 branch points.", run())
                    self.assertEqual(json.loads(report.read_bytes()), expected(full=True))
                    report.unlink()
