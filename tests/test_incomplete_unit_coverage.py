"""CLI coverage cannot present partial counts after a test worker aborts."""
from contextlib import ExitStack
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
SOURCE = """to find the score of a number
  if the number is greater than 0, {stop}.
  give back the number.
that's all.
{failing_case}
test "Fast": expect the score of 0 to be 0.
"""


@unittest.skipUnless(sys.platform.startswith("linux") and RUST.is_file() and shutil.which("clang"),
                     "requires Linux, native CLI, and clang")
class IncompleteCoverage(unittest.TestCase):
    def check_abort(self, stop, failing_case, timed_out=False):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as children:
            root = Path(directory)
            (root / "main.eng").write_text(SOURCE.format(stop=stop, failing_case=failing_case), encoding="utf-8")
            jobs = []
            for command, report in (([sys.executable, "-B", str(ROOT / "engc.py")], "python.json"),
                                    ([str(RUST)], "rust.json")):
                env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_UNIT_COVERAGE=report)
                child = children.enter_context(subprocess.Popen(
                    [*command, "test", "main.eng"], cwd=root, env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
                jobs.append((child, report))
            artifacts = []
            for child, report in jobs:
                stdout, stderr = child.communicate(timeout=30)
                self.assertEqual(child.returncode, 1, stdout + stderr)
                self.assertIn("PASS Fast", stdout)
                self.assertIn("FAIL Abort", stdout)
                if timed_out:
                    self.assertIn("The test timed out.", stdout)
                self.assertIn("Coverage incomplete: a test worker did not finish.", stdout)
                self.assertNotIn("branch points.", stdout)
                artifact = (root / report).read_bytes()
                self.assertEqual(json.loads(artifact), dict(version=1, complete=False, points=[]))
                artifacts.append(artifact)
            self.assertEqual(*artifacts)

    def test_failed_worker_discards_partial_report(self):
        # The expected expression runs outside the probe's exception handler.
        self.check_abort('fail with "unhandled"', 'test "Abort": expect 1 to be the score of 1.')

    @unittest.skipUnless(os.getenv("PLAIN_TEST_COVERAGE_TIMEOUT"), "opt-in 15-second timeout test")
    def test_timed_out_worker_discards_partial_report(self):
        self.check_abort("wait 16 seconds", 'test "Abort": expect the score of 1 to be 1.', timed_out=True)
