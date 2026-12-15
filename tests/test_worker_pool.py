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
