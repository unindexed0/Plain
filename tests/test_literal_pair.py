"""Prove two live loopback apps, not just matching output under a worker flag."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engc
from plainc import app_tests as runner

SOURCE = """on the "Home" screen
  show a heading "Fresh".
that's all.
on the "Other" screen
  show a heading "Next".
that's all.
test "First"
  expect the screen to show "Missing".
that's all.
test "Second"
  open the "Other" screen.
  expect the screen to show "Next".
that's all.
"""


@patch.dict(os.environ, PLAIN_LITERAL_SCREEN_WORKERS="2")
class LiteralPair(unittest.TestCase):
    def test_one_spawn_error_preserves_other_result(self):
        from contextlib import contextmanager
        seeded, popen = runner.seeded, runner.subprocess.Popen
        lines, children = {}, []

        @contextmanager
        def remember_line(prefix, fixtures, path, line):
            with seeded(prefix, fixtures, path, line) as working:
                lines[working] = line
                yield working

        def spawn(*args, **kwargs):
            if lines[kwargs["cwd"]] == failed_line:
                raise OSError("spawn denied")
            child = popen(*args, **kwargs)
            children.append(child)
            return child

        source = SOURCE.replace("Missing", "Fresh")
        for failed_line, expected in (
                (7, "FAIL First\n  line 7: spawn denied\nPASS Second"),
                (10, "PASS First\nFAIL Second\n  line 10: spawn denied")):
            lines.clear()
            children.clear()
            with self.subTest(line=failed_line), patch.object(runner, "seeded", remember_line), \
                    patch.object(runner.subprocess, "Popen", spawn), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(runner.run_tests(source, "demo.eng", engc.compile_source), 1)
                self.assertEqual(output.getvalue(), expected + "\n2 tests, 1 passed, 1 failed.\n")
                self.assertEqual(len(children), 1)
                self.assertIsNotNone(children[0].returncode)
                self.assertTrue(all(not os.path.exists(path) for path in lines))

    def test_live_pair(self):
        barrier = threading.Barrier(2, timeout=10)
        visitors = []
        perform = runner.perform

        def overlap(visitor, *args):
            visitors.append(visitor)
            barrier.wait()
            return perform(visitor, *args)

        with patch.object(runner, "perform", overlap), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.run_tests(SOURCE, "demo.eng", engc.compile_source), 1)
        self.assertEqual(len({v.port for v in visitors}), 2)
        self.assertLess(output.getvalue().index("FAIL First"), output.getvalue().index("PASS Second"))

    def test_serial_fallback(self):
        perform = runner.perform
        threads = []

        def observe(*args):
            threads.append(threading.current_thread())
            return perform(*args)

        with patch.object(runner, "perform", observe), redirect_stdout(io.StringIO()):
            runner.run_tests('set db to "/tmp/shared.db".\n' + SOURCE, "demo.eng", engc.compile_source)
        self.assertEqual(threads, [threading.current_thread()] * 2)

    def test_coverage_stays_serial(self):
        visits = []
        with redirect_stdout(io.StringIO()):
            runner.run_tests(SOURCE, "demo.eng", engc.compile_source,
                             app_trace=lambda name, _: visits.append((name, threading.current_thread())))
        self.assertEqual(visits, [(name, threading.current_thread()) for name in ("First", "Second")])

    def test_reader_failure_reaps_both_apps(self):
        children = []

        def fail_reader(proc):
            children.append(proc)
            raise RuntimeError("reader startup failed")

        with patch.object(runner, "site_address", fail_reader):
            with self.assertRaisesRegex(RuntimeError, "reader startup failed"):
                runner.run_tests(SOURCE, "demo.eng", engc.compile_source)
        self.assertEqual(len(children), 2)
        self.assertTrue(all(child.returncode is not None for child in children))

    def test_executor_failure_never_retries_a_submitted_case(self):
        from concurrent.futures import ThreadPoolExecutor
        submit = ThreadPoolExecutor.submit
        visits = []

        def fail_second(pool, execute, i, case):
            if i == 1:
                raise RuntimeError("worker startup failed")

            def record(*args):
                visits.append(i)
                return execute(*args)

            return submit(pool, record, i, case)

        with patch.object(ThreadPoolExecutor, "submit", fail_second):
            with self.assertRaisesRegex(runner.EngError, "Could not submit a paired app test"):
                runner.run_tests(SOURCE, "demo.eng", engc.compile_source)
        self.assertEqual(visits, [0])

    def test_reject_effects(self):
        _, cases = runner.split_tests(runner.split_sentences(SOURCE, "demo.eng"))
        for extra in ('use "lib.eng".', 'the app keeps rows in the database "/tmp/shared.db".',
                      'show a heading "{secret}".', 'expect the screen to match snapshot "a".',
                      'tap "Save" with "field" as "value".', 'show a heading "X". say "x".'):
            self.assertFalse(runner.literal_pair(extra + "\n" + SOURCE, cases, (), None))
        self.assertFalse(runner.literal_pair(SOURCE, cases, ("fixture",), None))
        self.assertFalse(runner.literal_pair(SOURCE, cases, (), "home"))
        os.environ["PLAIN_LITERAL_SCREEN_WORKERS"] = "3"
        self.assertFalse(runner.literal_pair(SOURCE, cases, (), None))


@patch.dict(os.environ, PLAIN_LITERAL_SCREEN_WORKERS="2")
class NavigationPair(unittest.TestCase):
    def test_literal_loopback_navigation_overlaps(self):
        source = (Path(__file__).parent / "fixtures/nav-pair.eng").read_text()
        rendezvous = threading.Barrier(2, timeout=8)
        perform = runner.perform

        def overlap(visitor, *args):
            rendezvous.wait()
            return perform(visitor, *args)

        with patch.object(runner, "perform", overlap), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.run_tests(source, "nav.eng", engc.compile_source), 1)
        self.assertLess(output.getvalue().index("PASS First"), output.getvalue().index("FAIL Second"))

    def test_external_effect_or_input_falls_back(self):
        source = (Path(__file__).parent / "fixtures/nav-pair.eng").read_text()
        _, cases = runner.split_tests(runner.split_sentences(source, "nav.eng"))
        self.assertTrue(runner.literal_pair(source, cases, (), None))
        for extra in ('write "content" to "/tmp/shared.txt".',
                      'go to the "https://example.com" screen.',
                      'show a file box "Upload".',
                      'tap "Next" with "input" as "secret".'):
            altered = source.replace('  go to the "Other" screen.', '  ' + extra + '\n  go to the "Other" screen.')
            self.assertFalse(runner.literal_pair(altered, cases, (), None))


if __name__ == "__main__":
    unittest.main()
