"""Coverage-only mapping may fail without changing the selected child."""
import unittest
from unittest.mock import patch

import engc
from plainc import parser
from plainc.core import CallStmt, Print, walk_stmts
from plainc.errors import EngError

SOURCE = 'to scribble a number, say the number.\nscribble 1.\n'


class InlineDefinitionMapperRefusal(unittest.TestCase):
    def test_mapping_failure_and_mismatch_keep_ordinary_parse(self):
        ordinary = engc.compile_source(SOURCE, "local.eng")
        original = parser.canonical_with_offsets
        traced = engc.compile_source(SOURCE, "local.eng", authored_through=2)
        self.assertTrue(any(isinstance(s, Print) and hasattr(s, "authored_print")
                            for s in walk_stmts(traced.prog)))

        for mode in ("error", "mismatch"):
            with self.subTest(mode=mode):
                def mapper(*args, **kwargs):
                    if kwargs.get("after_comma") and mode == "error":
                        raise EngError("Optional mapping failed.", 1, "local.eng")
                    result = original(*args, **kwargs)
                    return result[:-1] if kwargs.get("after_comma") else result

                with patch.object(parser, "canonical_with_offsets", mapper):
                    projected = engc.compile_source(SOURCE, "local.eng", authored_through=2)
                nodes = list(walk_stmts(projected.prog))
                self.assertTrue(any(isinstance(s, Print) for s in nodes))
                self.assertFalse(any(isinstance(s, Print) and hasattr(s, "authored_print") for s in nodes))
                self.assertTrue(any(isinstance(s, CallStmt) and hasattr(s, "authored_call") for s in nodes))
                self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(projected))
