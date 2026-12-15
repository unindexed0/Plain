"""The explicit OTHERWISE action keeps its statement span, not a wrapper."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import If, Print, clone_body, walk_stmts
from test_return_coverage_preview import ENGC

SOURCE = '''to find score of a number
  set total to 0.
  if the number is 1, say "x". otherwise, set total to 2.
  give back total.
that's all.
to find marker of a number
  if the number is 1, give back 1. otherwise, give back 7.
that's all.
'''
FIRST = 'test "Then": expect score of 1 to be 0.\n'
SECOND = ('test "Else": expect score of 0 to be 2.\n'
          'test "Inline return": expect marker of 0 to be 7.\n')
NATIVE = os.environ.get("PLAIN_INLINE_OTHERWISE_PREVIEW_BINARY")


class InlineOtherwiseOriginGolden(unittest.TestCase):
    def test_nested_and_generated_origins(self):
        authored = 'if 1 is 2, say "skip". otherwise, if 1 is 1, say "x".\n'
        source = authored + 'if 1 is 2, say "temporary". otherwise, say "generated".\n'
        ordinary = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=1)
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(captured))
        for prog in (captured.prog, clone_body(captured.prog, "old", "new")):
            nodes = list(walk_stmts(prog))
            branches = [s.authored_if for s in nodes if isinstance(s, If) and hasattr(s, "authored_if")]
            prints = [s.authored_print for s in nodes if isinstance(s, Print) and hasattr(s, "authored_print")]
            self.assertEqual(branches, [((1, 1), (1, 10))])
            self.assertEqual(prints, [((1, 12), (1, 22)), ((1, 46), (1, 53))])

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as d:
            cwd = Path(d)
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(extra, *flags, chosen=None):
                (cwd / "main.eng").write_text(SOURCE + FIRST + extra, encoding="ascii")
                r = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=cwd, env=chosen or env,
                                   capture_output=True, timeout=45)
                self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
                return r

            self.assertIn(b"PASS Inline return", run(SECOND).stdout)
            for extra, hit in (("", False), (SECOND, True)):
                for mode in ("statement", "source"):
                    points = json.loads(run(extra, f"--{mode}-coverage-preview").stderr)
                    self.assertTrue(points["complete"])
                    self.assertEqual([p for p in points["points"] if p["span"] == [3, 43, 3, 57]], [
                        dict(file="main.eng", span=[3, 43, 3, 57],
                             kind="statement", statement="assign", hit=hit)
                    ])
                    self.assertFalse(any(p.get("statement") == "otherwise" for p in points["points"]))
                    if mode == "source":
                        arms = [p for p in points["points"] if p["kind"] == "branch" and p["span"][0] == 3]
                        self.assertEqual([(p["arm"], p["hit"]) for p in arms], [("else", hit), ("then", True)])
                returns = json.loads(run(extra, "--return-coverage-preview").stderr)["points"]
                self.assertEqual([p["span"] for p in returns], [[4, 3, 4, 18]] + ([[7, 23, 7, 34]] if hit else []))
            run(SECOND, chosen=dict(env, PLAIN_UNIT_COVERAGE="v1.json"))
            self.assertEqual([p["span"] for p in json.loads((cwd / "v1.json").read_bytes())["points"]],
                             [[3, 3, 3, 21], [3, 3, 3, 21], [7, 3, 7, 21], [7, 3, 7, 21]])

    def test_reference(self):
        self.exercise([sys.executable, "-B", str(ENGC)])

    @unittest.skipUnless(NATIVE, "set PLAIN_INLINE_OTHERWISE_PREVIEW_BINARY to verify native parity")
    def test_native(self):
        self.exercise([str(Path(NATIVE).resolve())])
