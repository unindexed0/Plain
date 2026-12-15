"""Only physically authored block TRY openers report statement entry."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Try, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  try the following.
    if the number is 0, fail with "caught α".
  if something goes wrong
    give back 9.
  that's all.
  try to say "inline", and if that fails, say the error.
  do the following as one change.
    set subtotal to 1.
  that's all.
  give back 4.
that's all.
'''
EARLY = '''try this.
  fail with "outer".
if something goes wrong
  fail with "uncaught β".
that's all.
'''
MAIN = 'use "local.eng".\ntest "Caught": expect score of 0 to be 9.\n'
NATIVE = Path(os.getenv("PLAIN_TRY_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class AuthoredBlockTryPreview(unittest.TestCase):
    def test_metadata_does_not_change_ordinary_llvm(self):
        authored = MODULE + 'say score of 1.\n'
        source = authored + 'try this.\n  say "generated".\nthat\'s all.\n'
        ordinary = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(captured))

        def spans(prog):
            nodes = [s for s in walk_stmts(prog) if isinstance(s, Try)]
            self.assertEqual(len(nodes), 4)
            return [s.authored_try for s in nodes if hasattr(s, "authored_try")]

        self.assertEqual(spans(ordinary.prog), [])
        self.assertEqual(spans(captured.prog), [((2, 3), (2, 20))])
        self.assertEqual(spans(clone_body(captured.prog, "old", "new")), [((2, 3), (2, 20))])

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, flag, code=0):
                (root / "main.eng").write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", flag], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                return result.stdout, json.loads(result.stderr)

            def point(span, label, hit):
                branch = label in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": label}, hit=hit)

            for mode in ("statement", "source"):
                flag = f"--{mode}-coverage-preview"
                for extra, normal in (("", False),
                                      ('test "Normal": expect score of 1 to be 4.\n', True)):
                    stdout, report = run(MAIN + extra, flag)
                    self.assertIn("PASS Caught", stdout)
                    points = [point([2, 3, 2, 20], "try", True)]
                    if mode == "source":
                        points += [point([3, 5, 3, 23], "else", normal), point([3, 5, 3, 23], "then", True)]
                    points += [point([3, 25, 3, 45], "fail", True),
                               point([5, 5, 5, 16], "return", True),
                               point([7, 10, 7, 22], "print", normal),
                               point([7, 43, 7, 56], "print", False),
                               point([9, 5, 9, 22], "assign", normal),
                               point([11, 3, 11, 14], "return", normal)]
                    self.assertEqual(report, dict(version=2, format=f"plain-{mode}-coverage-preview",
                                                  complete=True, points=points))
                _, broken = run(MAIN.replace('test "Caught"', EARLY + 'test "Caught"'), flag, 1)
                self.assertEqual(broken, dict(report, complete=False, points=[]))

            _, legacy = run(MAIN, "--return-coverage-preview")
            self.assertEqual([p["statement"] for p in legacy["points"]], ["return", "return"])

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_TRY_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
