"""Typed record failures and the legacy textual error boundary."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_engc import ROOT, interpreted, native


class TypedErrors(unittest.TestCase):
    def check_program(self, source, expected):
        self.assertEqual(interpreted(source), expected)
        self.assertEqual(native(source), expected)
        binary = os.environ.get("PLAIN_TRANSPORT_BIN")
        if not binary:
            return
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prog.eng"
            path.write_text(source, encoding="utf-8")

            def invoke(command, action):
                result = subprocess.run([*command, action, str(path)], capture_output=True,
                                        text=True, cwd=folder, timeout=30,
                                        env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                return result.stdout, result.stderr, result.returncode

            self.assertEqual(invoke([binary], "run"), expected)
            for action in ("ir", "explain"):
                reference = invoke([sys.executable, str(Path(ROOT) / "engc.py")], action)
                self.assertEqual(reference[2], 0)
                self.assertEqual(invoke([binary], action), reference)

    def test_snapshot_after_rollback_and_unrelated_handler(self):
        self.check_program("""a payment has a code (number).
a refusal has a reason (text).
set detail to a new payment with code 42.
try the following.
  try the following.
    do the following as one change.
      set the code of detail to 51.
      fail with "Declined" carrying detail.
    that's all.
  on error refusal as issue
    say "wrong".
  that's all.
on error payment as problem
  say the error.
  say the error kind.
  say the code of problem.
  say the code of detail.
that's all.
""", ('Declined\npayment\n51\n42\n', '', 0))

    def test_payload_preserves_shared_list_without_aliasing_original(self):
        self.check_program("""a receipt has a left (a list of numbers) and a right (a list of numbers).
set numbers to 1 and 2.
set detail to a new receipt with left numbers and right numbers.
try the following.
  fail with "Declined" carrying detail.
on error receipt as incident
  set changes to the left of incident.
  add 3 to changes.
  say the right of incident.
  say numbers.
that's all.
""", ('1, 2 and 3\n1 and 2\n', '', 0))

    def test_record_and_same_named_string_tag(self):
        self.check_program("""a payment has a code (number).
try the following.
  fail with "Declined" carrying a new payment with code 8.
on error payment as issue
  say the code of issue.
that's all.
try the following.
  try the following.
    fail with "ordinary" as "payment".
  on error payment as issue
    say "wrong".
  that's all.
on error
  say the error.
that's all.
""", ('8\nordinary\n', '', 0))

    def test_jobs_parallel_and_repeat_wait(self):
        self.check_program("""a payment has a code (number).
to find the marked of a number
  set detail to a new payment with code number.
  fail with "Declined" carrying detail.
  give back 0.
that's all.
set j to the marked of 42, in the background.
try the following.
  say the result of j.
on error payment as issue
  say the code of issue.
that's all.
try the following.
  say the marked of n for every n in (3 and 4) at the same time.
on error payment as issue
  say the code of issue.
that's all.
set the code of issue to 99.
try the following.
  say the result of j.
on error payment as issue
  say the code of issue.
that's all.
""", ('42\n3\n42\n', '', 0))

    def test_unmatched_preserves_location(self):
        self.check_program("""a payment has a code (number).
try the following.
  fail with "ordinary" as "payment".
on error payment as issue
  say "wrong".
that's all.
""", ('', 'prog.eng, line 3:\nordinary\n', 1))

    def test_payload_must_be_record(self):
        from test_engc import engc, EngError
        with self.assertRaisesRegex(EngError, "An error payload must be a record"):
            engc.compile_source('fail with "Declined" carrying 3.')


if __name__ == "__main__":
    unittest.main()
