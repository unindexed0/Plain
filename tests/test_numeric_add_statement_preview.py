"""Only direct ADD to a typed scalar variable gets a numeric role."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import AddTo, Field, Var, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set total to 4.
  say "α". add 2 to total. add 3 to total if the number is 1.
  try the following
    if the number is 2, add (8 divided by (the number minus 2)) to total.
  if something goes wrong
    give back total plus 10.
  that's all.
  give back total.
that's all.
'''
CONTROLS = '''a counter has a tally (number).
set box to a new counter with tally 2.
add 4 to the tally of box.
set guests to "a" and "b".
add "c" to guests.
set note to "a".
add "b" to note.
'''
CASES = (
    'test "Base": expect score of 0 to be 6.\n',
    'test "Guarded": expect score of 1 to be 9.\n',
    'test "Caught": expect score of 2 to be 16.\n',
)
SPANS = ([3, 12, 3, 26], [3, 28, 3, 42], [5, 25, 5, 73])
NATIVE = Path(os.getenv("PLAIN_NUMERIC_ADD_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class NumericAddPreview(unittest.TestCase):
    maxDiff = None

    def test_final_typed_roles_and_unmarked_generated_tail(self):
        authored = MODULE + CONTROLS + 'say score of 0.\n'
        source = authored + 'set tail to 1.\nadd 7 to tail.\n'
        ordinary = engc.compile_source(source, "local.eng")
        traced = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))

        def spans(prog):
            nodes = [s for s in walk_stmts(prog) if isinstance(s, AddTo)]
            self.assertTrue(any(isinstance(s.target, Field) and s.kind == "num" for s in nodes))
            self.assertTrue(any(s.kind == "list" for s in nodes))
            self.assertTrue(any(s.kind == "text" for s in nodes))
            return {(*s.authored_add_candidate[0], *s.authored_add_candidate[1]) for s in nodes
                    if s.kind == "num" and isinstance(s.target, Var) and hasattr(s, "authored_add_candidate")}

        self.assertEqual(spans(ordinary.prog), set())
        self.assertEqual(spans(traced.prog), set(map(tuple, SPANS)))
        self.assertEqual(spans(clone_body(traced.prog, "old", "new")), set(map(tuple, SPANS)))

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE + CONTROLS, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(count, mode):
                (root / "main.eng").write_text('use "local.eng".\n' + "".join(CASES[:count]), encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", f"--{mode}-coverage-preview"],
                                        cwd=root, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result.stdout, json.loads(result.stderr)

            for mode in ("statement", "source", "return"):
                for count in (1, 3):
                    stdout, report = run(count, mode)
                    self.assertIn("PASS Base", stdout)
                    if count == 3:
                        self.assertIn("PASS Caught", stdout)
                    self.assertTrue(report["complete"])
                    expected = [] if mode == "return" else [
                        dict(file="local.eng", span=span, kind="statement", statement="add_number", hit=hit)
                        for span, hit in zip(SPANS, (True, count == 3, count == 3))
                    ]
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "add_number"], expected)

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_NUMERIC_ADD_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
