"""Text failure compatibility before introducing record payloads."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_engc import native, run_text


class ErrorTransport(unittest.TestCase):
    def check_output(self, source, expected):
        self.assertEqual(run_text(source), expected)
        self.assertEqual(native(source), (expected, "", 0))
        if os.environ.get("PLAIN_TRANSPORT_BIN"):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "transport.eng"
                path.write_text(source, encoding="utf-8")
                result = subprocess.run(
                    [os.environ["PLAIN_TRANSPORT_BIN"], "run", str(path)],
                    capture_output=True, text=True, cwd=folder,
                    env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                self.assertEqual((result.stdout, result.stderr, result.returncode), (expected, "", 0))

    def test_tag_matching_record_name_remains_text_after_rollback(self):
        self.check_output("""a payment has a code (number).
set balance to 9.
try the following.
  do the following as one change.
    set balance to 0.
    fail with "Declined" as "payment".
  that's all.
on error
  say the error kind.
  say the error.
  say balance.
that's all.
try the following.
  fail with "New failure".
on error
  say the error kind.
  say the error.
that's all.
""", "payment\nDeclined\n9\nfailure\nNew failure\n")

    def test_background_failure_crosses_wait_and_rollback(self):
        self.check_output("""set numbers to 1 and 2.
set job to item 5 of numbers, in the background.
try the following.
  do the following as one change.
    say the result of job.
  that's all.
on error
  say the error kind.
that's all.
""", "list\n")


if __name__ == "__main__":
    unittest.main()
