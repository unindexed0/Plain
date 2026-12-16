"""Real conformance runs and controls for the public report path."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "conformance/run.py"
CONTROL = ROOT / "conformance/adapters/lexical_control.py"
ADAPTER = ROOT / "conformance/adapters/plain_cli.py"
RUST = Path(os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))


class SpecConformance(unittest.TestCase):
    def run_control(self, argv, *options, deadline=10):
        return subprocess.run([sys.executable, str(RUN), "--adapter", json.dumps(argv), *options],
                              capture_output=True, text=True, timeout=deadline)

    def test_same_corpus_through_real_frontends(self):
        commands = [("reference", [sys.executable, str(ROOT / "engc.py")])]
        if RUST.is_file():
            commands.append(("native", [str(RUST.resolve())]))
        elif os.getenv("PLAIN_CONFORMANCE_REQUIRE_RUST") == "1":
            self.fail("The paired conformance test requires the built Rust CLI.")
        cases = json.loads((ROOT / "conformance/suite.json").read_text(encoding="utf-8"))["cases"]
        count = sum(len(case["editions"]) for case in cases)
        for name, cmd in commands:
            with self.subTest(backend=name):
                result = self.run_control([sys.executable, str(ADAPTER), *cmd], deadline=90)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertIn(f"{count} passed; 0 mismatched; 0 adapter errors", result.stdout)

    def test_independent_control_detects_only_the_2027_divergence(self):
        result = self.run_control([sys.executable, str(CONTROL)], "--case", "edition.bool-keyword")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("PASS edition 2026, rule 13, edition.bool-keyword", result.stdout)
        self.assertIn("FAIL edition 2027, rule 13, edition.bool-keyword", result.stdout)
        self.assertIn("minimal source:\n    say TRUE.\n", result.stdout)
        self.assertIn("1 passed; 1 mismatched; 0 adapter errors", result.stdout)

    def test_bad_adapter_response_is_not_a_conformance_result(self):
        for code in (
            'print("{}")',
            'print(\'{"status":"ok","stdout":"true\\\\n","stdout":"false\\\\n"}\')',
            'raise SystemExit(1)',
            'import time; time.sleep(30)',
        ):
            with self.subTest(code=code):
                result = self.run_control([sys.executable, "-c", code], "--case", "edition.bool-keyword",
                                          "--edition", "2027", "--timeout", "1")
                self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
                self.assertIn("ADAPTER ERROR edition 2027, rule 13", result.stdout)
                self.assertIn("0 passed; 0 mismatched; 1 adapter errors", result.stdout)

    def test_empty_selection_is_not_a_pass(self):
        result = self.run_control([sys.executable, str(CONTROL)], "--case", "does.not.exist")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("no matching cases", result.stderr)
