"""A partial native HTTP header list must never reach the transport."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux and cc")
class HttpRequestSetup(unittest.TestCase):
    def test_header_allocation_failure(self):
        fixture = Path(__file__).with_name("http_request_setup.c")
        runtime = fixture.parents[1] / "runtime"
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "http_request_setup"
            subprocess.run(["cc", "-O2", "-ffunction-sections", "-fdata-sections",
                            "-Wl,--gc-sections", fixture, runtime / "crypto.c",
                            "-pthread", "-lgc", "-lm", "-ldl", "-o", exe],
                           check=True, timeout=60)
            result = subprocess.run([exe], timeout=5, cwd=folder)
            if result.returncode == 77:
                self.skipTest("libcurl unavailable")
            result.check_returncode()
