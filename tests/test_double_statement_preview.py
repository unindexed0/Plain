"""A scalar DOUBLE has its own authored origin, not any multiply assignment."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Assign, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set total to the number.
  set extra to 8.
  say "α". double total. halve extra. set extra to extra times 2.
  double total if the number is 2.
  give back total plus extra.
that's all.
'''
MAIN = 'use "local.eng".\ntest "Small": expect score of 1 to be 10.\n'
SECOND = 'test "Large": expect score of 2 to be 16.\n'
NATIVE = Path(os.getenv("PLAIN_DOUBLE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class DoublePreview(unittest.TestCase):
    def test_authored_span_and_clone_ignore_field_and_generated_doubling(self):
        source = MODULE + '''say score of 1.
a counter has a tally (number).
set box to a new counter with tally 2.
double the tally of box.
set generated to 1.
double generated.
'''
        def spans(prog):
            return {node.authored_double for node in walk_stmts(prog)
                    if isinstance(node, Assign) and hasattr(node, "authored_double")}
        ordinary = engc.compile_source(source, "local.eng")
        self.assertEqual(spans(ordinary.prog), set())
        traced = engc.compile_source(source, "local.eng", authored_through=MODULE.count("\n") + 4)
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))
        expected = {((4, 12), (4, 24)), ((5, 3), (5, 15))}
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

            for extra, covered in (("", False), (SECOND, True)):
                (root / "main.eng").write_text(MAIN + extra, encoding="utf-8")
                self.assertIn("PASS Small", run().stdout)
                statements = [point(span, tag, hit) for span, tag, hit in [
                    ([2, 3, 2, 26], "assign", True), ([3, 3, 3, 17], "assign", True),
                    ([4, 3, 4, 10], "print", True), ([4, 12, 4, 24], "double", True),
                    ([4, 26, 4, 37], "halve", True), ([4, 39, 4, 65], "assign", True), ([5, 3, 5, 15], "double", covered),
                ]]
                branches = [point([5, 16, 5, 34], "else", True), point([5, 16, 5, 34], "then", covered)]
                returns = [point([6, 3, 6, 29], "return", True)]
                for mode, rows in [("statement", statements + returns),
                                   ("source", statements + branches + returns), ("return", returns)]:
                    report = json.loads(run(f"--{mode}-coverage-preview").stderr)
                    self.assertEqual(report, dict(version=2, format=f"plain-{mode}-coverage-preview",
                                                  complete=True, points=rows))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_DOUBLE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
