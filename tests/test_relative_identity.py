"""Module identity follows the logical import path, not a file's symlink target."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ('use "lib.eng" only score as points.\nuse export relay.\n'
          'to find relay of a value, give back points of the value.\n')
LEFT = 'use "a/bridge.eng" only relay as leftvalue.\n'
RIGHT = 'use "b/bridge.eng" only relay as rightvalue.\n'
MAIN = LEFT + RIGHT + 'say leftvalue of 0.\nsay rightvalue of 0.\n'


@unittest.skipUnless(os.name == "posix", "symlink test")
class RelativeIdentity(unittest.TestCase):
    def exercise(self, cli):
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        env.pop("PLAIN_OBJECT_CACHE", None)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "common.eng").write_text(BRIDGE)
            # The physical directory intentionally cannot satisfy "lib.eng".
            for name, result in [("a", "7"), ("b", '"right"')]:
                subdir = path / name
                subdir.mkdir()
                (subdir / "bridge.eng").symlink_to("../common.eng")
                (subdir / "lib.eng").write_text(f'use export score.\nto find score of a value, give back {result}.\n')
            self.assertEqual((path / "a/bridge.eng").resolve(), (path / "b/bridge.eng").resolve())

            def run(source, *args, code=0):
                (path / "main.eng").write_text(source)
                result = subprocess.run([*cli, args[0], "main.eng", *args[1:]], cwd=tmp,
                                        env=env, text=True, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, code, result.stderr + result.stdout)
                return result.stdout

            self.assertEqual(run(MAIN, "run"), "7\nright\n")
            self.assertEqual(run(MAIN.replace(RIGHT, 'use "a/../b/bridge.eng" only relay as rightvalue.\n'),
                                 "run"), "7\nright\n")
            self.assertEqual(run(LEFT + 'use "a/./bridge.eng" only relay as leftvalue.\nsay leftvalue of 0.\n',
                                 "run"), "7\n")
            diagnostic = json.loads(run(MAIN.replace(RIGHT, RIGHT.replace("rightvalue", "leftvalue")),
                                        "check", "--json", code=1))
            self.assertEqual(diagnostic["line"], 2)
            self.assertEqual(diagnostic["message"], 'More than one function is bound to "leftvalue".')
            self.assertEqual(run(MAIN, "run"), "7\nright\n")

    def test_reference(self):
        self.exercise([sys.executable, str(ROOT / "engc.py")])

    def test_native(self):
        binary = Path(os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()
        if not binary.is_file():
            self.skipTest("release Plain binary required")
        self.exercise([str(binary)])


if __name__ == "__main__":
    unittest.main()
