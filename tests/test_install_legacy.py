"""The shell installer's legacy archive path must not delete a working command."""
import hashlib
import io
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
import unittest

INSTALL = Path(__file__).resolve().parents[1] / "install.sh"


@unittest.skipUnless(platform.system() == "Linux" and all(
    shutil.which(tool) for tool in ("sh", "curl", "tar")), "requires Linux shell installer tools")
class LegacyInstall(unittest.TestCase):
    def exercise(self, scenario):
        arch = {"x86_64": "x86_64", "aarch64": "aarch64"}.get(platform.machine())
        if arch is None:
            self.skipTest("no release for this architecture")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            home, bin_dir, shim = (root / part for part in ("home", "bin", "shim"))
            release = root / "dist" / "v0.2.0"
            for path in (home, bin_dir, shim, release):
                path.mkdir(parents=True)
            name = f"plain-v0.2.0-{arch}-linux"
            archive = release / f"{name}.tar.gz"
            command = bin_dir / "plain"
            old = b"#!/bin/sh\necho old\n"
            new = b"#!/bin/sh\necho 'plain 0.2.0'\n"
            command.write_bytes(old)
            command.chmod(0o755)
            with tarfile.open(archive, "w:gz") as tar:
                entry = tarfile.TarInfo(f"{name}/{'README' if scenario == 'missing' else 'plain'}")
                entry.size = len(new)
                tar.addfile(entry, io.BytesIO(new))
            Path(f"{archive}.sha256").write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + "\n")
            if scenario == "interrupt":
                hook = shim / "chmod"
                hook.write_text(
                    '#!/bin/sh\n'
                    'command -p chmod "$@" || exit $?\n'
                    'case "$2" in */.plain-install.*) kill -TERM "$PPID";; esac\n'
                )
                hook.chmod(0o755)
            env = {
                "HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}",
                "PLAIN_INSTALL_DIR": str(bin_dir), "PLAIN_VERSION": "v0.2.0",
                "PLAIN_REPO": "", "PLAIN_NO_MODIFY_PATH": "1",
                "PLAIN_DOWNLOAD": (root / "dist").as_uri(),
            }
            result = subprocess.run(["sh", INSTALL], cwd=root, env=env,
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0 if scenario == "valid" else 1, result.stderr)
            self.assertEqual(command.read_bytes(), new if scenario == "valid" else old)
            self.assertTrue(os.access(command, os.X_OK))
            self.assertEqual(list(bin_dir.iterdir()), [command])
            if scenario == "missing":
                self.assertIn(b"The release does not contain a Plain executable.", result.stderr)

    def test_missing_legacy_member_preserves_command(self):
        self.exercise("missing")

    def test_valid_legacy_archive_installs_command(self):
        self.exercise("valid")

    def test_interruption_after_staging_preserves_command(self):
        self.exercise("interrupt")
