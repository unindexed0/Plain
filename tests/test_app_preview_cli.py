import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_durable_app_trace import APP


@unittest.skipUnless(os.getenv("PLAIN_APP_PREVIEW_BINARY"), "requires native plain")
class AppPreview(unittest.TestCase):
    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a space.eng"
            alias = Path(tmp) / "alias.eng"
            alias.symlink_to(path)
            for source, status in [(APP, 0), ('fail with "early".\n' + APP, 1)]:
                path.write_text(source, encoding="utf-8")
                reports = []
                for cli in ([sys.executable, "engc.py"], [os.environ["PLAIN_APP_PREVIEW_BINARY"]]):
                    def run(*flags):
                        return subprocess.run([*cli, "test", str(alias), *flags], capture_output=True,
                                              text=True, timeout=45)
                    result = run("--app-coverage")
                    self.assertEqual(result.returncode, status, result)
                    report = json.loads(result.stderr.splitlines()[-1])
                    self.assertEqual(report["complete"], not status)
                    if status:
                        self.assertEqual([case["points"] for case in report["cases"]], [None, None])
                    else:
                        points = report["cases"][1]["points"]
                        self.assertEqual([p["file"] for p in points], [path.name] * 2)
                        self.assertEqual([p["hit"] for p in points], [False, True])
                        ordinary = run()
                        self.assertEqual(ordinary.returncode, 0)
                        self.assertEqual(ordinary.stdout, result.stdout)
                        self.assertNotIn("plain-app-branches-preview", ordinary.stderr)
                    reports.append(report)
                self.assertEqual(*reports)

    def test_local_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            root.mkdir()
            path = root / "main.eng"
            lib, screen = APP.split("on the ", 1)
            path.write_text('use "score.eng".\non the ' + screen, encoding="utf-8")
            for local in (True, False):
                target = (root if local else Path(tmp)) / "actual.eng"
                target.write_text(lib, encoding="utf-8")
                link = root / "score.eng"
                link.symlink_to(target)
                for cli in ([sys.executable, "engc.py"], [os.environ["PLAIN_APP_PREVIEW_BINARY"]]):
                    result = subprocess.run([*cli, "test", str(path), "--app-coverage"],
                                            capture_output=True, text=True, timeout=45)
                    self.assertEqual(result.returncode, 0, result)
                    report = json.loads(result.stderr.splitlines()[-1])
                    self.assertTrue(report["complete"])
                    for case in report["cases"]:
                        self.assertEqual([p["file"] for p in case["points"]], [target.name] * (2 if local else 0))
                link.unlink()

    def test_usage_rejects_directory_and_combined_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.eng"
            for cli in ([sys.executable, "engc.py"], [os.environ["PLAIN_APP_PREVIEW_BINARY"]]):
                help_output = subprocess.run(cli, capture_output=True, text=True, timeout=10)
                self.assertIn("FILE --app-coverage", help_output.stdout + help_output.stderr)
                for path, flags, message in (
                    (root, ["--app-coverage"], "Use --app-coverage with one file."),
                    (missing, ["--mock", "[]", "--app-coverage"], "Use --app-coverage by itself"),
                    (missing, ["--app-coverage", "--update-snapshot", "home"], "Use --app-coverage by itself"),
                ):
                    result = subprocess.run([*cli, "test", str(path), *flags],
                                            capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 1, result)
                    self.assertIn(message, result.stderr)
                    self.assertEqual(result.stdout, "")
