"""Offline Linux acceptance for cooperative native statement profiles."""
import json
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
    def cli(self, tool, source, command="profile", *, modules=None, arguments=()):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "case.eng").write_text(source, encoding="utf-8")
            for name, text in (modules or {}).items():
                (Path(tmp) / name).write_text(text, encoding="utf-8")
            proc = subprocess.run([*tool, command, "case.eng", *arguments], cwd=tmp, capture_output=True, text=True,
                                  env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"), timeout=90)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc

    def test_clock_failure_reports_unavailable_without_changing_program_result(self):
        fixture = Path(__file__).with_name("cpu_profile_clock.c")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "clock"
            subprocess.run(["clang", "-O2", fixture, ROOT / "runtime/cpu_profile.c",
                            "-Wl,--wrap=clock_gettime", "-o", output],
                           check=True, timeout=20, capture_output=True)
            for phase in ("control", "startup", "after-sample"):
                with self.subTest(phase=phase):
                    result = subprocess.run([output, phase], capture_output=True, text=True, timeout=5)
                    self.assertEqual((result.returncode, result.stdout), (7, "Program result\n"))
                    lines = result.stderr.splitlines()
                    self.assertEqual(lines[0], "Program diagnostic")
                    if phase == "control":
                        self.assertTrue(lines[1].endswith("300 ns, 3 samples"), lines)
                        self.assertTrue(any("task.eng:3 " in line for line in lines[2:]))
                    else:
                        self.assertEqual(lines[1:], [
                            "CPU profile unavailable: main-thread clock could not be read."
                        ])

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

    def test_imported_function_uses_its_own_source_location(self):
        prefix, _, _ = PROGRAM.partition("say the checksum")
        for tool in TOOLS:
            with self.subTest(tool=tool):
                result = self.cli(tool, 'use "library.eng".\nsay the checksum of 5000000.',
                                  modules={"library.eng": prefix})
                self.assertEqual(result.stdout, "207808717\n")
                rows = result.stderr.splitlines()[1:]
                self.assertRegex(rows[0], r"^\s*[1-9]\d* .+library\.eng:4  find the checksum of a limit$")
                self.assertFalse(any("case.eng:4" in row for row in rows))

    def test_nested_calls_through_function_value_share_statement_location(self):
        source = PROGRAM.partition("say the checksum")[0] + (
            "to find the combined checksum of a limit\n"
            "  set run to a function that turns count into the checksum of count.\n"
            "  set first to run applied to limit.\n"
            "  give back first plus the checksum of limit.\n"
            "that's all.\n"
            "say the combined checksum of 5000000.\n"
        )
        for tool in TOOLS:
            with self.subTest(tool=tool):
                result = self.cli(tool, source)
                self.assertEqual(result.stdout, "415617434\n")
                rows = result.stderr.splitlines()[1:]
                hot_rows = [row for row in rows if "case.eng:4  " in row]
                self.assertEqual(len(hot_rows), 1, rows)
                self.assertRegex(hot_rows[0], r"^\s*\d+ ns  \d+ samples  case\.eng:4  find the checksum of a limit$")
                self.assertEqual(rows[0], hot_rows[0])

    def test_unicode_line_breaks_do_not_split_location_rows(self):
        name = "қазақ\u0085a\u2028b\u2029c.eng"
        for tool in TOOLS:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / name).write_text("say 7.", encoding="utf-8")
                result = subprocess.run([*tool, "profile", name], cwd=tmp, capture_output=True,
                                        encoding="utf-8", timeout=90,
                                        env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "7\n")
                rows = result.stderr.splitlines()
                self.assertEqual(len(rows), 2, rows)
                self.assertIn("қазақ?a?b?c.eng:1  <main>", rows[1])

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

    def test_unhandled_error_keeps_native_diagnostic_and_exit_code(self):
        source = 'say "before".\nfail with "unexpected case".\n'
        for tool in TOOLS:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "case.eng").write_text(source, encoding="utf-8")
                opts = dict(cwd=tmp, capture_output=True, text=True, timeout=90,
                            env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                built = subprocess.run([*tool, "build", "case.eng", "-o", "ordinary"], **opts)
                self.assertEqual(built.returncode, 0, built.stderr)
                ordinary = subprocess.run(["./ordinary"], **opts)
                profiled = subprocess.run([*tool, "profile", "case.eng"], **opts)
                self.assertEqual(ordinary.returncode, 1, ordinary.stderr)
                self.assertEqual(profiled.returncode, ordinary.returncode, profiled.stderr)
                self.assertEqual(ordinary.stdout, "before\n")
                self.assertEqual(profiled.stdout, ordinary.stdout)
                self.assertEqual(ordinary.stderr, "case.eng, line 2:\nunexpected case\n")
                self.assertTrue(profiled.stderr.startswith(ordinary.stderr))
                report = profiled.stderr[len(ordinary.stderr):]
                self.assertTrue(report.startswith("CPU profile (partial;"))


    def test_profile_forwards_arguments_without_consuming_flags(self):
        source = ("say the number of items in the arguments.\n"
                  "say (the arguments as json).\n")
        for tool in TOOLS:
            with self.subTest(tool=tool):
                result = self.cli(tool, source, arguments=("two words", "", "--profile", "--edition", "2027"))
                count, payload = result.stdout.splitlines()
                self.assertEqual(count, "5")
                self.assertEqual(json.loads(payload), ["two words", "", "--profile", "--edition", "2027"])
                self.assertIn("CPU profile (partial;", result.stderr)
