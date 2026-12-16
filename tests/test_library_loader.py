"""Dynamic loader ownership on a missing required symbol."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux and cc")
class LibraryLoader(unittest.TestCase):
    def test_partial_symbol_load_drops_library(self):
        fixture = Path(__file__).with_name("library_loader.c")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, library = root / "value.c", root / "value.so"
            source.write_text("int plain_test_value(void) { return 17; }\n", encoding="ascii")
            subprocess.run(["cc", "-shared", "-fPIC", source, "-o", library], check=True, timeout=60)
            exe = root / "loader"
            subprocess.run(["cc", "-O2", fixture, "-ldl", "-o", exe], check=True, timeout=60)
            subprocess.run([exe, library], check=True, timeout=5, cwd=root)
