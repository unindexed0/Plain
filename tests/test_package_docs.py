"""Real local registry, versioned documentation, and stock get/check/build/run CLI paths."""
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "examples/package_docs"
VERSIONS = ("1.0.0", "1.1.0")


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class RegistryDocumentation(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="plain-test-docs-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.site = self.root / "registry"
        self.site.mkdir()
        for version in VERSIONS:
            shutil.copytree(SAMPLES / version, self.site / version)
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=self.site))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addr = f"http://127.0.0.1:{server.server_port}"
        self.commands = [[sys.executable, str(ROOT / "engc.py")]]
        if os.environ.get("PLAIN_BIN"):
            self.commands.append([os.environ["PLAIN_BIN"]])
        self.env = dict(os.environ, PLAIN_REGISTRY=self.addr + "/index.json",
                        NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        self.write_registry()

    def write_registry(self):
        versions = {}
        for version in VERSIONS:
            content = (self.site / version / "scorebook.eng").read_bytes()
            versions[version] = {"url": f"{self.addr}/{version}/scorebook.eng",
                                 "sha256": hashlib.sha256(content).hexdigest()}
        self.index = {"packages": {"scorebook": {"description": "Explicit scores", "versions": versions}}}
        (self.site / "index.json").write_text(json.dumps(self.index), encoding="utf-8")

    def cli(self, command, *args, succeeds=True):
        p = subprocess.run(command + [str(x) for x in args], cwd=self.root, env=self.env,
                           text=True, capture_output=True, timeout=30)
        if succeeds:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        else:
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def test_versioned_examples(self):
        for version, expected_score, comment in zip(VERSIONS, ("42", "43"),
                                                     ("Add a point to a number.", "Add two points to a number."), strict=True):
            previous_doc = None
            for command in self.commands:
                doc = json.loads(self.cli(command, "docs", "scorebook", version).stdout)
                if previous_doc is not None:
                    self.assertEqual(previous_doc, doc)
                previous_doc = doc
                self.assertEqual(doc["version"], version)
                self.assertEqual(doc["sha256"], self.index["packages"]["scorebook"]["versions"][version]["sha256"])
                self.assertEqual([f["name"] for f in doc["functions"]], ["record", "score", "tally"])
                serialized = json.dumps(doc)
                for private in ("helper bonus", "hidden score", "This comment is private"):
                    self.assertNotIn(private, serialized)
                record, score, tally = doc["functions"]
                self.assertEqual(record["call"], "record <number>")
                self.assertEqual(record["result"], "no value (command)")
                self.assertEqual(record["parameters"], [{"name": "number", "type": "a whole number"}])
                self.assertEqual(record["comments"], ["Record a whole number to the output."])
                self.assertEqual(score["call"], "score of <number>")
                self.assertEqual(score["comments"], [comment])
                self.assertEqual(score["parameters"], [{"name": "number", "type": "a whole number"}])
                self.assertEqual(score["result"], "a whole number")
                self.assertEqual([p["name"] for p in tally["parameters"]], ["number", "offset"])
                for item, expected in zip((score, tally, record), (expected_score, "44", "9" if version == "1.0.0" else "10"), strict=True):
                    caller = self.root / "published-example.eng"
                    caller.write_text(item["examples"][0], encoding="utf-8")
                    self.assertTrue(caller.read_text().startswith(f'use the package "scorebook" version "{version}".\n'))
                    contents = None
                    for checker in self.commands:
                        self.cli(checker, "get", caller)
                        lock_path = self.root / "plain.lock"
                        locked = lock_path.read_bytes()
                        self.assertEqual(json.loads(locked), doc["lock"])
                        if contents is not None:
                            self.assertEqual(locked, contents)
                        contents = locked
                        self.cli(checker, "check", caller)
                        self.assertEqual(self.cli(checker, "run", caller).stdout.strip(), expected)
                    if os.getenv("PLAIN_DOCS_NATIVE"):
                        exe = self.root / "example-bin"
                        self.cli(command, "build", caller, "-o", exe)
                        self.assertEqual(subprocess.check_output([str(exe)], text=True).strip(), expected)

    @unittest.skipUnless(sys.platform.startswith("linux"), "locked restore is available on Linux")
    def test_documented_lock_replays_static_pinned_example(self):
        for version in VERSIONS:
            expected = (SAMPLES / version / "example.expected").read_text()
            for command in self.commands:
                sandbox = self.root / ("replay-" + version + "-" + str(self.commands.index(command)))
                sandbox.mkdir()
                program = sandbox / "example.eng"
                shutil.copyfile(SAMPLES / version / "example.eng", program)
                doc = json.loads(self.cli(command, "docs", "scorebook", version).stdout)
                lock = sandbox / "plain.lock"
                lock.write_text(json.dumps(doc["lock"]) + "\n", encoding="utf-8")
                before = lock.read_bytes()
                self.cli(command, "get", "--locked", program)
                self.assertEqual(before, lock.read_bytes())
                self.assertEqual(self.cli(command, "run", program).stdout, expected)

    def test_refuses_private_and_bad_documentation(self):
        for command in self.commands:
            for sample in ("helper bonus of 41", "hidden score of 41"):
                caller = self.root / "private.eng"
                caller.write_text(f'use the package "scorebook" version "1.0.0".\nsay {sample}.\n', encoding="utf-8")
                self.cli(command, "get", caller)
                self.cli(command, "check", caller, succeeds=False)
            caller.write_text('use the package "scorebook" version "1.0.0".\nwhisper 7.\n', encoding="utf-8")
            self.cli(command, "get", caller)
            self.cli(command, "check", caller, succeeds=False)
            (self.root / "sibling.eng").write_text("record 7.\n", encoding="utf-8")
            caller.write_text('use the package "scorebook" version "1.0.0".\nuse "sibling.eng".\n', encoding="utf-8")
            self.cli(command, "check", caller, succeeds=False)
            url = f"{self.addr}/1.0.0/scorebook.eng"
            caller.write_text(f'use "{url}".\nsay score of 41.\n', encoding="utf-8")
            self.cli(command, "get", caller)
            self.assertIn("Explicit modules require", self.cli(command, "check", caller, succeeds=False).stderr)
            self.assertFalse(self.cli(command, "docs", "scorebook", "1.3.0", succeeds=False).stdout)
            self.assertFalse(self.cli(command, "docs", "scorebook", "1.0", succeeds=False).stdout)
        pkg = self.site / "1.0.0/scorebook.eng"
        changed = pkg.read_text().replace("say score of 41.", "say helper bonus of 41.")
        pkg.write_text(changed, encoding="utf-8")
        for command in self.commands:
            failed = self.cli(command, "docs", "scorebook", "1.0.0", succeeds=False)
            self.assertIn("not the one the registry lists", failed.stderr)
            self.assertFalse(failed.stdout)
        self.write_registry()
        for command in self.commands:
            failed = self.cli(command, "docs", "scorebook", "1.0.0", succeeds=False)
            self.assertIn('Example for "score":', failed.stderr)
            self.assertFalse(failed.stdout)
