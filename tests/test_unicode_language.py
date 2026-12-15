"""Unicode operations opt in explicitly; ordinary text still counts code points."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))


class UnicodeLanguage(unittest.TestCase):
    def cli(self, source, command="run", status=0):
        tools = [[sys.executable, "-B", str(ROOT / "engc.py")]]
        if RUST.is_file():
            tools.append([str(RUST)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "unicode.eng"
            path.write_text(source, encoding="utf-8")
            results = []
            for tool in tools:
                p = subprocess.run([*tool, command, str(path)], capture_output=True, text=True, timeout=120,
                                   env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                self.assertEqual(p.returncode, status, (tool, p.stderr))
                results.append((p.stdout, p.stderr))
            self.assertEqual(results[0], results[-1])
            return results[0][int(bool(status))]

    def test_operations(self):
        source = ('set family to "👨‍👩‍👧‍👦".\n'
                  'say unicode nfc of "e\u0301".\n'
                  'say unicode lowercase of "ΟΣ".\n'
                  'say unicode uppercase of "άλφα".\n'
                  'say unicode grapheme count of family.\n'
                  'say the length of family.\n'
                  'say unicode grapheme count of "".\n'
                  'say unicode grapheme count of "e\u0301" plus 3.\n')
        self.assertEqual(self.cli(source), "é\nος\nΆΛΦΑ\n1\n7\n0\n4\n")
        self.cli(source, "core")
        self.cli(source, "explain")
        ir = self.cli(source, "ir")
        for op in ("nfc", "lower", "upper"):
            self.assertIn(f"call ptr @pl_unicode_{op}(ptr ", ir)
        self.assertIn("call i64 @pl_unicode_grapheme_count(ptr ", ir)

    def test_legacy_names(self):
        self.assertEqual(self.cli('set unicode to 42. say unicode.'), "42\n")
        source = ('to find the unicode nfc of a sample, give back "legacy".\n'
                  'say unicode nfc of "e\u0301".')
        self.assertEqual(self.cli(source), "legacy\n")

    def test_text_required(self):
        for op in ("nfc", "lowercase", "uppercase", "grapheme count"):
            error = self.cli(f"say unicode {op} of 42.", "check", 1)
            self.assertIn(f'"unicode {op} of 42" needs text', error)
