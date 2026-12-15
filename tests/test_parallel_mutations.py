"""Observe live screenless children and distinct authored fixture writes."""
from contextlib import contextmanager, redirect_stdout
import io
import tempfile
import os
from pathlib import Path
import subprocess
import threading
import unittest
from unittest.mock import patch

import engc
from plainc import unit_tests

SOURCE = '''to find the stamp of a number
  read the file "state.txt" into original.
  write (the number) to the file "state.txt".
  give back original.
that's all.
test "First": expect the stamp of 1 to be "wrong".
test "Second": expect the stamp of 2 to be "fresh".
test "Third": expect the stamp of 3 to be "fresh".
test "Fourth": expect the stamp of 4 to be "fresh".
'''


class ParallelMutations(unittest.TestCase):
    def test_distinct_case_writes_survive_until_cleanup(self):
        reports = []
        for width in (1, 4):
            ready = threading.Barrier(width, timeout=12)
            done = threading.Barrier(width, timeout=20)
            directories = {}
            lock = threading.Lock()
            current = threading.local()
            seeded = unit_tests.seeded
            communicate = subprocess.Popen.communicate

            def synchronize(child, *args, **kwargs):
                if kwargs.get("input") or (args and args[0]):
                    self.assertIsNone(child.poll())
                    ready.wait()
                    # Lose Third before stdin is sent; its seed must remain untouched.
                    if current.line == 8:
                        child.kill()
                return communicate(child, *args, **kwargs)

            @contextmanager
            def observe(prefix, fixtures, path, line):
                with seeded(prefix, fixtures, path, line) as folder:
                    with lock:
                        directories[line] = Path(folder)
                    current.line = line
                    yield folder
                    done.wait()
                    expected = ("1\n", "2\n", "fresh", "4\n")[line - 6]
                    self.assertEqual((Path(folder) / "state.txt").read_text(encoding="utf-8"), expected)

            output = io.StringIO()
            with patch.dict(os.environ, PLAIN_TEST_WORKERS=str(width)), \
                 patch.object(subprocess.Popen, "communicate", synchronize), \
                 patch.object(unit_tests, "seeded", observe), redirect_stdout(output):
                with tempfile.TemporaryDirectory() as root:
                    source = Path(root) / "suite.eng"
                    source.write_text(SOURCE, encoding="utf-8")
                    self.assertEqual(engc.main(["test", str(source), "--fixtures",
                                                '[["state.txt","fresh"]]']), 1)
            self.assertEqual(len(set(directories.values())), 4)
            self.assertFalse(any(folder.exists() for folder in directories.values()))
            reports.append(output.getvalue())
        self.assertEqual(reports[0], reports[1])
        self.assertIn("FAIL First", reports[0])
        self.assertIn("PASS Second\nFAIL Third\n  line 8: The test did not return both values.\nPASS Fourth\n4 tests, 2 passed, 2 failed.", reports[0])
