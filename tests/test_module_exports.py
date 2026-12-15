"""Local modules; set PLAIN_BIN for Rust CLI checks and native execution."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import engc  # noqa: E402

LIB = (ROOT / "examples/module_exports/math.eng").read_text(encoding="utf-8")
SELECT = 'use "math.eng" only score as points.\n'


class ModuleExports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write("math.eng", LIB)

    def write(self, name, src):
        path = self.root / name
        path.write_text(src, encoding="utf-8")
        return str(path)

    def check_case(self, src, output=None, line=None):
        main = self.write("main.eng", src)
        if output is None:
            with self.assertRaises(engc.EngError) as caught:
                engc.compile_file(main)
            if line:
                self.assertEqual(caught.exception.line, line)
            message = str(caught.exception)
        else:
            out = io.StringIO()
            engc.run(engc.compile_file(main), out=out)
            self.assertEqual(out.getvalue(), output)
        if os.environ.get("PLAIN_BIN"):
            command = "check" if output is None else "run"
            result = subprocess.run([os.environ["PLAIN_BIN"], command, main],
                                    capture_output=True, text=True, timeout=60)
            if output is None:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stdout + result.stderr)
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, output)

    def test_alias_and_private(self):
        self.check_case(SELECT + 'say points of 41.', "42\n")
        self.check_case(SELECT + 'say bonus of 41.', line=2)
        self.check_case(SELECT + 'say score of 41.', line=2)
        self.check_case('use "math.eng" only bonus as points.', line=1)
        self.check_case('use "math.eng".\nsay bonus of 41.', line=2)

    def test_selection(self):
        self.write("math.eng", LIB + 'use export extra.\nto find extra of a number, give back the number.\n')
        self.check_case('use "math.eng" only score.\nsay score of 2.', "3\n")
        self.check_case(SELECT + 'say extra of 2.', line=2)
        self.check_case('use "math.eng".\nsay extra of 2.', "2\n")

    def test_two_importers_and_no_leak(self):
        self.write("other.eng", 'use "./math.eng" only score as tally.\nsay tally of 6.\n')
        self.check_case('use "other.eng".\n' + SELECT + 'say points of 4.', "7\n5\n")
        self.check_case('use "other.eng".\nsay tally of 6.', line=2)

    def test_duplicate_edge_and_collision(self):
        self.check_case(SELECT + SELECT + 'say points of 8.', "9\n")
        self.write("other.eng", LIB)
        self.check_case(SELECT + 'use "other.eng" only score as points.', line=2)

    def test_legacy_cycle(self):
        self.write("old.eng", 'use "main.eng".\nsay "Once".\nto find cost of a number, give back the number.\n')
        self.check_case('use "old.eng".\nuse "./old.eng".\nsay cost of 7.', "Once\n7\n")

    def test_unsupported_or_missing(self):
        self.check_case('use "math.eng" only missing.', line=1)
        self.check_case('use export missing.', line=1)
        self.check_case('use export greet.\nto greet someone, say someone.', line=2)

    def test_offline_package_lock(self):
        from plainc.packages import cached, sha256, write_lock
        url = "https://example.com/lib/units.eng"
        data = b'to find inches of a number, give back the number times 12.\n'
        path = Path(cached(str(self.root), url))
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        write_lock(str(self.root), {url: sha256(data)}, {"units": {"version": "1.0", "url": url}})
        lock = self.root / "plain.lock"
        before = lock.read_bytes()
        src = SELECT + 'use the package "units" version "1".\nsay inches of 2.\nsay points of 3.'
        self.check_case(src, "24\n4\n")
        path.write_bytes(data + b'\n')
        self.check_case(src, line=2)
        self.assertEqual(before, lock.read_bytes())
