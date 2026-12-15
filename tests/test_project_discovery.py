import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from plainc.test_discovery import project_sources


ROOT = Path(__file__).resolve().parents[1]


def cli_commands():
    commands = [[sys.executable, str(ROOT / "engc.py")]]
    native = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()
    if native.is_file():
        commands.append([str(native)])
    return commands


class ProjectDiscovery(unittest.TestCase):
    def test_nested_sources_exclude_caches_dependencies_and_aliases(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            expected = ["a/one.eng", "app.eng", "z/deep/two.eng"]
            for name in [
                *reversed(expected), ".git/no.eng", "a/.cache/no.eng",
                "z/target/no.eng", "a/plain-packages/host/no.eng",
                "node_modules/no.eng", "z/__pycache__/no.eng", "notes.txt",
            ]:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            try:
                (root / "alias.eng").symlink_to(root / "app.eng")
                (root / "loop").symlink_to(root, target_is_directory=True)
            except (NotImplementedError, OSError):
                pass
            self.assertEqual(
                [file.relative_to(root).as_posix() for file in project_sources(root)],
                expected,
            )

    def test_missing_project_does_not_report_empty_success(self):
        with TemporaryDirectory() as temp, self.assertRaises(FileNotFoundError):
            project_sources(Path(temp) / "missing")


class ProjectRun(unittest.TestCase):
    def test_all_files_once_even_when_a_module_fails(self):
        commands = cli_commands()
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for name, source in {
                "a/one.eng": 'test "One": expect 1 to be 1.\n',
                "z/deep/two.eng": 'test "Two": expect 2 to be 2.\n',
                "app.eng": 'on the "Home" screen\n  say "Ready".\nthat\'s all.\ntest "App": expect the screen to show "Ready".\n',
                "plain-packages/ignored.eng": 'test "Ignored": expect 1 to be 0.\n',
                ".cache/ignored.eng": 'test "Ignored": expect 1 to be 0.\n',
                "no_tests.eng": 'say "Not a test".\n',
            }.items():
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(source, encoding="utf-8")
            for command in commands:
                fixture_args = subprocess.run(
                    [*command, "test", ".", "--fixtures", "[]"], cwd=root,
                    capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(fixture_args.returncode, 1)
                self.assertIn("Use --fixtures with one file", fixture_args.stderr)
                self.assertNotIn("PASS", fixture_args.stdout)
                for bad in (False, True):
                    with self.subTest(command=command, bad=bad):
                        (root / "a/one.eng").write_text(
                            f'test "One": expect 1 to be {0 if bad else 1}.\n', encoding="utf-8")
                        proc = subprocess.run(
                            [*command, "test", *(["."] if bad else [])], cwd=root,
                            capture_output=True, text=True, timeout=40,
                        )
                        out = proc.stdout + proc.stderr
                        self.assertEqual(proc.returncode, int(bad), out)
                        for line in ("FAIL One" if bad else "PASS One", "PASS Two", "PASS App"):
                            self.assertEqual(out.count(line), 1, out)
                        self.assertNotIn("Ignored", out)
                        self.assertNotIn("no_tests.eng", out)
                        self.assertIn(f"3 test files, {3 - int(bad)} passed, {int(bad)} failed.", out)

            # A pre-test parsing failure is different from a failed assertion:
            # the bad file must still count and later modules must still run.
            (root / "a/one.eng").write_text(
                'test "Unterminated description: expect 1 to be 1.\n',
                encoding="utf-8",
            )
            for command in commands:
                with self.subTest(command=command, bad="unterminated"):
                    proc = subprocess.run([*command, "test", "."], cwd=root,
                                          capture_output=True, text=True, timeout=40)
                    out = proc.stdout + proc.stderr
                    self.assertEqual(proc.returncode, 1, out)
                    self.assertIn("one.eng, line 1:", proc.stderr)
                    self.assertIn("A quote is opened but never closed.", proc.stderr)
                    self.assertEqual(out.count("Testing a/one.eng"), 1, out)
                    self.assertEqual(out.count("PASS App"), 1, out)
                    self.assertEqual(out.count("PASS Two"), 1, out)
                    self.assertIn("3 test files, 2 passed, 1 failed.", out)

    def test_named_update_requires_explicit_file(self):
        commands = cli_commands()
        with TemporaryDirectory() as temp:
            root = Path(temp)
            original = b"Unchanged\n"
            (root / "sample.snapshot.txt").write_bytes(original)
            (root / "demo.eng").write_text(
                'on the "Home" screen\n  show a heading "New".\nthat\'s all.\n'
                'test "Demo": expect the screen to match snapshot "sample".\n', encoding="utf-8",
            )
            for command in commands:
                with self.subTest(command=command):
                    result = subprocess.run([*command, "test", ".", "--update-snapshot", "sample"],
                                            cwd=root, capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 1, result)
                    self.assertIn("Use --update-snapshot with one file", result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual((root / "sample.snapshot.txt").read_bytes(), original)

    def test_explicit_project_path_resolves_transitive_imports_from_importers(self):
        with TemporaryDirectory() as temp:
            outside = Path(temp)
            project = outside / "isolated project"
            for relative, source in {
                "project tests/deep/rates.eng": 'use "../services/quotes.eng" only quote.\n'
                                                'test "Nested quotes": expect quote of 6 to be 42.\n',
                "project tests/services/quotes.eng": 'use "./data/values.eng" only rate.\nuse export quote.\n'
                                                     'to find quote of a value, give back rate of the value.\n',
                "project tests/services/data/values.eng": 'use export rate.\n'
                                                          'to find rate of a value, give back the value times 7.\n',
                "data/values.eng": 'use export rate.\nto find rate of a value, give back -1.\n',
                "outside.eng": 'test "Outside": expect 1 to be 0.\n',
            }.items():
                path = (outside if relative == "outside.eng" else project) / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source, encoding="utf-8")

            for command in cli_commands():
                with self.subTest(command=command):
                    result = subprocess.run(
                        [*command, "test", project.name], cwd=outside, capture_output=True,
                        encoding="utf-8", timeout=40,
                    )
                    self.assertEqual(result.returncode, 0, result)
                    self.assertEqual(result.stderr, "")
                    self.assertEqual(result.stdout, (
                        "Testing project tests/deep/rates.eng\n"
                        "PASS Nested quotes\n"
                        "1 tests, 1 passed, 0 failed.\n"
                        "1 test files, 1 passed, 0 failed.\n"
                    ))
