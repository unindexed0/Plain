"""Malformed lock tables still produce the ordinary offline package diagnostic."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PackageLockShape(unittest.TestCase):
    def tap(self, command, project, *args):
        return subprocess.run([*command, *args], cwd=project,
                              env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"),
                              capture_output=True, text=True, timeout=20)

    def compilers(self):
        yield [sys.executable, "-B", str(ROOT / "engc.py")]
        if os.getenv("PLAIN_BIN"):
            yield [str(Path(os.environ["PLAIN_BIN"]).resolve())]

    def test_unversioned_legacy_entry_still_loads_offline(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "main.eng").write_text('use the package "dummy".\nsay "legacy".\n', encoding="ascii")
            data = b"Note: neutral cached package.\n"
            fixture = "fixture.example.invalid/f.eng"
            cache = project / "plain-packages" / fixture
            cache.parent.mkdir(parents=True)
            cache.write_bytes(data)
            url = "https://" + fixture
            lock = project / "plain.lock"
            lock.write_text(json.dumps({"edition": "2026", "names": {"dummy": {"url": url}},
                                        "packages": {url: hashlib.sha256(data).hexdigest()}}))
            original = lock.read_bytes()
            for cmd in self.compilers():
                result = self.tap(cmd, project, "run", "main.eng")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "legacy\n", ""))
                self.assertEqual(lock.read_bytes(), original)

    def test_check_json_treats_malformed_named_entries_as_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "main.eng").write_text('use the package "dummy".\n', encoding="ascii")
            lock = project / "plain.lock"
            for data in (b"{}", b"[]", b'{"names":[]}', b'{"names":{"dummy":[1]}}',
                         b'{"names":{"dummy":{"version":"1.0.0"}}}',
                         b'{"names":{"dummy":{"version":1,"url":"https://fixture.example.invalid/f.eng"}}}'):
                with self.subTest(lock=data):
                    lock.write_bytes(data)
                    for cmd in self.compilers():
                        result = self.tap(cmd, project, "check", "main.eng", "--json")
                        self.assertEqual(result.returncode, 1)
                        self.assertEqual(result.stderr, "")
                        self.assertEqual(json.loads(result.stdout), {
                            "ok": False, "file": "main.eng", "line": 1, "ambiguous": False,
                            "message": 'The package "dummy" is not in plain.lock yet. Run: plain get main.eng',
                        })
                        self.assertEqual(lock.read_bytes(), data)
