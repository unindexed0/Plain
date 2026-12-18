import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("version_docs", ROOT / "tools/version_docs.py")
version_docs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(version_docs)


class VersionDocsSearch(unittest.TestCase):
    def test_late_prose_is_indexed_for_own_version_and_visible_in_linked_section(self):
        versions = [dict(id=v, label=v) for v in ("development", "v0.5")]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "docs"
            for version, zone in zip(versions, ("America/New_York", "Europe/Berlin")):
                source = root / version["id"]
                spec = "# Dates and times\n" + "Early prose.\n" * 6
                version_docs.put(source / "SPEC.md", spec + "\n```\nFenced sample marker\n```\n\n" + zone + " & more\n")
                version_docs.put(source / "AGENTS.md", "# Guide\n")
                version_docs.render_version(output, version, versions, [], source, [], {}, [])

            current = output / "development"
            archive = output / "v0.5"
            index = (current / "index.html").read_text()
            archived_index = (archive / "index.html").read_text()
            self.assertRegex(index, r'data-doc-search="[^"]*america/new_york[^"]*">')
            self.assertNotIn("europe/berlin", index)
            self.assertIn("europe/berlin", archived_index)
            self.assertNotIn("america/new_york", archived_index)
            self.assertIn('href="reference.html#section-1">Dates and times</a>', index)
            reference = (current / "reference.html").read_text()
            self.assertIn('id="section-1"', reference)
            self.assertIn('../v0.5/reference.html', reference)
            self.assertNotIn("America/New_York", (current / "index.html").read_text())
            self.assertIn("<p>America/New_York &amp; more</p></section>", reference)
            self.assertNotIn("Fenced sample marker", reference)
            self.assertNotIn("fenced sample marker", index)
            self.assertNotIn("Europe/Berlin", reference)
            self.assertIn("<p>Europe/Berlin &amp; more</p>", (archive / "reference.html").read_text())
            self.assertIn("America/New_York", (current / "source/SPEC.md").read_text())
