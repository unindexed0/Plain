import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGC = ROOT / "engc.py"
MODULE = '''to find score of a number
  Note: give back "not a statement".
  say "give back text".
  give back "high" if the number is greater than 5. give back "low".
that's all.
a number is generated if it is 1.
'''
FIRST = '''use "local.eng".
test "High": expect score of 7 to be "high".
if 1 is not generated, fail with "generated predicate did not run".
'''
SECOND = 'test "Low": expect score of 1 to be "low".\n'


class ReturnCoveragePreview(unittest.TestCase):
    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "main.eng")
            path.with_name("local.eng").write_text(MODULE, encoding="utf-8")
            env = {name: value for name, value in os.environ.items() if name != "PLAIN_UNIT_COVERAGE"}

            def run(source):
                path.write_text(source, encoding="utf-8")
                return subprocess.run([*compiler, "test", str(path),
                                       "--return-coverage-preview"],
                                      capture_output=True, text=True, env=env, timeout=60)

            def point(span, hit):
                return dict(file="local.eng", span=span, kind="statement", statement="return", hit=hit)

            def check(pr, complete, points, code):
                self.assertEqual(pr.returncode, code, (pr.stdout, pr.stderr))
                self.assertEqual(json.loads(pr.stderr), dict(version=2, format="plain-return-coverage-preview",
                                                             complete=complete, points=points))

            high = point([4, 3, 4, 19], True)
            first = run(FIRST)
            check(first, True, [high, point([4, 53, 4, 68], False)], 0)
            self.assertIn("not covered: local.eng:4:53 (return)", first.stdout)
            second = run(FIRST + SECOND)
            check(second, True, [high, point([4, 53, 4, 68], True)], 0)
            self.assertNotIn("not covered:", second.stdout)
            early = run(FIRST.replace('test "High"', 'fail with (score of 7).\ntest "High"'))
            check(early, False, [], 1)

    def test_reference_source_points_and_second_case(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(sys.platform == "linux", "native coverage preview requires Linux")
    def test_native_source_points_and_second_case(self):
        binary = Path(os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
        if not binary.is_file():
            self.skipTest("release Plain binary required")
        self.exercise([str(binary.resolve())])
