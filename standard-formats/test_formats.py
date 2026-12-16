"""Run with python3 -m unittest discover -s standard-formats."""
import json
from pathlib import Path
import unittest

from plain_formats import FormatError, read_document, write_document

HERE = Path(__file__).parent


class Formats(unittest.TestCase):
    def test_reference_structures(self):
        for fmt in ("xml", "yaml", "toml"):
            filename = "reference." + fmt
            with self.subTest(format=fmt):
                tree = read_document(fmt, filename, (HERE / filename).read_text())
                model = json.loads(tree)
                if fmt == "xml":
                    self.assertEqual(model["name"], "library")
                    self.assertEqual(list(model["attributes"].items()), [("name", "A & B"), ("region", "Demo")])
                    self.assertEqual([x if isinstance(x, str) else x["name"] for x in model["children"]],
                                     ["start", "book", "then", "note", "book", "end"])
                    self.assertEqual(model["children"][1]["attributes"], {"id": "1"})
                    self.assertEqual(model["children"][3]["children"], ["Hello"])
                else:
                    self.assertEqual(model["catalog"]["books"], [{"id": 1, "title": "History"}, {"id": 2, "title": "Law"}])
                    self.assertIs(model["active"], True)
                    self.assertEqual(model["rating"], 1.25)
                    if fmt == "yaml":
                        self.assertIn("empty", model)
                        self.assertIsNone(model["empty"])
                saved = write_document(fmt, filename, tree)
                self.assertEqual(read_document(fmt, filename, saved), tree)

    def test_normal_malformed_syntax(self):
        for fmt, location in [("xml", "2:11"), ("yaml", "3:12"), ("toml", "2:9")]:
            filename = "broken." + fmt
            with self.subTest(format=fmt):
                with self.assertRaisesRegex(FormatError, f'"broken[.]{fmt}":{location}:'):
                    read_document(fmt, filename, (HERE / filename).read_text())

    def test_writes_validate_subset(self):
        with self.assertRaisesRegex(FormatError, "TOML has no null"):
            write_document("toml", "settings.toml", '{"missing":null}')
        with self.assertRaisesRegex(FormatError, "expected XML"):
            write_document("xml", "book.xml", '{"name":"book","attributes":{"id":5},"children":[]}')
        with self.assertRaisesRegex(FormatError, "unique text key"):
            read_document("yaml", "settings.yaml", "name: A\nname: B\n")
        with self.assertRaisesRegex(FormatError, "outside the Plain range"):
            read_document("toml", "settings.toml", "value = 9223372036854775808\n")
        with self.assertRaisesRegex(FormatError, "1 MB limit"):
            read_document("yaml", "settings.yaml", "#" + "a" * 1_000_000)

    def test_xml_unicode_names_and_normalized_whitespace(self):
        source = '<caf\u00e9 theme="demo">a&#13;b&#10;c</caf\u00e9>'
        tree = read_document("xml", "book.xml", source)
        self.assertEqual(read_document("xml", "saved.xml", write_document("xml", "saved.xml", tree)), tree)
