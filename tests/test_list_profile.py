"""Opt-in native list-growth snapshots. Conservative roots vary with optimization."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "bench/memory/growth.eng"
PLAIN = Path(os.environ.get("PLAIN_PROFILE_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux native Boehm profile")
class ListProfile(unittest.TestCase):
    def run_native(self, compiler, point=None, source=FIXTURE, run_point=None):
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        env.pop("PLAIN_LIST_PROFILE_LINE", None)
        if point:
            env["PLAIN_LIST_PROFILE_LINE"] = str(point)
        run_env = dict(os.environ)
        run_env.pop("PLAIN_LIST_PROFILE_LINE", None)
        if run_point is not None:
            run_env["PLAIN_LIST_PROFILE_LINE"] = str(run_point)
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "profile"
            subprocess.run([*compiler, "build", source, "-o", exe], cwd=tmp, env=env, check=True,
                           stdout=subprocess.PIPE, timeout=120)
            return subprocess.run([exe], cwd=tmp, env=run_env, check=True, text=True, capture_output=True, timeout=20)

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

    @unittest.skipUnless(shutil.which("clang"), "needs clang")
    def test_descending_sort_uses_one_stable_scratch_buffer(self):
        runtime = ROOT / "runtime"
        fixture = Path(__file__).with_name("list_sort_scratch.c")
        sources = [runtime / (name + ".c") for name in ("list", "core", "map", "text", "crypto", "json", "time")]
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "sort"
            subprocess.run(["clang", "-O2", "-I", runtime, "-ffunction-sections", "-fdata-sections",
                            "-Wl,--gc-sections", "-Wl,--wrap=pl_alloc,--wrap=pl_alloc_text",
                            fixture, *sources, "-lgc", "-lm", "-ldl", "-o", exe],
                           check=True, timeout=60, capture_output=True)
            result = subprocess.run([exe], cwd=folder, check=True, timeout=10, capture_output=True)
        self.assertEqual(result.stderr, b"")
        # Preserve the old comparison outcome even for unordered decimal values.
        self.assertEqual(sha256(result.stdout).hexdigest(),
                         "d3a68e428769d2813691164dc55e98e596b835165f0442c381cd0287c75f9302")

    def test_sample_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "many lists.eng"
            path.write_text("repeat 8200 times\n  set xs to an empty list.\n  add 1 to xs.\n"
                            "that's all.\nsay 1.\n", encoding="utf-8")
            result = self.run_native([sys.executable, ROOT / "engc.py"], 5, path)
            self.assertIn("requested_bytes=524800 ", result.stderr)
            self.assertIn("unsampled_bytes=512 file=many%20lists.eng", result.stderr)

    @unittest.skipUnless(PLAIN.is_file(), "build the Rust compiler first")
    def test_non_utf8_line_is_not_an_unset_profile(self):
        env = dict(os.environb)
        env[b"PLAIN_LIST_PROFILE_LINE"] = bytes([255])
        env[b"PLAIN_NO_UPDATE_CHECK"] = b"1"
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "profile"
            for compiler in ([sys.executable, ROOT / "engc.py"], [PLAIN]):
                for args, message in (
                    (["build", FIXTURE, "-o", output], b"List profiling needs a positive Linux source line"),
                    (["profile", FIXTURE], b"Use only one profiler at a time"),
                ):
                    with self.subTest(compiler=compiler, args=args):
                        out = subprocess.run([*compiler, *args], env=env, cwd=tmp,
                                             capture_output=True, timeout=20)
                        self.assertEqual(out.returncode, 1, out)
                        self.assertIn(message, out.stderr)
                        self.assertFalse(output.exists())

    def test_checkpoint_only_once_and_build_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "repeated.eng"
            # Checkpoint 4 is entered three times. Only the initial 8-slot
            # allocation should precede the one snapshot; later growth occurs.
            path.write_text("set saved to an empty list.\nadd 1 to saved.\n"
                            "repeat 3 times\n  say the number of items in saved.\n"
                            "  repeat 8 times, add 1 to saved.\n"
                            "that's all.\nsay the number of items in saved.\n",
                            encoding="utf-8")
            compilers = [[sys.executable, ROOT / "engc.py"]]
            if PLAIN.is_file():
                compilers.append([PLAIN])
            for compiler in compilers:
                with self.subTest(compiler=compiler):
                    ordinary = self.run_native(compiler, source=path, run_point=4)
                    profiled = self.run_native(compiler, 4, path)
                    self.assertEqual(ordinary.stderr, "")
                    self.assertEqual(ordinary.stdout, "1\n9\n17\n25\n")
                    self.assertEqual(profiled.stdout, ordinary.stdout)
                    header, growth = profiled.stderr.splitlines()
                    self.assertIn("before_line=4 ", header)
                    self.assertIn("requested_bytes=64 sampled_surviving_bytes=64 ", growth)
                    self.assertIn("file=repeated.eng", growth)
                    self.assertIn("line=2", growth)
