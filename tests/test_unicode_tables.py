"""Synthetic records only; no upstream data or downloads required."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import unicode_tables as u


def row(cp, ccc="0", decomposition="", upper="", lower=""):
    return ";".join((cp, "TEST", "Lo", ccc, "L", decomposition, "", "", "", "N", "", "", upper, lower, ""))


class OfflineTables(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = {"version": u.VERSION, "sha256": {}}
        self.put("LICENSE.txt", "Synthetic test notice")
        self.put("UnicodeData.txt", "\n".join((
            row("0041", lower="0061"), row("0061", upper="0041"),
            row("00E9", decomposition="0065 0301"), row("0301", "230"),
            row("0344", "230", "0308 0301"), row("03A3", lower="03C3"),
            row("FB01", decomposition="<compat> 0066 0069"))))
        self.put("SpecialCasing.txt", "00DF; 00DF; 0053 0073; 0053 0053;\n"
                 "03A3; 03C2; 03A3; 03A3; Final_Sigma;\n0041; 1234; 0041; 0041; tr;")
        self.put("DerivedNormalizationProps.txt", "0344 ; Full_Composition_Exclusion")
        self.put("DerivedCoreProperties.txt", "0041..005A; Cased\n0301; Case_Ignorable\n094D; InCB; Linker")
        self.put(u.GCB, "200D ; ZWJ\n0300..036F ; Extend # comment")
        self.put(u.EMOJI, "1F468..1F469 ; Extended_Pictographic")

    def put(self, name, body):
        header = "" if name in ("LICENSE.txt", "UnicodeData.txt") else (
            "# Emoji Version 16.0\n" if name == u.EMOJI else f"# {Path(name).stem}-16.0.0.txt\n")
        raw = (header + body).encode()
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        self.manifest["sha256"][name] = hashlib.sha256(raw).hexdigest()

    def test_tables(self):
        t = u.generate(self.root, self.manifest)
        self.assertEqual(t["license"], "Synthetic test notice")
        self.assertEqual(t["compose"], [[101, 769, 233]])
        self.assertEqual(dict(t["decompose"]), {233: [101, 769], 836: [776, 769]})
        self.assertEqual(dict(t["ccc"])[769], 230)
        self.assertEqual(dict(t["upper"])[223], [83, 83])
        self.assertEqual(dict(t["lower"]), {65: [97], 223: [223], 931: [963]})
        self.assertEqual(t["conditional"], [[931, "Final_Sigma", [962], [931]]])
        self.assertEqual(t["properties"]["GCB"], [[768, 879, "Extend"], [8205, 8205, "ZWJ"]])
        self.assertEqual(t["properties"]["InCB"], [[2381, 2381, "Linker"]])
        self.assertEqual(t["properties"]["Extended_Pictographic"], [[128104, 128105]])

    def test_reproducible_cli(self):
        manifest = self.root / "pins.json"
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        outputs = [self.root / name for name in ("a", "b")]
        for path in outputs:
            subprocess.run([sys.executable, u.__file__, self.root, manifest, path], check=True)
        self.assertEqual(outputs[0].read_bytes(), outputs[1].read_bytes())

    def test_checksum(self):
        (self.root / "UnicodeData.txt").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            u.generate(self.root, self.manifest)

    def test_version(self):
        self.manifest["version"] = "15.0.0"
        with self.assertRaisesRegex(ValueError, "version"):
            u.generate(self.root, self.manifest)

    def test_ranges(self):
        self.put(u.GCB, "0300..036F; Extend\n0301; ZWJ")
        with self.assertRaisesRegex(ValueError, "overlapping"):
            u.generate(self.root, self.manifest)

    def test_invalid_row(self):
        self.put("UnicodeData.txt", "0041;missing")
        with self.assertRaisesRegex(ValueError, "UnicodeData.txt:1"):
            u.generate(self.root, self.manifest)
