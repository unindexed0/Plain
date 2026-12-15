import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import clone_body, walk_stmts
from test_return_coverage_preview import ENGC

MODULE = '''set heading to "α". set count to 1. set (constant) original to 9.
to find score of a number
  set result to 2. set result to 3 if the number is 4.
  double result.
  give back result.
that's all.
'''
MAIN = '''use "local.eng".
test "Some": expect score of 1 to be 4.
'''
SECOND = 'test "All": expect score of 4 to be 6.\n'


class SetPreview(unittest.TestCase):
    def test_assignment_identity_in_clones_and_authored_limit(self):
        source = MODULE + "set tail to 9.\nsay score of count.\n"
        def spans(prog):
            return {s.authored_assign for s in walk_stmts(prog) if hasattr(s, "authored_assign")}
        self.assertEqual(spans(engc.compile_source(source, "assign.eng").prog), set())
        program = engc.compile_source(source, "assign.eng", authored_through=6)
        expected = {((1, 1), (1, 19)), ((1, 21), (1, 35)), ((3, 3), (3, 18)), ((3, 20), (3, 35))}
        self.assertEqual(spans(program.prog), expected)
        self.assertEqual(spans(clone_body(program.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            path = root / "main.eng"
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, flag):
                path.write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", str(path), flag], env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return json.loads(result.stderr)

            def point(span, arm, hit):
                return dict(file="local.eng", span=span, kind="statement", statement=arm, hit=hit)

            returns = [point([5, 3, 5, 19], "return", True)]
            partial = [
                point([1, 1, 1, 19], "assign", True),
                point([1, 21, 1, 35], "assign", True),
                point([3, 3, 3, 18], "assign", True),
                point([3, 20, 3, 35], "assign", False),
                point([4, 3, 4, 16], "double", True),
            ] + returns
            for extra, points in [("", partial), (SECOND, [dict(p, hit=True) for p in partial])]:
                self.assertEqual(run(MAIN + extra, "--statement-coverage-preview"),
                    dict(version=2, format="plain-statement-coverage-preview", complete=True, points=points))
            self.assertEqual(run(MAIN, "--return-coverage-preview")["points"], returns)

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    def test_native(self):
        binary = os.getenv("PLAIN_STATEMENT_PREVIEW_BINARY") or os.getenv("PLAIN_TEST_BINARY")
        if not binary:
            self.skipTest("set PLAIN_STATEMENT_PREVIEW_BINARY for native parity")
        self.exercise([str(Path(binary).resolve())])
