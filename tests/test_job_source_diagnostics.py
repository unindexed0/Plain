"""Background failure reports the imported source location, not its join."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MAIN = """use "failure.eng".
to find the nested of a number
  set child to the exploding of number, in the background.
  give back the result of child.
that's all.
set broken to the nested of 8, in the background.
say "joining".
say the result of broken.
"""
LIBRARY = """to find the exploding of a number
  set result to the number times 2.
  fail with "worker diagnostic".
  give back result.
that's all.
"""


class JobSourceDiagnostics(unittest.TestCase):
    def test_error_location_survives_nested_job_and_module_boundary(self):
        compilers = [[sys.executable, str(ROOT / "engc.py")]]
        if os.getenv("PLAIN_TRANSPORT_BIN"):
            compilers.append([os.environ["PLAIN_TRANSPORT_BIN"]])
        env = dict(os.environ, PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="0", PLAIN_NO_UPDATE_CHECK="1")
        wanted = (1, "joining\n", "failure.eng, line 3:\nworker diagnostic\n")
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "main.eng"
            (source.parent / "failure.eng").write_text(LIBRARY, encoding="utf-8")
            source.write_text(MAIN, encoding="utf-8")
            exe = source.with_suffix("")
            for compiler in compilers:
                with self.subTest(compiler=compiler):
                    subprocess.run([*compiler, "build", source, "-o", exe], cwd=folder, env=env,
                                   check=True, timeout=30, capture_output=True)
                    for command in ([*compiler, "run", source], [exe]):
                        result = subprocess.run(command, cwd=folder, env=env, capture_output=True,
                                                text=True, timeout=10)
                        self.assertEqual((result.returncode, result.stdout, result.stderr), wanted)
