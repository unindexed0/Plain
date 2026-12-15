"""An exported function can require a new specialization without a source edit."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
NATIVE = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()
LIBRARY = 'use export score.\nto find score of a value, give back the value.\n'


class ModuleCliSpecialization(unittest.TestCase):
    def exercise(self, tool):
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        env.pop("PLAIN_OBJECT_CACHE", None)

        def observe(root):
            def cli(command):
                result = subprocess.run([*tool, command, "main.eng"], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            ir = cli("ir")
            signatures = re.findall(
                r"^define internal (i64|ptr) @plain\.score_of_\d+_v\d+\((i64|ptr) %p\.value\)",
                ir, re.MULTILINE,
            )
            return signatures, cli("run")

        with tempfile.TemporaryDirectory() as tmp:
            warm = Path(tmp) / "warm"
            warm.mkdir()
            lib = warm / "lib.eng"
            lib.write_text(LIBRARY, encoding="utf-8")
            for index, (arg, typ, out) in enumerate(
                (("41", "i64", "41\n"), ('"hello"', "ptr", "hello\n"), ("41", "i64", "41\n"))
            ):
                with self.subTest(arg=arg, index=index):
                    source = f'use "lib.eng" only score as points.\nsay points of {arg}.\n'
                    fresh = Path(tmp) / f"fresh-{index}"
                    fresh.mkdir()
                    (fresh / "lib.eng").write_text(LIBRARY, encoding="utf-8")
                    for root in (warm, fresh):
                        (root / "main.eng").write_text(source, encoding="utf-8")
                    self.assertEqual(lib.read_bytes(), LIBRARY.encode())
                    self.assertEqual(observe(warm), ([(typ, typ)], out))
                    self.assertEqual(observe(fresh), ([(typ, typ)], out))

    def test_reference(self):
        self.exercise([sys.executable, "-B", str(ROOT / "engc.py")])

    @unittest.skipUnless(NATIVE.is_file(), "build plain or set PLAIN_TEST_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
