"""Run a release archive rehearsal for the explicitly fictional LTS fixture."""
import argparse
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

import release_version

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "tests/fixtures/lts/support-plan.json"
MISSING = 'The package "fixture" version "1" is not in plain.lock yet. Run: plain get malformed.eng'


def selected(plan, branch, as_of, tag):
    demand = release_version.demand
    demand(plan.get("schema") == 1 and plan.get("rehearsal_only") is True,
           "this tool only accepts a fictional rehearsal plan")
    matches = [row for row in plan["lines"] if row["branch"] == branch]
    demand(len(matches) == 1, "unknown or ambiguous rehearsal line")
    line = matches[0]
    demand(line["channel"] == "pinned-offline-archive", "preview is not a maintained archive channel")
    start, end = (date.fromisoformat(line[key]) for key in ("support_start", "support_end"))
    demand(start <= as_of <= end, "date is outside the fictional support window")
    version = release_version.from_tag(tag)
    demand(version.rsplit(".", 1)[0] == line["series"]
           and version == release_version.choose(line["base_version"], "fix"),
           "only the next patch of the selected maintenance series is accepted")
    return line


def exercise(binary, folder):
    def call(args):
        return subprocess.run([str(binary), *args], cwd=folder, capture_output=True,
                              env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"), timeout=45)

    source = folder / "edition.eng"
    source.write_text("set true to 17.\nsay true.\n", encoding="ascii")
    for flags in ([], ["--edition", "2026"]):
        result = call([*flags, "run", source.name])
        release_version.demand((result.returncode, result.stdout, result.stderr) == (0, b"17\n", b""),
                               f"preserved edition run failed: {result.stderr.decode(errors='replace')}")
    preview = call(["--edition", "2027", "check", source.name, "--json"])
    preview_data = json.loads(preview.stdout)
    release_version.demand(preview.returncode == 1 and not preview.stderr
                           and "can't be a name" in preview_data["message"],
                           "the existing opt-in edition boundary did not survive")

    original = folder / "malformed.eng"
    original.write_text('use the package "fixture" version "1".\nsay "fixture OK".\n', encoding="ascii")
    lock = folder / "plain.lock"
    bad_entries = [["not an entry"], {"version": "1"}, {"version": 1, "url": "https://fixture.example.invalid/f.eng"},
                   {"version": "", "url": "https://fixture.example.invalid/f.eng"}]
    for entry in bad_entries:
        lock.write_text(json.dumps({"names": {"fixture": entry}}), encoding="ascii")
        before = lock.read_bytes()
        result = call(["check", original.name, "--json"])
        report = json.loads(result.stdout)
        release_version.demand((result.returncode, result.stderr, report["ok"], report["line"], report["message"])
                               == (1, b"", False, 1, MISSING), "backported structured diagnostic was not observed")
        release_version.demand(lock.read_bytes() == before, "rejected lock was changed")
    data = b"Note: frozen test library.\n"
    cache = folder / "plain-packages/fixture.example.invalid/f.eng"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(data)
    address = "https://fixture.example.invalid/f.eng"
    lock.write_text(json.dumps({"edition": "2026", "packages": {address: hashlib.sha256(data).hexdigest()},
                               "names": {"fixture": {"version": "1.0.0", "url": address}}}), encoding="ascii")
    before = lock.read_bytes()
    valid = call(["run", original.name])
    release_version.demand((valid.returncode, valid.stdout, valid.stderr) == (0, b"fixture OK\n", b"")
                           and lock.read_bytes() == before, "valid offline lock changed behavior")
    return {"default_output": 17, "explicit_2026_output": 17, "opt_in_2027_rejects_old_name": True,
            "malformed_lock_diagnostics": len(bad_entries), "valid_lock_unchanged": True}


def rehearsal(path, tag, target, branch, as_of):
    line = selected(json.loads(PLAN.read_bytes()), branch, as_of, tag)
    receipt = release_version.verify(tag, target, path)
    release_version.demand(receipt["edition"] == line["edition"], "maintained edition differs from archive")
    with tempfile.TemporaryDirectory(prefix="Plain maintained line ") as temp:
        folder = Path(temp)
        binary = folder / Path(receipt["binary"]).name
        name = f"plain-{tag}-{target}/{receipt['binary']}"
        with tarfile.open(path, "r:gz") as tar, tar.extractfile(release_version.member(tar, name)) as source:
            with binary.open("xb") as output:
                shutil.copyfileobj(source, output)
        with binary.open("rb") as stream:
            release_version.demand(release_version.digest(stream) == receipt["binary_sha256"],
                                   "archive binary changed after preflight")
        binary.chmod(0o700)
        result = exercise(binary, folder)
    return {"rehearsal_only": True, "fictional_as_of": as_of.isoformat(), "line": branch,
            "receipt": receipt, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--target", choices=release_version.TARGETS, required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    try:
        print(json.dumps(rehearsal(args.archive, args.tag, args.target, args.branch, args.as_of), sort_keys=True))
    except (ValueError, OSError, KeyError, tarfile.TarError, subprocess.TimeoutExpired) as err:
        parser.exit(1, f"LTS rehearsal: {err}\n")


if __name__ == "__main__":
    main()
