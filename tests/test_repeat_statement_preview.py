"""Direct REPEAT coverage counts header entry, independent of iteration count."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Repeat, clone_body, walk_stmts
from test_return_coverage_preview import ENGC

MODULE = '''to find score of a number
  set tally to 0.
  repeat 0 times, set tally to 100. repeat 2 times, add the number to tally.
  say "other" 3 times.
  if the number is 0, repeat 4 times, say "unused".
  give back tally.
that's all.
'''
MAIN = 'use "local.eng".\ntest "Loop": expect score of 4 to be 8.\n'
SECOND = 'test "Optional": expect score of 0 to be 0.\n'


class RepeatPreview(unittest.TestCase):
    def test_generated_repeat_and_lowered_print_have_no_repeat_origin(self):
        source = MODULE + 'say score of 4.\nrepeat 0 times, say "generated".\n'
        plain = engc.compile_source(source, "repeat.eng")
        def repeats(prog):
            return [node for node in walk_stmts(prog) if isinstance(node, Repeat)]
        def spans(prog):
            return {node.authored_repeat for node in repeats(prog) if hasattr(node, "authored_repeat")}
        self.assertEqual(spans(plain.prog), set())
        program = engc.compile_source(source, "repeat.eng", authored_through=7)
        self.assertEqual(len(repeats(program.prog)), 5)
        expected = {((3, 3), (3, 17)), ((3, 37), (3, 51)), ((5, 23), (5, 37))}
        self.assertEqual(spans(program.prog), expected)
        self.assertEqual(spans(clone_body(program.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, flag):
                (root / "main.eng").write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", flag], cwd=root,
                                        env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result.stdout, json.loads(result.stderr)

            def point(span, tag, hit):
                branch = tag in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": tag}, hit=hit)

            for extra, covered in (("", False), (SECOND, True)):
                early = [point([2, 3, 2, 17], "assign", True),
                         point([3, 3, 3, 17], "repeat", True),
                         point([3, 19, 3, 35], "assign", False),
                         point([3, 37, 3, 51], "repeat", True),
                         point([3, 53, 3, 76], "add_number", True)]
                late = [point([5, 23, 5, 37], "repeat", covered),
                        point([5, 39, 5, 51], "print", covered),
                        point([6, 3, 6, 18], "return", True)]
                branches = [point([5, 3, 5, 21], "else", True),
                            point([5, 3, 5, 21], "then", covered)]
                for mode, points in (("statement", early + late),
                                     ("source", early + branches + late)):
                    stdout, report = run(MAIN + extra, f"--{mode}-coverage-preview")
                    self.assertEqual(report, dict(version=2, format=f"plain-{mode}-coverage-preview",
                                                  complete=True, points=points))
                    self.assertEqual("not covered: local.eng:5:23 (repeat)" in stdout, not covered)
            self.assertEqual(run(MAIN, "--return-coverage-preview")[1]["points"], late[-1:])

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    def test_native(self):
        compiler = os.getenv("PLAIN_REPEAT_PREVIEW_BINARY")
        if not compiler:
            self.skipTest("set PLAIN_REPEAT_PREVIEW_BINARY for native parity")
        self.exercise([str(Path(compiler).resolve())])
