"""Direct FOR EACH headers, and UNTIL, not comprehension-generated loops."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import ForEach, ForRange, clone_body, walk_stmts
from plainc.syntax import Lexicon, canonical_with_offsets, split_sentences_with_origins
from test_return_coverage_preview import ENGC, ROOT

LEAF = '''to find tally of a text
  set count to 0.
  set copy to n for every n in (1 and 2) where n is more than 0.
  for every item in the text
    if item is "α", set count to count plus 1.
  that's all.
  do the following until count is at least the number of items in copy
    set count to count plus 1.
  that's all.
  give back count.
that's all.
'''
BRIDGE = 'use "leaf.eng".\nto find score of a text, give back tally of the text.\n'
IMPORT = 'use "bridge.eng".\n'
ZERO = 'test "Zero": expect score of "" to be 2.\n'
SKIP_UNTIL = 'test "Skip until": expect score of "αα" to be 2.\n'
OTHER = 'test "Other": expect score of "β" to be 2.\n'
NATIVE = Path(os.getenv("PLAIN_FOR_EACH_PREVIEW_BINARY") or os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class ForEachStatementPreview(unittest.TestCase):
    def test_physical_header_tokens(self):
        specs = {4: ("FOREACH", (4, 3), (4, 28)), 7: ("REPEAT", (7, 3), (7, 70))}
        for sentence, origins in split_sentences_with_origins(LEAF, "leaf.eng"):
            if sentence.line in specs:
                tokens = canonical_with_offsets(sentence.text, sentence.line, "leaf.eng", Lexicon())
                role, start, last = specs.pop(sentence.line)
                self.assertEqual(tokens[0][0].kind, role)
                self.assertEqual((origins[tokens[0][1][0]], origins[tokens[-1][1][1] - 1]), (start, last))
        self.assertEqual(specs, {})

    def test_inline_end_scope_and_generated_controls(self):
        source = ('say "α". for every item in "αβ", say item.\n'
                  'for every n from 1 to 2, say n.\n'
                  'say n for every n in (1 and 2).\n'
                  'for every tail in "α", say tail.\n')
        def spans(prog):
            return {node.authored_for_each for node in walk_stmts(prog)
                    if hasattr(node, "authored_for_each")}
        ordinary = engc.compile_source(source, "local.eng")
        self.assertEqual(spans(ordinary.prog), set())
        compiled = engc.compile_source(source, "local.eng", authored_through=3)
        self.assertTrue(any(isinstance(n, ForRange) for n in walk_stmts(compiled.prog)))
        self.assertEqual(sum(isinstance(n, ForEach) for n in walk_stmts(compiled.prog)), 2)
        expected = {((1, 10), (1, 32))}
        self.assertEqual(spans(compiled.prog), expected)
        self.assertEqual(spans(clone_body(compiled.prog, "old", "new")), expected)

    def exercise(self, tool):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "leaf.eng").write_text(LEAF, encoding="utf-8")
            (root / "bridge.eng").write_text(BRIDGE, encoding="utf-8")
            main = root / "main.eng"
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(*args):
                result = subprocess.run([*tool, *args], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result

            main.write_text(IMPORT + 'say score of "αα".\n', encoding="utf-8")
            explained = run("explain", main.name).stdout
            leaf = explained.split("leaf.eng:\n")[-1]
            self.assertIn('bridge.eng:', explained)
            self.assertRegex(leaf, r"(?m)^ +3 \| +set copy to n for every n\b")
            self.assertRegex(leaf, r"(?m)^ +4 \| +for every item in text:")
            self.assertRegex(leaf, r"(?m)^ +7 \| +while not \(")
            core = run("core", main.name).stdout
            for shape in (r"\bForEach\(", r"\bWhile\(", r"\bEach\("):
                self.assertEqual(len(re.findall(shape, core)), 1, core)

            def point(span, label, hit):
                branch = label in ("else", "then")
                return dict(file="leaf.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": label}, hit=hit)

            def expected(then, other, until):
                return [
                    point([2, 3, 2, 17], "assign", True),
                    point([3, 3, 3, 64], "assign", True),
                    point([4, 3, 4, 29], "for_each", True),
                    point([5, 5, 5, 19], "else", other),
                    point([5, 5, 5, 19], "then", then),
                    point([5, 21, 5, 46], "assign", then),
                    point([7, 3, 7, 71], "until", True),
                    point([8, 5, 8, 30], "assign", until),
                    point([10, 3, 10, 18], "return", True),
                ]

            for source, hits in ((ZERO, (False, False, True)),
                                 (SKIP_UNTIL, (True, False, False)),
                                 (SKIP_UNTIL + OTHER, (True, True, True))):
                main.write_text(IMPORT + source, encoding="utf-8")
                all_points = expected(*hits)
                for mode, points in (
                    ("source", all_points),
                    ("statement", [p for p in all_points if p["kind"] == "statement"]),
                    ("return", [p for p in all_points if p.get("statement") == "return"]),
                ):
                    report = run("test", main.name, f"--{mode}-coverage-preview")
                    self.assertEqual(json.loads(report.stderr),
                        dict(version=2, format=f"plain-{mode}-coverage-preview", complete=True, points=points))
                    if mode == "source" and not hits[0]:
                        self.assertIn("not covered: leaf.eng:5:5 (then)", report.stdout)

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_TEST_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
