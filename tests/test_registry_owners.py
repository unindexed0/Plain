import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
PACKAGE = b"Note: algebra: test package.\nTo double a number x, return x + x.\n"


class LocalOwnerRegistry(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.db = self.path / "registry.sqlite"
        self.file = self.path / "algebra.eng"
        self.file.write_bytes(PACKAGE)
        self.operator = self.run_cli("bootstrap", "ops", "--proof", "operator setup")
        self.owner = self.verify("alice")
        self.collab = self.verify("bob")
        self.other = self.verify("eve")

    def run_cli(self, *args, token="", invitation="", status=0):
        result = subprocess.run([PY, str(ROOT / "tools/registry_owners.py"), "--db", str(self.db), *map(str, args)],
                                env={**os.environ, "PLAIN_REGISTRY_TOKEN": token, "PLAIN_INVITATION_TOKEN": invitation},
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, status, result.stderr)
        return (result.stdout if status == 0 else result.stderr).strip()

    def verify(self, name):
        return self.run_cli("verify", name, "--proof", "approved fixture identity", token=self.operator)

    def assert_publish(self, version, token, allowed):
        output = self.run_cli("publish", "algebra", version, self.file, token=token, status=0 if allowed else 2)
        if allowed:
            self.assertEqual(output, hashlib.sha256(PACKAGE).hexdigest())
        else:
            self.assertIn("requires ownership or an accepted collaborator", output)

    def get_from_restarted_server(self):
        env = dict(os.environ)
        server = subprocess.Popen([PY, str(ROOT / "tools/registry_owners.py"), "--db", str(self.db), "serve"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        try:
            url = server.stdout.readline().strip()
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            with urlopen(url, timeout=5) as response:
                entries = json.load(response)["packages"]["algebra"]["versions"]
            with urlopen(entries["1.1.0"]["url"], timeout=5) as response:
                self.assertEqual(response.read(), PACKAGE)
            src = self.path / "main.eng"
            src.write_text('use the package "algebra" version "1.1".\n', encoding="utf-8")
            py = subprocess.run([PY, str(ROOT / "engc.py"), "get", str(src)], env={**env, "PLAIN_REGISTRY": url},
                                capture_output=True, text=True, timeout=10)
            self.assertEqual(py.returncode, 0, py.stderr)
            lock = self.path / "plain.lock"
            py_lock = lock.read_bytes()
            rust = os.environ.get("PLAIN_OWNER_TEST_RUST")
            if rust:
                lock.unlink()
                native = subprocess.run([rust, "get", str(src)], env={**env, "PLAIN_REGISTRY": url},
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(native.returncode, 0, native.stderr)
                self.assertEqual(lock.read_bytes(), py_lock)
            return {k: v["sha256"] for k, v in entries.items()}
        finally:
            server.terminate()
            server.communicate(timeout=10)

    def test_accept_publish_revoke_restart(self):
        self.run_cli("claim", "algebra", token=self.owner)
        self.assert_publish("1.0.0", self.owner, True)
        self.assert_publish("1.1.0", self.collab, False)
        invitation = self.run_cli("invite", "algebra", "bob", token=self.owner)
        self.assert_publish("1.1.0", self.collab, False)
        denied = self.run_cli("accept", "algebra", token=self.other, invitation=invitation, status=2)
        self.assertIn("invalid or no longer pending", denied)
        self.run_cli("accept", "algebra", token=self.collab, invitation="wrong", status=2)
        self.run_cli("accept", "algebra", token=self.collab, invitation=invitation)
        self.assert_publish("1.1.0", self.collab, True)
        self.run_cli("publish", "algebra", "1.1.0", self.file, token=self.collab, status=2)
        self.run_cli("invite", "algebra", "eve", token=self.collab, status=2)
        self.run_cli("revoke", "algebra", "bob", token=self.other, status=2)
        self.run_cli("revoke", "algebra", "bob", token=self.owner)
        self.assert_publish("1.2.0", self.collab, False)
        self.run_cli("accept", "algebra", token=self.collab, invitation=invitation, status=2)
        before = self.get_from_restarted_server()
        after = self.get_from_restarted_server()
        self.assertEqual(before, after)
        self.assertEqual(set(after), {"1.0.0", "1.1.0"})
        audit = json.loads(self.run_cli("audit", token=self.operator))
        phases = [(row[2], row[3], row[6]) for row in audit]
        self.assertIn(("bob", "accept", "allowed"), phases)
        self.assertIn(("bob", "publish", "allowed"), phases)
        self.assertIn(("alice", "revoke", "allowed"), phases)
        self.assertIn(("bob", "publish", "refused"), phases)
        self.assertNotIn(invitation, self.db.read_bytes().decode("latin1"))
        self.assertNotIn(self.collab, self.db.read_bytes().decode("latin1"))

    def test_concurrent_release_preserves_the_winning_bytes(self):
        self.run_cli("claim", "algebra", token=self.owner)
        invitation = self.run_cli("invite", "algebra", "bob", token=self.owner)
        self.run_cli("accept", "algebra", token=self.collab, invitation=invitation)
        for number in range(3):
            version = f"2.0.{number}"
            second = self.path / "alternate.eng"
            second.write_bytes(PACKAGE.replace(b"return x + x.", b"return x + x + 1."))
            inputs = (self.file.read_bytes(), second.read_bytes())
            pids = []
            try:
                with sqlite3.connect(self.db) as gate:
                    gate.execute("BEGIN IMMEDIATE")
                    for path, token in ((self.file, self.owner), (second, self.collab)):
                        cmd = [PY, str(ROOT / "tools/registry_owners.py"), "--db", str(self.db),
                               "publish", "algebra", version, str(path)]
                        env = {**os.environ, "PLAIN_REGISTRY_TOKEN": token}
                        child = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                                                 stderr=subprocess.PIPE, text=True)
                        pids.append(child)
                    time.sleep(0.15)
                    self.assertTrue(all(child.poll() is None for child in pids))
                    self.assertIsNone(gate.execute(
                        "SELECT 1 FROM release WHERE package=? AND version=?", ("algebra", version)).fetchone())
                outcome = [child.communicate(timeout=10) for child in pids]
            finally:
                for child in pids:
                    if child.poll() is None:
                        child.kill()
                        child.communicate(timeout=10)
            statuses = [child.returncode for child in pids]
            self.assertEqual(sorted(statuses), [0, 2], outcome)
            winner = statuses.index(0)
            content = inputs[winner]
            digest = hashlib.sha256(content).hexdigest()
            self.assertEqual(outcome[winner][0].strip(), digest)
            self.assertIn("version is already immutable", outcome[1-winner][1])
            with sqlite3.connect(self.db) as db:
                self.assertEqual(db.execute(
                    "SELECT body,sha256 FROM release WHERE package=? AND version=?", ("algebra", version)).fetchall(),
                    [(content, digest)])
            server_cmd = [PY, str(ROOT / "tools/registry_owners.py"), "--db", str(self.db), "serve"]
            for restart in range(2):
                server = subprocess.Popen(server_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    index_url = server.stdout.readline().strip()
                    self.assertTrue(index_url.startswith("http://127.0.0.1:"))
                    with urlopen(index_url, timeout=5) as response:
                        release = json.load(response)["packages"]["algebra"]["versions"][version]
                    self.assertEqual(release["sha256"], digest)
                    for _ in range(2):
                        with urlopen(release["url"], timeout=5) as response:
                            self.assertEqual(response.getheader("ETag"), f'"{digest}"')
                            downloaded = response.read()
                        self.assertEqual((downloaded, hashlib.sha256(downloaded).hexdigest()), (content, digest))
                finally:
                    server.terminate()
                    server.communicate(timeout=10)
            for path in (self.file, second):
                self.run_cli("publish", "algebra", version, path, token=self.owner, status=2)

    def test_only_verified_actor_and_current_invitation(self):
        self.assertIn("Invalid publisher credential.",
                      self.run_cli("claim", "algebra", token="x" * 43, status=2))
        self.run_cli("verify", "stranger", "--proof", "fixture", token=self.collab, status=2)
        self.run_cli("claim", "algebra", token=self.owner)
        previous = self.run_cli("invite", "algebra", "bob", token=self.owner)
        expired = self.run_cli("invite", "algebra", "bob", token=self.owner)
        self.run_cli("accept", "algebra", token=self.collab, invitation=previous, status=2)
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE invitation SET expires=0 WHERE state='pending'")
        self.run_cli("accept", "algebra", token=self.collab, invitation=expired, status=2)
        self.assert_publish("1.0.0", self.collab, False)
        renewed = self.run_cli("invite", "algebra", "bob", token=self.owner)
        self.run_cli("accept", "algebra", token=self.collab, invitation=renewed)
        self.assert_publish("1.0.0", self.collab, True)

    def test_reserved_legacy_and_pending_revoke(self):
        index = self.path / "legacy.json"
        index.write_text(json.dumps({"packages": {"algebra": {"description": "legacy", "versions": {
            "1.0.0": {"url": "https://example.invalid/algebra.eng", "sha256": "a" * 64}
        }}}}), encoding="utf-8")
        self.run_cli("import-legacy", index, token=self.operator)
        self.run_cli("claim", "algebra", token=self.owner, status=2)
        self.run_cli("assign-legacy", "algebra", "alice", token=self.owner, status=2)
        self.run_cli("assign-legacy", "algebra", "alice", token=self.operator)
        self.run_cli("assign-legacy", "algebra", "bob", token=self.operator, status=2)
        self.run_cli("publish", "algebra", "1.0.0", self.file, token=self.owner, status=2)
        invitation = self.run_cli("invite", "algebra", "bob", token=self.owner)
        self.run_cli("revoke", "algebra", "bob", token=self.owner)
        self.run_cli("accept", "algebra", invitation=invitation, token=self.collab, status=2)
        self.assert_publish("1.1.0", self.collab, False)
        self.assert_publish("1.1.0", self.owner, True)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT sha256,publisher FROM release WHERE version='1.0.0'").fetchone(),
                             ("a" * 64, None))


if __name__ == "__main__":
    unittest.main()
