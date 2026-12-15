"""Repeated reads must not mutate the memoized background exception."""
import unittest

import engc
from plainc.errors import EngError
from plainc.interpreter import Interpreter


class BackgroundErrorIsolation(unittest.TestCase):
    def test_repeated_payloadless_error_preserves_origin_without_reusing_exception(self):
        program = engc.compile_source("""set n to 0.
set job to 4 divided by n, in the background.
say the result of job.
""", "background.eng")
        interpreter = Interpreter(program.prog, program.types)
        interpreter.run_block(program.prog[:2])
        awaited = program.prog[2].parts[0]
        saved = interpreter.ev(awaited.job).error
        traceback = saved.__traceback__
        errors = []
        for _ in range(3):
            try:
                interpreter.ev(awaited)
            except EngError as issue:
                errors.append(issue)
        self.assertEqual(len(errors), 3)
        self.assertEqual(len({id(error) for error in [*errors, saved]}), 4)
        self.assertIs(saved.__traceback__, traceback)
        self.assertEqual([(e.message, e.kind, e.file, e.line, e.payload) for e in errors],
                         [(saved.message, "math", "background.eng", 2, None)] * 3)


if __name__ == "__main__":
    unittest.main()
