"""Raw token provenance in normalized sentence scalar coordinates."""
import unittest

from plainc.syntax import tokenize, tokenize_with_offsets


class RawTokenOffsets(unittest.TestCase):
    def test_unicode_escapes_and_multiple_clauses(self):
        text = r'say "Қ\n😀", then say 09:30:15 >= 2.5'
        mapped = tokenize_with_offsets(text, 1)
        self.assertEqual([token for token, _ in mapped], tokenize(text, 1))
        self.assertEqual([span for _, span in mapped],
                         [(0, 3), (4, 10), (10, 11), (12, 16), (17, 20),
                          (21, 29), (30, 32), (33, 36)])
        self.assertEqual(mapped[1][0].value, "Қ\n😀")
        self.assertEqual(mapped[1][0].text, r'"Қ\n😀"')
        for token, (start, end) in mapped:
            self.assertEqual(text[start:end], token.text)
            self.assertEqual(token.pos, 0)
