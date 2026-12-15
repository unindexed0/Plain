"""Only timed WAIT statements report entry, not job waits or commands."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Await, Builtin, CallStmt, Eval, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to measure wait.
  say "Command".
that's all.
to find score of a number
  set job to 42, in the background.
  wait for job.
  measure wait.
  say "α". wait 0 milliseconds. pause for 0 milliseconds if the number is 1.
  try the following
    if the number is 2, wait (1 divided by (the number minus 2)) milliseconds.
  if something goes wrong
    give back 9.
  that's all.
  give back the result of job.
that's all.
'''
CASES = (
    'test "Base": expect score of 0 to be 42.\n',
    'test "Guarded": expect score of 1 to be 42.\n',
    'test "Caught duration": expect score of 2 to be 9.\n',
)
SPANS = ([8, 12, 8, 31], [8, 33, 8, 57], [10, 25, 10, 78])
NATIVE = Path(os.getenv("PLAIN_WAIT_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class TimedWaitPreview(unittest.TestCase):
    maxDiff = None

    def test_only_explicit_timed_wait_survives_clone(self):
        authored = MODULE + 'say score of 0.\n'
        source = authored + 'wait 0 milliseconds.\n'
        ordinary = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(captured))

        def spans(prog):
            nodes = list(walk_stmts(prog))
            self.assertTrue(any(isinstance(s, CallStmt) for s in nodes))
            self.assertTrue(any(isinstance(s, Eval) and isinstance(s.expr, Await) for s in nodes))
            waits = [s for s in nodes if isinstance(s, Eval) and isinstance(s.expr, Builtin) and s.expr.name == "wait"]
            self.assertEqual(len(waits), 4)
            marked = [s for s in nodes if hasattr(s, "authored_wait")]
            self.assertTrue(all(s in waits for s in marked))
            return {(*s.authored_wait[0], *s.authored_wait[1]) for s in marked}

        self.assertEqual(spans(ordinary.prog), set())
        self.assertEqual(spans(captured.prog), set(map(tuple, SPANS)))
        self.assertEqual(spans(clone_body(captured.prog, "old", "new")), set(map(tuple, SPANS)))

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="2")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(count, *flags):
                (root / "main.eng").write_text('use "local.eng".\n' + "".join(CASES[:count]), encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result

            self.assertIn("PASS Caught duration", run(3).stdout)
            for mode in ("statement", "source", "return"):
                for count in (1, 3):
                    result = run(count, f"--{mode}-coverage-preview")
                    report = json.loads(result.stderr)
                    self.assertTrue(report["complete"])
                    expected = [] if mode == "return" else [
                        dict(file="local.eng", span=span, kind="statement", statement="wait", hit=hit)
                        for span, hit in zip(SPANS, (True, count == 3, count == 3))
                    ]
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "wait"], expected)

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_WAIT_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
