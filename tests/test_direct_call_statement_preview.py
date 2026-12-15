"""The selected caller statement enters before evaluating arguments."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import CallStmt, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''set tally to 0.
to record a number
  say "Entered command".
  set tally to the number.
that's all.
to find score of a number
  try the following
    say "α". record (2 divided by the number).
    record 7 if the number is 2.
  if something goes wrong
    give back 9.
  that's all.
  give back tally.
that's all.
'''
DISPATCH = """an animal has a name.
a dog is a kind of animal.
to describe an animal, say the name of the animal.
to describe a dog, say the name of the dog.
set pet to a new dog with name "Rex".
describe pet.
"""
FIRST = 'use "local.eng".\ntest "Caught operand": expect score of 0 to be 9.\n'
SECOND = 'test "Entered once": expect score of 1 to be 2.\n'
THIRD = 'test "Entered twice": expect score of 2 to be 7.\n'
CALLS = ([8, 14, 8, 46], [9, 5, 9, 13])
NATIVE = Path(os.getenv("PLAIN_DIRECT_CALL_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class DirectCallPreview(unittest.TestCase):
    maxDiff = None

    def test_clone_and_generated_calls(self):
        authored = MODULE + 'say score of 1.\n'
        source = authored + 'record 42.\n'
        ordinary = engc.compile_source(source, "local.eng")
        traced = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))

        def spans(prog):
            nodes = list(walk_stmts(prog))
            self.assertEqual(sum(isinstance(s, CallStmt) for s in nodes), 3)
            marked = [s for s in nodes if hasattr(s, "authored_call")]
            self.assertTrue(all(isinstance(s, CallStmt) for s in marked))
            return {(*s.authored_call[0], *s.authored_call[1]) for s in marked}

        self.assertEqual(spans(ordinary.prog), set())
        self.assertEqual(spans(traced.prog), set(map(tuple, CALLS)))
        self.assertEqual(spans(clone_body(traced.prog, "old", "new")), set(map(tuple, CALLS)))

    def test_actual_generated_dispatch_calls_are_not_origins(self):
        program = engc.compile_source(DISPATCH, "dispatch.eng", authored_through=DISPATCH.count("\n"))
        nodes = [s for s in walk_stmts(program.prog) if isinstance(s, CallStmt)]
        self.assertEqual(len(nodes), 3)
        self.assertEqual([s.authored_call for s in nodes if hasattr(s, "authored_call")],
                         [((6, 1), (6, 13))])

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, *flags):
                (root / "main.eng").write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result

            ordinary = run(FIRST + SECOND + THIRD)
            self.assertIn("PASS Caught operand", ordinary.stdout)
            self.assertIn("PASS Entered twice", ordinary.stdout)

            def point(span, tag, hit):
                return dict(file="local.eng", span=span, kind="statement", statement=tag, hit=hit)

            for mode in ("statement", "source", "return"):
                for source, entered, second in ((FIRST, False, False), (FIRST + SECOND, True, False),
                                                (FIRST + SECOND + THIRD, True, True)):
                    result = run(source, f"--{mode}-coverage-preview")
                    report = json.loads(result.stderr)
                    self.assertTrue(report["complete"])
                    expected = [] if mode == "return" else [
                        point(CALLS[0], "call", True), point(CALLS[1], "call", second)]
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "call"], expected)
                    if mode != "return":
                        callee = [p for p in report["points"] if p["span"][0] in (3, 4)]
                        self.assertEqual(callee, [
                            point([3, 3, 3, 24], "print", entered), point([4, 3, 4, 26], "assign", entered)])

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_DIRECT_CALL_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
