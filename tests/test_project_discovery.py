from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from plainc.test_discovery import project_sources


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
        import subprocess
        import sys

        repo = Path(__file__).resolve().parents[1]
        commands = [[sys.executable, str(repo / "engc.py")]]
        native = repo / "compiler-rs/target/release/plain"
        if native.is_file():
            commands.append([str(native)])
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

    def test_named_update_requires_explicit_file(self):
        import subprocess
        import sys

        repo = Path(__file__).resolve().parents[1]
        commands = [[sys.executable, str(repo / "engc.py")]]
        native = repo / "compiler-rs/target/release/plain"
        if native.is_file():
            commands.append([str(native)])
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
