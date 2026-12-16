from pathlib import Path
import tempfile
import unittest

import engc
from plainc.constraint_replay import Recipes
from plainc.errors import EngError
from plainc.llvm import emit
from plainc.parser import parse_program
from plainc.types import check


def parse(path):
    return parse_program(path.read_text(), str(path), _record_sources=True)


def render(path, recipes=None):
    if recipes is None:
        return engc.emit_llvm(engc.compile_file(str(path)))
    prog, funcs = parse(path)
    return emit(prog, funcs, check(prog, funcs, _checker=recipes.checker), str(path))


class ConstraintReplayTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.main = Path(root.name) / "main.eng"
        self.leaf = self.main.with_name("leaf.eng")

    def write(self, body, calls, name="mirror"):
        self.leaf.write_text(f"use export {name}.\n\nto find {name} of a value{body}\n")
        self.main.write_text(f'use "leaf.eng" only {name} as points.\n' + calls)

    def test_alias_polymorphic_instances_match_cold(self):
        self.write(", give back the value.", 'say points of 1.\nsay points of "text".\n')
        recipes = Recipes(parse(self.main)[1])
        cold = render(self.main)
        self.assertEqual(cold, render(self.main, recipes))
        self.assertIn("define internal i64 @plain.mirror_", cold)
        self.assertIn("define internal ptr @plain.mirror_", cold)
        ids = {name for _, name in recipes.replays}
        self.assertGreaterEqual(len(ids), 3)
        self.assertEqual({key[0] for key, _ in recipes.replays}, {str(self.leaf)})

    def test_arithmetic_provenance_and_changed_body(self):
        self.write(", give back the value divided by 2.", 'say points of 12.\n', "score")
        recipes = Recipes(parse(self.main)[1])
        self.assertEqual(render(self.main), render(self.main, recipes))
        self.assertTrue(recipes.replays)
        self.main.write_text('use "leaf.eng" only score as points.\nsay points of "bad".\n')
        results = []
        for cache in (None, recipes):
            with self.assertRaises(EngError) as err:
                render(self.main, cache)
            results.append((err.exception.file, err.exception.line, str(err.exception)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0][:2], (str(self.leaf), 3))
        self.assertIn("arithmetic", results[0][2])

        self.write(", give back the value divided by 3.", 'say points of 12.\n', "score")
        recipes.replays.clear()
        self.assertEqual(render(self.main), render(self.main, recipes))
        self.assertEqual(recipes.replays, [])

    def test_effects_and_recursion_not_issued(self):
        self.write('\nsay "side effect".\ngive back the value.\nthat\'s all.', 'say points of 1.\n')
        recipes = Recipes(parse(self.main)[1])
        self.assertEqual(recipes.issued, {})
        self.assertEqual(render(self.main), render(self.main, recipes))
        self.write(", give back mirror of the value.", 'say points of 1.\n')
        self.assertEqual(Recipes(parse(self.main)[1]).issued, {})


    def test_module_digest_invalidates_only_changed_provider(self):
        extra = self.main.with_name("extra.eng")
        extra.write_text('use export score.\nto find score of a value, give back the value divided by 2.\n')
        self.leaf.write_text('use export mirror.\nto find mirror of a value, give back the value.\n')
        self.main.write_text('use "leaf.eng" only mirror as points.\n'
                             'use "extra.eng" only score as total.\n'
                             'say points of "hello".\nsay total of 6.\n')
        recipes = Recipes(parse(self.main)[1])
        self.assertEqual(render(self.main, recipes), render(self.main))
        self.assertEqual({key[0] for key, _ in recipes.replays}, {str(extra), str(self.leaf)})
        extra.write_bytes(extra.read_bytes().replace(b"by 2.", b"by 3."))
        recipes.replays.clear()
        self.assertEqual(render(self.main, recipes), render(self.main))
        self.assertEqual({key[0] for key, _ in recipes.replays}, {str(self.leaf)})
