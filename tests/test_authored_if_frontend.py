"""Authored IF provenance uses the ordinary screenless probe and import path."""
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.app_tests import split_tests
from plainc.core import walk_stmts
from plainc.syntax import split_sentences
from plainc.unit_tests import compile_probe

IMPORT = """to find score of a number
  if the number is greater than 0
    give back 2 if the number is greater than 10. give back 1 if the number is greater than 5.
  that's all.
  give back 0.
that's all.
"""
MAIN = """use "local.eng".
if “Қ” is “Қ” or
  “ә” is “ә”, say "ready".
test "Scores": expect score of 7 to be 1.
"""


class AuthoredIfFrontend(unittest.TestCase):
    def test_real_probe_with_local_import_and_unicode_condition(self):
        with tempfile.TemporaryDirectory() as folder:
            main = Path(folder) / "main.eng"
            imported = Path(folder) / "local.eng"
            main.write_text(MAIN, encoding="utf-8")
            imported.write_text(IMPORT, encoding="utf-8")
            source = main.read_text(encoding="utf-8")
            _, cases = split_tests(split_sentences(source, str(main)))
            _, _, ordinary = compile_probe(source, cases[0], str(main), engc.compile_source)
            _, _, authored = compile_probe(source, cases[0], str(main), engc.compile_source, authored_ifs=True)
            self.assertFalse(any(hasattr(stmt, "authored_if") for stmt in walk_stmts(ordinary.prog)))
            self.assertEqual([(stmt.file, stmt.authored_if) for stmt in walk_stmts(authored.prog)
                              if hasattr(stmt, "authored_if")], [
                (str(main), ((2, 1), (3, 13))),
                (str(imported), ((2, 3), (2, 34))),
                (str(imported), ((3, 17), (3, 49))),
                (str(imported), ((3, 63), (3, 94))),
            ])
            out, expected = StringIO(), StringIO()
            engc.run(ordinary, out=expected)
            engc.run(authored, out=out)
            self.assertEqual(out.getvalue(), expected.getvalue())
            self.assertEqual(engc.emit_llvm(authored), engc.emit_llvm(ordinary))
            cli = subprocess.run([sys.executable, "-B", engc.__file__, "test", str(main)],
                                 cwd=folder, text=True, capture_output=True, timeout=20)
            self.assertEqual(cli.returncode, 0, cli.stderr)
            self.assertIn("PASS Scores", cli.stdout)
