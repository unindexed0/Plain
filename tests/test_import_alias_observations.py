"""Cold CLI observations for sequential source edits, not a typed cache test."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = Path(os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()
MAIN = 'use "middle.eng" only score as points.\nsay points of 5.\n'
MIDDLE = '''use "leaf.eng" only {selected} as chosen.
use export score.
to find score of a number, give back chosen of the number.
'''
LEAF = '''use export north.
use export south.
to find north of a number, give back the number plus 1.
to find south of a number, give back the number plus 2.
'''


class ImportAliasObservations(unittest.TestCase):
    def exercise(self, tools):
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        env.pop("PLAIN_OBJECT_CACHE", None)

        def invoke(tool, root, command):
            return subprocess.run([*tool, command, "main.eng"], cwd=root, env=env,
                                  capture_output=True, text=True, timeout=30)

        def observe(tool, root, chosen, addend):
            check = invoke(tool, root, "check")
            if addend is None:
                self.assertNotEqual(check.returncode, 0)
                error = check.stderr + check.stdout
                self.assertIn("middle.eng, line 1:", error)
                self.assertIn(f'This file does not export "{chosen}".', error)
                return ("missing export", chosen)

            def output(result):
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                return result.stdout

            self.assertIn("main.eng: no problems found.", output(check))
            explained = output(invoke(tool, root, "explain"))
            calls = re.findall(r"give back (north|south) of number\.", explained)
            self.assertEqual(calls, [chosen])
            self.assertIn(f"give back number plus {addend}.", explained)
            core = output(invoke(tool, root, "core"))
            edges = re.findall(r"Return\(Call\((north|south)_of_\d+_v\d+, Var\(number\)\)\)", core)
            self.assertEqual(edges, [chosen])
            self.assertIn(f"Return(Bin(+, Var(number), Int({addend})))", core)
            return ("resolved", *calls, *edges, addend)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.eng").write_text(MAIN, encoding="utf-8")
            baseline = LEAF
            body_only = baseline.replace("plus 1", "plus 9")
            changed = body_only.replace("use export south.\n", "")
            for leaf, selected, addend in (
                (baseline, "north", 1),
                (body_only, "north", 9),  # bindings unchanged, body is freshly observed
                (body_only, "south", 2),  # same call spelling, different imported binding
                (changed, "south", None),  # private declaration alone cannot satisfy the import
                (body_only, "south", 2),  # restoring the export restores the binding
            ):
                with self.subTest(chosen=selected, addend=addend):
                    for name, source in (("middle.eng", MIDDLE.format(selected=selected)), ("leaf.eng", leaf)):
                        path = root / name
                        contents = source.encode("utf-8")
                        if not path.exists() or path.read_bytes() != contents:
                            path.write_bytes(contents)
                    self.assertEqual((root / "main.eng").read_text(encoding="utf-8"), MAIN)
                    observations = [observe(tool, root, selected, addend) for tool in tools]
                    self.assertTrue(all(row == observations[0] for row in observations[1:]))

    def test_reference(self):
        self.exercise([[sys.executable, "-B", str(ROOT / "engc.py")]])

    @unittest.skipUnless(NATIVE.is_file(), "build plain or set PLAIN_TEST_BINARY")
    def test_native_parity(self):
        self.exercise([[sys.executable, "-B", str(ROOT / "engc.py")], [str(NATIVE)]])
