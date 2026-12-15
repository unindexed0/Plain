"""Strict receiver checks. PLAIN_STRICT_BIN enables native CLI parity."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.errors import EngError

ORDER = """a courier has a name (text).
an order has an address (required text) and a courier (courier or nothing).
set driver to a new courier with name "Sam".
set sale to a new order with address "Park" and courier driver.
set alias to sale.
"""
READ = "say the name of the courier of sale."
GUARD = "if the courier of sale is not nothing"
EMPTY = ORDER.replace(" and courier driver", "")


class StrictPresence(unittest.TestCase):
    def test_strict_check_and_native_parity(self):
        commands = [[sys.executable, "-B", str(Path(engc.__file__).resolve())]]
        if os.environ.get("PLAIN_STRICT_BIN"):
            commands.append([os.environ["PLAIN_STRICT_BIN"]])
        cases = [
            (ORDER + GUARD + ", " + READ, 0),
            (EMPTY + "if the courier of sale is something, " + READ, 0),
            (ORDER + 'if the courier of sale is nothing\n  say "none".\notherwise\n  ' + READ + "\nthat's all.", 0),
            (ORDER + READ, 6),
            (ORDER + GUARD + ", " + READ + "\n" + READ, 7),
            (ORDER + GUARD + "\n  " + READ + "\notherwise\n  " + READ + "\nthat's all.", 9),
            (ORDER + GUARD + "\n  set the courier of alias to nothing.\n  " + READ + "\nthat's all.", 8),
            (ORDER + GUARD + "\n  set sale to a new order with address \"Oak\".\n  " + READ + "\nthat's all.", 8),
            (ORDER + "set rider to the courier of sale.\nsay the name of rider.", 7),
            (ORDER + "set rider to the courier of sale.\nif rider is something, say the name of rider.", 0),
            (ORDER + GUARD + "\n  say the name of the courier of alias.\nthat's all.", 7),
            (ORDER + GUARD + "\n  set the courier of sale to nothing.\n  " + READ + "\nthat's all.", 8),
            (ORDER + 'to greetvisitor, say "start".\n' + GUARD + "\n  greetvisitor.\n  " + READ + "\nthat's all.", 9),
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "order.eng"
            for text, error_line in cases:
                with self.subTest(source=text):
                    path.write_text(text, encoding="utf-8")
                    results = [subprocess.run(cmd + ["check", str(path), "--strict", "--json"],
                                              capture_output=True, text=True, timeout=30,
                                              env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")) for cmd in commands]
                    for p in results:
                        self.assertEqual(p.returncode, int(bool(error_line)), p.stderr or p.stdout)
                        self.assertEqual(p.stdout, results[0].stdout)
                    report = json.loads(results[0].stdout)
                    self.assertEqual(report["ok"], not error_line)
                    if error_line:
                        self.assertEqual(report["file"], "order.eng")
                        self.assertEqual(report["line"], error_line)
                        self.assertIn("may be nothing", report["message"])

    def test_guard_and_legacy_runtime(self):
        for text, expected in [(EMPTY, ""), (ORDER, "Sam\n")]:
            out = io.StringIO()
            engc.run(engc.compile_source(text + GUARD + ", " + READ, strict=True), out=out)
            self.assertEqual(out.getvalue(), expected)
        program = engc.compile_source(EMPTY + READ)
        with self.assertRaisesRegex(EngError, "it is nothing"):
            engc.run(program)
