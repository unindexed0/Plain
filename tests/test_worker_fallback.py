"""Exercise native fallback paths with thread creation forced to fail."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plainc import llvm  # noqa: E402


class WorkerFallback(unittest.TestCase):
    def test_nested_fallback(self):
        source = Path(__file__).with_name("worker_fallback.c")
        objects = [obj for obj in llvm.runtime_objects(False) if Path(obj).name != "core.o"]
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "fallback"
            subprocess.run(["clang", "-O2", *llvm.LTO, source, *objects, "-lgc", "-lm", "-o", exe], check=True)
            subprocess.run([exe], check=True, timeout=20)


if __name__ == "__main__":
    unittest.main()
