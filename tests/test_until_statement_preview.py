"""Only explicit UNTIL headers get a source-level loop entry point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import While, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

SOURCE = '''set count to 0.
say "α". do the following until count is 0, say "not visited".
do the following while count is greater than 0, say "also not visited".
keep doubling count until count is 0.
'''
TEST = 'test "Loop": expect count to be 0.\n'
NATIVE = Path(os.getenv("PLAIN_UNTIL_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class UntilStatementPreview(unittest.TestCase):
    def test_authored_scope_and_clone(self):
        source = SOURCE + 'do the following until count is 0, say "generated".\n'
        def whiles(prog):
            return [node for node in walk_stmts(prog) if isinstance(node, While)]
        def spans(prog):
            return {node.authored_until for node in whiles(prog) if hasattr(node, "authored_until")}
        self.assertEqual(spans(engc.compile_source(source, "local.eng").prog), set())
        prog = engc.compile_source(source, "local.eng", authored_through=4).prog
        self.assertEqual(len(whiles(prog)), 4)
        expected = {((2, 10), (2, 43))}
        self.assertEqual(spans(prog), expected)
        self.assertEqual(spans(clone_body(prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(SOURCE, encoding="utf-8")
            (root / "main.eng").write_text('use "local.eng".\n' + TEST, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)
            expected = [dict(file="local.eng", span=span, kind="statement", statement=kind, hit=True)
                        for span, kind in [([1, 1, 1, 15], "assign"), ([2, 1, 2, 8], "print"),
                                           ([2, 10, 2, 43], "until")]]
            expected.append(dict(file="local.eng", span=[2, 45, 2, 62], kind="statement",
                                 statement="print", hit=False))
            for mode, points in [("source", expected), ("statement", expected), ("return", [])]:
                result = subprocess.run([*compiler, "test", "main.eng", f"--{mode}-coverage-preview"],
                                        cwd=root, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertEqual(json.loads(result.stderr),
                    dict(version=2, format=f"plain-{mode}-coverage-preview", complete=True, points=points))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_UNTIL_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
