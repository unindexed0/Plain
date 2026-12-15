import re
import unittest
from pathlib import Path


class TableSpacing(unittest.TestCase):
    def test_density_uses_horizontal_spacing_token(self):
        css = (Path(__file__).resolve().parents[1] / "runtime/app.css").read_text(encoding="utf-8")
        self.assertIn("--space-4: 16px;", css)
        for density, vertical, expected in (("compact", 8, [12, 0, 20]), ("spacious", 16, [20, 4, 28])):
            with self.subTest(density=density):
                selector = f".{density} .table th, .{density} .table td"
                pattern = re.escape(selector) + rf" \{{ padding: {vertical}px max\(0px, var\(--space-4\) ([+-]) (\d+)px\) \}}"
                match = re.search(pattern, css)
                self.assertIsNotNone(match)
                offset = int("".join(match.groups()))
                self.assertEqual([max(0, token + offset) for token in (16, 0, 24)], expected)
