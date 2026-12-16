"""Frozen release inputs and saved data checked under today's Plain readers."""
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/compat/v0.5"
RUST = Path(os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
ENV = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")


class CompatibilityMatrix(unittest.TestCase):
    def setUp(self):
        self.tools = [("reference", [sys.executable, str(ROOT / "engc.py")])]
        if RUST.is_file():
            self.tools.append(("native", [str(RUST.resolve())]))
        elif os.getenv("PLAIN_COMPAT_REQUIRE_RUST") == "1":
            self.fail("Release gate requires a built Rust plain binary.")
        temp = tempfile.TemporaryDirectory(prefix="plain-compat-")
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        shutil.copytree(FIXTURES, self.work / "fixtures")
        self.inputs = self.work / "fixtures"

    def test_frozen_fixture_hashes(self):
        manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["release_label"], "v0.5")
        actual = {p.relative_to(FIXTURES).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in FIXTURES.rglob("*") if p.is_file() and p.name != "manifest.json"}
        self.assertEqual(actual, manifest["files"])

    def call(self, command, args, code=0):
        result = subprocess.run([*command, *map(str, args)], cwd=self.work, env=ENV,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, code, result.stderr.decode(errors="replace"))
        return result

    def test_historical_sources_outputs_and_cli_shape(self):
        example_dir = self.inputs / "examples"
        for backend, command in self.tools:
            for relative in ("snapshot", "anyjson", "errors", "module_exports/main"):
                with self.subTest(backend=backend, fixture=relative):
                    path = example_dir / (relative + ".eng")
                    want = (example_dir / (relative + ".expected")).read_bytes()
                    got = self.call(command, ["--edition", "2026", "run", path])
                    self.assertEqual(got.stdout, want)
            diagnostic = self.call(command, ["check", "--json", example_dir / "type_error.eng"], 1)
            expected = json.loads((example_dir / "type_error.check.json").read_bytes())
            observed = json.loads(diagnostic.stdout)
            self.assertEqual({key: observed[key] for key in expected}, expected)
            legacy_text = self.call(command, ["check", example_dir / "type_error.eng"], 1)
            self.assertEqual(legacy_text.stderr.decode(),
                             f"type_error.eng, line {expected['line']}:\n{expected['message']}\n")

    def test_offline_historical_package_lock(self):
        project = self.inputs / "package"
        lock = project / "plain.lock"
        historical = lock.read_bytes()
        addr = json.loads(historical)["names"]["stats"]["url"]
        filesystem = project / "plain-packages" / addr.split("://", 1)[1]
        filesystem.parent.mkdir(parents=True)
        shutil.copyfile(project / "stats-1.0.0.eng", filesystem)
        for backend, command in self.tools:
            with self.subTest(backend=backend), mock.patch.dict(ENV, {
                    "PLAIN_REGISTRY": "http://127.0.0.1:1/unused",
                    "HTTPS_PROXY": "http://127.0.0.1:1", "https_proxy": "http://127.0.0.1:1",
                    "HTTP_PROXY": "http://127.0.0.1:1", "http_proxy": "http://127.0.0.1:1",
                    "NO_PROXY": "", "no_proxy": ""}):
                result = self.call(command, ["--edition", "2026", "run", project / "main.eng"])
                self.assertEqual(result.stdout, b"4.0\n")
                self.assertEqual(lock.read_bytes(), historical)
                original_source = filesystem.read_bytes()
                try:
                    filesystem.write_bytes(original_source + b"\n")
                    rejected = self.call(command, ["check", project / "main.eng"], 1)
                    self.assertIn(b"not the one recorded in plain.lock", rejected.stderr)
                    self.assertEqual(lock.read_bytes(), historical)
                finally:
                    filesystem.write_bytes(original_source)

    def test_2027_opt_in_and_migration(self):
        editions = self.inputs / "edition"
        for backend, command in self.tools:
            with self.subTest(backend=backend):
                old = editions / "legacy.eng"
                new = editions / "migrated.eng"
                self.assertEqual(self.call(command, ["run", old]).stdout, b"7\n")
                no = self.call(command, ["--edition", "2027", "check", old], 1)
                self.assertEqual(no.stderr.decode(), 'legacy.eng, line 1:\n"true" is a word the language already uses, so it can\'t be a name. Pick another name for this value.\n')
                self.assertEqual(self.call(command, ["--edition", "2027", "run", new]).stdout, b"7\n")

    def visit_site(self, executable, folder, path, user=17):
        request_env = {**ENV, "PORT": "0", "PLAIN_WEB_EXIT_AFTER": "1"}
        proc = subprocess.Popen(executable, cwd=folder, env=request_env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        notice = queue.Queue()

        def status():
            for raw in proc.stderr:
                if m := re.search(rb"http://localhost:(\d+)", raw):
                    notice.put(int(m[1]))
                    return
            notice.put(None)

        threading.Thread(target=status, daemon=True).start()
        try:
            port = notice.get(timeout=20)
            self.assertIsNotNone(port, "site did not start")
            request = Request(f"http://127.0.0.1:{port}{path}", headers={"Cookie": f"plain_id={user}"})
            with urlopen(request, timeout=10) as response:
                data = response.read()
            self.assertEqual(proc.wait(timeout=10), 0)
            return data
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            proc.stderr.close()

    def test_historical_memory_cross_backend_and_restart(self):
        sites = {}
        for backend, command in self.tools:
            with self.subTest(backend=backend):
                folder = self.work / backend
                shutil.copytree(self.inputs / "memory", folder)
                ledger = folder / "ledger.eng"
                if backend == "native":
                    exe = folder / "ledger"
                    self.call(command, ["--edition", "2026", "build", ledger, "-o", exe])
                    entry = [str(exe)]
                else:
                    entry = [*command, "--edition", "2026", "run", str(ledger)]
                self.assertEqual(self.visit_site(entry, folder, "/"), b"2 1")
                self.assertEqual(self.visit_site(entry, folder, "/increase"), b"4 2")
                self.assertEqual(self.visit_site(entry, folder, "/"), b"4 2")
                self.assertEqual(self.visit_site(entry, folder, "/", 18), b"4 0")
                seen = json.loads((folder / "memory.json").read_bytes())
                self.assertEqual(seen["globals"]["total"], 4)
                self.assertEqual(seen["users"]["17"]["visits"], 2)
                sites[backend] = (entry, folder)
        if len(sites) == 2:
            snapshots = {backend: (folder / "memory.json").read_bytes() for backend, (_, folder) in sites.items()}
            for writer, reader in (("native", "reference"), ("reference", "native")):
                with self.subTest(writer=writer, reader=reader):
                    entry, target = sites[reader]
                    (target / "memory.json").write_bytes(snapshots[writer])
                    self.assertEqual(self.visit_site(entry, target, "/"), b"4 2")
