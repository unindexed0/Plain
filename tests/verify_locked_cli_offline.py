"""Use real command dispatch and filesystem-only download substitutes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path.cwd()
candidate = Path(sys.argv[1]).resolve(strict=True)
stock = Path(sys.argv[2]).resolve(strict=True)
base = "https://fixture.invalid"
index = base + "/index.json"
old, leaf, new, new_leaf = [base + "/" + p for p in ("1/score.eng", "1/leaf.eng", "2/score.eng", "2/leaf.eng")]
bridge = b'use "leaf.eng".\nto find scoreval, give back wordval.\n'
alpha = b'to find wordval, give back "locked old".\n'
beta = b'to find wordval, give back "new offering".\n'

with tempfile.TemporaryDirectory(prefix="plain-locked-cli-") as directory:
    scratch = Path(directory)
    assets = {}
    for n, (address, source) in enumerate([(old, bridge), (leaf, alpha), (new, bridge), (new_leaf, beta), (index, b"")]):
        path = scratch / str(n)
        path.write_bytes(source)
        assets[address] = str(path)
    routes = scratch / "routes.json"
    routes.write_text(json.dumps(assets), encoding="utf-8")
    ledger = scratch / "ledger"
    provider = scratch / "local_transport.py"
    provider.write_text(
        "import json,os,sys\nfrom pathlib import Path\n"
        "def fetch(url, token=None):\n    assert token is None\n"
        "    with open(os.environ['LEDGER'], 'a', encoding='utf-8') as f: f.write(url+'\\n')\n"
        "    if url == os.getenv('CHANGE_ON'):\n"
        "        if os.getenv('CHANGE') == 'cache':\n"
        "            cache=Path('plain-packages'); cache.mkdir(); (cache/'marker').write_text('other writer')\n"
        "        elif os.getenv('CHANGE') == 'lock':\n"
        "            Path('plain.lock').write_bytes(b'replaced by another process')\n"
        "    return Path(json.loads(Path(os.environ['ROUTES']).read_text())[url]).read_bytes()\n"
        "if __name__ == '__main__': sys.stdout.buffer.write(fetch(sys.argv[-1]))\n",
        encoding="utf-8",
    )
    shim = scratch / "curl"
    shim.write_text(f"#!{sys.executable}\nexec(open({str(provider)!r}, encoding='utf-8').read())\n", encoding="utf-8")
    shim.chmod(0o755)
    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PYTHONDONTWRITEBYTECODE="1",
               PLAIN_REGISTRY=index, PATH=str(scratch) + os.pathsep + os.environ["PATH"],
               PYTHONPATH=os.pathsep.join((str(root), str(scratch))), ROUTES=str(routes), LEDGER=str(ledger))
    def release(which):
        from hashlib import sha256
        by_version = {version: {"url": url, "sha256": sha256(bridge).hexdigest()} for version, url in which}
        Path(assets[index]).write_text(json.dumps({"packages":{"score":{"versions":by_version}}}), encoding="utf-8")

    python = [sys.executable, "-B", "-c",
              "import sys,engc,local_transport; from plainc import packages,locked_restore;"
              "packages.download=locked_restore.download=local_transport.fetch;"
              "raise SystemExit(engc.main(sys.argv[1:]))"]
    commands = [python, [str(candidate)]]
    def call(command, app, *args, change=None):
        ledger.write_text("", encoding="utf-8")
        options = env if change is None else dict(env, CHANGE_ON=leaf, CHANGE=change)
        p = subprocess.run([*command, *args], cwd=app, env=options, capture_output=True, timeout=25)
        return (p.returncode, p.stdout, p.stderr), ledger.read_text(encoding="utf-8").splitlines()

    all_pins = []
    for label, command in enumerate(commands):
        app = scratch / f"app-{label}"
        app.mkdir()
        app.joinpath("main.eng").write_text('use the package "score" version "1".\nsay scoreval.\n')
        lock, cache = app / "plain.lock", app / "plain-packages"
        release([("1.0.0", old)])
        expected = (0, b"got 2 packages; wrote plain.lock\n", b"")
        assert call(command, app, "get", "main.eng") == (expected, [index, old, leaf])
        pinned = lock.read_bytes()
        initial_stat = lock.stat()
        all_pins.append(pinned)
        shutil.rmtree(cache)
        release([("1.0.0", old), ("1.1.0", new)])
        for args in [("get", "--locked", "main.eng"), ("get", "main.eng", "--locked")]:
            assert call(command, app, *args) == ((0, b"restored 2 packages; kept plain.lock\n", b""), [old, leaf])
            assert lock.read_bytes() == pinned and lock.stat().st_mtime_ns == initial_stat.st_mtime_ns
            outcome = call(command, app, "run", "main.eng")
            assert outcome == ((0, b"locked old\n", b""), []), (label, outcome)
            assert not list(app.glob(".plain-locked-*"))
            shutil.rmtree(cache)
        for args in [("get", "--locked"), ("get", "--locked", "--locked", "main.eng"),
                     ("get", "--locked", "main.eng", "--bad"), ("get", "--locked", "main.eng", "--json")]:
            assert call(command, app, *args) == ((2, b"", b"Write: get --locked FILE.\n"), [])
        Path(assets[leaf]).write_bytes(beta)
        assert call(command, app, "get", "--locked", "main.eng") == (
            (1, b"", f"SHA-256 mismatch for {leaf}.\n".encode()), [old, leaf])
        assert lock.read_bytes() == pinned and not cache.exists() and not list(app.glob(".plain-locked-*"))
        Path(assets[leaf]).write_bytes(alpha)
        short = json.loads(pinned)
        del short["packages"][leaf]
        lock.write_text(json.dumps(short), encoding="utf-8")
        before = lock.read_bytes()
        assert call(command, app, "get", "--locked", "main.eng") == (
            (1, b"", b"No valid digest for locked address.\n"), [old])
        assert lock.read_bytes() == before and not cache.exists()
        lock.write_bytes(pinned)
        cache.symlink_to(scratch / "nonexistent-directory", target_is_directory=True)
        assert call(command, app, "get", "--locked", "main.eng") == (
            (1, b"", b"Locked restore requires a missing plain-packages directory.\n"), [])
        assert cache.is_symlink()
        cache.unlink()
        assert call(command, app, "get", "--locked", "main.eng", change="lock") == (
            (1, b"", b"plain.lock changed during locked restore.\n"), [old, leaf])
        assert lock.read_bytes() == b"replaced by another process" and not cache.exists()
        assert not list(app.glob(".plain-locked-*"))
        lock.write_bytes(pinned)
        assert call(command, app, "get", "--locked", "main.eng", change="cache") == (
            (1, b"", b"Could not publish locked cache without replacing it.\n"), [old, leaf])
        assert (cache / "marker").read_text() == "other writer" and lock.read_bytes() == pinned
        assert not list(app.glob(".plain-locked-*"))
        shutil.rmtree(cache)
        assert call(command, app, "get", "main.eng") == (expected, [index, new, new_leaf])
        refreshed = lock.read_bytes()
        assert json.loads(refreshed)["names"]["score"]["version"] == "1.1.0"
        assert call(command, app, "run", "main.eng") == ((0, b"new offering\n", b""), [])
        assert call([str(stock)], app, "get", "main.eng") == (expected, [index, new, new_leaf])
        assert lock.read_bytes() == refreshed
    assert all_pins[0] == all_pins[1]
print("Paired locked routing, clean restore, lock preservation and rejection passed without sockets.")
print("Ordinary get matched existing Rust CLI status, output, requests and lock bytes.")
