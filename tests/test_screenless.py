"""Screenless test runner parity. Set PLAIN_TEST_BINARY to exercise native builds."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "examples/unit_tests/square.eng").read_text(encoding="utf-8")


class Screenless(unittest.TestCase):
    def cli(self, source, code=0, files=None, command="test"):
        commands = [[sys.executable, "-B", str(ROOT / "engc.py")]]
        if os.getenv("PLAIN_TEST_BINARY"):
            commands.append([os.path.abspath(os.environ["PLAIN_TEST_BINARY"])])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "main.eng"
            path.write_text(source, encoding="utf-8")
            for name, content in (files or {}).items():
                (path.parent / name).write_text(content, encoding="utf-8")
            results = []
            for cmd in commands:
                result = subprocess.run(cmd + [command, path.name], cwd=tmp, text=True,
                                        capture_output=True, timeout=90)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertFalse((path.parent / "state.txt").exists())
                results.append((result.stdout, result.stderr))
            self.assertEqual(results[0], results[-1])
            return "".join(results[0])

    def test_square(self):
        self.assertEqual(self.cli(SOURCE), 'PASS Square\nPASS Zero\n2 tests, 2 passed, 0 failed.\n')
        self.assertEqual(self.cli(SOURCE.replace("be 9", "be 8"), 1),
                         'FAIL Square\n  line 5: Expected 8, got 9.\nPASS Zero\n2 tests, 1 passed, 1 failed.\n')

    def test_import_and_types(self):
        lib = 'to find the square of a number\n  give back the number times the number.\n'
        self.assertIn('PASS Imported', self.cli('use "math.eng".\ntest "Imported": expect the square of 3 to be 9.',
                                                 files={"math.eng": lib}))
        self.assertIn('Expected "9", got 9.', self.cli('test "Type": expect 9 to be "9".', 1))

    def test_expected_errors(self):
        self.assertIn('Expected error "bad", got error "Division by zero.".',
                      self.cli('test "Wrong": expect 1 divided by 0 to raise "bad".', 1))
        self.assertIn('Expected error "bad", got "bad".',
                      self.cli('test "Missing": expect "bad" to raise "bad".', 1))
        self.assertIn('Expected 1, got error "Division by zero.".',
                      self.cli('test "Unexpected": expect 1 divided by 0 to be 1.', 1))

    def test_setup_failure_is_not_an_expected_error(self):
        src = ('fail with "setup broke".\n'
               'test "Setup": expect 1 divided by 0 to raise "setup broke".\n'
               'test "Also setup": expect 1 to be 1.\n')
        self.assertEqual(
            self.cli(src, 1),
            "FAIL Setup\n  line 2: The test did not return both values.\n"
            "FAIL Also setup\n  line 3: The test did not return both values.\n"
            "2 tests, 0 passed, 2 failed.\n",
        )

    def test_case_state_and_noise(self):
        src = '''set total to 0.
to find the tally of a number
  add the number to total.
  say "unrelated output".
  write "test" to the file "state.txt".
  give back total.
that's all.
test "Shared"
  expect the tally of 2 to be 2.
  expect the tally of 3 to be 5.
that's all.
test "Fresh": expect the tally of 3 to be 3.
'''
        self.assertIn('2 tests, 2 passed', self.cli(src))

    def test_original_line(self):
        out = self.cli('test "Invalid"\n  expect unknownxyz of 3 to raise "error".\nthat\'s all.', 1)
        self.assertIn("line 2", out)
        self.assertNotIn("PASS", out)

    def test_non_test_commands(self):
        self.assertEqual(self.cli(SOURCE, command="run"), "")
        self.assertEqual(self.cli('say "unused".'), "No tests found.\n")
        self.assertIn("need an app with a screen", self.cli('test "UI": tap "Save".', 1))

    def test_two_workers_drain_cases_before_a_compile_diagnostic(self):
        source = '''read the file "state.txt" into seed.
write "changed" to the file "state.txt".
test "One": expect seed to be "fresh".
test "Two": expect seed to be "fresh".
test "Three": expect seed to be "fresh".
test "Invalid": expect unknownxyz of 3 to be 3.
test "Not reached": expect seed to be "fresh".
'''
        commands = [[sys.executable, "-B", str(ROOT / "engc.py")]]
        if os.getenv("PLAIN_TEST_BINARY"):
            commands.append([os.path.abspath(os.environ["PLAIN_TEST_BINARY"])])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "suite.eng"
            path.write_text(source, encoding="utf-8")
            for cmd in commands:
                results = []
                for workers in (None, "2"):
                    with self.subTest(cmd=cmd, workers=workers):
                        env = dict(os.environ)
                        env.pop("PLAIN_TEST_WORKERS", None)
                        if workers is not None:
                            env["PLAIN_TEST_WORKERS"] = workers
                        result = subprocess.run(
                            [*cmd, "test", path.name, "--fixtures", '[["state.txt","fresh"]]'],
                            cwd=tmp, env=env, capture_output=True, text=True, timeout=90,
                        )
                        self.assertEqual(result.returncode, 1, result)
                        # Case Three is already prepared when the same batch's
                        # later case fails to compile; it must not be dropped.
                        self.assertEqual(result.stdout, "PASS One\nPASS Two\nPASS Three\n")
                        self.assertIn("line 6", result.stderr)
                        self.assertIn("unknownxyz", result.stderr)
                        self.assertFalse((path.parent / "state.txt").exists())
                        results.append((result.stdout, result.stderr))
                self.assertEqual(results[0], results[1])
