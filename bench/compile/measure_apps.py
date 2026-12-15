"""Local multi-entry benchmark, not the canonical monolithic large compile."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time

from make_big import part
from measure import DEFAULT_PLAIN, digest, measure, measurement_sha256

SCHEMA = 1
SCENARIOS = ("check_all", "clean_build_all", "edit_one_build")


def corpus(apps, parts, seed):
    target = int(digest(str(seed).encode()), 16) % (apps * parts)
    changed_app, local_part = divmod(target, parts)
    sources = []
    for app in range(apps):
        source = "".join(part(i) for i in range(app * parts, (app + 1) * parts))
        source += 'for every key in the tally, say key and then (the tally of key).\n'
        sources.append(source.encode())
    edited = sources[changed_app].splitlines(keepends=True)
    candidates = [i for i, line in enumerate(edited) if line.endswith(b"the thing times 3.\n")]
    if len(candidates) != parts:
        raise ValueError("Unexpected score count; check the generator")
    line = candidates[local_part]
    edited[line] = edited[line].replace(b"times 3.", b"times 4.")
    return sources, changed_app, line + 1, b"".join(edited)


def manifest(items):
    # Sequence matters: same file content assigned to a different entry is a change.
    rows = [{"entry": i, "lines": data.count(b"\n"), "bytes": len(data), "sha256": digest(data)}
            for i, data in enumerate(items)]
    return rows, digest(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode())


def machine():
    result = {"os": platform.system(), "arch": platform.machine(),
              "kernel": platform.release(), "python": platform.python_version(),
              "cpu_count": len(os.sched_getaffinity(0))}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                result["memory_kib"] = int(line.split()[1])
                break
    except (OSError, ValueError, IndexError):
        pass
    # These are published runner image identifiers, not arbitrary environment.
    for env_name, label in (("ImageOS", "hosted_image_os"), ("ImageVersion", "hosted_image_version")):
        value = os.environ.get(env_name, "")
        if value and len(value) <= 80 and all(c.isascii() and (c.isalnum() or c in "_.-") for c in value):
            result[label] = value
    return result


VERSION_TOKEN = r"[0-9][0-9A-Za-z.+-]{0,63}"


def plain_identity(headline):
    # Preserve a recognized release independently of optional edition metadata.
    match = re.match(rf"plain\s+(?:version\s+)?({VERSION_TOKEN})(?=\s|$)", headline)
    if not match:
        return None, None
    edition = re.fullmatch(r"\(edition ([0-9]{4})\)", headline[match.end():].strip())
    return match.group(1), int(edition.group(1)) if edition else None


def benchmark(plain, apps, parts, seed, invocation_limit, overall_limit, profile, output):
    started = time.monotonic()
    deadline = started + overall_limit
    plain = plain.resolve(strict=True)
    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
    for name in ("PLAIN_HOME", "PLAIN_LIST_PROFILE_LINE", "PLAIN_OBJECT_CACHE",
                 "PLAIN_BENCH_MAIN_LTO_LINES", "PLAIN_EXPERIMENTAL_TIMER", "PLAIN_EXPERIMENTAL_HTTP_GET"):
        env.pop(name, None)

    def version_headline(command):
        left = deadline - time.monotonic()
        if left <= 0:
            return ""
        try:
            result = subprocess.run([command, "--version"], env=env, capture_output=True,
                                    text=True, timeout=min(2, left), check=True)
            return result.stdout.splitlines()[0]
        except (OSError, subprocess.SubprocessError, IndexError):
            return ""

    original, changed_app, changed_line, edited = corpus(apps, parts, seed)
    rows, original_digest = manifest(original)
    changed = original[:]
    changed[changed_app] = edited
    edited_rows, edited_digest = manifest(changed)
    plain_sha256 = digest(plain.read_bytes())
    plain_release, plain_default_edition = plain_identity(version_headline(plain))
    clang = re.search(rf"\bversion\s+({VERSION_TOKEN})(?=\s|$)", version_headline("clang"))
    report = {
        "schema": SCHEMA, "workload": "independent-app-entries", "profile": profile,
        "apps": apps, "parts_per_app": parts, "seed": seed,
        "measurement_sha256": measurement_sha256(),
        "generator": {"part_sha256": digest(Path(__file__).with_name("make_big.py").read_bytes()),
                      "partition_sha256": digest(Path(__file__).read_bytes())},
        "total_lines": sum(row["lines"] for row in rows),
        "entries": rows, "original_manifest_sha256": original_digest, "edited_manifest_sha256": edited_digest,
        "edit": {"entry": changed_app, "line": changed_line, "sha256": digest(edited)},
        "limits": {"per_invocation_seconds": invocation_limit, "overall_seconds": overall_limit},
        "compiler": {"sha256": plain_sha256, "plain": plain_release,
                     "plain_default_edition": plain_default_edition,
                     "clang": clang.group(1) if clang else None},
        "machine": machine(),
        "memory": "Linux wait4 largest single-process peak RSS per invocation; aggregate takes max, not sum",
        "runtime_objects": "one fresh cache for the build set; retained for one edited build",
        "application_cache": False, "scenarios": [], "complete": False,
    }

    def checkpoint():
        report["wall_seconds"] = round(time.monotonic() - started, 6)
        # Keep the last complete report even if the benchmark is interrupted.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=output.parent, delete=False) as stream:
            staging = Path(stream.name)
            try:
                json.dump(report, stream, indent=2)
                stream.write("\n")
                stream.close()
                os.replace(staging, output)
            finally:
                staging.unlink(missing_ok=True)

    checkpoint()
    with tempfile.TemporaryDirectory(prefix="plain-bench-apps-") as temporary:
        root = Path(temporary)
        check_cache, build_cache = root / "checking", root / "building"
        check_cache.mkdir()
        build_cache.mkdir()
        entries = []
        for i, data in enumerate(original):
            entry = root / f"entry-{i:04d}"
            entry.mkdir()
            (entry / "main.eng").write_bytes(data)
            entries.append(entry)
        for name in SCENARIOS:
            building = name != "check_all"
            editing = name == "edit_one_build"
            selected = [changed_app] if editing else range(apps)
            sizes = edited_rows if editing else rows
            scenario_start = time.monotonic()
            scenario = {"name": name, "planned_entries": len(selected), "entries": [],
                        "planned_lines": sum(sizes[i]["lines"] for i in selected),
                        "planned_bytes": sum(sizes[i]["bytes"] for i in selected),
                        "seconds": 0.0, "peak_rss_kib": None, "complete": False}
            report["scenarios"].append(scenario)
            if editing:
                (entries[changed_app] / "main.eng").write_bytes(edited)
            for idx in selected:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    report["stopped"] = "overall_deadline"
                    checkpoint()
                    return 1
                cache = build_cache if building else check_cache
                cmd = [plain, "build" if building else "check", "main.eng"]
                if building:
                    cmd.extend(("--profile", profile, "-o", "app"))
                row = measure(cmd, entries[idx], dict(env, TMPDIR=str(cache)), min(invocation_limit, remaining))
                scenario["entries"].append({**sizes[idx], **row})
                scenario["seconds"] = round(time.monotonic() - scenario_start, 6)
                measured = [r["peak_rss_kib"] for r in scenario["entries"] if r["peak_rss_kib"] is not None]
                scenario["peak_rss_kib"] = max(measured, default=None)
                if row["exit_code"] or row["timed_out"]:
                    report["stopped"] = ("overall_deadline" if remaining <= invocation_limit and row["timed_out"]
                                         else "invocation_timeout" if row["timed_out"] else "compiler_failure")
                    checkpoint()
                    return 1
                checkpoint()
            scenario["complete"] = True
            checkpoint()
    report["complete"] = True
    checkpoint()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plain", type=Path, default=DEFAULT_PLAIN)
    parser.add_argument("--apps", type=int, default=10)
    parser.add_argument("--parts-per-app", type=int, default=300)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--invocation-timeout", type=float, default=15)
    parser.add_argument("--overall-timeout", type=float, default=90)
    parser.add_argument("--profile", choices=("debug", "release"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("Linux is required for wait4 RSS")
    if not 2 <= args.apps <= 100 or not 1 <= args.parts_per_app <= 5000 or args.apps * args.parts_per_app > 10000:
        parser.error("use 2..100 apps and at most 10,000 parts in total")
    if not 0 < args.invocation_timeout <= args.overall_timeout <= 120:
        parser.error("require 0 < invocation timeout <= overall timeout <= 120 seconds")
    if not args.plain.is_file():
        parser.error("choose an existing Plain executable")
    try:
        with args.output.open("x", encoding="utf-8"):
            pass
    except FileExistsError:
        parser.error("choose a new report file")
    return benchmark(args.plain, args.apps, args.parts_per_app, args.seed, args.invocation_timeout,
                     args.overall_timeout, args.profile, args.output)


if __name__ == "__main__":
    sys.exit(main())
