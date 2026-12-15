"""Only the selected built-in cancel-pending sentence contributes a point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Builtin, CallStmt, Eval, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set job to (the number plus 40), in the background.
  wait for job.
  say "α". cancel pending job. cancel pending job if the number is 2.
  give back the result of job.
that's all.
'''
SHADOWED = '''to cancel pending a value.
  say value.
that's all.
to find score of a number
  cancel pending the number.
  give back the number.
that's all.
'''
FIRST = 'use "local.eng".\ntest "Completed": expect score of 1 to be 41.\n'
SECOND = 'test "Guarded": expect score of 2 to be 42.\n'
SPANS = ([4, 12, 4, 30], [4, 32, 4, 50])
NATIVE = Path(os.getenv("PLAIN_CANCEL_PENDING_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class CancelPendingPreview(unittest.TestCase):
    maxDiff = None

    def test_origin_clone_and_shadowed_generated_exclusions(self):
        authored = MODULE + 'say score of 1.\n'
        source = authored + 'set generated to 1, in the background.\ncancel pending generated.\n'
        plain = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(plain), engc.emit_llvm(captured))

        def spans(prog):
            nodes = [s for s in walk_stmts(prog) if isinstance(s, Eval) and isinstance(s.expr, Builtin)
                     and s.expr.name == "cancel_pending"]
            self.assertEqual(len(nodes), 3)
            return {(*s.authored_cancel_pending[0], *s.authored_cancel_pending[1])
                    for s in nodes if hasattr(s, "authored_cancel_pending")}

        self.assertEqual(spans(plain.prog), set())
        self.assertEqual(spans(captured.prog), set(map(tuple, SPANS)))
        self.assertEqual(spans(clone_body(captured.prog, "old", "new")), set(map(tuple, SPANS)))

        shadow = SHADOWED + 'say score of 1.\n'
        program = engc.compile_source(shadow, "local.eng", authored_through=SHADOWED.count("\n"))
        nodes = list(walk_stmts(program.prog))
        self.assertTrue(any(isinstance(s, CallStmt) for s in nodes))
        self.assertFalse(any(hasattr(s, "authored_cancel_pending") for s in nodes))

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local = root / "local.eng"
            local.write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, *flags):
                (root / "main.eng").write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result

            ordinary = run(FIRST + SECOND)
            self.assertIn("PASS Completed", ordinary.stdout)
            self.assertIn("PASS Guarded", ordinary.stdout)
            for mode in ("statement", "source", "return"):
                for extra, guarded in (("", False), (SECOND, True)):
                    result = run(FIRST + extra, f"--{mode}-coverage-preview")
                    report = json.loads(result.stderr)
                    self.assertTrue(report["complete"])
                    expected = [] if mode == "return" else [
                        dict(file="local.eng", span=span, kind="statement", statement="cancel_pending", hit=hit)
                        for span, hit in zip(SPANS, (True, guarded))
                    ]
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "cancel_pending"],
                                     expected)

            local.write_text(SHADOWED, encoding="utf-8")
            source = 'use "local.eng".\ntest "Shadowed": expect score of 1 to be 1.\n'
            result = run(source, "--source-coverage-preview")
            self.assertTrue(json.loads(result.stderr)["complete"])
            self.assertFalse(any(p.get("statement") == "cancel_pending" for p in json.loads(result.stderr)["points"]))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_CANCEL_PENDING_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
