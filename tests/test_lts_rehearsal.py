"""Check the fictional maintenance boundary using the rehearsal's public command."""
from pathlib import Path
import subprocess
import sys
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/lts_rehearsal.py"


class MaintenanceWindow(unittest.TestCase):
    def test_ineligible_candidates_fail_before_archive_access(self):
        for branch, tag, day, phrase in (
            ("rehearsal/lts-1.4", "v1.4.3", "2039-12-31", "outside"),
            ("rehearsal/lts-1.4", "v1.4.3", "2041-01-01", "outside"),
            ("rehearsal/preview", "v1.4.3", "2040-06-01", "preview is not"),
            ("rehearsal/lts-1.4", "v1.5.0", "2040-06-01", "only the next patch"),
            ("rehearsal/lts-1.4", "v1.4.4", "2040-06-01", "only the next patch"),
            ("unknown", "v1.4.3", "2040-06-01", "unknown or ambiguous"),
        ):
            with self.subTest(branch=branch, tag=tag, day=day):
                p = subprocess.run([sys.executable, str(TOOL), "--branch", branch, "--tag", tag,
                                    "--as-of", day, "--target", "x86_64-linux",
                                    "--archive", "intentionally-missing.tar.gz"],
                                   capture_output=True, text=True, timeout=10)
                self.assertEqual((p.returncode, p.stdout), (1, ""))
                self.assertIn(phrase, p.stderr)
