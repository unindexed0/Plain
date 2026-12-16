"""Real loopback registry tests. Set PLAIN_RUST to require an additional Rust CLI."""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

ROOT = Path(__file__).resolve().parents[1]


def use(name, version=""):
    return f'use the package "{name}"' + (f' version "{version}"' if version else "") + ".\n"


class DependencySolver(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        rust = Path(os.environ.get("PLAIN_RUST", ROOT / "compiler-rs/target/release/plain"))
        self.drivers = [[sys.executable, str(ROOT / "engc.py")]]
        if rust.is_file() or "PLAIN_RUST" in os.environ:
            self.drivers.append([str(rust.resolve())])
        self.bodies, self.catalog, self.hits = {}, {}, []
        fixture = self

        class Registry(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                fixture.hits.append(self.path)
                if self.path == "/index.json":
                    body = json.dumps({"packages": fixture.catalog}).encode()
                elif self.path in fixture.bodies:
                    body = fixture.bodies[self.path]
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Registry)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        self.env = dict(os.environ, PLAIN_REGISTRY=self.origin + "/index.json", NO_PROXY="127.0.0.1")

    def package(self, name, version, source, address=None, digest=None):
        path = address or f"/{name}/{version}.eng"
        data = source.encode()
        self.bodies[path] = data
        self.catalog.setdefault(name, {"versions": {}})["versions"][version] = {
            "url": self.origin + path, "sha256": digest or sha256(data).hexdigest(),
        }

    def project(self, name, program, prior=False):
        folder = self.workspace / name
        folder.mkdir()
        (folder / "main.eng").write_text(program)
        if prior:
            (folder / "plain.lock").write_bytes(b"old lock\r\n")
            (folder / "plain-packages" / "old").mkdir(parents=True)
            (folder / "plain-packages" / "old" / "kept.eng").write_bytes(b"old source\0\n")
        return folder

    @staticmethod
    def snapshot(folder):
        return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}

    def cli(self, driver, folder, *command, ok=True):
        result = subprocess.run([*driver, *command], cwd=folder, env=self.env,
                                capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result

    def compatible_graph(self, right):
        self.package("north", "1.0.0", use("common", "1"))
        self.package("south", "1.0.0", 'use "helper.eng".\n')
        self.bodies["/south/helper.eng"] = use("common", right).encode()
        for number, version in [(190, "1.9.0"), (124, "1.2.4"), (127, "1.2.7"), (200, "2.0.0")]:
            self.package("common", version, f"to find the package mark of a number, give back the number + {number}.\n")

    def test_compatible_prefixes_choose_highest_compatible_and_lock_matches(self):
        self.compatible_graph("1.2")
        locks = []
        for i, driver in enumerate(self.drivers):
            project = self.project(f"compatible-{i}", 'use "local.eng".\n' + use("south", "1") + use("common")
                                   + "say the package mark of 1.\n", prior=True)
            (project / "local.eng").write_text(use("north", "1"))
            self.cli(driver, project, "get", "main.eng")
            raw = (project / "plain.lock").read_bytes()
            lock = json.loads(raw)
            self.assertEqual(lock["names"]["common"]["version"], "1.2.7")
            self.assertEqual(len(lock["packages"]), 4)
            self.assertEqual(self.cli(driver, project, "run", "main.eng").stdout, "128\n")
            shutil.rmtree(project / "plain-packages")
            self.cli(driver, project, "get", "--locked", "main.eng")
            self.assertEqual((project / "plain.lock").read_bytes(), raw)
            self.assertEqual(self.cli(driver, project, "run", "main.eng").stdout, "128\n")
            locks.append(raw)
        self.assertTrue(all(lock == locks[0] for lock in locks))
        for command in ("check", "core", "ir", "explain", "fmt"):
            results = [self.cli(driver, project, command, "main.eng").stdout for driver in self.drivers]
            self.assertTrue(all(result == results[0] for result in results), command)

    def test_conflict_reports_both_chains_and_does_not_tamper_with_old_state(self):
        self.compatible_graph("2")
        messages = []
        for i, driver in enumerate(self.drivers):
            for prior in (False, True):
                project = self.project(f"conflict-{i}-{prior}", 'use "local.eng".\n' + use("south", "1"), prior)
                (project / "local.eng").write_text(use("north", "1"))
                before = self.snapshot(project)
                result = self.cli(driver, project, "get", "main.eng", ok=False)
                self.assertIn("main.eng -> local.eng -> north@1 -> common@1", result.stderr)
                self.assertIn("main.eng -> south@1 -> helper.eng -> common@2", result.stderr)
                self.assertEqual(self.snapshot(project), before)
                self.assertEqual((project / "plain-packages").exists(), prior)
                self.assertFalse(list(project.glob(".plain-get-*")))
                messages.append(result.stderr)
        self.assertTrue(all(msg == messages[0] for msg in messages))

    def test_backtracking_does_not_install_rejected_branches_and_honors_pin(self):
        self.package("alpha", "2.0.0", use("detour"))
        self.package("alpha", "1.0.0", use("common", "1.2.4"))
        self.package("detour", "1.0.0", use("common", "2"))
        self.package("zulu", "1.0.0", use("common", "1"))
        for v in ("2.0.0", "1.2.7", "1.2.4"):
            self.package("common", v, f"Note: {v}.\n")
        locks = []
        for i, driver in enumerate(self.drivers):
            project = self.project(f"backtracking-{i}", use("alpha") + use("zulu"))
            self.hits.clear()
            self.cli(driver, project, "get", "main.eng")
            self.assertIn("/alpha/2.0.0.eng", self.hits)
            self.assertIn("/detour/1.0.0.eng", self.hits)
            raw = (project / "plain.lock").read_bytes()
            lock = json.loads(raw)
            self.assertEqual(lock["names"]["alpha"]["version"], "1.0.0")
            self.assertEqual(lock["names"]["common"]["version"], "1.2.4")
            self.assertNotIn("detour", lock["names"])
            self.assertEqual(sorted(path.name for path in (project / "plain-packages").rglob("*.eng")),
                             ["1.0.0.eng", "1.0.0.eng", "1.2.4.eng"])
            locks.append(raw)
        self.assertTrue(all(lock == locks[0] for lock in locks))

    def test_checksum_is_verified_even_after_a_direct_import_of_the_same_url(self):
        self.package("checked", "1.0.0", "Note: body.\n", digest="0" * 64)
        errors = []
        for i, driver in enumerate(self.drivers):
            url = self.origin + "/checked/1.0.0.eng"
            project = self.project(f"checksum-{i}", f'use "{url}".\n' + use("checked"), prior=True)
            before = self.snapshot(project)
            failed = self.cli(driver, project, "get", "main.eng", ok=False)
            self.assertIn('The file of the package "checked" 1.0.0 is not the one the registry lists.', failed.stderr)
            self.assertEqual(self.snapshot(project), before)
            self.assertFalse(list(project.glob(".plain-get-*")))
            errors.append(failed.stderr)
        self.assertTrue(all(error == errors[0] for error in errors))

    def test_named_checksum_failure_is_reported_before_invalid_source_is_parsed(self):
        self.package("checked", "1.0.0", "Note: expected text.\n")
        self.bodies["/checked/1.0.0.eng"] = b"\xff"
        for i, driver in enumerate(self.drivers):
            project = self.project(f"unreadable-{i}", use("checked"), prior=True)
            before = self.snapshot(project)
            failed = self.cli(driver, project, "get", "main.eng", ok=False)
            self.assertIn('The file of the package "checked" 1.0.0 is not the one the registry lists.', failed.stderr)
            self.assertEqual(self.snapshot(project), before)

    def test_lock_publication_error_rolls_back_cache(self):
        self.package("alpha", "1.0.0", "Note: body.\n")
        for i, driver in enumerate(self.drivers):
            project = self.project(f"rollback-{i}", use("alpha"), prior=True)
            (project / "plain.lock").unlink()
            (project / "plain.lock").mkdir()
            before = self.snapshot(project)
            result = self.cli(driver, project, "get", "main.eng", ok=False)
            self.assertIn("Could not install packages:", result.stderr)
            self.assertEqual(self.snapshot(project), before)
            self.assertTrue((project / "plain.lock").is_dir())
            self.assertFalse(list(project.glob(".plain-get-*")))


if __name__ == "__main__":
    unittest.main()
