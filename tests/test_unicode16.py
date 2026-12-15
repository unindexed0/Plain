"""Reference logic only. These tests do not change or exercise Plain syntax."""
import hashlib
import json
from pathlib import Path
import unittest

from plainc import unicode16 as u


class Unicode16(unittest.TestCase):
    def test_provenance(self):
        root = Path(__file__).resolve().parents[1]
        raw = (root / "plainc/unicode16.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "fcced2d71211dbdf128d65ea4c6cee96a7d13dcf6c594b8ae5a74d2242466bde")
        table = json.loads(raw)
        self.assertEqual(table["source"], json.loads((root / "tools/unicode16-pins.json").read_bytes()))
        self.assertEqual(hashlib.sha256(table["license"].encode()).hexdigest(),
                         table["source"]["sha256"]["LICENSE.txt"])

    def test_nfc(self):
        for source, expected in (("", ""), ("e\u0301", "é"), ("\u1100\u1161\u11a8", "각"),
                                 ("A\u0305\u0301", "A\u0305\u0301"), ("\ufb01", "\ufb01"),
                                 ("\u0301\u0327", "\u0327\u0301"), ("Å", "Å")):
            self.assertEqual(u.nfc(source), expected)
            self.assertEqual(u.nfc(expected), expected)

    def test_full_default_case(self):
        self.assertEqual(u.upper("Straße σς"), "STRASSE ΣΣ")
        self.assertEqual(u.lower("İ ΟΣ Σ ΣΟ ΟΣΟΣ"), "i\u0307 ος σ σο οσος")
        self.assertEqual(u.lower("Α\u0301Σ\u0301Α Α\u0301Σ\u0301"), "α\u0301σ\u0301α α\u0301ς\u0301")
        self.assertEqual(u.lower("ҚАЗАҚСТАН"), "қазақстан")

    def test_graphemes(self):
        self.assertEqual(u.graphemes(""), [])
        clusters = ["e\u0301", "👨‍👩‍👧‍👦", "👍🏽", "🇰🇿", "🇦", "\r\n", "क्ष", "각"]
        self.assertEqual(u.graphemes("".join(clusters)), clusters)
