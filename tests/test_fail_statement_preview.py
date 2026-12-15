"""Only direct authored FAIL enters the statement inventory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Fail, clone_body, walk_stmts
from test_return_coverage_preview import ENGC

MODULE = '''to find score of a number
  if the number is 1, fail with "α" as "chosen". if the number is 2, fail with "β".
  give back the number.
that's all.
'''
MAIN = 'use "local.eng".\ntest "Chosen": expect score of 1 to raise "α".\n'
SECOND = 'test "Other": expect score of 2 to raise "β".\n'
FLAG = "--source-coverage-preview"


class AuthoredFail(unittest.TestCase):
    def test_metadata_scope_and_generated_tail(self):
        source = MODULE + 'say score of 0.\nfail with "generated".\n'
        def fails(prog):
            return [node for node in walk_stmts(prog) if isinstance(node, Fail)]
        def spans(prog):
            return {node.authored_fail for node in fails(prog) if hasattr(node, "authored_fail")}
        self.assertEqual(spans(engc.compile_source(source, "fail.eng").prog), set())
        program = engc.compile_source(source, "fail.eng", authored_through=4)
        self.assertTrue(any(not hasattr(node, "authored_fail") for node in fails(program.prog)))
        expected = {((2, 23), (2, 48)), ((2, 70), (2, 83))}
        self.assertEqual(spans(program.prog), expected)
        self.assertEqual(spans(clone_body(program.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, flag, code=0):
                (root / "main.eng").write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", flag], cwd=root,
                                        env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                return json.loads(result.stderr)

            def expected(second):
                return [dict(file="local.eng", span=span, kind="statement", statement="fail", hit=hit)
                        for span, hit in [([2, 23, 2, 48], True), ([2, 70, 2, 83], second)]]

            for flag in (FLAG, "--statement-coverage-preview"):
                for extra, hit in (("", False), (SECOND, True)):
                    report = run(MAIN + extra, flag)
                    self.assertTrue(report["complete"])
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "fail"], expected(hit))
                early = MAIN.replace('test "Chosen"', 'fail with "setup".\ntest "Chosen"')
                self.assertEqual(run(early, flag, code=1), dict(report, complete=False, points=[]))
            self.assertTrue(all(p["statement"] == "return" for p in run(MAIN, "--return-coverage-preview")["points"]))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    def test_native(self):
        binary = os.getenv("PLAIN_FAIL_PREVIEW_BINARY")
        if not binary:
            self.skipTest("set PLAIN_FAIL_PREVIEW_BINARY for native parity")
        self.exercise([str(Path(binary).resolve())])
