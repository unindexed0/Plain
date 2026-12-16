"""Check a single-project report against this checkout, not its authenticity."""
import argparse
import json
import math
from pathlib import Path
import re

import measure

WORKLOADS = {"large-default": (3000, "default", 600),
             "large-200k-default": (6000, "default", 600),
             "large-200k-debug": (6000, "debug", 600),
             "bounded-debug": (1000, "debug", 90)}


def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate JSON key")
    return data


def expect(record, **fields):
    if not isinstance(record, dict):
        raise ValueError("expected object")
    for key, value in fields.items():
        if type(record.get(key)) is not type(value) or record[key] != value:
            raise ValueError("missing or unexpected " + key)


def validate(report, workload):
    parts, profile, timeout = WORKLOADS[workload]
    expect(report, schema=1, profile=profile, application_cache=False, parts=parts,
           seed=2026, timeout_seconds=timeout, measurement_sha256=measure.measurement_sha256(),
           generator_sha256=measure.digest((measure.HERE / "make_big.py").read_bytes()),
           memory="Linux wait4 ru_maxrss: largest single-process RSS, not simultaneous tree RSS")
    machine = report.get("machine")
    expect(machine, os="Linux")
    if (type(machine.get("cpu_count")) is not int or machine["cpu_count"] <= 0
            or not all(isinstance(machine.get(k), str) and machine[k] for k in ("arch", "python"))):
        raise ValueError("missing machine metadata")
    compiler = report.get("compiler")
    expect(compiler)
    sha = compiler.get("sha256")
    if not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{64}", sha):
        raise ValueError("missing compiler digest")
    for key in ("plain", "clang"):
        if key not in compiler or (compiler[key] is not None and not isinstance(compiler[key], str)):
            raise ValueError("invalid compiler metadata")
    rows = report.get("scenarios")
    if not isinstance(rows, list) or len(rows) != len(measure.SCENARIOS):
        raise ValueError("incomplete scenario set")
    original, edited, line = measure.inputs(parts, 2026)
    expect(report, edit_line=line)
    for name, row in zip(measure.SCENARIOS, rows):
        data = edited if name == "edited_build" else original
        expect(row, name=name, exit_code=0, timed_out=False, lines=data.count(b"\n"),
               bytes=len(data), sha256=measure.digest(data))
        if "launch_errno" in row:
            raise ValueError("unexpected launch_errno for " + name)
        rss, seconds = row.get("peak_rss_kib"), row.get("seconds")
        if (type(rss) is not int or rss <= 0 or type(seconds) not in (int, float)
                or seconds < 0 or (type(seconds) is float and not math.isfinite(seconds))):
            raise ValueError("invalid metrics for " + name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", choices=WORKLOADS)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        validate(json.loads(args.report.read_text(encoding="utf-8"), object_pairs_hook=unique),
                 args.workload)
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    print("Complete scenario records match local workload; origin not verified.")
