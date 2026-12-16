"""Exercise real loopback workers without broadening app isolation."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engc
from plainc import app_tests as runner

SOURCE = (Path(__file__).parent / "fixtures/nav-pair.eng").read_text(encoding="utf-8") + '''
test "Third"
  tap "Next".
  expect the screen to show "Destination".
that's all.
test "Fourth"
  tap "Next".
  expect the screen to show "Missing".
that's all.
test "Tail"
  tap "Next".
  expect the screen to show "Destination".
that's all.
'''


class LiteralFour(unittest.TestCase):
    def test_matrix_order_real_overlap_and_cleanup(self):
        popen, perform = runner.subprocess.Popen, runner.perform
        observations = {}
        for setting in ("1", "4"):
            with self.subTest(workers=setting):
                barrier = threading.Barrier(4, timeout=12)
                finished = [threading.Event() for _ in range(4)]
                children, completions, ports = [], [], {}
                lock = threading.Lock()

                def spawn(*args, **kwargs):
                    proc = popen(*args, **kwargs)
                    with lock:
                        children.append((proc, kwargs["cwd"]))
                    return proc

                def observe(visitor, case, i, snapshots):
                    with lock:
                        ports[i] = visitor.port
                    if setting == "4" and i < 4:
                        barrier.wait()
                    outcome = perform(visitor, case, i, snapshots)
                    if setting == "4" and i < 3 and not finished[i + 1].wait(12):
                        raise AssertionError("later loopback test did not finish")
                    with lock:
                        completions.append(i)
                    if i < 4:
                        finished[i].set()
                    return outcome

                # Run one app file with five cases, not several apps sharing data.
                with patch.dict(os.environ, PLAIN_LITERAL_SCREEN_WORKERS=setting), \
                        patch.object(runner.subprocess, "Popen", spawn), \
                        patch.object(runner, "perform", observe), redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(runner.run_tests(SOURCE, "nav.eng", engc.compile_source), 1)
                observations[setting] = out.getvalue()
                self.assertEqual(completions, [0, 1, 2, 3, 4] if setting == "1" else [3, 2, 1, 0, 4])
                self.assertEqual(len(children), 5)
                self.assertEqual(len({cwd for _, cwd in children}), 5)
                self.assertTrue(all(proc.returncode is not None and not Path(cwd).exists()
                                    for proc, cwd in children))
                if setting == "4":
                    self.assertEqual(len({ports[i] for i in range(4)}), 4)
        self.assertEqual(observations["1"], observations["4"])
        self.assertEqual([line for line in observations["4"].splitlines() if line.startswith(("PASS", "FAIL"))],
                         ["PASS First", "FAIL Second", "PASS Third", "FAIL Fourth", "PASS Tail"])

    def test_four_keeps_all_existing_exclusions(self):
        _, cases = runner.split_tests(runner.split_sentences(SOURCE, "nav.eng"))
        with patch.dict(os.environ, PLAIN_LITERAL_SCREEN_WORKERS="4"):
            self.assertTrue(runner.literal_pair(SOURCE, cases, (), None))
            self.assertFalse(runner.literal_pair(SOURCE, cases, ("fixture",), None))
            self.assertFalse(runner.literal_pair(SOURCE, cases, (), "home"))
            for extra in ('use "lib.eng".', 'show a heading "{secret}".',
                          'write "x" to "/tmp/shared.txt".', 'tap "Next" with "x" as "y".',
                          'expect the screen to match snapshot "home".'):
                self.assertFalse(runner.literal_pair(extra + "\n" + SOURCE, cases, (), None))

    def test_production_gate_rejects_effects_anywhere_in_action(self):
        _, cases = runner.split_tests(runner.split_sentences(SOURCE, "nav.eng"))

        def gate(src):
            return runner.literal_pair(src, cases, (), None, setting="4")

        self.assertTrue(gate(SOURCE))
        effects = (
            'say the contents of the file "state.txt".',
            'write "changed" to the file "state.txt".',
            'write "changed" to the file "/tmp/state.txt".',
            'write "changed" to the file "../state.txt".',
            'write "changed" to the file "alias.txt".',
            'do the work.',
            'set rows to database rows.',
            'if yes',
            'otherwise',
        )
        allowed = '  go to the "Other" screen.'
        self.assertEqual(SOURCE.count(allowed), 1)
        for line in effects:
            for branch in (f"  {line}\n{allowed}", f"{allowed}\n  {line}"):
                with self.subTest(line=line, branch=branch):
                    self.assertFalse(gate(SOURCE.replace(allowed, branch)))

    def test_native_cli_order_matrix(self):
        binary = os.getenv("PLAIN_LITERAL_FOUR_NATIVE_BINARY")
        if not binary:
            self.skipTest("set PLAIN_LITERAL_FOUR_NATIVE_BINARY for native CLI parity")
        binary = str(Path(binary).resolve())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "nav.eng").write_text(SOURCE, encoding="utf-8")
            observations = []
            for setting in ("1", "4"):
                env = dict(os.environ, PLAIN_LITERAL_SCREEN_WORKERS=setting, PLAIN_NO_UPDATE_CHECK="1")
                result = subprocess.run([binary, "test", "nav.eng"], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=90)
                self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
                self.assertEqual([line for line in result.stdout.splitlines() if line.startswith(("PASS", "FAIL"))],
                                 ["PASS First", "FAIL Second", "PASS Third", "FAIL Fourth", "PASS Tail"])
                observations.append((result.stdout, result.stderr))
            self.assertEqual(*observations)
