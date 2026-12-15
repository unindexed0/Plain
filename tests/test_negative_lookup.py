"""Typed-reuse blocker in the real transitive alias chain, without any cache."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LIB = 'use export score.\nto find score of a value, give back sentinel.\n'
BRIDGE = ('use "lib.eng" only score as points.\nuse export relay.\n'
          'to find relay of a value, give back points of the value.\n')
MAIN = 'use "bridge.eng" only relay as sendit.\nsay sendit of 41.\n'


class NegativeLookup(unittest.TestCase):
    def exercise(self, cli):
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        env.pop("PLAIN_OBJECT_CACHE", None)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "bridge.eng").write_text(BRIDGE)
            (path / "lib.eng").write_text(LIB)

            def run(command):
                result = subprocess.run([*cli, command, "main.eng"], cwd=path, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            for prefix, result, typ, reading in (
                ("", "sentinel", "ptr", 'give back "sentinel".'),
                ("set (constant) sentinel to 7.\n", "7", "i64", "give back sentinel."),
                ("", "sentinel", "ptr", 'give back "sentinel".'),
            ):
                (path / "main.eng").write_text(prefix + MAIN)
                self.assertEqual((path / "bridge.eng").read_text(), BRIDGE)
                self.assertEqual((path / "lib.eng").read_text(), LIB)
                self.assertIn(reading, run("explain"))
                self.assertEqual(run("run"), result + "\n")
                found = re.findall(r"^define internal (\w+) @plain\.(relay|score)_of_\d+_v\d+\(i64 ",
                                   run("ir"), re.MULTILINE)
                self.assertCountEqual(found, [(typ, "score"), (typ, "relay")])

    def test_reference(self):
        self.exercise([sys.executable, str(ROOT / "engc.py")])

    def test_native(self):
        plain = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()
        if not plain.is_file():
            self.skipTest("release Plain binary required")
        self.exercise([str(plain)])


if __name__ == "__main__":
    unittest.main()
