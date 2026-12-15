"""A shared vocabulary must not share one program's field protection."""
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import engc
from plainc.syntax import Lexicon


class ProgramLexiconBoundary(unittest.TestCase):
    def test_import_with_reused_lexicon_matches_fresh_program(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "helper.eng").write_text("say 42.\n")
            first = str(root / "first.eng")
            second = str(root / "second.eng")
            source = 'use the text "helper.eng".\n'
            lx = Lexicon()
            for _ in range(2):
                program = engc.compile_source("a marker has a text.\n", first, lx)
                self.assertIn("text", program.funcs.kinds.by_name["marker"].fields)
                self.assertIn("text", lx.protected)
                for current in (lx, Lexicon()):
                    out = StringIO()
                    engc.run(engc.compile_source(source, second, current), out=out)
                    self.assertEqual(out.getvalue(), "42\n")
                    self.assertNotIn("text", current.protected)
