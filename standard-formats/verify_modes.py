"""Compare all three Plain execution modes on loopback and on actual files."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RUST = Path(sys.argv[1]).resolve()
ENV = dict(os.environ, PYTHONPATH=str(HERE) + os.pathsep + os.getenv("PYTHONPATH", ""))
PYTHON = [sys.executable, str(ROOT / "engc.py")]
FORMATS = ("xml", "yaml", "toml")


@contextmanager
def site(command, work):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen(command, cwd=work, env=dict(ENV, PORT=str(port), PLAIN_WEB_EXIT_AFTER="32"),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        start = time.monotonic()
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.1):
                    break
            except OSError:
                if p.poll() is not None or time.monotonic() - start > 10:
                    raise RuntimeError("site did not start")
                time.sleep(.05)
        yield f"http://127.0.0.1:{port}"
    finally:
        p.terminate()
        p.wait(timeout=5)


with TemporaryDirectory(prefix="plain-formats-") as directory:
    work = Path(directory)
    for fmt in FORMATS:
        for name in ("reference", "broken"):
            shutil.copy(HERE / f"{name}.{fmt}", work)
    cases = {"roundtrip": [], "diagnostics": [], "site": []}
    for name in cases:
        source = HERE / f"{name}.eng"
        cases[name].append(("interpreter", PYTHON + ["run", str(source)]))
        for mode, compiler in (("python-native", PYTHON), ("rust-native", [str(RUST)])):
            binary = work / f"{name}-{mode}"
            subprocess.run(compiler + ["build", str(source), "-o", str(binary)], env=ENV, check=True)
            cases[name].append((mode, [str(binary)]))
    for name in ("roundtrip", "diagnostics"):
        expected = (HERE / f"{name}.expected").read_text().splitlines()
        for mode, cmd in cases[name]:
            got = subprocess.check_output(cmd, env=ENV, cwd=work, text=True).splitlines()
            if name == "diagnostics":
                # Libraries can word the error differently. Assert the exact position, not prose.
                for fmt, position, line in zip(FORMATS, ("2:11", "3:12", "2:9"), got, strict=True):
                    assert f'"broken.{fmt}":{position}:' in line, line
            else:
                assert got == expected, got
                for fmt in FORMATS:
                    assert (work / f"roundtrip.{fmt}").stat().st_size
            print(name, mode, "PASS")
    answers = {}
    for mode, cmd in cases["site"]:
        with site(cmd, work) as url:
            for fmt, position in zip(FORMATS, ("2:11", "3:12", "2:9"), strict=True):
                with urlopen(f"{url}/roundtrip/{fmt}", timeout=5) as response:
                    assert response.status == 200
                    value = json.loads(response.read())
                    assert value == answers.setdefault(fmt, value)
                with urlopen(f"{url}/diagnostic/{fmt}", timeout=5) as response:
                    assert f'"broken.{fmt}":{position}:'.encode() in response.read()
        print("loopback routes", mode, "PASS")
