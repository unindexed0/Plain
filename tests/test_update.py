"""Release updates through an isolated install and a local mirror."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
PLAIN = ROOT / "compiler-rs/target/release/plain"


class ReleaseUpdates(unittest.TestCase):
    def setUp(self):
        curl = shutil.which("curl")
        if not PLAIN.is_file() or not curl or platform.system() not in ("Linux", "Darwin"):
            self.skipTest("needs a release compiler, curl and a supported release platform")
        self.platform = {"Linux": "linux", "Darwin": "macos"}[platform.system()]
        self.arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}[platform.machine()]
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.work / "home"
        self.install = self.home / ".plain"
        self.bin = self.home / ".local/bin"
        self.cache = self.work / "cache/plain/release-check"
        self.tools = self.work / "tools"
        self.tools.mkdir()
        self.mirror = self.work / "dist"
        self.lookups = self.work / "lookups"
        self.metadata = self.work / "release.json"
        self.executable(self.tools / "curl", f'''#!/bin/sh
case "$*" in
  *api.github.com/repos/example/plain/releases/latest*)
    printf 'lookup\\n' >> "$PLAIN_TEST_LOOKUPS"
    if [ -f "$PLAIN_TEST_RELEASE" ]; then cat "$PLAIN_TEST_RELEASE"; else exit 6; fi ;;
  *) exec {shlex.quote(curl)} "$@" ;;
esac
''')
        self.env = dict(os.environ, HOME=str(self.home), XDG_CACHE_HOME=str(self.cache.parent.parent),
                        PATH=f"{self.tools}{os.pathsep}{os.environ['PATH']}", PLAIN_DOWNLOAD=self.mirror.as_uri(),
                        PLAIN_REPO="example/plain", PLAIN_TEST_LOOKUPS=str(self.lookups), PLAIN_TEST_RELEASE=str(self.metadata))
        for key in ("PLAIN_HOME", "PLAIN_INSTALL_DIR", "PLAIN_NO_UPDATE_CHECK", "PLAIN_VERSION"):
            self.env.pop(key, None)
        self.bin.mkdir(parents=True)
        installed = self.install / "bin/plain"
        self.bundle_tools(self.install)
        installed.parent.mkdir()
        shutil.copy2(PLAIN, installed)
        self.plain = self.bin / "plain"
        self.plain.symlink_to(installed)
        self.program = self.work / "hello.eng"
        self.program.write_text('say "hello".\n', encoding="utf-8")

    def executable(self, path, source):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        path.chmod(0o755)

    def bundle_tools(self, path):
        self.executable(path / "lib/plain/zig/zig", "#!/bin/sh\nexit 1\n")
        gc = path / "lib/plain/gc/lib/libgc.a"
        gc.parent.mkdir(parents=True)
        gc.touch()

    def release(self, tag, reported=None):
        self.metadata.write_text(json.dumps({"tag_name": tag, "draft": False, "prerelease": False}), encoding="utf-8")
        name = f"plain-{tag}-{self.arch}-{self.platform}"
        root = self.work / "package" / name
        self.bundle_tools(root)
        self.executable(root / "bin/plain", f"#!/bin/sh\nprintf 'plain %s (edition 2026)\\n' {shlex.quote(reported or tag[1:])}\n")
        folder = self.mirror / tag
        folder.mkdir(parents=True)
        archive = folder / f"{name}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(root, arcname=name)
        checksum = archive.with_suffix(".gz.sha256")
        checksum.write_text(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n", encoding="utf-8")
        return archive, checksum

    def invoke(self, *args, env=None):
        return subprocess.run([self.plain, *args], env=self.env if env is None else env, cwd=self.work,
                              capture_output=True, text=True, timeout=20)

    def test_plain_update_installs_the_latest_release(self):
        tag = "v900.12.3"
        self.release(tag)
        sentinel = self.home / "project.eng"
        sentinel.write_text('say "my work".\n', encoding="utf-8")
        result = self.invoke("update")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Updated to plain 900.12.3", result.stdout)
        self.assertEqual(self.invoke("--version").stdout, "plain 900.12.3 (edition 2026)\n")
        self.assertTrue(self.plain.is_symlink())
        self.assertEqual((self.install / ".plain-install").read_text(), f"{tag}\n")
        self.assertEqual(sentinel.read_text(), 'say "my work".\n')
        self.assertFalse(list(self.home.glob(".plain-stage.*")))

    def test_plain_update_preserves_the_old_install_on_failure(self):
        current = self.invoke("--version").stdout
        _, checksum = self.release("v900.12.4", reported="900.12.1")
        original = checksum.read_text()
        checksum.write_text(f"{'0' * 64}  unused\n", encoding="utf-8")
        rejected = self.invoke("update")
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("does not match its SHA-256", rejected.stderr)
        self.assertEqual(self.invoke("--version").stdout, current)
        self.assertFalse(list(self.home.glob(".plain-stage.*")))
        checksum.write_text(original, encoding="utf-8")
        rejected = self.invoke("update")
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("does not report version", rejected.stderr)
        self.assertEqual(self.invoke("--version").stdout, current)
        self.assertFalse((self.home / ".plain.update-lock").exists())
        self.metadata.write_text('{"tag_name":"v0.0.1"}', encoding="utf-8")
        done = self.invoke("update")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("is up to date", done.stdout)

    def test_release_notice_is_shared_by_run_and_check_and_silent_offline(self):
        self.metadata.write_text('{"tag_name":"v900.1.0"}', encoding="utf-8")
        first = self.invoke("check", "--json", self.program)
        self.assertEqual(json.loads(first.stdout), {"ok": True, "file": "hello.eng"})
        self.assertEqual(first.stderr, "Plain v900.1.0 is available. Update with plain update.\n")
        second = self.invoke("check", self.program)
        self.assertEqual((second.returncode, second.stderr), (0, ""))
        self.assertEqual(self.lookups.read_text().splitlines(), ["lookup"])
        self.cache.write_text(str(int(time.time()) - 86_401), encoding="ascii")
        run = self.invoke("run", self.work / "absent.eng")
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stderr.splitlines()[0], first.stderr.strip())
        self.assertEqual(self.lookups.read_text().splitlines(), ["lookup", "lookup"])
        self.cache.write_text("1", encoding="ascii")
        self.metadata.unlink()
        offline = self.invoke("check", self.program)
        again = self.invoke("check", self.program)
        self.assertEqual((offline.returncode, offline.stderr, again.returncode, again.stderr), (0, "", 0, ""))
        self.assertEqual(self.lookups.read_text().splitlines(), ["lookup", "lookup", "lookup"])
        self.cache.write_text("1", encoding="ascii")
        self.invoke("check", self.program, env=dict(self.env, PLAIN_NO_UPDATE_CHECK="1"))
        self.assertEqual(self.lookups.read_text().splitlines(), ["lookup", "lookup", "lookup"])
