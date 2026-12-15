import re
import unittest
from pathlib import Path


class CardSpacing(unittest.TestCase):
    def test_density_offsets(self):
        css = (Path(__file__).resolve().parents[1] / "runtime/app.css").read_text(encoding="utf-8")
        self.assertIn("--space-4: 16px;", css)
        for density, vertical, expected in (("compact", 10, [14, 0, 22]), ("spacious", 20, [22, 6, 30])):
            with self.subTest(density=density):
                selector = f".{density} .card, .{density} .stat"
                rule = re.escape(selector) + rf" \{{ padding: {vertical}px max\(0px, var\(--space-4\) ([+-]) (\d+)px\);"
                match = re.search(rule, css)
                self.assertIsNotNone(match)
                offset = int("".join(match.groups()))
                self.assertEqual([max(0, token + offset) for token in (16, 0, 24)], expected)
