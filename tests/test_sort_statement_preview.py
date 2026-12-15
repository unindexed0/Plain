"""Direct selected SORT only, with full keyed/direction spans."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Sort, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set items to 3 and 1 and 2.
  say "α". sort items.
  set words to "zz", "a" and "bbb".
  if the number is 1, sort words by the length of each from highest to lowest.
  give back item 1 of items plus the length of item 1 of words.
that's all.
'''
FIRST = 'use "local.eng".\ntest "Default": expect score of 0 to be 3.\n'
SECOND = 'test "Keyed": expect score of 1 to be 4.\n'
CAUGHT = '''to find outcome of a number
  set words to "" and "a".
  try the following
    sort words by the number divided by the length of each.
  if something goes wrong
    give back 9.
  that's all.
  give back 0.
that's all.
test "Caught key error": expect outcome of 1 to be 9.
'''
NATIVE = Path(os.getenv("PLAIN_SORT_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class SortPreview(unittest.TestCase):
    def test_origins_clone_and_generated_tail(self):
        authored = MODULE + 'say score of 0.\n'
        source = authored + 'set tail to 2 and 1.\nsort tail.\n'
        ordinary = engc.compile_source(source, "local.eng")
        compiled = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(compiled))

        def spans(prog):
            return {node.authored_sort for node in walk_stmts(prog)
                    if isinstance(node, Sort) and hasattr(node, "authored_sort")}

        self.assertEqual(sum(isinstance(node, Sort) for node in walk_stmts(compiled.prog)), 3)
        self.assertEqual(spans(ordinary.prog), set())
        expected = {((3, 12), (3, 22)), ((5, 23), (5, 78))}
        self.assertEqual(spans(compiled.prog), expected)
        self.assertEqual(spans(clone_body(compiled.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(*args):
                return subprocess.run([*compiler, *args], cwd=root, env=env,
                                      capture_output=True, text=True, timeout=60)

            def point(span, label, hit=True):
                branch = label in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": label}, hit=hit)

            for extra, entered in (("", False), (SECOND, True)):
                (root / "main.eng").write_text(FIRST + extra, encoding="utf-8")
                leading = [point([2, 3, 2, 29], "assign"), point([3, 3, 3, 10], "print"),
                           point([3, 12, 3, 22], "sort"), point([4, 3, 4, 35], "assign")]
                branch = [point([5, 3, 5, 21], "else"), point([5, 3, 5, 21], "then", entered)]
                trailing = [point([5, 23, 5, 78], "sort", entered), point([6, 3, 6, 63], "return")]
                for mode, points in (("source", leading + branch + trailing),
                                     ("statement", leading + trailing), ("return", trailing[-1:])):
                    result = run("test", "main.eng", f"--{mode}-coverage-preview")
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    self.assertEqual(json.loads(result.stderr),
                        dict(version=2, format=f"plain-{mode}-coverage-preview", complete=True, points=points))
                    if mode != "return":
                        self.assertEqual("not covered: local.eng:5:23 (sort)" in result.stdout, not entered)

            (root / "caught.eng").write_text(CAUGHT, encoding="utf-8")
            result = run("test", "caught.eng", "--source-coverage-preview")
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            report = json.loads(result.stderr)
            self.assertTrue(report["complete"])
            self.assertEqual([row for row in report["points"] if row.get("statement") == "sort"],
                             [dict(file="caught.eng", span=[4, 5, 4, 59], kind="statement", statement="sort", hit=True)])

            (root / "invalid.eng").write_text("sort 7.\n", encoding="utf-8")
            result = run("check", "invalid.eng")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Only lists can be sorted or reversed", result.stderr)

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_SORT_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
