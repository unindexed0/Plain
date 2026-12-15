"""Four actual loopback popup app children, not a comparison of serial reports."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

import engc
from plainc import app_tests as runner

FIXTURE = Path(__file__).parent / "fixtures/popup-pair.eng"
SOURCE = FIXTURE.read_text()
REPORT = ('PASS First\nFAIL Second\n  line 16: Expected popup "Missing", got "Marked".\n'
          'PASS Third\nPASS Fourth\n4 tests, 3 passed, 1 failed.\n')


class PopupWorkers(unittest.TestCase):
    def test_actual_four_ready_ports_and_ordered_intentional_failure(self):
        report = []
        for width in ("1", "4"):
            barrier = threading.Barrier(4, timeout=10)
            ports, workdirs = set(), set()
            lock = threading.Lock()
            perform, seeded = runner.perform, runner.seeded

            @contextmanager
            def note_directory(*args):
                with seeded(*args) as directory:
                    with lock:
                        workdirs.add(directory)
                    yield directory

            def overlap(visitor, *args):
                with lock:
                    ports.add(visitor.port)
                if width == "4":
                    barrier.wait()
                return perform(visitor, *args)

            output = StringIO()
            with patch.dict(os.environ, PLAIN_LITERAL_SCREEN_WORKERS=width), \
                 patch.object(runner, "perform", overlap), patch.object(runner, "seeded", note_directory), \
                 redirect_stdout(output):
                self.assertEqual(runner.run_tests(SOURCE, str(FIXTURE), engc.compile_source), 1)
            self.assertEqual(len(workdirs), 4)
            self.assertFalse(any(os.path.exists(directory) for directory in workdirs))
            if width == "4":
                self.assertEqual(len(ports), 4)
            report.append(output.getvalue())
        self.assertEqual(report, [REPORT, REPORT])

    def test_plan_refuses_fixtures_db_env_and_nonliteral_popup(self):
        _, cases = runner.split_tests(runner.split_sentences(SOURCE, str(FIXTURE)))
        self.assertEqual(cases[0].steps[1].kind, "popup")
        self.assertTrue(runner.literal_pair(SOURCE, cases, (), None, setting="4"))
        self.assertFalse(runner.literal_pair(SOURCE, cases, (("state.txt", "seed"),), None, setting="4"))
        self.assertFalse(runner.literal_pair(SOURCE, cases, (), "snapshot", setting="4"))
        for tail in ('the app keeps orders in the database "case.db".',
                     'set label to the setting "PLAIN_FAKE_ONLY".',
                     'show a popup label.', 'show a popup "{computed}".'):
            with self.subTest(tail=tail):
                self.assertFalse(runner.literal_pair(SOURCE + tail + "\n", cases, (), None, setting="4"))
