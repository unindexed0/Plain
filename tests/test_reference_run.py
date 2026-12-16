"""Ordinary reference CLI execution must not select a preview runner."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ReferenceRun(unittest.TestCase):
    def test_run_prints_using_the_reference_interpreter(self):
        cli = Path(__file__).resolve().parents[1] / "engc.py"
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "ordinary.eng"
            source.write_text('say "ordinary run".\n', encoding="utf-8")
            result = subprocess.run([sys.executable, str(cli), "run", str(source)],
                                    capture_output=True, check=True, timeout=15)
        self.assertEqual(result.stdout, b"ordinary run\n")
        self.assertEqual(result.stderr, b"")
