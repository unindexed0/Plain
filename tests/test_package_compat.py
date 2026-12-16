"""Actual paired CLI checks for a local package migration."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_BIN", ROOT / "compiler-rs/target/release/plain"))
FIXTURES = ROOT / "registry/compat-fixtures"
TOOL = ROOT / "tools/package_compat.py"


@unittest.skipUnless(RUST.is_file(), "Build the Rust compiler or set PLAIN_BIN.")
class PackageCompat(unittest.TestCase):
    def invoke(self, *files, observe=False):
        return subprocess.run([sys.executable, TOOL, *(FIXTURES / name for name in files),
                               "--rust", RUST, *(["--observe"] if observe else [])],
                              cwd=ROOT, text=True, capture_output=True, timeout=60)

    def test_removed_command_and_changed_reading(self):
        result = self.invoke("old.eng", "breaking.eng", "phrase.eng", "reserve.eng")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertIn("command: reserve <value>", report["removed"])
        phrase, reserve = report["clients"]
        self.assertEqual(phrase["outcome"], "changed_reading_or_types")
        self.assertIn("(rate of 3) squared", phrase["before"]["reading"])
        self.assertIn("say rate of 3 squared", phrase["after"]["reading"])
        self.assertEqual(phrase["before"]["calls"][0]["arguments"], ["a whole number"])
        self.assertEqual(reserve["outcome"], "no_longer_checks")
        self.assertIn('I don\'t know the word "reserve"', reserve["after"]["check"]["stderr"])

    def test_unambiguous_addition_ignores_symbol_ordinals(self):
        result = self.invoke("old.eng", "added.eng", "phrase.eng", "reserve.eng")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["added"], ["command: confirm <value>"])
        self.assertTrue(report["compatible"])
        self.assertTrue(all(w["outcome"] == "unchanged" for w in report["clients"]))

    def test_ambiguous_addition_is_not_compatible(self):
        result = self.invoke("old.eng", "ambiguous.eng", "phrase.eng")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["removed"])
        evidence = report["clients"][0]["after"]["check"]["stderr"]
        self.assertIn("can mean 2 different things", evidence)
        self.assertIn("say (rate of 3) squared", evidence)

    def test_explicit_exports_ignore_private_helpers_and_keep_alias(self):
        result = self.invoke("explicit-old.eng", "explicit-added.eng", "alias.eng")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["public"]["old"], ["function: score of <value>"])
        self.assertEqual(report["added"], ["function: rating of <value>"])
        self.assertEqual(report["clients"][0]["outcome"], "unchanged")
        self.assertIn("score of", report["clients"][0]["before"]["reading"])

    @unittest.skipUnless(os.environ.get("PLAIN_COMPAT_OBSERVE_TEST") == "1",
                         "Enable with clang and the native GC available.")
    def test_different_behavior_only_claimed_when_observed(self):
        checked = self.invoke("old.eng", "behavior.eng", "phrase.eng")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        observed = self.invoke("old.eng", "behavior.eng", "phrase.eng", observe=True)
        self.assertEqual(observed.returncode, 1, observed.stderr)
        case = json.loads(observed.stdout)["clients"][0]
        self.assertEqual(case["outcome"], "changed_observation")
        self.assertEqual(case["before"]["run"]["stdout"], "16\n")
        self.assertEqual(case["after"]["run"]["stdout"], "25\n")

    def test_changed_inferred_type_with_same_phrase(self):
        with tempfile.TemporaryDirectory() as folder:
            version = Path(folder) / "type-change.eng"
            version.write_text('to reserve an item, say "Reserved" and then item.\n'
                               'to find rate of a number, give back "rate changed".\n',
                               encoding="utf-8")
            client = Path(folder) / "typed.eng"
            client.write_text('use "package.eng".\nsay rate of 3.\n', encoding="utf-8")
            result = subprocess.run([sys.executable, TOOL, FIXTURES / "old.eng", version, client,
                                     "--rust", RUST], cwd=ROOT, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 1, result.stderr)
        witness = json.loads(result.stdout)["clients"][0]
        self.assertEqual(witness["outcome"], "changed_reading_or_types")
        self.assertEqual(witness["before"]["core"], witness["after"]["core"])
        self.assertEqual(witness["before"]["calls"][0]["result"], "a whole number")
        self.assertEqual(witness["after"]["calls"][0]["result"], "text")

    def test_nonlocal_module_import_is_refused_before_invoking_compilers(self):
        with tempfile.TemporaryDirectory() as folder:
            module = Path(folder) / "wrong.eng"
            module.write_text('use the package "stats".\n', encoding="utf-8")
            result = subprocess.run([sys.executable, TOOL, module, FIXTURES / "added.eng",
                                     FIXTURES / "phrase.eng", "--rust", RUST],
                                    cwd=ROOT, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("modules must be standalone", result.stderr)
