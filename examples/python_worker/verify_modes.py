"""Benchmark real Python starts and test public interpreter and native modes."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
RUST = Path(sys.argv[1]).resolve()
PY = [sys.executable, str(ROOT / "engc.py")]
CASES = ("scalar", "batch", "errors", "restart", "limit", "rotate", "timeout")
ENV = dict(os.environ, PYTHONPATH=str(HERE) + os.pathsep + os.getenv("PYTHONPATH", ""))

with TemporaryDirectory(prefix="plain-worker-") as directory:
    work = Path(directory)
    count = work / "starts"
    wrapper = work / "count-python"
    wrapper.write_text("#!" + sys.executable + "\n" +
                       "import os, sys\n"
                       "with open(os.environ['WORKER_COUNT_FILE'], 'ab') as log: log.write(b'1\\n')\n"
                       "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n")
    wrapper.chmod(0o700)
    env = dict(ENV, PLAIN_PYTHON=str(wrapper), WORKER_COUNT_FILE=str(count))
    env.pop("PLAIN_PYTHON_MODE", None)
    commands = {mode: {} for mode in ("interpreter", "python-native", "rust-native")}
    for case in CASES:
        program = HERE / f"{case}.eng"
        commands["interpreter"][case] = PY + ["run", str(program)]
        for mode, compiler in (("python-native", PY), ("rust-native", [str(RUST)])):
            exe = work / f"{case}-{mode}"
            subprocess.run(compiler + ["build", str(program), "-o", str(exe)], check=True)
            commands[mode][case] = [str(exe)]

    def run(cmd, reuse):
        count.write_bytes(b"")
        settings = dict(env, PLAIN_PYTHON_MODE="reuse") if reuse else env
        start = time.monotonic()
        got = subprocess.check_output(cmd, cwd=work, env=settings, text=True, timeout=60)
        elapsed = time.monotonic() - start
        return got, len(count.read_bytes().splitlines()), elapsed

    expected = (HERE / "results.expected").read_text()
    for mode, programs in commands.items():
        for case in ("scalar", "batch"):
            for reuse in (False, True):
                actual, starts, elapsed = run(programs[case], reuse)
                assert actual == expected
                assert starts == (1 if reuse else 96 if case == "scalar" else 8), (mode, case, reuse, starts)
                print(json.dumps(dict(mode=mode, workload=case, reuse=reuse, starts=starts,
                                      elapsed_seconds=round(elapsed, 6))))
        for case, starts in (("errors", 1), ("restart", 2), ("limit", 1), ("rotate", 2), ("timeout", 2)):
            actual, observed, _ = run(programs[case], True)
            assert actual == (HERE / f"{case}.expected").read_text(), (case, actual)
            assert observed == starts, (case, observed)
        actual, starts, _ = run(programs["errors"], False)
        assert actual == (HERE / "errors.expected").read_text() and starts == 4
        print(mode, "PASS: Python catch, return type, worker restart, batch limit, request rollover and timeout")
