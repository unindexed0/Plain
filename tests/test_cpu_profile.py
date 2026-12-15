"""Offline Linux acceptance for cooperative native statement profiles."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = [[sys.executable, "-B", str(ROOT / "engc.py")]]
if os.environ.get("PLAIN_TEST_BINARY"):
    TOOLS.append([str(Path(os.environ["PLAIN_TEST_BINARY"]).resolve())])
PROGRAM = (ROOT / "bench/cpu-profile.eng").read_text(encoding="utf-8")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("clang"), "Linux native toolchain required")
class CpuProfile(unittest.TestCase):
    def cli(self, tool, source, command="profile"):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "case.eng").write_text(source, encoding="utf-8")
            proc = subprocess.run([*tool, command, "case.eng"], cwd=tmp, capture_output=True, text=True,
                                  env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"), timeout=90)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc

    def test_compute_and_wait(self):
        for tool in TOOLS:
            durations = []
            for source in (PROGRAM.partition("wait 300")[0], PROGRAM):
                result = self.cli(tool, source)
                self.assertEqual(result.stdout, "207808717\n")
                lines = result.stderr.splitlines()
                self.assertIn("partial; cooperative main-thread", lines[0])
                total, samples = map(int, re.search(r"(\d+) ns, (\d+) samples", lines[0]).groups())
                self.assertGreater(samples, 100)
                self.assertIn("case.eng:4  find the checksum of a limit", lines[1])
                self.assertGreater(int(lines[1].split()[0]), total * 0.75)
                for line in lines[1:]:
                    if "case.eng:9 " in line:
                        self.assertLess(int(line.split()[0]), 30_000_000)
                durations.append(total)
            # A 300 ms wall-clock sleep must not add 300 ms of measured CPU.
            self.assertLess(abs(durations[1] - durations[0]), 100_000_000)

    def test_wait_only(self):
        for tool in TOOLS:
            out = self.cli(tool, "wait 300 milliseconds.")
            self.assertEqual(out.stdout, "")
            self.assertLess(int(re.search(r"(\d+) ns,", out.stderr)[1]), 30_000_000)

    def test_bounded_and_opt_in(self):
        source = "set total to 0.\n" + "add 1 to total.\n" * 32 + "say total."
        for tool in TOOLS:
            ir = self.cli(tool, source, "ir")
            self.assertNotIn("@pl_cpu_", ir.stdout)
            self.assertEqual(ir.stderr, "")
            result = self.cli(tool, source + "\n" + "wait 1 millisecond.\n" * 32)
            self.assertEqual(len(result.stderr.splitlines()), 22)
            self.assertIn(" ns omitted", result.stderr)
            self.assertEqual(result.stdout, "32\n")
