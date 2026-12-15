"""Direct ADD only when the selected typed AST mutates a list."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import AddTo, WriteFile, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set guests to "α" and "β".
  set total to 0. set note to "x".
  add "γ" to guests. add 1 to total. add "y" to note.
  add "file only" to file "out.txt".
  add "δ" to guests if the number is 2.
  give back the number of items in guests plus total.
that's all.
'''
MAIN = 'use "local.eng".\ntest "Small": expect score of 1 to be 4.\n'
SECOND = 'test "Large": expect score of 2 to be 5.\n'
NATIVE = Path(os.getenv("PLAIN_ADD_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class AddPreview(unittest.TestCase):
    def test_typed_scope_and_clone(self):
        source = MODULE + 'say score of 1.\nset generated to "x" and "y".\nadd "tail" to generated.\n'
        def spans(prog):
            return {node.authored_add_candidate for node in walk_stmts(prog)
                    if isinstance(node, AddTo) and node.kind == "list" and hasattr(node, "authored_add_candidate")}
        ordinary = engc.compile_source(source, "local.eng")
        self.assertEqual(spans(ordinary.prog), set())
        traced = engc.compile_source(source, "local.eng", authored_through=MODULE.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))
        nodes = list(walk_stmts(traced.prog))
        self.assertTrue(any(isinstance(node, WriteFile) and node.append
                            and not hasattr(node, "authored_add_candidate") for node in nodes))
        for kind in ("num", "text"):
            self.assertTrue(any(isinstance(node, AddTo) and node.kind == kind for node in nodes))
        self.assertTrue(any(isinstance(node, AddTo) and node.kind == "list"
                            and not hasattr(node, "authored_add_candidate") for node in nodes))
        expected = {((4, 3), (4, 20)), ((6, 3), (6, 20))}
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
                self.assertFalse((root / "out.txt").exists())
                return result

            def point(span, tag, hit):
                branch = tag in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": tag}, hit=hit)

            for extra, covered in (("", False), (SECOND, True)):
                (root / "main.eng").write_text(MAIN + extra, encoding="utf-8")
                self.assertIn("PASS Small", run().stdout)
                sets = [point(span, "assign", True) for span in ([2, 3, 2, 28], [3, 3, 3, 17], [3, 19, 3, 34])]
                adds = [point([4, 3, 4, 20], "add", True),
                        point([4, 22, 4, 36], "add_number", True),
                        point([5, 3, 5, 36], "append_file", True),
                        point([6, 3, 6, 20], "add", covered)]
                branches = [point([6, 21, 6, 39], "else", True), point([6, 21, 6, 39], "then", covered)]
                returns = [point([7, 3, 7, 53], "return", True)]
                for mode, rows in [("statement", sets + adds + returns), ("source", sets + adds + branches + returns),
                                   ("return", returns)]:
                    report = json.loads(run(f"--{mode}-coverage-preview").stderr)
                    self.assertEqual(report, dict(version=2, format=f"plain-{mode}-coverage-preview",
                                                  complete=True, points=rows))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_ADD_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
