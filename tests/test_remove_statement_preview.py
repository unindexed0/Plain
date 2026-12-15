"""Only explicit collection REMOVE, not file deletion or generated statements."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import clone_body, walk_stmts
from test_return_coverage_preview import ENGC

MODULE = '''set guests to "α" and "Bob" and "Dana".
remove "α" from guests. remove item 1 from guests if 1 is 2.
set totals to an empty table.
set totals of "x" to 3.
remove totals of "x".
'''
TESTS = 'test "List": expect item 1 of guests to be "Bob".\n'
EXPECTED = [([2, 1, 2, 23], True), ([2, 25, 2, 50], False), ([5, 1, 5, 21], True)]


class RemovePreview(unittest.TestCase):
    def test_authored_spans_survive_clones_exclude_tail_and_file_delete(self):
        source = MODULE + 'remove file "tmp.txt".\nremove item 1 from guests.\n'
        def spans(prog):
            return {s.authored_remove for s in walk_stmts(prog) if hasattr(s, "authored_remove")}
        self.assertEqual(spans(engc.compile_source(source, "remove.eng").prog), set())
        program = engc.compile_source(source, "remove.eng", authored_through=6)
        expected = {(tuple(span[:2]), tuple(span[2:])) for span, _ in EXPECTED}
        self.assertEqual(spans(program.prog), expected)
        self.assertEqual(spans(clone_body(program.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            (root / "main.eng").write_text('use "local.eng".\n' + TESTS, encoding="utf-8")
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)
            def run(flag):
                result = subprocess.run([*compiler, "test", "main.eng", flag], cwd=root,
                                        env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                return result.stdout, json.loads(result.stderr)
            out, report = run("--statement-coverage-preview")
            self.assertTrue(report["complete"])
            self.assertEqual(report["format"], "plain-statement-coverage-preview")
            self.assertEqual([p for p in report["points"] if p["statement"] == "remove"],
                             [dict(file="local.eng", span=span, kind="statement", statement="remove", hit=hit)
                              for span, hit in EXPECTED])
            self.assertIn("not covered: local.eng:2:25 (remove)", out)
            self.assertEqual(run("--return-coverage-preview")[1]["points"], [])

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    def test_native(self):
        native = os.getenv("PLAIN_STATEMENT_PREVIEW_BINARY")
        if not native:
            self.skipTest("set PLAIN_STATEMENT_PREVIEW_BINARY for native parity")
        self.exercise([str(Path(native).resolve())])
