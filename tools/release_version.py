"""Stable Plain version policy and a local release-archive gate."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile

TARGETS = ("x86_64-linux", "aarch64-linux", "x86_64-macos", "aarch64-macos", "x86_64-windows")
VERSION = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
MAX_COMPONENT = (1 << 64) - 1  # same as rustc's release lookup implementation


def demand(test, message):
    if not test:
        raise ValueError(message)


def parts(version):
    match = re.fullmatch(VERSION, version)
    demand(match, "expected canonical MAJOR.MINOR.PATCH")
    values = tuple(int(p) for p in match.groups())
    demand(all(p <= MAX_COMPONENT for p in values), "version number is out of range")
    return values


def from_tag(tag):
    demand(tag.startswith("v"), "release tag must be vMAJOR.MINOR.PATCH")
    parts(tag[1:])
    return tag[1:]


def choose(current, change):
    major, minor, patch = parts(current)
    if change == "fix":
        result = major, minor, patch + 1
    elif change == "feature" or (change == "break" and major == 0):
        result = major, minor + 1, 0
    elif change == "break":
        result = major + 1, 0, 0
    else:
        demand(major == 0, "only a pre-1.0 project can promote to 1.0.0")
        result = 1, 0, 0
    version = ".".join(map(str, result))
    parts(version)
    return version


def edition():
    schema = Path(__file__).resolve().parents[1] / "lexicon.json"
    result = str(json.loads(schema.read_bytes())["edition"])
    demand(re.fullmatch(r"[0-9]{4}", result), "invalid default edition in lexicon")
    return result


def exe_name(target):
    return "bin/plain.exe" if target.endswith("-windows") else "bin/plain"


def digest(stream):
    checksum = hashlib.sha256()
    for data in iter(lambda: stream.read(1024 * 1024), b""):
        checksum.update(data)
    return checksum.hexdigest()


def metadata(tag, target, executable_digest):
    return {"schema": 1, "tag": tag, "version": from_tag(tag), "edition": edition(),
            "target": target, "binary": exe_name(target), "binary_sha256": executable_digest}


def stamp(tag, target, folder):
    demand(folder.name == f"plain-{tag}-{target}", "staging directory does not match tag and target")
    with (folder / exe_name(target)).open("rb") as binary:
        data = metadata(tag, target, digest(binary))
    with (folder / "release.json").open("x", encoding="utf-8") as out:
        json.dump(data, out, indent=2, sort_keys=True)
        out.write("\n")


def native_target():
    os_name = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}.get(platform.system())
    arch = {"AMD64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64",
            "aarch64": "aarch64"}.get(platform.machine())
    return f"{arch}-{os_name}"


def member(archive, name):
    entries = [entry for entry in archive.getmembers() if entry.name == name]
    demand(len(entries) == 1 and entries[0].isfile(), f"expected one regular packaged file: {name}")
    return entries[0]


def verify(tag, target, path):
    version = from_tag(tag)
    demand(native_target() == target, "verification must run on the native target")
    root = f"plain-{tag}-{target}"
    demand(path.name == f"{root}.tar.gz", "archive name does not match tag and target")
    checksum_path = path.with_suffix(".gz.sha256")
    with checksum_path.open("rb") as checksum:
        text = checksum.read(4097)
    match = re.fullmatch(rb"([0-9a-fA-F]{64}) [ *]([^\r\n]+)\r?\n?", text)
    demand(match and match[2] == path.name.encode("ascii"), "invalid or mismatched archive checksum record")
    with path.open("rb") as source, tempfile.TemporaryDirectory(prefix="plain-version-") as temp:
        archive_hash = digest(source)
        demand(archive_hash == match[1].decode("ascii").lower(), "archive SHA-256 mismatch")
        source.seek(0)
        with tarfile.open(fileobj=source, mode="r:gz") as archive:
            marker = member(archive, root + "/release.json")
            executable = member(archive, root + "/" + exe_name(target))
            demand(marker.size < 4096 and executable.size <= 128 * 1024 * 1024, "invalid packaged file size")
            with archive.extractfile(marker) as data:
                observed = json.load(data)
            # Copy only one exact member, never extract a whole archive or its paths.
            binary = Path(temp) / Path(exe_name(target)).name
            with archive.extractfile(executable) as data, binary.open("xb") as output:
                shutil.copyfileobj(data, output)
        with binary.open("rb") as f:
            expected = metadata(tag, target, digest(f))
        demand(type(observed) is dict and type(observed.get("schema")) is int and observed == expected,
               "packaged release.json does not match tag, edition, target or binary digest")
        binary.chmod(0o700)
        outcome = subprocess.run([str(binary), "--version"], cwd=temp, capture_output=True,
                                 env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"), timeout=15)
        display = f"plain {version} (edition {expected['edition']})"
        demand(outcome.returncode == 0 and not outcome.stderr
               and outcome.stdout.replace(b"\r\n", b"\n") == (display + "\n").encode("ascii"),
               "packaged plain --version does not match tag and edition")
    return {**expected, "archive_sha256": archive_hash, "reported": display}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    bump = commands.add_parser("bump")
    bump.add_argument("current")
    bump.add_argument("change", choices=("fix", "feature", "break", "promote"))
    for action, operand in (("stamp", "folder"), ("verify", "archive")):
        command = commands.add_parser(action)
        command.add_argument("tag")
        command.add_argument("target", choices=TARGETS)
        command.add_argument(operand, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "bump":
            print(choose(args.current, args.change))
        elif args.command == "stamp":
            stamp(args.tag, args.target, args.folder)
        else:
            print(json.dumps(verify(args.tag, args.target, args.archive), sort_keys=True))
    except (ValueError, OSError, tarfile.TarError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Release version gate: {error}\n")


if __name__ == "__main__":
    main()
