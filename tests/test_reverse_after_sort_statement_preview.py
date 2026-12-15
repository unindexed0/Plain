"""Explicit list reversal is separate from authored descending SORT."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Reverse, Sort, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set items to 1 and 2 and 3.
  say "α". reverse items. if the number is 1, reverse items.
  set spare to 1 and 2.
  sort spare from highest to lowest.
  give back item 1 of items plus item 1 of spare.
that's all.
'''
FIRST = 'use "local.eng".\ntest "One reverse": expect score of 0 to be 5.\n'
SECOND = 'test "Two reverses": expect score of 1 to be 3.\n'
NATIVE = Path(os.getenv("PLAIN_REVERSE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class ReverseAfterSortPreview(unittest.TestCase):
    def test_origins_clone_and_generated_tail(self):
        authored = MODULE + 'say score of 0.\n'
        source = authored + 'set tail to 1 and 2.\nreverse tail.\n'
        ordinary = engc.compile_source(source, "local.eng")
        compiled = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(compiled))

        def spans(prog):
            return {node.authored_reverse for node in walk_stmts(prog)
                    if isinstance(node, Reverse) and hasattr(node, "authored_reverse")}

        nodes = list(walk_stmts(compiled.prog))
        self.assertEqual(sum(isinstance(node, Reverse) for node in nodes), 3)
        self.assertEqual(sum(isinstance(node, Sort) for node in nodes), 1)
        self.assertEqual(spans(ordinary.prog), set())
        expected = {((3, 12), (3, 25)), ((3, 47), (3, 60))}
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
                           point([3, 12, 3, 25], "reverse")]
                branch = [point([3, 27, 3, 45], "else"), point([3, 27, 3, 45], "then", entered)]
                trailing = [point([3, 47, 3, 60], "reverse", entered), point([4, 3, 4, 23], "assign"),
                            point([5, 3, 5, 36], "sort"), point([6, 3, 6, 49], "return")]
                for mode, points in (("source", leading + branch + trailing),
                                     ("statement", leading + trailing), ("return", trailing[-1:])):
                    result = run("test", "main.eng", f"--{mode}-coverage-preview")
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    self.assertEqual(json.loads(result.stderr),
                        dict(version=2, format=f"plain-{mode}-coverage-preview", complete=True, points=points))
                    if mode != "return":
                        self.assertEqual("not covered: local.eng:3:47 (reverse)" in result.stdout, not entered)

            (root / "invalid.eng").write_text("reverse 7.\n", encoding="utf-8")
            result = run("check", "invalid.eng")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Only lists can be sorted or reversed", result.stderr)

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_REVERSE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
