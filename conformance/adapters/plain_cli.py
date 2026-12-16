"""Translate an actual Plain --edition CLI into the conformance adapter protocol."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def diagnostic(data):
    message = data.get("message", "")
    if data.get("ambiguous") is True and "different things:" in message:
        return "ambiguous-expression"
    if message == "A bracket is opened but never closed.":
        return "unclosed-parenthesis"
    if message.endswith(" is not a yes/no question."):
        return "non-boolean-condition"
    if " is a word the language already uses, so it can't be a name." in message:
        return "reserved-name"
    return "other-compile-error"


def run(args, req):
    if req.get("protocol") != 1 or req["operation"] not in ("run", "check"):
        raise ValueError("unsupported adapter protocol/operation")
    # Check first even for a run: a cleanly reported compiler rejection is an
    # observation, while a crash/missing native build tool is an adapter error.
    file = Path("specimen.eng")
    file.write_bytes(req["source"].encode("utf-8"))
    cmd = [*args, "--edition", req["edition"]]
    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
    checked = subprocess.run([*cmd, "check", str(file), "--json"], stdin=subprocess.DEVNULL,
                             capture_output=True, env=env)
    data = json.loads(checked.stdout.decode("utf-8"))
    if checked.stderr:
        raise ValueError(f"unexpected check stderr: {checked.stderr[:180]!r}")
    if checked.returncode == 1 and data["ok"] is False and data.get("file") == file.name:
        return {"status": "rejected", "diagnostic": {"line": data["line"], "code": diagnostic(data)}}
    if checked.returncode != 0 or data["ok"] is not True:
        raise ValueError(f"check exited {checked.returncode} without a recognized diagnostic")
    if req["operation"] == "check":
        return {"status": "ok", "stdout": ""}
    p = subprocess.run([*cmd, "run", str(file)], input=req["stdin"].encode("utf-8"),
                       capture_output=True, env=env)
    runtime = re.fullmatch(rb"specimen\.eng, line ([0-9]+):\r?\nDivision by zero\.\r?\n", p.stderr)
    if p.returncode == 1 and runtime:
        return {"status": "runtime-error", "stdout": p.stdout.decode("utf-8"),
                "diagnostic": {"code": "division-by-zero", "line": int(runtime[1])}}
    if p.returncode != 0 or p.stderr:
        raise ValueError(f"run failed at the tool/runtime boundary: exit {p.returncode}; {p.stderr[:180]!r}")
    return {"status": "ok", "stdout": p.stdout.decode("utf-8")}


if __name__ == "__main__":
    try:
        print(json.dumps(run(sys.argv[1:], json.load(sys.stdin)), ensure_ascii=True))
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"Plain CLI adapter: {e}", file=sys.stderr)
        raise SystemExit(2)
