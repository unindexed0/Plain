import hashlib
import json
import os
import subprocess
import sys
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from test_registry_owners import LocalOwnerRegistry, ROOT


class SelfService(LocalOwnerRegistry):
    def test_public_publish_search_and_verified_install(self):
        self.run_cli("claim", "algebra", token=self.owner)
        server = subprocess.Popen([sys.executable, str(ROOT / "tools/registry_owners.py"),
                                   "--db", str(self.db), "serve", "--allow-publish"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def stop():
            server.terminate()
            out, err = server.communicate(timeout=10)
            self.assertNotIn(self.owner, out + err)
        self.addCleanup(stop)
        address = server.stdout.readline().strip()
        self.assertTrue(address.startswith("http://127.0.0.1:"))
        tools = [[sys.executable, str(ROOT / "engc.py")]]
        if os.environ.get("PLAIN_OWNER_TEST_RUST"):
            tools.append([os.environ["PLAIN_OWNER_TEST_RUST"]])
        observed = {}
        for i, tool in enumerate(tools):
            version = f"1.{i}.0"
            body = f"Note: Test package.\nTo find the parcel score of a number, give back the number plus {i + 7}.\n".encode()
            self.file.write_bytes(body)
            def run(cli, *args, token=None, status=0, cwd=None):
                env = {**os.environ, "PLAIN_REGISTRY": address, "PLAIN_NO_UPDATE_CHECK": "1", "NO_PROXY": "127.0.0.1"}
                env.pop("PLAIN_REGISTRY_TOKEN", None)
                if token is not None: env["PLAIN_REGISTRY_TOKEN"] = token
                p = subprocess.run([*cli, *map(str, args)], cwd=cwd, env=env, capture_output=True, timeout=15)
                self.assertFalse(self.owner.encode() in p.stdout + p.stderr)
                self.assertEqual(p.returncode, status, p.stderr)
                return p
            flags = ["--name", "algebra", "--version", version, "--upload-local", address]
            self.assertIn(b"HTTP 403", run(tool, "publish", self.file, *flags, token=self.other, status=1).stderr)
            digest = hashlib.sha256(body).hexdigest()
            self.assertIn(digest.encode(), run(tool, "publish", self.file, *flags, token=self.owner).stdout)
            self.assertIn(b"HTTP 409", run(tool, "publish", self.file, *flags, token=self.owner, status=1).stderr)
            self.file.write_text('Say "not a declaration".\n')
            flags[3] = f"2.{i}.0"
            self.assertIn(b"no executable top-level", run(tool, "publish", self.file, *flags, token=self.owner, status=1).stderr)
            # Bypass the CLI deliberately: the receiving service checks the same source.
            denied_url = address.removesuffix("/index.json") + f"/packages/algebra/2.{i}.0/algebra.eng"
            raw = Request(denied_url, data=self.file.read_bytes(), method="PUT",
                          headers={"Authorization": "Bearer " + self.owner})
            with self.assertRaises(HTTPError) as refused:
                urlopen(raw, timeout=5)
            self.assertEqual(refused.exception.code, 422)
            refused.exception.close()
            with urlopen(address, timeout=5) as r:
                releases = json.load(r)["packages"]["algebra"]["versions"]
            observed[version] = digest
            self.assertEqual({k: v["sha256"] for k, v in releases.items()}, observed)
            url = releases[version]["url"]
            with urlopen(url, timeout=5) as r:
                self.assertEqual(r.read(), body)
            locks = []
            for j, consumer in enumerate(tools):
                app = self.path / f"consumer-{i}-{j}"
                app.mkdir()
                self.assertIn(f"algebra {version}".encode(), run(consumer, "search", "algebra", cwd=app).stdout)
                (app / "main.eng").write_text(f'Use the package "algebra" version "{version}".\nSay the parcel score of 3.\n')
                run(consumer, "get", "main.eng", cwd=app)
                run(consumer, "check", "main.eng", cwd=app)
                lock = (app / "plain.lock").read_bytes()
                locks.append(lock)
                self.assertEqual(json.loads(lock)["packages"], {url: digest})
                installed, = (app / "plain-packages").rglob("*.eng")
                self.assertEqual(installed.read_bytes(), body)
                installed.write_bytes(body + b"\n")
                self.assertIn(b"not the one recorded in plain.lock",
                              run(consumer, "check", "main.eng", cwd=app, status=1).stderr)
                self.assertNotIn(self.owner.encode(), lock)
            self.assertEqual(len(set(locks)), 1)
