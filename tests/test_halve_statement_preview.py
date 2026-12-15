"""Explicit single-variable HALVE is distinct from SET to a division."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Assign, Bin, Field, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  set total to 24.
  say "α". halve total. set total to total divided by 2.
  halve total if the number is 1.
  give back total.
that's all.
'''
FIRST = 'use "local.eng".\ntest "Base": expect score of 0 to be 6.\n'
SECOND = 'test "Guarded": expect score of 1 to be 3.\n'
SPANS = ([3, 12, 3, 23], [4, 3, 4, 14])
NATIVE = Path(os.getenv("PLAIN_HALVE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class HalvePreview(unittest.TestCase):
    def test_explicit_physical_variable_only(self):
        authored = MODULE + '''a counter has a tally (number).
set box to a new counter with tally 8.
halve the tally of box.
say score of 0.
'''
        source = authored + 'set tail to 8.\nhalve tail.\n'
        ordinary = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(captured))

        def spans(prog):
            nodes = [s for s in walk_stmts(prog) if isinstance(s, Assign)
                     and isinstance(s.expr, Bin) and s.expr.op == "/"]
            self.assertEqual(len(nodes), 5)
            self.assertTrue(any(isinstance(s.target, Field) for s in nodes))
            self.assertFalse(any(hasattr(s, "authored_halve") and hasattr(s, "authored_assign") for s in nodes))
            return {(*s.authored_halve[0], *s.authored_halve[1]) for s in nodes if hasattr(s, "authored_halve")}

        self.assertEqual(spans(ordinary.prog), set())
        self.assertEqual(spans(captured.prog), set(map(tuple, SPANS)))
        self.assertEqual(spans(clone_body(captured.prog, "old", "new")), set(map(tuple, SPANS)))

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="2")
            env.pop("PLAIN_UNIT_COVERAGE", None)
            for extra, entered in (("", False), (SECOND, True)):
                (root / "main.eng").write_text(FIRST + extra, encoding="utf-8")
                for mode in ("statement", "source", "return"):
                    result = subprocess.run([*compiler, "test", "main.eng", f"--{mode}-coverage-preview"],
                                            cwd=root, env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    report = json.loads(result.stderr)
                    self.assertTrue(report["complete"])
                    expected = [] if mode == "return" else [
                        dict(file="local.eng", span=span, kind="statement", statement="halve", hit=hit)
                        for span, hit in zip(SPANS, (True, entered))
                    ]
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "halve"], expected)
                    if mode != "return":
                        self.assertTrue(any(p.get("statement") == "assign" and p["span"][0] == 3
                                            for p in report["points"]))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_HALVE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
