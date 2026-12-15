"""Loop transfers represent authored statements, not generated CFG edges."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Break, Continue, Exit, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set total to 0.
  for every n from 1 to 4
    if n is 2 and the number is 1, skip this one. if n is 4 and the number is 1, stop the loop.
    add n to total.
  that's all.
  give back total.
that's all.
'''
MAIN = 'use "local.eng".\ntest "All": expect score of 0 to be 10.\n'
SECOND = 'test "Skip and stop": expect score of 1 to be 4.\n'
NATIVE = Path(os.getenv("PLAIN_LOOP_CONTROL_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class LoopControlPreview(unittest.TestCase):
    def test_authored_metadata_and_scope(self):
        authored = MODULE + 'say score of 1.\nif 1 is 2, stop the program.\n'
        source = authored + "repeat 1 times\n  skip this one.\n  stop the loop.\nthat's all.\n"
        def spans(prog):
            return {getattr(node, f"authored_{role}") for node in walk_stmts(prog)
                    if isinstance(node, (Break, Continue))
                    for role in ("break", "continue") if hasattr(node, f"authored_{role}")}
        ordinary = engc.compile_source(source, "local.eng")
        self.assertEqual(spans(ordinary.prog), set())
        traced = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))
        nodes = list(walk_stmts(traced.prog))
        self.assertTrue(any(isinstance(node, Exit) and not hasattr(node, "authored_exit") for node in nodes))
        self.assertEqual(sum(isinstance(node, (Break, Continue)) for node in nodes), 4)
        expected = {((4, 36), (4, 49)), ((4, 82), (4, 95))}
        self.assertEqual(spans(traced.prog), expected)
        self.assertEqual(spans(clone_body(traced.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(*flags):
                result = subprocess.run([*compiler, "test", "main.eng", *flags],
                                        cwd=root, env=env, capture_output=True, text=True, timeout=25)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result

            def point(span, tag, hit):
                branch = tag in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": tag}, hit=hit)

            for extra, visited in (("", False), (SECOND, True)):
                (root / "main.eng").write_text(MAIN + extra, encoding="utf-8")
                self.assertIn("PASS All", run().stdout)
                assign = [point([2, 3, 2, 17], "assign", True),
                          point([3, 3, 3, 26], "for_range", True)]
                skips = [point([4, 36, 4, 49], "continue", visited)]
                stops = [point([4, 82, 4, 95], "break", visited)]
                first_if = [point([4, 5, 4, 34], "else", True), point([4, 5, 4, 34], "then", visited)]
                second_if = [point([4, 51, 4, 80], "else", True), point([4, 51, 4, 80], "then", visited)]
                addition = [point([5, 5, 5, 19], "add_number", True)]
                returns = [point([7, 3, 7, 18], "return", True)]
                for mode, rows in [("statement", assign + skips + stops + addition + returns),
                                   ("source", assign + first_if + skips + second_if + stops + addition + returns),
                                   ("return", returns)]:
                    report = json.loads(run(f"--{mode}-coverage-preview").stderr)
                    self.assertEqual(report, dict(version=2, format=f"plain-{mode}-coverage-preview",
                                                  complete=True, points=rows))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_LOOP_CONTROL_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
