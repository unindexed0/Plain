"""Private-package acceptance across the real local registry and public CLIs."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


class PrivateRegistry(unittest.TestCase):
    def test_local_membership_access_install_scope_and_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            self.exercise(Path(directory))

    def exercise(self, root):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PLAIN_REGISTRY")}
        db = root / "registry.sqlite"
        logs = []
        secrets = []
        entry = [PY, str(ROOT / "tools/registry_owners.py"), "--db", str(db)]

        def assert_clean(data):
            # Do not include credential material in unittest's failure output.
            self.assertFalse(any(secret.encode() in data for secret in secrets), "Credential appeared in output")

        def manage(*args, token="", issue=False, status=0):
            run = subprocess.run(entry + list(map(str, args)), env={**env, "PLAIN_REGISTRY_TOKEN": token},
                                 capture_output=True, timeout=10)
            logs.append(run.stderr)
            self.assertEqual(run.returncode, status, run.stderr.decode() if not issue else "")
            if issue:
                secret = run.stdout.decode().strip()
                self.assertEqual(len(secret), 43)
                secrets.append(secret)
                return secret
            logs.append(run.stdout)
            return run.stdout

        @contextmanager
        def serving():
            server = subprocess.Popen(entry + ["serve"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                url = server.stdout.readline().decode().strip()
                self.assertTrue(url.startswith("http://127.0.0.1:"))
                yield url
            finally:
                server.terminate()
                logs.extend(server.communicate(timeout=10))

        operator = manage("bootstrap", "operator", "--proof", "synthetic", issue=True)
        publisher = manage("verify", "publisher", "--proof", "synthetic", token=operator, issue=True)
        reader = manage("grant-reader", "alpine", "member", token=operator, issue=True)
        other_reader = manage("grant-reader", "valley", "other", token=operator, issue=True)
        manage("grant-reader", "alpine", "stranger", token=publisher, status=2)
        manage("claim", "suite", "--organization", "alpine", "--publisher", "publisher", token=publisher, status=2)
        manage("claim", "suite", "--organization", "alpine", "--publisher", "publisher", token=operator)
        manage("claim", "public-utils", token=publisher)
        source = root / "suite.eng"
        source.write_bytes((ROOT / "registry/private-example/suite.eng").read_bytes())
        manage("publish", "suite", "1.0.0", source, token=reader, status=2)
        manage("publish", "suite", "1.0.0", source, token=publisher)
        manage("publish", "public-utils", "1.0.0", source, token=publisher)

        clients = [[PY, str(ROOT / "engc.py")]]
        rust = os.environ.get("PLAIN_OWNER_TEST_RUST")
        if rust:
            clients.append([rust])

        def run(cli, arguments, registry, *, credential="", scope="", status=0):
            result = subprocess.run(cli + list(map(str, arguments)), env={**env, "PLAIN_REGISTRY": registry,
                                    "PLAIN_REGISTRY_READ_SCOPE": scope, "PLAIN_REGISTRY_READ_TOKEN": credential},
                                    capture_output=True, timeout=15)
            assert_clean(result.stdout + result.stderr)
            logs.extend((result.stdout, result.stderr))
            self.assertEqual(result.returncode, status, (result.stdout, result.stderr))
            return result

        locks = []
        with serving() as url, serving() as other_url:
            release = url.replace("index.json", "packages/suite/1.0.0/suite.eng")
            for token in ("", other_reader, publisher):
                request = Request(release, headers={"Authorization": "Bearer " + token} if token else {})
                with self.assertRaises(HTTPError) as denied:
                    urlopen(request, timeout=5)
                with denied.exception as response:
                    self.assertEqual(response.code, 404)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
            with urlopen(Request(release, headers={"Authorization": "Bearer " + reader}), timeout=5) as response:
                self.assertEqual(response.read(), source.read_bytes())
            for n, cli in enumerate(clients):
                project = root / f"project-{n}"
                project.mkdir()
                main = project / "main.eng"
                main.write_bytes((ROOT / "registry/private-example/main.eng").read_bytes())
                lock = project / "plain.lock"
                for credential, scope in (("", ""), (other_reader, url), (publisher, url), (reader, other_url)):
                    self.assertNotIn(b"suite ", run(cli, ["search", "suite"], url, credential=credential, scope=scope).stdout)
                    result = run(cli, ["get", main], url, credential=credential, scope=scope, status=1)
                    self.assertIn(b'The registry has no version "1.0" of the package "suite"', result.stderr)
                    self.assertFalse(lock.exists())
                    self.assertFalse((project / "plain-packages").exists())
                self.assertIn(b"suite 1.0.0", run(cli, ["search", "suite"], url, credential=reader, scope=url).stdout)
                self.assertNotIn(b"suite ", run(cli, ["search", "suite"], other_url, credential=reader, scope=url).stdout)
                self.assertIn(b"public-utils 1.0.0", run(cli, ["search", "public-utils"], url).stdout)
                run(cli, ["get", main], url, credential=reader, scope=url)
                locks.append(lock.read_bytes())
                self.assertEqual(json.loads(locks[-1])["names"]["suite"]["url"], release)
                assert_clean(locks[-1])
                run(cli, ["check", main], url)
                if n == 0:
                    expected = (ROOT / "registry/private-example/main.expected").read_bytes()
                    self.assertEqual(run(cli, ["run", main], url).stdout, expected)
                    if len(clients) == 2:
                        for command in ("core", "ir", "explain", "fmt"):
                            result = run(cli, [command, main], url).stdout
                            self.assertEqual(run(clients[1], [command, main], url).stdout, result,
                                             f"{command} frontend parity")
                public = project / "public.eng"
                public.write_text('use the package "public-utils".\n', encoding="utf-8")
                run(cli, ["get", public], url)
            self.assertTrue(all(lock == locks[0] for lock in locks))
            manage("revoke-reader", "alpine", "member", token=operator)
            self.assertNotIn(b"suite ", run(clients[0], ["search", "suite"], url, credential=reader, scope=url).stdout)
        with serving() as restarted:
            for cli in clients:
                self.assertNotIn(b"suite ", run(cli, ["search", "suite"], restarted, credential=reader, scope=restarted).stdout)
        audit = manage("audit", token=operator)
        self.assertIn(b'"revoke-reader"', audit)
        for output in [*logs, db.read_bytes()]:
            assert_clean(output)


if __name__ == "__main__":
    unittest.main()
