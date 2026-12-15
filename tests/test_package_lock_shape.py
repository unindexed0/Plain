"""Malformed lock tables still produce the ordinary offline package diagnostic."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PackageLockShape(unittest.TestCase):
    def test_check_json_treats_non_object_tables_as_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "main.eng").write_text('use the package "dummy".\n', encoding="ascii")
            lock = project / "plain.lock"
            for data in (b"{}", b"[]", b'{"names":[]}'):
                with self.subTest(lock=data):
                    lock.write_bytes(data)
                    result = subprocess.run(
                        [sys.executable, "-B", str(ROOT / "engc.py"), "check", "main.eng", "--json"],
                        cwd=project, env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"),
                        capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stderr, "")
                    self.assertEqual(json.loads(result.stdout), {
                        "ok": False, "file": "main.eng", "line": 1, "ambiguous": False,
                        "message": 'The package "dummy" is not in plain.lock yet. Run: plain get main.eng',
                    })
                    self.assertEqual(lock.read_bytes(), data)
