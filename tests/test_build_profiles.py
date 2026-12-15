"""Explicit native profiles leave the unprofiled build and program I/O alone."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
TOOLS = [[sys.executable, "-B", str(ROOT / "engc.py")]] + ([[str(RUST)]] if RUST.is_file() else [])


class BuildProfiles(unittest.TestCase):
    def cli(self, tool, folder, *args, stdin="", code=0):
        env = dict(os.environ, TMPDIR=folder, PLAIN_NO_UPDATE_CHECK="1")
        proc = subprocess.run([*tool, *args], cwd=folder, input=stdin, capture_output=True, text=True,
                              timeout=120, env=env)
        self.assertEqual(proc.returncode, code, (tool, args, proc.stderr))
        return proc

    def test_selector_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            for args in (["build", "task.eng", "--profile"], ["build", "task.eng", "--profile", "fast"],
                         ["build", "task.eng", "--profile", "release", "--profile", "debug"],
                         ["build", "task.eng", "--profile", "debug", "--target", "wasm"],
                         ["check", "task.eng", "--profile", "release"]):
                messages = [self.cli(tool, folder, *args, code=2).stderr for tool in TOOLS]
                self.assertTrue(messages[0])
                self.assertEqual(len(set(messages)), 1)

    @unittest.skipUnless(os.name != "nt" and shutil.which("clang"), "needs native clang on a non-Windows host")
    def test_profiles_and_source_debugger(self):
        for tool in TOOLS:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "task.eng").write_text("set total to 6.\nsay total.\n", encoding="utf-8")
                for profile in ("debug", "release"):
                    result = self.cli(tool, folder, "build", "task.eng", "--profile", profile)
                    self.assertEqual(result.stdout, f"built task.{profile}\n")
                    if profile == "debug":
                        self.assertIn("profile debug: app -O0 -g; runtime -O0 -g", result.stderr)
                        self.assertNotIn("-flto", result.stderr)
                    else:
                        self.assertIn("profile release: app -O3", result.stderr)
                        self.assertIn("runtime -O2", result.stderr)
                plain = self.cli(tool, folder, "build", "task.eng")
                self.assertEqual(plain.stdout, "built task\n")
                self.assertNotIn("profile ", plain.stderr)
                self.cli(tool, folder, "build", "task.eng", "-o", "custom", "--profile", "debug")
                for name in ("task.debug", "task.release", "task", "custom"):
                    p = self.cli([str(root / name)], folder)
                    self.assertEqual((p.stdout, p.stderr), ("6\n", ""))
                result = self.cli(tool, folder, "debug", "task.eng", stdin="step\ncontinue\n")
                self.assertIn("line 2: say total.", result.stderr)
                self.assertEqual(result.stdout, "6\n")

    @unittest.skipUnless(os.name != "nt" and shutil.which("clang"), "needs native clang on a non-Windows host")
    def test_debugger_keeps_readings_separate_for_same_named_files(self):
        for tool in TOOLS:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "lib").mkdir()
                (root / "lib/task.eng").write_text(
                    "to find the checksum of a limit\n  set acc to 1.\n  give back acc plus limit.\nthat's all.\n",
                    encoding="utf-8")
                (root / "task.eng").write_text('use "lib/task.eng".\nsay the checksum of 5.\n', encoding="utf-8")
                result = self.cli(tool, folder, "debug", "task.eng", stdin="explain\nstep\nexplain\ncontinue\n")
                self.assertEqual(result.stdout, "6\n")
                main, imported = result.stderr.split("task.eng, line 2: ")
                self.assertIn("say checksum of 5.", main)
                self.assertNotIn("set acc to 1.", main)
                self.assertIn("set acc to 1.", imported)
                self.assertNotIn("say checksum of 5.", imported)
