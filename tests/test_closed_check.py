from pathlib import Path
import tempfile
import unittest

import engc
from plainc.closed_check import ClosedChecks
from plainc.errors import EngError
from plainc.llvm import emit
from plainc.parser import parse_program


class ClosedModuleChecks(unittest.TestCase):
    def test_independent_solved_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, leaf, other = (root / name for name in ("app.eng", "leaf.eng", "other.eng"))
            src = ('use "leaf.eng" only score as points.\nuse "other.eng" only bonus as awards.\n'
                   'to find total, give back points.\nto find extra, give back awards.\n'
                   'say total.\nsay extra.\n')
            app.write_text(src)
            other.write_text('use export bonus.\nto find bonus, give back 6.\n')
            checks = ClosedChecks()

            def parse():
                return parse_program(app.read_text(), str(app), _record_sources=True)

            def verify(body, dirty):
                leaf.write_text(f'use export score.\n\nto find score, give back {body}.\n')
                p, f = parse()
                result = checks.check(p, f)
                self.assertEqual(emit(p, f, result, str(app)), engc.emit_llvm(engc.compile_file(str(app))))
                self.assertEqual({pattern[0][2] for _, _, pattern in checks.checked}, set(dirty))
                self.assertEqual(len(checks.checked) + len(checks.reused), 4)

            verify("4", {"score", "bonus", "total", "extra"})
            verify("4", set())
            verify("3", {"score"})
            verify('"changed"', {"score", "total"})
            app.write_text(src.replace("say total.", "say total divided by 2."))
            errors = []
            for cached in (False, True):
                with self.assertRaises(EngError) as error:
                    if cached:
                        checks.check(*parse())
                    else:
                        engc.compile_file(str(app))
                errors.append((error.exception.file, error.exception.line, str(error.exception)))
            self.assertEqual(errors[0], errors[1])
            self.assertEqual((checks.checked, checks.reused), ([], []))
