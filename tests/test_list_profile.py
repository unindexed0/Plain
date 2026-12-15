"""Opt-in native list-growth snapshots. Conservative roots vary with optimization."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "bench/memory/growth.eng"
PLAIN = Path(os.environ.get("PLAIN_PROFILE_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux native Boehm profile")
class ListProfile(unittest.TestCase):
    def run_native(self, compiler, point=None, source=FIXTURE):
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        env.pop("PLAIN_LIST_PROFILE_LINE", None)
        if point:
            env["PLAIN_LIST_PROFILE_LINE"] = str(point)
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "profile"
            subprocess.run([*compiler, "build", source, "-o", exe], cwd=tmp, env=env, check=True,
                           stdout=subprocess.PIPE, timeout=120)
            return subprocess.run([exe], cwd=tmp, check=True, text=True, capture_output=True, timeout=20)

    def verify(self, compiler):
        baseline = self.run_native(compiler)
        self.assertEqual(baseline.stderr, "")
        result = self.run_native(compiler, 11)
        self.assertEqual(result.stdout, baseline.stdout)
        self.assertEqual(result.stdout, "1024\n" * 64 + "4096\n")
        header, *rows = result.stderr.splitlines()
        self.assertRegex(header, r"^plain-list-profile before_line=11 peak_rss_kib=[1-9]\d* overflow_bytes=0$")
        by_line = {}
        for row in rows:
            kind, *fields = row.split()
            self.assertEqual(kind, "plain-list-growth")
            values = dict(field.split("=", 1) for field in fields)
            self.assertEqual(values["file"], "growth.eng")
            self.assertEqual(values["unsampled_bytes"], "0")
            by_line[int(values["line"])] = values
        self.assertEqual(set(by_line), {3, 7})
        self.assertEqual(int(by_line[3]["requested_bytes"]), 1044480)
        self.assertEqual(int(by_line[7]["requested_bytes"]), 65472)
        self.assertLess(int(by_line[3]["sampled_surviving_bytes"]), 1044480 // 2)
        self.assertGreaterEqual(int(by_line[7]["sampled_surviving_bytes"]), 32768)

    def test_python_native(self):
        self.verify([sys.executable, ROOT / "engc.py"])

    @unittest.skipUnless(PLAIN.is_file(), "build the Rust compiler first")
    def test_rust_native(self):
        self.verify([PLAIN])

    def test_sample_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "many lists.eng"
            path.write_text("repeat 8200 times\n  set xs to an empty list.\n  add 1 to xs.\n"
                            "that's all.\nsay 1.\n", encoding="utf-8")
            result = self.run_native([sys.executable, ROOT / "engc.py"], 5, path)
            self.assertIn("requested_bytes=524800 ", result.stderr)
            self.assertIn("unsampled_bytes=512 file=many%20lists.eng", result.stderr)
