"""Cancellation through an alias must not change a terminal job result."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = '''set donejob to 42, in the background.
wait for donejob.
set firsthandle to donejob.
cancel pending firsthandle.
cancel pending donejob.
say the result of donejob.
set divisor to 0.
set badjob to 1 divided by divisor, in the background.
try the following
  wait for badjob.
on error
  say the error kind.
that's all.
set secondhandle to badjob.
cancel pending secondhandle.
try the following
  say the result of badjob.
on error
  say the error kind.
that's all.
'''


NATIVE = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class CancelTerminalCompatibility(unittest.TestCase):
    def exercise(self, compiler):
        for edition in ("2026", "2027"):
            with self.subTest(edition=edition):
                with tempfile.TemporaryDirectory() as d:
                    root = Path(d)
                    (root / "terminal.eng").write_text(SOURCE, encoding="ascii")
                    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_WORKERS="1")
                    env.pop("PLAIN_EXPERIMENTAL_TIMER", None)
                    out = subprocess.run([*compiler, "--edition", edition, "run", "terminal.eng"],
                                         cwd=root, env=env, capture_output=True, text=True, timeout=45)
                    self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "42\nmath\nmath\n", ""))

    def test_reference(self):
        self.exercise([sys.executable, "-B", str(ROOT / "engc.py")])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_TEST_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])


if __name__ == "__main__":
    unittest.main()
