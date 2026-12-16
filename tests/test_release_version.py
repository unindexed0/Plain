"""Exercise the public version tool and validate trusted actual tagged compiler archives."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/release_version.py"


class VersionPolicy(unittest.TestCase):
    def tool(self, *args, code=0):
        p = subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, code, p.stderr)
        return p

    def test_examples(self):
        for old, change, wanted in (
            ("1.4.2", "fix", "1.4.3"), ("1.4.2", "feature", "1.5.0"),
            ("1.4.2", "break", "2.0.0"), ("0.9.5", "break", "0.10.0"),
            ("0.9.5", "feature", "0.10.0"), ("0.9.5", "fix", "0.9.6"),
            ("0.9.5", "promote", "1.0.0"),
        ):
            with self.subTest(old=old, change=change):
                self.assertEqual(self.tool("bump", old, change).stdout, wanted + "\n")
        self.tool("bump", "01.4.2", "fix", code=1)
        self.tool("bump", "1.4.2", "promote", code=1)
        self.tool("bump", "1.4.2-rc.1", "fix", code=1)
        self.tool("bump", "1.4.18446744073709551615", "fix", code=1)

    def test_actual_archive_and_independent_failures(self):
        executable = os.environ.get("PLAIN_TAGGED_TEST_BINARY")
        if not executable:
            self.skipTest("set PLAIN_TAGGED_TEST_BINARY and PLAIN_TAGGED_TEST_TAG to a built native compiler and its tag")
        target = "x86_64-linux"
        out = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="Plain stable gate ")))

        def bundle(tag):
            folder = out / f"plain-{tag}-{target}"
            local = folder / "bin/plain"
            local.parent.mkdir(parents=True)
            shutil.copy2(executable, local)
            self.tool("stamp", tag, target, folder)
            return folder

        def archive(folder):
            path = out / (folder.name + ".tar.gz")
            with tarfile.open(path, "w:gz") as tar:
                tar.add(folder, arcname=folder.name)
            record_hash(path)
            return path

        def record_hash(path):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            path.with_suffix(".gz.sha256").write_text(f"{digest}  {path.name}\n")

        tag = os.environ.get("PLAIN_TAGGED_TEST_TAG") or os.environ.get("PLAIN_RELEASE_TAG", "v9.8.7")
        version = tag.removeprefix("v")
        edition = str(json.loads((ROOT / "lexicon.json").read_bytes())["edition"])
        wrong = "v9.8.8" if tag != "v9.8.8" else "v9.8.7"
        alternate_edition = "2027" if edition != "2027" else "2026"
        folder = bundle(tag)
        binary = folder / "bin/plain"
        self.assertEqual(subprocess.check_output([binary, "--version"], text=True), f"plain {version} (edition {edition})\n")
        packaged = archive(folder)
        good = json.loads(self.tool("verify", tag, target, packaged).stdout)
        self.assertEqual(good["reported"], f"plain {version} (edition {edition})")
        self.assertIn("archive name", self.tool("verify", wrong, target, packaged, code=1).stderr)
        self.assertIn("native target", self.tool("verify", tag, "aarch64-linux", packaged, code=1).stderr)
        with packaged.open("ab") as f:
            f.write(b"transport damage")
        self.assertIn("SHA-256 mismatch", self.tool("verify", tag, target, packaged, code=1).stderr)

        marker = folder / "release.json"
        original = json.loads(marker.read_bytes())
        for key, value in (("tag", wrong), ("edition", alternate_edition), ("binary_sha256", "0" * 64)):
            marker.write_text(json.dumps({**original, key: value}))
            self.assertIn("release.json does not match", self.tool("verify", tag, target, archive(folder), code=1).stderr)

        # A different tag and a newly matching digest/metadata alone are not enough.
        self.assertIn("--version does not match", self.tool("verify", wrong, target, archive(bundle(wrong)), code=1).stderr)
