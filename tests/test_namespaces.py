"""Command namespace acceptance. Set PLAIN_BIN to include the Rust CLI."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engc  # noqa: E402


NORTH = 'to (north) greet someone, say "North" and then someone.\n'
SOUTH = 'to (south) greet someone, say "South" and then someone.\n'


class Namespaces(unittest.TestCase):
    def native(self, src, fails=False):
        if not os.environ.get("PLAIN_BIN"):
            return
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "names.eng"
            path.write_text(src, encoding="utf-8")
            result = subprocess.run([os.environ["PLAIN_BIN"], "check" if fails else "run", str(path)],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode != 0, fails, result.stderr)
            return result.stdout + result.stderr if fails else result.stdout

    def output(self, src, expected):
        out = io.StringIO()
        engc.run(engc.compile_source(src), out=out)
        self.assertEqual(out.getvalue(), expected)
        native = self.native(src)
        if native is not None:
            self.assertEqual(native, expected)

    def test_qualified(self):
        self.output(NORTH + SOUTH + '(south) greet "Ana".\n(north) greet "Bo".', "South Ana\nNorth Bo\n")

    def test_single_and_ordinary(self):
        self.output(NORTH + 'greet "Ana".', "North Ana\n")
        self.output(NORTH.replace("(north) ", "") + 'greet "Ana".', "North Ana\n")

    def test_ambiguity(self):
        for defs in (NORTH + SOUTH, SOUTH + NORTH):
            src = defs + 'greet "Ana".'
            with self.assertRaises(engc.AmbiguityError) as err:
                engc.compile_source(src)
            message = str(err.exception)
            self.assertEqual(err.exception.line, 3)
            self.assertLess(message.index("north"), message.index("south"))
            self.assertEqual(message.count("greet someone"), 2)
            native = self.native(src, True)
            if native is not None:
                self.assertIn(message, native)

    def test_no_fallback(self):
        for qualifier in ("west", "south"):
            src = NORTH + SOUTH.replace("greet", "welcome") + f'({qualifier}) greet "Ana".'
            with self.assertRaises(engc.EngError):
                engc.compile_source(src)
            self.native(src, True)
