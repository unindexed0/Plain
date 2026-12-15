"""Block ON_ERROR records a direct physical action, never a synthetic binding."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Assign, Builtin, Print, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

SOURCE = '''try the following.
  say "α". fail with "boom".
on error, say "caught".
try the following.
  say "normal".
if something goes wrong, say "unused".
to find score of a number
  try the following
    fail with "return".
  on error, give back 9.
  give back the number.
that's all.
if 1 is 1, say "legacy".
'''
TESTS = 'test "Completed": expect score of 7 to be 9.\n'
TYPED = '''a payment has a code (number).
set detail to a new payment with code 42.
try the following
  fail with "declined" carrying detail.
on error payment as issue
  say the code of issue.
that's all.
'''
GEN = '''try the following
  fail with "tail".
on error, say "generated".
'''
NATIVE = Path(os.getenv("PLAIN_INLINE_ON_ERROR_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class InlineOnErrorPreview(unittest.TestCase):
    maxDiff = None

    def test_typed_binding_and_generated_handler_are_not_authored(self):
        authored = SOURCE + TYPED
        program = engc.compile_source(authored + GEN, "local.eng", authored_through=authored.count("\n"))

        def spans(prog):
            nodes = list(walk_stmts(prog))
            bindings = [s for s in nodes if isinstance(s, Assign) and isinstance(s.expr, Builtin)
                        and s.expr.name == "catch_record"]
            self.assertEqual(len(bindings), 1)
            self.assertFalse(hasattr(bindings[0], "authored_assign"))
            return [s.authored_print for s in nodes if isinstance(s, Print) and hasattr(s, "authored_print")]

        expected = [((2, 3), (2, 10)), ((3, 11), (3, 23)), ((5, 3), (5, 15)), ((6, 26), (6, 38)),
                    ((13, 12), (13, 24)), ((19, 3), (19, 24))]
        self.assertEqual(spans(program.prog), expected)
        self.assertEqual(spans(clone_body(program.prog, "a", "b")), expected)
        ordinary = engc.compile_source(authored + GEN, "local.eng")
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(program))

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "main.eng").write_text(SOURCE + TESTS, encoding="utf-8")
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="2")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(*flags, chosen=None):
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=chosen or env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result

            self.assertIn("PASS Completed", run().stdout)
            for mode in ("statement", "source"):
                report = json.loads(run(f"--{mode}-coverage-preview").stderr)
                self.assertTrue(report["complete"])
                self.assertEqual([p for p in report["points"] if p["span"][0] in (3, 6)], [
                    dict(file="main.eng", span=span, kind="statement", statement="print", hit=hit)
                    for span, hit in [([3, 11, 3, 23], True), ([6, 26, 6, 38], False)]
                ])
            legacy = json.loads(run("--return-coverage-preview").stderr)
            self.assertEqual([p["span"] for p in legacy["points"]], [[11, 3, 11, 23]])
            run(chosen=dict(env, PLAIN_UNIT_COVERAGE="v1.json"))
            self.assertEqual([p["span"] for p in json.loads((root / "v1.json").read_bytes())["points"]],
                             [[13, 1, 13, 10], [13, 1, 13, 10]])

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_INLINE_ON_ERROR_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
