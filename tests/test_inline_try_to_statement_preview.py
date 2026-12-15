"""Only supported physical child statements of direct inline TRY_TO report."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Fail, Print, Try, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

RED = 'try to fail with "α", and if that fails, say "caught".\n'
SOURCE = RED + '''try to say "normal", and if that fails, say "miss".
try to say "lowered" 2 times, and if that fails, say "unused".
try to say "guarded" if 1 is 1, and if that fails, say "not entered".
if 1 is 1, say "legacy".
to find chosen of a number
  try to give back the number, and if that fails, say "error".
  give back 3.
that's all.
'''
TESTS = 'test "Completed": expect chosen of 7 to be 7.\n'
NATIVE = Path(os.getenv("PLAIN_INLINE_TRY_TO_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class InlineTryToPreview(unittest.TestCase):
    maxDiff = None

    def test_generated_tail_and_lowered_wrapper_are_unmarked(self):
        source = RED + 'try to say "lowered" 2 times.\ntry to fail with "tail", and if that fails, say "generated".\n'
        ordinary = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=2)
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(captured))

        def spans(prog):
            nodes = list(walk_stmts(prog))
            self.assertEqual(sum(isinstance(s, Try) for s in nodes), 3)
            self.assertFalse(any(hasattr(s, "authored_try") for s in nodes))
            return [
                getattr(s, name) for s in nodes for cls, name in [(Fail, "authored_fail"), (Print, "authored_print")]
                if isinstance(s, cls) and hasattr(s, name)
            ]

        expected = [((1, 8), (1, 21)), ((1, 42), (1, 54))]
        self.assertEqual(spans(ordinary.prog), [])
        self.assertEqual(spans(captured.prog), expected)
        self.assertEqual(spans(clone_body(captured.prog, "old", "new")), expected)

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
                points = [p for p in report["points"] if p["kind"] == "statement"]
                expected = [
                    ([1, 8, 1, 21], "fail", True), ([1, 42, 1, 54], "print", True),
                    ([2, 8, 2, 20], "print", True), ([2, 41, 2, 51], "print", False),
                    ([3, 50, 3, 62], "print", False),
                    ([4, 8, 4, 21], "print", True), ([4, 52, 4, 69], "print", False),
                    ([5, 12, 5, 24], "print", True), ([7, 51, 7, 62], "print", False),
                    ([8, 3, 8, 14], "return", False),
                ]
                self.assertEqual(points, [dict(file="main.eng", span=span, kind="statement", statement=role, hit=hit)
                                          for span, role, hit in expected])
                self.assertTrue(all(p["span"][0] == 5 for p in report["points"] if p["kind"] == "branch"))
            only_return = json.loads(run("--return-coverage-preview").stderr)
            self.assertEqual([p["span"] for p in only_return["points"]], [[8, 3, 8, 14]])
            run(chosen=dict(env, PLAIN_UNIT_COVERAGE="v1.json"))
            self.assertEqual([p["span"] for p in json.loads((root / "v1.json").read_bytes())["points"]],
                             [[5, 1, 5, 10], [5, 1, 5, 10]])

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_INLINE_TRY_TO_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
