"""Declared unary signatures are checked even without a call."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))

SHAPES = """a shape is a kind of thing.
a square is a kind of shape that has a side (number).
a rectangle is a kind of shape that has a width (number) and a height (number).
contract shape requires area returning number.
to find the area of a square, give back the side of the square times the side of the square.
to find the area of a rectangle, give back the width of the rectangle times the height of the rectangle.
"""


SUM_AREAS = """a shape is a kind of thing.
a square is a kind of shape that has a side (number).
a circle is a kind of shape that has a radius (number).
contract shape requires area returning decimal.
to find the area of a square, give back the side of the square times the side of the square.
to find the area of a circle, give back 3.14 times the radius of the circle times the radius of the circle.
constraint combined requires shape area for items of figures.
to find the combined of some figures:
  set acc to 0.0.
  for every figure in figures, add the area of figure to acc.
  give back acc.
that's all.
set squares to (a new square with side 3) and (a new square with side 4).
set circles to (a new circle with radius 2) and (a new circle with radius 1).
say the combined of squares.
say the combined of circles.
"""


class Contracts(unittest.TestCase):
    def cli(self, text, command="check", status=0):
        tools = [[sys.executable, "-B", str(ROOT / "engc.py")]]
        if RUST.is_file():
            tools.append([str(RUST)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "area.eng"
            path.write_text(text, encoding="utf-8")
            results = []
            for tool in tools:
                p = subprocess.run([*tool, command, str(path)], capture_output=True, text=True, timeout=30,
                                   env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                self.assertEqual(p.returncode, status, (tool, p.stderr))
                results.append((p.stdout, p.stderr))
            self.assertEqual(results[0], results[-1])
            return results[0][int(bool(status))]

    def test_area_dispatch(self):
        program = SHAPES + ('set shapes to (a new square with side 3) and (a new rectangle with width 4 and height 5).\n'
                            'for every s in shapes, say the area of s.\n')
        self.assertEqual(self.cli(program, "run"), "9\n20\n")
        self.cli(program, "ir")

    def test_wrong_result_without_call(self):
        program = SHAPES + ('a triangle is a kind of shape.\n'
                            'to find the area of a triangle, give back "large".\n')
        error = self.cli(program, status=1)
        self.assertIn("contract shape requires area returning number", error)
        self.assertIn("find the area of a triangle", error)
        self.assertIn("text, expected a whole number", error)

    def test_wrong_receiver(self):
        program = SHAPES + ('a triangle is a kind of shape.\n'
                            'to find the area of a triangle and a scale, give back 10.\n')
        self.assertIn('needs a version for "triangle"', self.cli(program, status=1))

    def test_command_and_inheritance(self):
        program = SHAPES + 'contract shape requires describe.\n'
        self.assertIn('needs a version for "square"', self.cli(program, status=1))
        self.cli(program + 'to describe a shape, say "shape".\n')

    def test_legacy_open_family(self):
        program = SHAPES.replace("contract shape requires area returning number.\n", "")
        self.cli(program + 'a triangle is a kind of shape.\n')

    def test_generic_area_list(self):
        self.assertEqual(self.cli(SUM_AREAS, "run"), "25.0\n15.7\n")
        self.cli(SUM_AREAS, "ir")

    def test_generic_call_error(self):
        program = SUM_AREAS + 'set labels to "small" and "large".\nsay the combined of labels.\n'
        error = self.cli(program, status=1)
        self.assertIn(f'line {len(program.splitlines())}:', error)
        self.assertIn('Call to "find the combined of some figures": text does not support "area" on "shape".', error)
        self.assertIn("requires a list", self.cli(SUM_AREAS + 'say the combined of 5.\n', status=1))

    def test_constraint_reference(self):
        error = self.cli(SUM_AREAS.replace("requires shape area", "requires shape volume"), status=1)
        self.assertIn('There is no function contract for "volume" on "shape".', error)
        error = self.cli(SUM_AREAS.replace("items of figures", "items of missing"), status=1)
        self.assertIn('an untyped parameter "missing"', error)

    def test_generic_direct_and_unconstrained(self):
        program = SHAPES + ('to find the copy of a figure, give back the figure.\n'
                            'say the copy of "paper".\nsay the copy of 7.\n')
        self.assertEqual(self.cli(program, "run"), "paper\n7\n")
        constrained = program + "constraint copy requires shape area for figure.\n"
        self.assertIn('text does not support "area"', self.cli(constrained, status=1))
