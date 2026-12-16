"""Public edition migration preview, refusal, replay and behavior parity."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).with_name("edition_migration")
FLAGS = ["--from", "2026", "--to", "2027"]
NOTE = bytes.fromhex("f09f9398")


class EditionMigration(unittest.TestCase):
    def test_preview_write_replay_behavior_and_ambiguous_nonrewrite(self):
        cli = [[sys.executable, str(ROOT / "engc.py")]]
        if os.getenv("PLAIN_BIN"):
            cli.append([os.environ["PLAIN_BIN"]])
        elif os.getenv("PLAIN_MIGRATION_REQUIRE_RUST") == "1":
            self.fail("The paired migration test requires the Rust CLI.")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            shutil.copytree(FIXTURE / "project", source)
            entry_source = source / "main.eng"
            entry_source.write_bytes(entry_source.read_bytes().replace(b"__UTF8_NOTE__", NOTE))
            imported = source / "parts/values.eng"
            imported.write_bytes(imported.read_bytes().replace(b"\n", b"\r\n"))
            if os.name == "posix":
                imported.chmod(0o640)
            baseline = {p.relative_to(source): p.read_bytes() for p in source.rglob("*.eng")}
            previews, comparisons = [], []
            expected = (FIXTURE / "output.expected").read_bytes().replace(b"__UTF8_NOTE__", NOTE)
            for i, frontend in enumerate(cli):
                with self.subTest(frontend=frontend):
                    def call(*args, status=0):
                        out = subprocess.run(frontend + list(map(str, args)), cwd=root, capture_output=True, timeout=45)
                        self.assertEqual(out.returncode, status, out.stdout + out.stderr)
                        return out
                    entry = source / "main.eng"
                    output = root / f"migrated-{i}"
                    preview = call("migrate-edition", entry, *FLAGS).stdout
                    previews.append(preview)
                    self.assertIn(b"--- 2026/parts/values.eng", preview)
                    self.assertIn(b"+say PLAINTRUTHFLAG. say plainfalseflag.", preview)
                    self.assertIn(b"Preview only", preview)
                    self.assertFalse(output.exists())
                    self.assertEqual(call("--edition", "2026", "run", entry).stdout, expected)
                    call("--edition", "2027", "check", entry, status=1)
                    call("migrate-edition", entry, *FLAGS, "--write", output)
                    advanced = output / "main.eng"
                    self.assertEqual(call("--edition", "2027", "run", advanced).stdout, expected)
                    after = {file: (output / file).read_bytes() for file in baseline}
                    self.assertEqual(after[Path("main.eng")], baseline[Path("main.eng")].replace(
                        b"say TRUE. say false.", b"say PLAINTRUTHFLAG. say plainfalseflag."))
                    self.assertEqual(after[Path("parts/values.eng")], baseline[Path("parts/values.eng")].replace(
                        b"set true", b"set plaintruthflag").replace(b"set False", b"set Plainfalseflag"))
                    if os.name == "posix":
                        self.assertEqual((output / "parts/values.eng").stat().st_mode & 0o777, 0o640)
                    times = {file: (output / file).stat().st_mtime_ns for file in baseline}
                    self.assertIn(b"Output already matches", call("migrate-edition", entry, *FLAGS, "--write", output).stdout)
                    self.assertIn(b"No source changes necessary", call("migrate-edition", advanced, *FLAGS).stdout)
                    self.assertEqual(times, {file: (output / file).stat().st_mtime_ns for file in baseline})
                    self.assertEqual(baseline, {file: (source / file).read_bytes() for file in baseline})
                    comparisons.append([call("--edition", "2027", verb, advanced).stdout
                                        for verb in ("core", "ir", "explain")])

                    controls = [
                        (b'set true to 7.\nsay true plus 1.\n', b"ambiguous supported assignment or read"),
                        (b'set true to 7.\nset true to 8.\nsay true.\n', b"needs one binding"),
                        (b'set true to 7.\nset plaintruthflag to 10.\nsay true.\n', b"unused replacement name"),
                        (b'use the package "uninstalled".\nsay "untouched".\n', b"import requires review"),
                    ]
                    for case, (data, notice) in enumerate(controls):
                        path = root / "unsafe.eng"
                        path.write_bytes(data)
                        if case != 3:
                            call("--edition", "2026", "check", path)
                        denied = root / "never-created"
                        result = call("migrate-edition", path, *FLAGS, "--write", denied, status=1)
                        self.assertIn(notice, result.stderr)
                        self.assertFalse(result.stdout)
                        self.assertFalse(denied.exists())
                        self.assertEqual(path.read_bytes(), data)
                    # Existing different output must never be clobbered.
                    (output / "main.eng").write_bytes(b"# local changes")
                    self.assertIn(b"already exists", call("migrate-edition", entry, *FLAGS, "--write", output, status=1).stderr)
                    self.assertEqual((output / "main.eng").read_bytes(), b"# local changes")
            self.assertTrue(all(p == previews[0] for p in previews))
            self.assertTrue(all(c == comparisons[0] for c in comparisons))
