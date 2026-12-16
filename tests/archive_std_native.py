"""Authored standard-library archives: real interpreter and paired native builds."""
import argparse
import gzip
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PY = [sys.executable, str(ROOT/"engc.py")]
SOURCE = ROOT/"examples/archive_roundtrip.eng"
DATA = {"note.txt": b"hello ZIP\n", "nested/tape.bin": bytes(range(256))*256}
FAILURE = '''set zip unpack to the Python function "_plain_std_archive.zip_extract" taking a text, a text and a number and giving back a list of texts.
set tar unpack to the Python function "_plain_std_archive.tar_extract" taking a text, a text and a number and giving back a list of texts.
set gzip unpack to the Python function "_plain_std_archive.gzip_decompress" taking a text, a text and a number and giving back a number.
try to say zip unpack applied to "files.zip" and "too-small-zip" and 65536, and if that fails, say the error.
try to say tar unpack applied to "files.tar" and "too-small-tar" and 65536, and if that fails, say the error.
try to say gzip unpack applied to "one.gz" and "too-small-gzip" and 65535, and if that fails, say the error.
try to say zip unpack applied to "files.zip" and "already-there" and 65546, and if that fails, say the error.
try to say gzip unpack applied to "one.gz" and "existing.bin" and 65536, and if that fails, say the error.
try to say zip unpack applied to "broken.zip" and "bad-zip" and 65546, and if that fails, say the error.
try to say gzip unpack applied to "truncated.gz" and "bad-gzip" and 65536, and if that fails, say the error.
try to say gzip unpack applied to "two.gz" and "too-small-two" and 65536, and if that fails, say the error.
say gzip unpack applied to "empty.gz" and "empty-out" and 0.
'''


def run(cmd, cwd, env):
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stderr
    assert not proc.stderr, proc.stderr
    return proc.stdout


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stage(folder):
    for name, payload in DATA.items():
        out = folder/"input"/name
        out.parent.mkdir(exist_ok=True, parents=True)
        out.write_bytes(payload)
    (folder/"outside-sentinel").write_bytes(b"unchanged")
    (folder/"already-there").mkdir()
    (folder/"already-there"/"sentinel").write_bytes(b"unchanged")
    (folder/"existing.bin").write_bytes(b"unchanged")
    (folder/"broken.zip").write_bytes(b"Not a zip file.")


def execute(cli, label, folder, interpreted=False):
    folder.mkdir()
    stage(folder)
    tmp = folder/"temporary files"
    tmp.mkdir()
    env = {**os.environ, "PLAIN_NO_UPDATE_CHECK":"1", "TMPDIR":str(tmp)}
    failing = folder/"fail.eng"
    failing.write_text(FAILURE)

    def plain(source, tag):
        if interpreted:
            return run([*cli, "run", str(source)], folder, env)
        binary = folder/tag
        run([*cli, "build", str(source), "-o", str(binary)], folder, env)
        return run([str(binary)], folder, env)

    output = plain(SOURCE, "roundtrip")
    lines = output.splitlines()
    assert len(lines) == 8 and len(set(lines[:6])) == 1 and lines[-2:] == ["65536", "65536"], output
    assert all(name in lines[0] for name in DATA)
    expected = {n: sha(data) for n, data in DATA.items()}
    for dest in ("zip-out", "tar-out"):
        root = folder/dest
        actual = {p.relative_to(root).as_posix(): sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
        assert actual == expected, actual
    with zipfile.ZipFile(folder/"files.zip") as archive:
        assert {n:sha(archive.read(n)) for n in archive.namelist()} == expected
    with tarfile.open(folder/"files.tar", "r:") as archive:
        assert {n:sha(archive.extractfile(n).read()) for n in archive.getnames()} == expected
    assert sha((folder/"gunzip.bin").read_bytes()) == expected["nested/tape.bin"]
    assert sha(gzip.decompress((folder/"one.gz").read_bytes())) == expected["nested/tape.bin"]
    (folder/"truncated.gz").write_bytes((folder/"one.gz").read_bytes()[:-3])
    (folder/"two.gz").write_bytes((folder/"one.gz").read_bytes()*2)
    (folder/"empty.gz").write_bytes(gzip.compress(b""))
    failed = plain(failing, "failure")
    assert failed.count("Archive output limit exceeded.") == 4, failed
    assert failed.count("Archive output already exists.") == 2, failed
    assert len(failed.splitlines()) == 9 and "not a zip file" in failed.lower(), failed
    assert not any((folder/n).exists() for n in ("too-small-zip", "too-small-tar", "too-small-gzip", "bad-zip", "bad-gzip", "too-small-two"))
    assert (folder/"empty-out").read_bytes() == b""
    assert (folder/"already-there"/"sentinel").read_bytes() == b"unchanged"
    assert (folder/"existing.bin").read_bytes() == b"unchanged"
    assert (folder/"outside-sentinel").read_bytes() == b"unchanged"
    assert not list(folder.glob(".plain-archive-*")), "A failed archive left staging artifacts"
    print(f"{label}: 3 formats; exact names and SHA-256; aggregate output limit, bad input, no overwrite or partial output", flush=True)
    print("  " + ", ".join(f"{name}: {digest}" for name, digest in sorted(expected.items())), flush=True)
    return output, failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rust", type=lambda p: Path(p).resolve())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="plain archive ") as work:
        directory = Path(work)
        ref = execute(PY, "reference", directory/"reference", interpreted=True)
        assert execute(PY, "Python native", directory/"python") == ref
        if args.rust:
            assert execute([str(args.rust)], "Rust native", directory/"rust") == ref
