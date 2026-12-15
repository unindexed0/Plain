"""Only an explicit UNTIL forwards physical inline statement origins."""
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

SOURCE = '''to find score of a number
  set tally to the number.
  say "α". do the following until tally is 2, set tally to 2.
  if the number is 7, say "unused".
  give back tally.
that's all.
to find sooner of a number
  do the following until the number is 0, give back 9.
  give back 7.
that's all.
'''
FIRST = 'test "Zero": expect score of 2 to be 2.\n'
SECOND = ('test "One": expect score of 1 to be 2.\n'
          'test "Early": expect sooner of 1 to be 9.\n')
NATIVE = Path(os.getenv("PLAIN_INLINE_UNTIL_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class InlineUntilPreview(unittest.TestCase):
    maxDiff = None

    def test_only_explicit_until_body_origin_survives_clone(self):
        authored = '''say "α". do the following until 1 is 1, say "direct".
do the following while 1 is 2, say "lowered".
say "block".
'''
        source = authored + 'do the following until 1 is 1, say "generated".\n'
        plain = engc.compile_source(source, "local.eng")
        captured = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(plain), engc.emit_llvm(captured))

        def spans(prog):
            nodes = [s for s in walk_stmts(prog) if isinstance(s, Print)]
            self.assertEqual(len(nodes), 5)
            return [s.authored_print for s in nodes if hasattr(s, "authored_print")]

        expected = [((1, 1), (1, 8)), ((1, 41), (1, 53)), ((3, 1), (3, 12))]
        self.assertEqual(spans(plain.prog), [])
        self.assertEqual(spans(captured.prog), expected)
        self.assertEqual(spans(clone_body(captured.prog,"old","new")), expected)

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

            self.assertIn("PASS One", run(SECOND).stdout)
            self.assertIn("PASS Early", run(SECOND).stdout)
            for extra, entered in (("", False), (SECOND, True)):
                for mode in ("statement", "source"):
                    report = json.loads(run(extra, f"--{mode}-coverage-preview").stderr)
                    self.assertTrue(report["complete"])
                    self.assertEqual([p for p in report["points"] if p["span"] == [3,47,3,61]], [
                        dict(file="main.eng", span=[3,47,3,61], kind="statement", statement="assign", hit=entered)
                    ])
                legacy = json.loads(run(extra, "--return-coverage-preview").stderr)
                self.assertEqual([p["span"] for p in legacy["points"]], [[5,3,5,18]] + ([[9,3,9,14]] if entered else []))
            run(SECOND, chosen=dict(env, PLAIN_UNIT_COVERAGE="v1.json"))
            self.assertEqual([p["span"] for p in json.loads((root / "v1.json").read_bytes())["points"]],
                             [[4,3,4,21], [4,3,4,21]])

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_INLINE_UNTIL_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
