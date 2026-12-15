"""Direct WHILE/AS LONG AS only; other loop grammar remains distinguishable."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import While, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set tally to 0.
  say "α". while tally is less than the number, set tally to tally plus 1.
  as long as tally is less than 0
    say "not reached".
  that's all.
  do the following while tally is less than 0, say "lowered".
  keep doubling tally until tally is at least 0.
  do the following until tally is at least 0, say "until".
  give back tally.
that's all.
'''
MAIN = 'use "local.eng".\ntest "Zero": expect score of 0 to be 0.\n'
SECOND = 'test "More": expect score of 2 to be 2.\n'
NATIVE = Path(os.getenv("PLAIN_WHILE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class DirectWhilePreview(unittest.TestCase):
    def test_authored_scope_and_clone(self):
        source = MODULE + 'say score of 0.\nwhile 1 is 2, say "generated".\n'

        def loops(prog):
            return [node for node in walk_stmts(prog) if isinstance(node, While)]

        def spans(prog, arm):
            attr = f"authored_{arm}"
            return {getattr(node, attr) for node in loops(prog) if hasattr(node, attr)}

        self.assertEqual(spans(engc.compile_source(source, "local.eng").prog, "while"), set())
        prog = engc.compile_source(source, "local.eng", authored_through=MODULE.count("\n")).prog
        self.assertEqual(len(loops(prog)), 6)
        expected = {((3, 12), (3, 47)), ((4, 3), (4, 34))}
        self.assertEqual(spans(prog, "while"), expected)
        self.assertEqual(spans(prog, "until"), {((9, 3), (9, 45))})
        self.assertEqual(spans(clone_body(prog, "old", "new"), "while"), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def expected(visited):
                return [dict(file="local.eng", span=span, kind="statement", statement=kind, hit=hit)
                        for span, kind, hit in [
                            ([2, 3, 2, 17], "assign", True),
                            ([3, 3, 3, 10], "print", True),
                            ([3, 12, 3, 47], "while", True),
                            ([3, 49, 3, 74], "assign", visited),
                            ([4, 3, 4, 34], "while", True),
                            ([5, 5, 5, 22], "print", False),
                            ([9, 3, 9, 45], "until", True),
                            ([9, 47, 9, 58], "print", False),
                            ([10, 3, 10, 18], "return", True),
                        ]]

            for extra, visited in (("", False), (SECOND, True)):
                (root / "main.eng").write_text(MAIN + extra, encoding="utf-8")
                points = expected(visited)
                for mode, rows in [("source", points), ("statement", points), ("return", points[-1:])]:
                    result = subprocess.run([*compiler, "test", "main.eng", f"--{mode}-coverage-preview"],
                                            cwd=root, env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    self.assertEqual(json.loads(result.stderr), dict(version=2,
                        format=f"plain-{mode}-coverage-preview", complete=True, points=rows))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_WHILE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
