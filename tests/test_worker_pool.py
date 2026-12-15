"""Native concurrency, fallback-independent scheduling, and language parity."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plainc import llvm  # noqa: E402


class WorkerPool(unittest.TestCase):
    def check_program(self, source, expected, limit):
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PLAIN_WORKERS=str(limit), PLAIN_NO_UPDATE_CHECK="1")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pool.eng"
            path.write_text(source, encoding="utf-8")
            commands = [[sys.executable, str(root / "engc.py"), "run", str(path)]]
            if os.environ.get("PLAIN_TRANSPORT_BIN"):
                commands.append([os.environ["PLAIN_TRANSPORT_BIN"], "run", str(path)])
            subprocess.run([sys.executable, str(root / "engc.py"), "build", str(path)],
                           env=env, cwd=folder, timeout=30, check=True, capture_output=True)
            commands.append([str(path.with_suffix(""))])
            for command in commands:
                result = subprocess.run(command, env=env, cwd=folder, timeout=30,
                                        text=True, capture_output=True)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, ""))

    def test_queued_snapshots(self):
        source = "set numbers to 1 and 2.\n"
        for i in range(100):
            source += f"set item 1 of numbers to {i}.\nset task{i} to item 1 of numbers, in the background.\n"
        source += "".join(f"say the result of task{i}.\n" for i in reversed(range(100)))
        self.check_program(source, "".join(f"{i}\n" for i in reversed(range(100))), 4)

    def test_nested_typed_errors_on_one_worker(self):
        source = """a payment has a code (number).
to find the marked of a number
  set detail to a new payment with code number.
  fail with "Declined" carrying detail.
  give back 0.
that's all.
to find the nested of a number
  set child to the marked of number, in the background.
  give back the result of child.
that's all.
set j to the nested of 42, in the background.
try the following.
  say the result of j.
on error payment as issue
  say the code of issue.
that's all.
set the code of issue to 99.
try the following.
  say the result of j.
on error payment as issue
  say the code of issue.
that's all.
"""
        self.check_program(source, "42\n42\n", 1)

    def test_compiled_program_respects_worker_cap_and_memoizes_results(self):
        root = Path(__file__).resolve().parents[1]
        source = ['set probe to the C function "poolprobe" taking a number and giving back a number.']
        source += [f"set work{i} to probe applied to {i}, in the background." for i in range(100)]
        source.append("say probe applied to -1.")
        for i in reversed(range(100)):
            source += [f"say the result of work{i}."] * 2
        source.append("say probe applied to -2.")
        expected = "-1\n" + "".join(f"{i + 1000}\n" * 2 for i in reversed(range(100))) + "4\n"
        env = dict(os.environ, PLAIN_WORKERS="4", PLAIN_QUEUE_LIMIT="0", PLAIN_NO_UPDATE_CHECK="1")
        compilers = [[sys.executable, str(root / "engc.py")]]
        native = os.environ.get("PLAIN_TRANSPORT_BIN")
        if native:
            compilers.append([native])
        helper = Path(__file__).with_name("worker_pool_cli.c")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pool.eng"
            path.write_text("\n".join(source) + "\n", encoding="utf-8")
            ir, exe = path.with_suffix(".ll"), path.with_suffix("")
            for compiler in compilers:
                with self.subTest(compiler=compiler):
                    ir.write_bytes(subprocess.check_output([*compiler, "ir", path], env=env, timeout=15))
                    subprocess.run(["clang", "-O2", *llvm.LTO, "-Wno-override-module", ir, helper,
                                    *llvm.runtime_objects(False), "-lgc", "-lm", "-o", exe],
                                   check=True, timeout=30)
                    result = subprocess.run([exe], env=env, check=True, capture_output=True, text=True, timeout=10)
                    self.assertEqual((result.stdout, result.stderr), (expected, ""))

    def test_limits_and_ignored_work(self):
        source = Path(__file__).with_name("worker_pool.c")
        objects = [obj for obj in llvm.runtime_objects(False) if Path(obj).name != "core.o"]
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "pool"
            subprocess.run(["clang", "-O2", *llvm.LTO, source, *objects, "-lgc", "-lm", "-o", exe], check=True)
            for setting, limit in [("4", 4), ("1", 1), ("invalid", 4)]:
                env = dict(os.environ, PLAIN_WORKERS=setting)
                result = subprocess.run([exe, str(limit)], env=env, check=True,
                                        timeout=15, text=True, capture_output=True)
                self.assertEqual(result.stdout, f"100 jobs, peak {limit}, workers {limit}\n")
            subprocess.run([exe, "4", "ignored"], env=dict(os.environ, PLAIN_WORKERS="4"),
                           check=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
