"""Strict name checks. Set PLAIN_STRICT_BIN to test a native compiler too."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class StrictChecks(unittest.TestCase):
    def test_check(self):
        commands = [[sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "engc.py")]]
        if os.environ.get("PLAIN_STRICT_BIN"):
            commands.append([os.environ["PLAIN_STRICT_BIN"]])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strict.eng"
            for expr, strict, ok in [
                ("scroe", False, True),
                ("scroe", True, False),
                ('"scroe"', True, True),
                ("score", True, True),
                ('the length of "hello"', True, True),
            ]:
                path.write_text(f"set score to 5.\nsay {expr}.\n", encoding="utf-8")
                for command in commands:
                    with self.subTest(command=command, expr=expr, strict=strict):
                        args = command + ["check", str(path), "--json"]
                        if strict:
                            args.append("--strict")
                        result = subprocess.run(args, capture_output=True, text=True,
                                                env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
                        report = json.loads(result.stdout)
                        self.assertEqual(report["ok"], ok)
                        if not ok:
                            self.assertEqual(report["line"], 2)
                            self.assertIn('Unknown name "scroe". Did you mean "score"?', report["message"])


if __name__ == "__main__":
    unittest.main()
