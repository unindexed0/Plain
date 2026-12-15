"""Compare sequential debug jobs with a single native worker."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux and cc")
class DebugJob(unittest.TestCase):
    def test_nested_failure(self):
        fixture = Path(__file__).with_name("debug_job.c")
        runtime = fixture.parents[1] / "runtime"
        sources = [runtime / (name + ".c") for name in ("list", "map", "text")]
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "debug_job"
            subprocess.run(["cc", "-O2", "-ffunction-sections", "-fdata-sections",
                            "-Wl,--gc-sections", fixture, *sources, "-pthread", "-lgc", "-lm",
                            "-o", exe], check=True, timeout=60)
            env = dict(os.environ, PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="0")
            for args in ([], ["debug"]):
                with self.subTest(args=args):
                    subprocess.run([exe, *args], env=env, check=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
