"""Cancellation is a statement, not a result read or a rollback operation."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CancelPending(unittest.TestCase):
    def invoke(self, cmd, source, error=False):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cancel.eng"
            path.write_text(source, encoding="utf-8")
            result = subprocess.run([sys.executable, ROOT / "engc.py", cmd, path], timeout=10,
                                    env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"),
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode != 0, error, result.stderr)
            return result.stdout + result.stderr

    def test_eager_completed(self):
        source = """set job to 42, in the background.
cancel pending job.
cancel pending job.
say the result of job.
"""
        self.assertEqual(self.invoke("run", source), "42\n")
        self.assertEqual(self.invoke("ir", source).count("call void @pl_job_cancel("), 2)
        self.assertIn("cancel pending job.", self.invoke("explain", source))

    def test_eager_failed(self):
        source = """set divisor to 0.
set job to 1 divided by divisor, in the background.
cancel pending job.
say "still here".
try the following.
  wait for job.
on error
  say "saved failure".
that's all.
"""
        self.assertEqual(self.invoke("run", source), "still here\nsaved failure\n")

    def test_invalid_target(self):
        self.assertIn("Only background work can be cancelled.",
                      self.invoke("check", "cancel pending 42.", error=True))

    def test_rollback(self):
        source = """set job to 42, in the background.
do the following as one change.
  if true, cancel pending job.
that's all.
"""
        self.assertIn("Cancellation cannot be undone", self.invoke("check", source, error=True))

    def test_existing_command_wins(self):
        source = """to cancel pending a value.
  say value.
that's all.
cancel pending 42.
"""
        self.assertEqual(self.invoke("run", source), "42\n")

    def test_called_rollback(self):
        source = """to withdraw a value.
  cancel pending value.
that's all.
set job to 42, in the background.
do the following as one change.
  withdraw job.
that's all.
"""
        self.assertIn("Cancellation cannot be undone", self.invoke("check", source, error=True))
