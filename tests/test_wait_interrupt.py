"""Opt-in Linux native regression for an ordinary wait interrupted by SIGALRM."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


@unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("PLAIN_TEST_WAIT_EINTR"),
                     "requires Linux and PLAIN_TEST_WAIT_EINTR")
class WaitInterrupt(unittest.TestCase):
    def test_native_wait_retries_after_signal(self):
        root = Path(__file__).resolve().parents[1]
        tools = [[sys.executable, str(root / "engc.py")]]
        if os.environ.get("PLAIN_TRANSPORT_BIN"):
            tools.append([os.environ["PLAIN_TRANSPORT_BIN"]])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            probe = path / "wait_interrupt.so"
            subprocess.run(["cc", "-shared", "-fPIC", str(Path(__file__).with_name("wait_interrupt.c")),
                            "-o", str(probe), "-ldl"], check=True)
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
            for i, tool in enumerate(tools):
                with self.subTest(tool=tool):
                    source = path / f"wait_{i}.eng"
                    source.write_text("wait 400 milliseconds.\nsay 42.\n", encoding="utf-8")
                    subprocess.run(tool + ["build", str(source)], cwd=folder, env=env,
                                   check=True, timeout=60, capture_output=True)
                    started = time.monotonic()
                    out = subprocess.run([str(source.with_suffix(""))], cwd=folder,
                                         env=dict(env, LD_PRELOAD=str(probe)),
                                         check=True, timeout=5, capture_output=True, text=True)
                    self.assertGreaterEqual(time.monotonic() - started, 0.35)
                    self.assertEqual(out.stdout.strip(), "42")
