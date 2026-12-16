import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """use export score.
use export tally.
use private bonus.
# Hidden
to find bonus of a number, give back the number plus 1.
to find secret of a number, give back the number plus 2.
# Add a point.
Note: Example: say score of 41.
to find score of a number, give back bonus of the number.
# Example: say tally of 41.
to find tally of a number, give back the number plus 3.
"""


class Documentation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.module = Path(tmp.name) / "math.eng"

    def invoke(self, source=SOURCE, version="1.0.0"):
        self.module.write_bytes(source.encode())
        return subprocess.run([sys.executable, "-m", "tools.module_docs", str(self.module), version],
                              cwd=ROOT, capture_output=True, text=True)

    def test_public_examples(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, self.invoke().stdout)
        for private in ("bonus", "secret", "Hidden"):
            self.assertNotIn(private, result.stdout)
        data = json.loads(result.stdout)
        self.assertEqual(data["sha256"], hashlib.sha256(SOURCE.encode()).hexdigest())
        entries = data["functions"]
        self.assertEqual([f["name"] for f in entries], ["score", "tally"])
        self.assertEqual(entries[0]["comments"], ["Add a point."])
        commands = [[sys.executable, "engc.py"]]
        if os.getenv("PLAIN_BIN"):
            commands.append([os.environ["PLAIN_BIN"]])
        for entry, expected in zip(entries, ["42", "44"]):
            self.assertEqual(entry["call"], entry["name"] + " of <number>")
            self.assertEqual(entry["parameters"], {"number": "a whole number"})
            self.assertEqual(entry["result"], "a whole number")
            main = self.module.with_name("main.eng")
            main.write_text(entry["examples"][0], encoding="utf-8")
            for command in commands:
                self.assertEqual(subprocess.check_output(command + ["run", str(main)], cwd=ROOT,
                                                         text=True).strip(), expected)

    def test_invalid(self):
        for source in (SOURCE.replace("say score", "say bonus"), SOURCE.replace("say score of 41.", ""),
                       'use "missing.eng".\n' + SOURCE, SOURCE.replace("say score of 41.", 'use "x.eng".')):
            result = self.invoke(source)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(result.stdout)

    def test_revision(self):
        old = json.loads(self.invoke().stdout)
        new = json.loads(self.invoke(SOURCE.replace("plus 1", "plus 2"), "1.0.1").stdout)
        self.assertEqual(new["version"], "1.0.1")
        self.assertNotEqual(old["sha256"], new["sha256"])
