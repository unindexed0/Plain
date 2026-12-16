"""Implementation-neutral runner for the authored Plain specification examples."""
import argparse
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
MAX_JSON = 1024 * 1024


def loads(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=unique)


def has(obj, fields):
    return isinstance(obj, dict) and obj.keys() == set(fields)


def result_shape(result):
    if has(result, ("status", "stdout")):
        return result["status"] == "ok" and isinstance(result["stdout"], str)
    if (has(result, ("status", "diagnostic")) and result["status"] == "rejected"
            or has(result, ("status", "diagnostic", "stdout")) and result["status"] == "runtime-error"
            and isinstance(result["stdout"], str)):
        diagnostic = result["diagnostic"]
        return (has(diagnostic, ("line", "code"))
                and type(diagnostic["line"]) is int and diagnostic["line"] >= 1
                and isinstance(diagnostic["code"], str)
                and re.fullmatch(r"[a-z][a-z-]*", diagnostic["code"]) is not None)
    return False


def cases():
    data = loads((ROOT / "suite.json").read_text(encoding="utf-8"))
    if not has(data, ("schema", "cases")) or type(data["schema"]) is not int or data["schema"] != 1:
        raise ValueError("invalid suite manifest")
    seen = set()
    for case in data["cases"]:
        identifier, rule = case["id"], case["rule"]
        p = (ROOT / case["source"]).resolve()
        if (identifier in seen or not re.fullmatch(r"[a-z0-9.\-]+", identifier)
                or not re.fullmatch(r"[1-9][0-9]*(\.[0-9]+)*", rule) or p.suffix != ".eng"
                or not p.is_relative_to(ROOT / "cases")):
            raise ValueError("invalid or duplicate case")
        seen.add(identifier)
        source = p.read_bytes().decode("utf-8")
        input_text, operation = case.get("stdin", ""), case["operation"]
        if (not source or not isinstance(input_text, str) or not case["editions"]
                or operation not in ("check", "run") or (operation == "check" and input_text)):
            raise ValueError("invalid case source, input, operation or editions")
        for edition, expected in case["editions"].items():
            if (not re.fullmatch(r"[0-9]{4}", edition) or not result_shape(expected)
                    or (operation == "check" and (expected["status"] == "runtime-error"
                                                  or expected.get("stdout", "") != ""))):
                raise ValueError("invalid expected result")
            # Do not send the rule ID, the case ID or the expectation to adapter processes.
            yield identifier, rule, {
                "protocol": 1, "edition": edition, "source": source, "stdin": input_text,
                "operation": operation,
            }, expected


def ask(argv, request, timeout):
    with tempfile.TemporaryDirectory(prefix="plain-conformance-") as directory:
        with subprocess.Popen(argv, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, start_new_session=os.name == "posix") as process:
            try:
                out, err = process.communicate(json.dumps(request).encode("utf-8"), timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass
                # Close inherited pipes rather than wait on unrelated descendants.
                process.stdout.close()
                process.stderr.close()
                process.wait()
                raise
    if process.returncode != 0:
        detail = err.decode("utf-8", "replace").strip()[:160]
        raise ValueError(f"adapter exit {process.returncode}" + (f": {detail}" if detail else ""))
    if len(out) > MAX_JSON:
        raise ValueError("adapter result exceeds 1 MiB")
    response = loads(out.decode("utf-8"))
    if not result_shape(response):
        raise ValueError("adapter result is not a protocol v1 observation")
    return response


def select(argv=None):
    g = argparse.ArgumentParser(description=__doc__)
    g.add_argument("--adapter", required=True, help="JSON argv array (use absolute script paths)")
    g.add_argument("--case", help="Select one case ID; default is all")
    g.add_argument("--edition", help="Select one four-digit edition; default is all")
    g.add_argument("--timeout", type=int, default=20, choices=range(1, 121), metavar="1..120")
    args = g.parse_args(argv)
    try:
        cmd = loads(args.adapter)
        if type(cmd) is not list or not cmd or any(type(arg) is not str or not arg or "\0" in arg for arg in cmd):
            raise ValueError("adapter must be a nonempty JSON string array")
        selected = [(identifier, rule, req, want) for identifier, rule, req, want in cases()
                    if (args.case is None or args.case == identifier)
                    and (args.edition is None or args.edition == req["edition"])]
        if not selected:
            raise ValueError("no matching cases")
    except (ValueError, OSError, KeyError, TypeError) as e:
        g.exit(2, f"Conformance setup error: {e}\n")
    return args, cmd, selected


def main(argv=None):
    args, cmd, selected = select(argv)
    passed = failed = errors = 0
    for identifier, rule, req, expected in selected:
        label = f"edition {req['edition']}, rule {rule}, {identifier}"
        try:
            result = ask(cmd, req, args.timeout)
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            print(f"ADAPTER ERROR {label}: {e}")
            errors += 1
            continue
        if result == expected:
            print(f"PASS {label}")
            passed += 1
            continue
        print(f"FAIL {label}")
        print("  expected:", json.dumps(expected, ensure_ascii=False, sort_keys=True))
        print("  observed:", json.dumps(result, ensure_ascii=False, sort_keys=True))
        if req["stdin"]:
            print("  stdin:", json.dumps(req["stdin"], ensure_ascii=False))
        print("  minimal source:")
        for line in req["source"].splitlines():
            print("    " + line)
        failed += 1
    print(f"{passed} passed; {failed} mismatched; {errors} adapter errors")
    return 2 if errors else int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
