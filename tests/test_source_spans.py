"""Sentence provenance does not change Plain's normalized splitting."""
import unittest

from plainc.syntax import Lexicon, canonical_with_offsets, split_sentences, split_sentences_with_origins


class SourceSpans(unittest.TestCase):
    def test_physical_origins_after_normalization_and_join(self):
        src = '  say “Қ.:!” and   \n # omitted\n\t  then “ә”. say 2.\n'
        mapped = split_sentences_with_origins(src, "demo.eng")
        self.assertEqual([sentence for sentence, _ in mapped], split_sentences(src, "demo.eng"))
        (first, first_origins), (second, second_origins) = mapped
        self.assertEqual(first.text, 'say "Қ.:!" and then "ә"')
        self.assertEqual(first_origins, (*((1, i) for i in range(3, 17)), None,
                                         *((3, i) for i in range(4, 12))))
        self.assertEqual(second.text, "say 2")
        self.assertEqual(second_origins, tuple((3, i) for i in range(14, 19)))

    def test_two_same_line_statements_and_escaped_quote(self):
        src = r'say "a\".b". say "ж".'
        mapped = split_sentences_with_origins(src)
        self.assertEqual([sentence for sentence, _ in mapped], split_sentences(src))
        self.assertEqual(mapped[0][1], tuple((1, i) for i in range(1, 12)))
        self.assertEqual(mapped[1][1], tuple((1, i) for i in range(14, 21)))

    def test_longest_lexicon_phrase_and_guarded_shorter_fallback(self):
        lexicon = Lexicon()
        for text, expected in (
            ("is no greater than score", [("LE", (0, 18)), ("WORD", (19, 24))]),
            ("is number", [("ISNUMBER", (0, 9))]),
            ("is number of rows", [("IS", (0, 2)), ("WORD", (3, 9)),
                                   ("WORD", (10, 12)), ("WORD", (13, 17))]),
        ):
            with self.subTest(text=text):
                tokens = canonical_with_offsets(text, 1, "sample.eng", lexicon)
                self.assertEqual([(token.kind, span) for token, span in tokens], expected)
        lexicon.protected.add("length")
        tokens = canonical_with_offsets("length of path", 1, "sample.eng", lexicon)
        self.assertEqual([(token.kind, token.value) for token, _ in tokens],
                         [("WORD", "length"), ("WORD", "of"), ("WORD", "path")])
