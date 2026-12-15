"""Canonical token offsets are provenance, not parser token indices."""
from dataclasses import asdict
import unittest

from plainc.syntax import Lexicon, canonical, canonical_with_offsets, split_sentences_with_origins


class CanonicalOffsets(unittest.TestCase):
    def check(self, text, expected):
        lx = Lexicon()
        mapped = canonical_with_offsets(text, 1, "sample.eng", lx)
        plain = canonical(text, 1, "sample.eng", lx)
        self.assertEqual([asdict(token) for token, _ in mapped], [asdict(token) for token in plain])
        self.assertTrue(all("_source_offsets" not in vars(token) for token in plain))
        self.assertTrue(all("_source_offsets" not in vars(token) for token, _ in mapped))
        self.assertEqual([(token.kind, token.value, span) for token, span in mapped], expected)
        return mapped

    def test_joined_synonym_phrase_possessive_number_and_dropped_article(self):
        [(sentence, origins)] = split_sentences_with_origins(
            "  tell the user’s score and  \n    then twenty one.", "sample.eng")
        mapped = self.check(sentence.text, [
            ("PRINT", "tell", (0, 4)), ("WORD", "user.score", (9, 21)),
            ("CONCAT", "and then", (22, 30)), ("NUM", 21, (31, 41)),
        ])
        _, (start, end) = mapped[2]
        self.assertEqual(origins[start:end], ((1, 25), (1, 26), (1, 27), None,
                                              (2, 5), (2, 6), (2, 7), (2, 8)))

    def test_expansion_merges_per_user_and_symbols(self):
        self.check("do this twice", [
            ("REPEAT", "do this", (0, 7)), ("NUM", 2, (8, 13)), ("TIMES", "times", (8, 13)),
        ])
        self.check("if their score isn't greater than one hundred and five", [
            ("IF", "if", (0, 2)), ("WORD", "their.score", (3, 14)), ("NE", "is not", (15, 20)),
            ("WORD", "greater", (21, 28)), ("WORD", "than", (29, 33)), ("NUM", 105, (34, 54)),
        ])
        self.check("if 3 >= 2", [
            ("IF", "if", (0, 2)), ("NUM", 3, (3, 4)), ("GE", ">=", (5, 7)), ("NUM", 2, (8, 9)),
        ])

    def test_removed_number_label_leaves_original_gap(self):
        self.check("print the number 5", [("PRINT", "print", (0, 5)), ("NUM", 5, (17, 18))])
