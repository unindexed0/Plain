import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs" / "target" / "release" /
                            ("plain.exe" if os.name == "nt" else "plain"))).resolve()
SOURCE = '''read the file "state.txt" into original.
write "changed" to the file "state.txt".
test "first": expect original to be "wrong".
test "second": expect original to be "fresh".
test "third": expect original to be "fresh".
test "fourth": expect original to be "fresh".
'''


class FileFixtures(unittest.TestCase):
    def check_cli(self, command, *, native=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "suite.eng"
            source.write_text(SOURCE, encoding="utf-8")
            scratch = root / "scratch"
            scratch.mkdir()
            sentinel = root / "state.txt"
            sentinel.write_bytes(b"untouched")

            def run(*args, workers="1"):
                return subprocess.run([*command, "test", str(source), "--fixtures", *args],
                                      env=dict(os.environ, PLAIN_TEST_WORKERS=workers, TMPDIR=str(scratch), TEMP=str(scratch), TMP=str(scratch)),
                                      cwd=root, capture_output=True, text=True, timeout=60)

            def assert_clean():
                for entry in scratch.iterdir():
                    # Native compilation caches runtime objects separately from test directories.
                    self.assertTrue(native and entry.is_dir() and
                                    re.fullmatch(r"plain-runtime-rs-[0-9a-f]{16}", entry.name),
                                    f"Unexpected leftover: {entry}")
                self.assertEqual(list(scratch.rglob("state.txt")), [])

            valid = '[["state.txt","fresh"]]'
            result = run(valid)
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("FAIL first", result.stdout)
            self.assertIn("PASS second", result.stdout)
            assert_clean()
            parallel = run(valid, workers="4")
            self.assertEqual((parallel.returncode, parallel.stdout, parallel.stderr),
                             (result.returncode, result.stdout, result.stderr))
            assert_clean()
            source.write_text(SOURCE.replace("wrong", "fresh"), encoding="utf-8")
            result = run(valid)
            self.assertEqual(result.returncode, 0, result)
            self.assertIn("PASS first", result.stdout)
            assert_clean()
            self.assertEqual(sentinel.read_bytes(), b"untouched")

            # Exercise the separate loopback app runner: the first case must
            # see its actual mutation before deliberately failing. The next
            # app process must get a fresh seed, not just a new visitor.
            source.write_text('''on the "Home" screen
  show a button "Change".
  say the contents of the file "state.txt".
that's all.
when someone taps "Change"
  write "mutated value" to the file "state.txt".
that's all.
test "mutating app case"
  tap "Change".
  expect the screen to show "mutated value".
  expect the screen to show "intentional mismatch".
that's all.
test "fresh app case"
  expect the screen to show "fresh".
that's all.
''', encoding="utf-8")
            app = run(valid)
            self.assertEqual(app.returncode, 1, app)
            self.assertIn("FAIL mutating app case", app.stdout)
            self.assertIn("intentional mismatch", app.stdout)
            self.assertIn("PASS fresh app case", app.stdout)
            assert_clean()
            self.assertEqual(sentinel.read_bytes(), b"untouched")

            for args in [(), ("{",), ("{}",), ('[["a.txt",2]]',), ('[["../a.txt",""]]',),
                         ('[["a.exe",""]]',), ('[["a.txt",""],["A.txt",""]]',),
                         (json.dumps([["a.txt", "a"*4097]]),), (valid, "--fixtures", valid)]:
                result = run(*args)
                self.assertEqual(result.returncode, 1, result)
                self.assertIn("Expected --fixtures", result.stderr)
                self.assertNotIn("PASS", result.stdout)

    def test_reference(self):
        self.check_cli([sys.executable, str(ROOT / "engc.py")])

    @unittest.skipUnless(NATIVE.is_file(), "build the release compiler first")
    def test_native(self):
        self.check_cli([str(NATIVE)], native=True)
