"""Explicit numeric range headers, independent of traversal or generated IR."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import ForRange, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set tally to 0.
  say "α". for every item from 1 to the number, add item to tally.
  for every n from the number down to 1
    set tally to tally plus n.
  that's all.
  set filtered to n for every n in (1 and 2) where n is more than 0.
  if the number is 2, for every m from 1 to 2, say m.
  give back tally plus the number of items in filtered.
that's all.
'''
FIRST = 'use "local.eng".\ntest "Empty": expect score of 0 to be 2.\n'
SECOND = 'test "Nonempty": expect score of 2 to be 8.\n'
SINGLE = 'test "One bound": expect score of 1 to be 4.\n'
BOUNDS = '''to find boundary of a number
  fail with "bound".
  give back the number.
that's all.
to find score of a number
  try the following
    for each n from 1 down to boundary of the number, say n.
  if something goes wrong
    give back 7.
  that's all.
  give back 0.
that's all.
test "Bound": expect score of 1 to be 7.
'''
NATIVE = Path(os.getenv("PLAIN_FOR_RANGE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class ForRangePreview(unittest.TestCase):
    def test_scope_generated_tail_and_clone(self):
        source = MODULE + 'say score of 0.\nfor every n from 2 to 1, say n.\n'

        def spans(prog):
            return {node.authored_for_range for node in walk_stmts(prog)
                    if isinstance(node, ForRange) and hasattr(node, "authored_for_range")}

        self.assertEqual(spans(engc.compile_source(source, "range.eng").prog), set())
        program = engc.compile_source(source, "range.eng", authored_through=MODULE.count("\n"))
        self.assertEqual(sum(isinstance(node, ForRange) for node in walk_stmts(program.prog)), 4)
        expected = {((3, 12), (3, 47)), ((4, 3), (4, 40)), ((8, 23), (8, 46))}
        self.assertEqual(spans(program.prog), expected)
        self.assertEqual(spans(clone_body(program.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def point(span, tag, hit=True):
                branch = tag in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": tag}, hit=hit)

            for extra, has_item, guarded in (("", False, False), (SINGLE, True, False),
                                             (SECOND, True, True)):
                (root / "main.eng").write_text(FIRST + extra, encoding="utf-8")
                leading = [
                    point([2, 3, 2, 17], "assign"),
                    point([3, 3, 3, 10], "print"),
                    point([3, 12, 3, 47], "for_range"),
                    point([3, 49, 3, 66], "add_number", has_item),
                    point([4, 3, 4, 40], "for_range"),
                    point([5, 5, 5, 30], "assign", has_item),
                    point([7, 3, 7, 68], "assign"),
                ]
                branches = [point([8, 3, 8, 21], "else"), point([8, 3, 8, 21], "then", guarded)]
                trailing = [point([8, 23, 8, 46], "for_range", guarded),
                            point([8, 48, 8, 53], "print", guarded), point([9, 3, 9, 55], "return")]
                for mode, expected in (("source", leading + branches + trailing),
                                       ("statement", leading + trailing), ("return", trailing[-1:])):
                    result = subprocess.run([*compiler, "test", "main.eng", f"--{mode}-coverage-preview"],
                                            cwd=root, env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    self.assertEqual(json.loads(result.stderr),
                        dict(version=2, format=f"plain-{mode}-coverage-preview", complete=True, points=expected))
                    if mode != "return":
                        self.assertEqual("not covered: local.eng:8:23 (for_range)" in result.stdout, not guarded)

            # The alias and the complete descending header are entered even
            # when evaluating the end bound raises before the body.
            (root / "main.eng").write_text(BOUNDS, encoding="utf-8")
            result = subprocess.run([*compiler, "test", "main.eng", "--source-coverage-preview"],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            expected = [
                dict(file="main.eng", span=span, kind="statement", statement=role, hit=hit)
                for span, role, hit in [
                    ([2, 3, 2, 20], "fail", True), ([3, 3, 3, 23], "return", False),
                    ([6, 3, 6, 20], "try", True),
                    ([7, 5, 7, 53], "for_range", True), ([7, 55, 7, 60], "print", False),
                    ([9, 5, 9, 16], "return", True),
                    ([11, 3, 11, 14], "return", False),
                ]
            ]
            self.assertEqual(json.loads(result.stderr), dict(version=2, format="plain-source-coverage-preview",
                                                              complete=True, points=expected))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_FOR_RANGE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
