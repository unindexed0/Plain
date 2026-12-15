"""End-to-end named snapshots through the Plain test runner."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/screen_snapshot"
NATIVE = ROOT / "compiler-rs/target/release/plain"


class ScreenSnapshots(unittest.TestCase):
    def check_cli(self, command):
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder)
            shutil.copytree(EXAMPLE, app, dirs_exist_ok=True)
            source = app / "app.eng"
            original = source.read_text(encoding="utf-8")
            home, other = app / "home.snapshot.txt", app / "other.snapshot.txt"

            def run(*flags):
                return subprocess.run([*command, "test", "app.eng", *flags], cwd=app,
                                      capture_output=True, text=True, timeout=75)

            first = run()
            self.assertEqual(first.returncode, 0, first)
            source.write_text(original.replace('"Fresh"', '"Changed"'), encoding="utf-8")
            mismatch = run()
            self.assertEqual(mismatch.returncode, 1, mismatch)
            self.assertIn('Snapshot home differs.\n- "Fresh\\n"\n+ "Changed\\n"', mismatch.stdout)
            self.assertEqual(home.read_bytes(), b"Fresh\n")
            self.assertEqual(other.read_bytes(), b"Unrelated\n")

            source.write_text(original.replace('"Fresh"', '"Changed"').replace('"Unrelated"', '"Wrong"'),
                              encoding="utf-8")
            refused = run("--update-snapshot", "home")
            self.assertEqual(refused.returncode, 1, refused)
            self.assertIn("Snapshot other differs.", refused.stdout)
            self.assertEqual(home.read_bytes(), b"Fresh\n")

            source.write_text(original.replace('"Fresh"', '"Changed"'), encoding="utf-8")
            changed = run("--update-snapshot", "home")
            self.assertEqual(changed.returncode, 0, changed)
            self.assertEqual(home.read_bytes(), b"Changed\n")
            self.assertEqual(other.read_bytes(), b"Unrelated\n")
            self.assertEqual(run().returncode, 0)
            self.assertEqual(run("--update-snapshot", "../outside").returncode, 1)
            if os.name != "nt":
                home.unlink()
                home.symlink_to(other)
                blocked = run("--update-snapshot", "home")
                self.assertEqual(blocked.returncode, 1, blocked)
                self.assertIn("must be a regular file", blocked.stderr)
                self.assertEqual(other.read_bytes(), b"Unrelated\n")

    def check_html_cli(self, command):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(EXAMPLE / "html", root, dirs_exist_ok=True)
            home, other = root / "home.snapshot.html", root / "other.snapshot.txt"
            before = home.read_text(encoding="utf-8")
            other_bytes = other.read_bytes()

            def run(*flags):
                return subprocess.run([*command, "test", "app.eng", *flags], cwd=root,
                                      capture_output=True, text=True, timeout=75)

            self.assertIn('name="_csrf" value="[csrf]"', before)
            for _ in range(2):
                result = run()
                self.assertEqual(result.returncode, 0, result)
            source = root / "app.eng"
            source.write_text(source.read_text(encoding="utf-8").replace('"Fresh"', '"Changed"'), encoding="utf-8")
            after = before.replace("<h1>Fresh</h1>", "<h1>Changed</h1>")
            result = run()
            self.assertEqual(result.returncode, 1, result)
            self.assertIn(f"Snapshot home differs.\n- {json.dumps(before)}\n+ {json.dumps(after)}", result.stdout)
            self.assertEqual(home.read_text(encoding="utf-8"), before)
            result = run("--update-snapshot", "home")
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual(home.read_text(encoding="utf-8"), after)
            self.assertEqual(other.read_bytes(), other_bytes)

    def check_json_cli(self, command):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(EXAMPLE / "json", root, dirs_exist_ok=True)
            items, home = root / "items.snapshot.json", root / "home.snapshot.txt"
            source = root / "app.eng"
            original = source.read_text(encoding="utf-8")
            before = items.read_bytes()

            def run(*flags):
                return subprocess.run([*command, "test", "app.eng", *flags], cwd=root,
                                      capture_output=True, text=True, timeout=75)

            reordered = b'{ "z": [2,1], "a": { "label": "local" } }\n'
            items.write_bytes(reordered)
            result = run()
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual(items.read_bytes(), reordered)

            changed = original.replace("[2,1]", "[1,2]")
            source.write_text(changed, encoding="utf-8")
            result = run()
            self.assertEqual(result.returncode, 1, result)
            after = before.replace(b"[2,1]", b"[1,2]")
            self.assertIn(f"Snapshot items differs.\n- {json.dumps(before.decode())}"
                          f"\n+ {json.dumps(after.decode())}", result.stdout)
            self.assertEqual(items.read_bytes(), reordered)

            source.write_text(changed.replace('"Local items"', '"Wrong title"'), encoding="utf-8")
            result = run("--update-snapshot", "items")
            self.assertIn("Snapshot home differs.", result.stdout)
            self.assertEqual(result.returncode, 1, result)
            self.assertEqual(items.read_bytes(), reordered)

            source.write_text(changed.replace('[1,2]', '[1,]'), encoding="utf-8")
            result = run("--update-snapshot", "items")
            self.assertIn("Snapshot items requires valid JSON.", result.stdout)
            self.assertEqual(result.returncode, 1, result)
            self.assertEqual(items.read_bytes(), reordered)

            source.write_text(changed.replace('JSON at "/items"', 'JSON at "//outside.invalid/items"'),
                              encoding="utf-8")
            result = run("--update-snapshot", "items")
            self.assertIn("outside the test site", result.stdout)
            self.assertEqual(result.returncode, 1, result)
            self.assertEqual(items.read_bytes(), reordered)

            source.write_text(changed, encoding="utf-8")
            result = run("--update-snapshot", "items")
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual(items.read_bytes(), after)
            self.assertEqual(home.read_bytes(), b"Local items\n")

    def check_input_guards(self, command):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(EXAMPLE / "json", root, dirs_exist_ok=True)
            source = root / "app.eng"
            original = source.read_text(encoding="utf-8")
            items = root / "items.snapshot.json"
            home = root / "home.snapshot.txt"
            expected = items.read_bytes()

            def run(*flags):
                return subprocess.run([*command, "test", "app.eng", *flags], cwd=root,
                                      capture_output=True, text=True, timeout=75)

            for alias in ("items", "ITEMS"):
                source.write_text(original.replace('snapshot "home"', f'snapshot "{alias}"'), encoding="utf-8")
                for flags in ((), ("--update-snapshot", "items")):
                    result = run(*flags)
                    self.assertEqual(result.returncode, 1, result)
                    self.assertIn("unique within a test file", result.stderr)
                    self.assertEqual(items.read_bytes(), expected)

            for name in ("a" * 61, "con", "LPT2", "../outside", "bad name"):
                source.write_text(original.replace('snapshot "items"', f'snapshot "{name}"'), encoding="utf-8")
                result = run()
                self.assertEqual(result.returncode, 1, result)
                self.assertIn("Use a simple snapshot name", result.stderr)

            source.write_text(original, encoding="utf-8")
            for invalid, diagnostic in [
                (b'{"z": [}', "requires valid JSON"),
                (b"\xff", "must be UTF-8"),
                (b" " * 1048577, "larger than 1 MiB"),
            ]:
                items.write_bytes(invalid)
                result = run()
                self.assertEqual(result.returncode, 1, result)
                self.assertIn(diagnostic, result.stdout)
                self.assertEqual(items.read_bytes(), invalid)
            items.write_bytes(expected)

            if os.name != "nt":
                items.unlink()
                items.symlink_to(home)
                for flags in ((), ("--update-snapshot", "items")):
                    result = run(*flags)
                    self.assertEqual(result.returncode, 1, result)
                    self.assertIn("must be a regular file", result.stdout + result.stderr)
                    self.assertTrue(items.is_symlink())
                self.assertEqual(home.read_bytes(), b"Local items\n")
                items.unlink()
                items.write_bytes(expected)

            items.unlink()
            items.mkdir()
            for flags in ((), ("--update-snapshot", "items")):
                result = run(*flags)
                self.assertEqual(result.returncode, 1, result)
                self.assertIn("must be a regular file", result.stdout + result.stderr)
                self.assertTrue(items.is_dir())
            items.rmdir()
            items.write_bytes(expected)

            redirect = "\n".join('  go to "//outside.invalid/items".' if line.lstrip().startswith("reply ") else line
                                 for line in original.splitlines()) + "\n"
            source.write_text(redirect, encoding="utf-8")
            result = run("--update-snapshot", "items")
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("outside the test site", result.stdout)
            self.assertEqual(items.read_bytes(), expected)

    def check_json_number_unicode(self, command):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(EXAMPLE / "json", root, dirs_exist_ok=True)
            source = root / "app.eng"
            items = root / "items.snapshot.json"
            original = source.read_text(encoding="utf-8")

            def reply(json_text):
                quoted = json_text.replace("\\", "\\\\")
                replacement = f"  reply '{quoted}'."
                return "\n".join(replacement if line.lstrip().startswith("reply ") else line
                                 for line in original.splitlines()) + "\n"

            def run(*flags):
                return subprocess.run([*command, "test", "app.eng", *flags], cwd=root,
                                      capture_output=True, encoding="utf-8", timeout=75)

            wire = r'{"whole":1.0,"tiny":1e-07,"large":18446744073709551617,"emoji":"\ud83d\ude03","zero":-0.0}'
            expected = '{"emoji":"😃","large":1.8446744073709551617e19,"tiny":1e-7,"whole":1,"zero":0}\n'
            source.write_text(reply(wire), encoding="utf-8")
            result = run("--update-snapshot", "items")
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual(items.read_bytes(), expected.encode())

            equivalent = wire.replace("1.0", "10e-1").replace("1e-07", "0.00000010").replace("-0.0", "0e2")
            source.write_text(reply(equivalent), encoding="utf-8")
            result = run()
            self.assertEqual(result.returncode, 0, result)
            source.write_text(reply(wire.replace("18446744073709551617", "18446744073709551616")), encoding="utf-8")
            result = run()
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("1.8446744073709551617e19", result.stdout)
            self.assertIn("1.8446744073709551616e19", result.stdout)
            self.assertEqual(items.read_bytes(), expected.encode())

            edge = '{"positive":10e999998,"negative":0.1e-999998}'
            source.write_text(reply(edge), encoding="utf-8")
            result = run("--update-snapshot", "items")
            self.assertEqual(result.returncode, 0, result)
            expected = '{"negative":1e-999999,"positive":1e999999}\n'
            self.assertEqual(items.read_bytes(), expected.encode())
            result = run()
            self.assertEqual(result.returncode, 0, result)
            result = run("--update-snapshot", "items")
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual(items.read_bytes(), expected.encode())

            for bad in [
                r'{"x":"\ud800"}', '{"x":NaN}', '{"x":1e1000000}',
                '{"x":10e999999}', '{"x":0.1e-999999}',
                r'{"x":"\ud800","x":"good"}', r'{"outer":{"x":1,"\u0078":2}}',
            ]:
                source.write_text(reply(bad), encoding="utf-8")
                result = run("--update-snapshot", "items")
                self.assertEqual(result.returncode, 1, result)
                self.assertIn("Snapshot items requires valid JSON.", result.stdout)
                self.assertEqual(items.read_bytes(), expected.encode())

    def test_reference(self):
        command = [sys.executable, str(ROOT / "engc.py")]
        self.check_cli(command)
        self.check_html_cli(command)
        self.check_json_cli(command)
        self.check_input_guards(command)
        self.check_json_number_unicode(command)

    @unittest.skipUnless(os.getenv("PLAIN_TEST_BINARY") or NATIVE.is_file(), "build the release compiler first")
    def test_native(self):
        command = [str(Path(os.getenv("PLAIN_TEST_BINARY", NATIVE)).resolve())]
        self.check_cli(command)
        self.check_html_cli(command)
        self.check_json_cli(command)
        self.check_input_guards(command)
        self.check_json_number_unicode(command)
