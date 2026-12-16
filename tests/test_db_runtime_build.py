"""Compile both database translation-unit modes in ordinary test discovery."""

from pathlib import Path
import shutil
import subprocess
import sys
import unittest


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"),
                     "needs Linux and a C compiler")
class DatabaseRuntimeBuild(unittest.TestCase):
    def test_stock_and_mixed_fixture_translation_units(self):
        source = Path(__file__).resolve().parents[1] / "runtime" / "db.c"
        for defines in ((), ("-DPL_INTERNAL_MIXED_FIXTURES",)):
            with self.subTest(defines=defines):
                subprocess.run(["cc", "-fsyntax-only", *defines, str(source)],
                               check=True, timeout=20)
