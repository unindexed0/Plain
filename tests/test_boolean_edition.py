"""Run against engc and, when built, the native CLI."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "rfcs/examples/boolean-literals"
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))


class BooleanEdition(unittest.TestCase):
    def cli(self, source, *args, status=0):
        tools = [[sys.executable, "-B", str(ROOT / "engc.py")]]
        if RUST.exists():
            tools.append([str(RUST)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "flags.eng"
            path.write_text(source, encoding="utf-8")
            results = []
            for tool in tools:
                result = subprocess.run([*tool, *args, str(path)], capture_output=True, text=True,
                                        env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                self.assertEqual(result.returncode, status, (tool, args, result.stderr))
                results.append((result.stdout, result.stderr))
            self.assertEqual(results[0], results[-1])
            return results[0][0]

    def test_literals(self):
        source = ('set enabled to true.\nif enabled, say "On".\nset enabled to false.\n'
                  'if enabled, say "Off".\nsay "true".\nsay "false".\nsay FALSE.\n')
        preview = ("--edition", "2027")
        self.assertEqual(self.cli(source, *preview, "run"), "On\ntrue\nfalse\nfalse\n")
        core = self.cli(source, *preview, "core")
        for node in ('Bool(true)', 'Bool(false)', 'Text("true")', 'Text("false")'):
            self.assertIn(node, core)
        for command in ("explain", "ir", "check"):
            self.cli(source, *preview, command)

    def test_names_and_text(self):
        source = 'set true to 5. set false to 6. say true. say false.'
        self.assertEqual(self.cli(source, "run"), "5\n6\n")
        self.assertEqual(self.cli(source, "--edition", "2026", "run"), "5\n6\n")
        self.cli(source, "--edition", "2027", "check", status=1)
        self.cli('if "false", say "Off".', "--edition", "2027", "check", status=1)
        self.cli('if true, say "On".', "check", status=1)
        self.assertEqual(self.cli('set trueish to 7. say trueish.', "--edition", "2027", "run"), "7\n")

    def test_documented_examples(self):
        for name, edition in (
            ("names", ()), ("names", ("--edition", "2026")),
            ("preview", ("--edition", "2027")), ("condition", ("--edition", "2026")),
            ("condition", ("--edition", "2027")),
        ):
            with self.subTest(name=name, edition=edition):
                source = (EXAMPLES / f"{name}.eng").read_text(encoding="ascii")
                expected = (EXAMPLES / f"{name}.expected").read_text(encoding="ascii")
                self.assertEqual(self.cli(source, *edition, "run"), expected)

    def test_documented_reservation_and_rename(self):
        source = (EXAMPLES / "names.eng").read_text(encoding="ascii")
        preview = ("--edition", "2027")
        self.cli(source, *preview, "check", status=1)
        migrated = (EXAMPLES / "renamed.eng").read_text(encoding="ascii")
        expected = (EXAMPLES / "names.expected").read_text(encoding="ascii")
        self.assertEqual(self.cli(migrated, "run"), expected)
        self.assertEqual(self.cli(migrated, *preview, "run"), expected)

    def test_bad_selector(self):
        self.cli("", "--edition", "2099", "check", status=2)
        self.cli("", "--edition", "2027", "fmt", status=2)
        self.cli("", "check", "--edition", "2027", status=2)
