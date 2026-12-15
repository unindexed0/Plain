"""Physical points for a counted REPEAT body, not for generated repeat nodes."""
from io import StringIO
from pathlib import Path
import tempfile
import unittest

import engc
from plainc.app_coverage_trace import AppTrace

AUTHORED = '''say "α". repeat 0 times, say "zero". repeat 2 times, say "live".
repeat 1 times
  say "block".
that's all.
say "lowered" 2 times.
if 1 is 1, say "branch".
'''
SOURCE = AUTHORED + 'repeat 0 times, say "generated".\n'


class InlineRepeatPreview(unittest.TestCase):
    def test_real_inline_body_physical_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name = str(root / "loop.eng")
            ordinary = engc.compile_source(SOURCE, name)
            captured = engc.compile_source(SOURCE, name, authored_through=AUTHORED.count("\n"))
            trace = AppTrace(captured, root, StringIO(), returns=True, statements=True, branches=True)
            trace.out = StringIO()
            trace.run()
            self.assertEqual(trace.out.getvalue(), "α\nlive\nlive\nblock\nlowered\nlowered\nbranch\n")
            self.assertEqual({span: hit for (_, span, tag), hit in trace.points.items() if tag == "print"}, {
                (1, 1, 1, 8): True,
                (1, 26, 1, 36): False,
                (1, 54, 1, 64): True,
                (3, 3, 3, 14): True,
                (6, 12, 6, 24): True,
            })
            self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(captured))
