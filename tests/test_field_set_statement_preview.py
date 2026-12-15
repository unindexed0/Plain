"""Explicit record field SET is not an implicit or lowered field write."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Assign, Field, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''a counter has a tally (number).
to find score of a number
  set box to a new counter with tally 1.
  the tally of box is 2.
  double the tally of box.
  say "α". set the tally of box to 7. set the tally of box to 8 if the number is 1.
  try the following
    if the number is 2, set the tally of box to 8 divided by (the number minus 2).
  if something goes wrong
    give back the tally of box plus 10.
  that's all.
  give back the tally of box.
that's all.
'''
CASES = (
    'test "Base": expect score of 0 to be 7.\n',
    'test "Guarded": expect score of 1 to be 8.\n',
    'test "Caught": expect score of 2 to be 17.\n',
)
SPANS = ([6, 12, 6, 37], [6, 39, 6, 64], [8, 25, 8, 82])
NATIVE = Path(os.getenv("PLAIN_FIELD_SET_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class AuthoredFieldSet(unittest.TestCase):
    def test_authored_fields_and_clones_without_lowered_writes(self):
        authored = MODULE + '''set xs to 1 and 2.
set item 1 of xs to 3.
set table to an empty table.
set table of "key" to 4.
say score of 0.
'''
        source = authored + '''set tail to a new counter with tally 3.
set the tally of tail to 9.
'''
        ordinary = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(captured))

        def spans(prog):
            nodes = list(walk_stmts(prog))
            self.assertEqual(sum(isinstance(s, Assign) and isinstance(s.target, Field) for s in nodes), 6)
            marked = [s for s in nodes if hasattr(s, "authored_set_field")]
            self.assertTrue(all(isinstance(s, Assign) and isinstance(s.target, Field) for s in marked))
            return {(*s.authored_set_field[0], *s.authored_set_field[1]) for s in marked}

        self.assertEqual(spans(ordinary.prog), set())
        self.assertEqual(spans(captured.prog), set(map(tuple, SPANS)))
        self.assertEqual(spans(clone_body(captured.prog, "old", "new")), set(map(tuple, SPANS)))

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(mode, count):
                (root / "main.eng").write_text('use "local.eng".\n' + "".join(CASES[:count]), encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", f"--{mode}-coverage-preview"],
                                        cwd=root, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                report = json.loads(result.stderr)
                self.assertTrue(report["complete"])
                return result.stdout, report["points"]

            for mode in ("statement", "source"):
                for count in (1, 3):
                    stdout, points = run(mode, count)
                    self.assertIn("PASS Base", stdout)
                    if count == 3:
                        self.assertIn("PASS Caught", stdout)
                    self.assertEqual([p for p in points if p.get("statement") == "set_field"], [
                        dict(file="local.eng", span=span, kind="statement", statement="set_field", hit=hit)
                        for span, hit in zip(SPANS, (True, count == 3, count == 3))
                    ])
            self.assertTrue(all(p["statement"] == "return" for p in run("return", 3)[1]))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_FIELD_SET_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
