"""Run the native deadline and cancellation regressions on Linux."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux and cc")
class TimerPool(unittest.TestCase):
    def test_deadlines_and_cancelled_joiners(self):
        fixtures = Path(__file__).resolve().parent
        runtime = fixtures.parent / "runtime"
        sources = [runtime / (name + ".c") for name in ("map", "list", "crypto")]
        cases = (("timer_pool", 1, []), ("timer_pool", 1, ["clock", "failure"]),
                 ("timer_cancel_joiners", 2, []))
        with tempfile.TemporaryDirectory() as folder:
            for name in dict.fromkeys(name for name, _, _ in cases):
                subprocess.run(["cc", "-O2", "-ffunction-sections", "-fdata-sections",
                                "-Wl,--gc-sections", fixtures / (name + ".c"), *sources,
                                "-pthread", "-lgc", "-lm", "-o", Path(folder) / name],
                               check=True, timeout=60)
            for name, workers, args in cases:
                with self.subTest(name=name, args=args):
                    env = dict(os.environ, PLAIN_WORKERS=str(workers), PLAIN_QUEUE_LIMIT="0")
                    subprocess.run([Path(folder) / name, *args], env=env, check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
