"""Run from the repository root with a Rust Plain binary as the first argument."""
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
RUST = Path(sys.argv[1]).resolve()
PYTHON = [sys.executable, str(HERE.parent / "engc.py")]
ENV = dict(os.environ, LC_ALL="C", PYTHONPATH=str(HERE) + os.pathsep + os.getenv("PYTHONPATH", ""))
ROOT_NAME = "workspace"
UNICODE_DIR = "data \u03b1 space"
UNICODE_FILE = "caf\u00e9 \u25c7.bin"
ORIGINAL = b"original\x00\xff\n"
INCOMING = bytes(range(256)) * 512


def prepare(work):
    root = work / ROOT_NAME
    nested = root / "folder with spaces" / "sub folder" / UNICODE_DIR / "deeper space"
    nested.mkdir(parents=True)
    (nested / UNICODE_FILE).write_bytes(b"abc\x00z")
    (root / "original.bin").write_bytes(ORIGINAL)
    (root / "incoming.bin").write_bytes(INCOMING)
    for entry in root.rglob("*"):
        os.utime(entry, (0, 0))
    return root


def constrained_output():
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))


def run(cmd, work, limited=False):
    return subprocess.check_output(cmd, cwd=work, env=ENV, text=True,
                                   preexec_fn=constrained_output if limited else None,
                                   restore_signals=not limited).splitlines()


with TemporaryDirectory(prefix="plain-filesystem-") as temp:
    base = Path(temp)
    modes = {"interpreter": [], "python-native": [], "rust-native": []}
    for case in ("example", "io-failure"):
        program = HERE / (case + ".eng")
        modes["interpreter"].append(PYTHON + ["run", str(program)])
        for mode, compiler in [("python-native", PYTHON), ("rust-native", [str(RUST)])]:
            exe = base / (case + "-" + mode)
            subprocess.run(compiler + ["build", str(program), "-o", str(exe)], check=True)
            modes[mode].append([str(exe)])
    for mode, (success, failure) in modes.items():
        work = base / mode
        root = prepare(work)
        lines = run(success, work)
        assert lines == (HERE / "example.expected").read_text().splitlines(), lines
        rows, metadata, *statuses = lines
        listing = json.loads(rows)
        assert [i["path"] for i in listing] == [
            f"folder with spaces/sub folder/{UNICODE_DIR}",
            f"folder with spaces/sub folder/{UNICODE_DIR}/deeper space",
            f"folder with spaces/sub folder/{UNICODE_DIR}/deeper space/{UNICODE_FILE}",
        ], listing
        assert listing[-1]["bytes"] == 5 and listing[-1]["kind"] == "file"
        assert json.loads(metadata)["bytes"] == len(ORIGINAL)
        assert statuses == ["ok", "ok", "ok"]
        assert (root / "original.bin").read_bytes() == INCOMING
        assert (root / "moved.bin").read_bytes() == INCOMING
        assert not (root / "copy.bin").exists()
        assert (root / "incoming.bin").read_bytes() == INCOMING
        assert not list(root.glob(".plain-stage-*"))
        (root / "original.bin").write_bytes(ORIGINAL)
        got = run(failure, work, limited=True)
        assert len(got) == 1 and 'replace: "incoming.bin" to "original.bin": File too large' in got[0], got
        assert (root / "original.bin").read_bytes() == ORIGINAL
        assert (root / "incoming.bin").read_bytes() == INCOMING
        assert not list(root.glob(".plain-stage-*"))
        print(mode, "PASS: 3 nested entries, 5-byte file, copy/move/replace, kernel EFBIG before commit")
