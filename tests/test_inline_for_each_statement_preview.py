"""Direct collection FOR EACH gives its inline child a physical point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Print, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

SOURCE = '''to find score of a text
  set tally to 0.
  say "λ". for every item in the text, set tally to tally plus 1.
  if the text is "x", say "unused".
  give back tally.
that's all.
to find marker of a text
  for every item in the text, give back 9.
  give back 7.
that's all.
'''
FIRST = 'test "Empty": expect score of "" to be 0.\n'
SECOND = ('test "Live": expect score of "αβ" to be 2.\n'
          'test "Early": expect marker of "α" to be 9.\n')
NATIVE = Path(os.getenv("PLAIN_INLINE_FOR_EACH_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class InlineForEachPreview(unittest.TestCase):
    def test_clone_and_generated_body_do_not_infer_span(self):
        authored = ('say "λ". for every item in "α", say item.\n'
                    'set copied to n for every n in (1 and 2) where n is more than 0.\n')
        source = authored + 'for every tail in "β", say tail.\n'
        ordinary = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(captured))

        def spans(prog):
            nodes = [s for s in walk_stmts(prog) if isinstance(s, Print)]
            self.assertEqual(len(nodes), 3)
            return [s.authored_print for s in nodes if hasattr(s, "authored_print")]

        expected = [((1, 1), (1, 8)), ((1, 33), (1, 41))]
        self.assertEqual(spans(ordinary.prog), [])
        self.assertEqual(spans(captured.prog), expected)
        self.assertEqual(spans(clone_body(captured.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="2")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(extra, *flags, chosen=None):
                (root / "main.eng").write_text(SOURCE + FIRST + extra, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=chosen or env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result

            self.assertIn("PASS Early", run(SECOND).stdout)
            self.assertIn("PASS Live", run(SECOND).stdout)
            for extra, entered in (("", False), (SECOND, True)):
                for mode in ("statement", "source"):
                    report = json.loads(run(extra, f"--{mode}-coverage-preview").stderr)
                    self.assertTrue(report["complete"])
                    self.assertEqual([p for p in report["points"] if p["span"] == [3,40,3,65]], [
                        dict(file="main.eng", span=[3,40,3,65], kind="statement", statement="assign", hit=entered)
                    ])
                legacy = json.loads(run(extra, "--return-coverage-preview").stderr)
                self.assertEqual([p["span"] for p in legacy["points"]],
                                 [[5,3,5,18]] + ([[9,3,9,14]] if entered else []))
            run(SECOND, chosen=dict(env, PLAIN_UNIT_COVERAGE="v1.json"))
            self.assertEqual([p["span"] for p in json.loads((root / "v1.json").read_bytes())["points"]],
                             [[4,3,4,21], [4,3,4,21]])

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_INLINE_FOR_EACH_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
