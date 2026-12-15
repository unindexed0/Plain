"""Screenless test cases. Compile expressions in their source file's scope."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .app_tests import describe, equal_values
from .errors import EngError
from .fixtures import seeded


def probe(source, case, path):
    # A new command closes a trailing implicit definition. Run it once after setup.
    name = "plainunitprobe"
    lower = source.lower()
    while name in lower:
        name += "z"
    lines = [source, "to " + name]
    locations = {}
    first = source.count("\n") + 1
    if not case.steps:
        raise EngError("Write at least one expectation.", case.line, path)
    for i, step in enumerate(case.steps):
        if step.kind not in ("equal", "raise"):
            raise EngError("Tests in Plain need an app with a screen.", step.line, path)
        start = len(lines)
        # The marker is absent from the user's source. Ordinary output is not an assertion.
        lines += [f'say "{name}{i}e:" and then (({step.other}) as json).',
                  "try the following.",
                  f'say "{name}{i}v:" and then (({step.value}) as json).',
                  "if something goes wrong",
                  f'say "{name}{i}x:" and then ((the error) as json).',
                  "that's all."]
        for offset in range(start, len(lines)):
            locations[first + offset] = step.line
    lines += ["that's all.", name + "."]
    return "\n".join(lines), name, locations


def results(case, name, output):
    rows = {}
    for line in output:
        if line.startswith(name):
            key, _, raw = line[len(name):].partition(":")
            rows.setdefault(key, []).append(raw)
    for i, step in enumerate(case.steps):
        expected = rows.get(f"{i}e", [])
        values, errors = rows.get(f"{i}v", []), rows.get(f"{i}x", [])
        if len(expected) != 1 or len(values) + len(errors) != 1:
            return f"line {step.line}: The test did not return both values."
        try:
            want, got = json.loads(expected[0]), json.loads((values or errors)[0])
        except ValueError:
            return f"line {step.line}: The test did not return JSON values."
        raises = step.kind == "raise"
        if raises != bool(errors) or not equal_values(want, got):
            lhs = ("error " if raises else "") + describe(want)
            rhs = ("error " if errors else "") + describe(got)
            return f"line {step.line}: Expected {lhs}, got {rhs}."
    return ""


def compile_probe(source, case, path, compile_source, *, authored_ifs=False, test_mock=None):
    """Compile the screenless test probe; optionally retain authored IF provenance."""
    executable, name, locations = probe(source, case, path)
    try:
        if authored_ifs:
            program = compile_source(executable, path, authored_through=len(source.splitlines()))
        elif test_mock is not None:
            program = compile_source(executable, path, test_mock=test_mock)
        else:
            program = compile_source(executable, path)
    except EngError as err:
        for issue in [err, *err.more]:
            if issue.file == path:
                issue.line = locations.get(issue.line, issue.line)
        raise
    return executable, name, program


def _return_child(file, last_line, destination, mode):
    import engc
    from .app_coverage_trace import AppTrace

    program = engc.compile_source(sys.stdin.read(), file, authored_through=int(last_line))
    with open(destination, "x", encoding="utf-8") as trace:
        AppTrace(program, Path(file).resolve().parent, trace, returns=True,
                 statements=mode != "return", branches=mode == "source").run()


def run_units(source, path, cases, compile_source, fixtures=(), *, outcomes=None, mocks=None, return_trace=None, statements=False, branches=False):
    root = str(Path(__file__).resolve().parents[1])
    # The child changes cwd; make the path absolute without folding symlink/..
    # components, which would change the directory used for local imports.
    source_path = os.path.abspath(path) if os.name == "nt" else os.path.join(os.getcwd(), path)
    child = [sys.executable, "-B", "-c",
             "import sys; sys.path.insert(0, sys.argv[2]); import engc; "
             "engc.run(engc.compile_source(sys.stdin.read(), sys.argv[1]))", source_path, root]
    coverage = os.getenv("PLAIN_UNIT_COVERAGE") if outcomes is None and return_trace is None else None
    if return_trace is not None:
        if mocks:
            raise ValueError("Internal return tracing cannot run mocks.")
        from .app_coverage_trace import read_points

        child[3] = ("import sys; sys.path.insert(0, sys.argv[2]); "
                    "from plainc.unit_tests import _return_child; "
                    "_return_child(sys.argv[1], sys.argv[3], sys.argv[4], sys.argv[5])")
    tracing = coverage or return_trace is not None
    if coverage:
        from threading import Event, Lock
        from . import branch_coverage

        hits, lock, incomplete = {}, Lock(), Event()
        child[3] = ("import sys; sys.path.insert(0, sys.argv[2]); "
                    "from plainc.branch_coverage import child; child(sys.argv[1], sys.argv[3], sys.argv[4])")

    def prepare(case):
        mock = (mocks or {}).get(case.name)
        executable, name, _ = compile_probe(source, case, path, compile_source, test_mock=mock)
        return case, executable, name, mock

    def execute(task):
        case, executable, name, mock = task
        command = child
        points = None
        if mock is not None:
            command = [*child]
            command[3] = ("import sys,json; sys.path.insert(0,sys.argv[2]); import engc; "
                          "source,mock=json.load(sys.stdin); "
                          "engc.run(engc.compile_source(source,sys.argv[1],test_mock=mock))")
            executable = json.dumps((executable, mock))
        with seeded("plain-unit-", fixtures, path, case.line) as working, tempfile.TemporaryFile(
                mode="w+", encoding="utf-8") as output:
            try:
                with (tempfile.TemporaryDirectory() if tracing else nullcontext()) as trace_dir:
                    if tracing:
                        trace = Path(trace_dir) / "trace.json"
                        command = [*child, str(len(source.splitlines())), str(trace)]
                    if return_trace is not None:
                        command = [*command, "source" if branches else "statement" if statements else "return"]
                    proc = subprocess.run(command, cwd=working, input=executable, text=True, encoding="utf-8",
                                      stdout=output, stderr=subprocess.DEVNULL, timeout=15,
                                      env=dict(os.environ, PYTHONIOENCODING="utf-8"))
                    if coverage and (proc.returncode or not trace.is_file()):
                        incomplete.set()
                    elif coverage:
                        with lock:
                            for file, span, arm, hit in json.loads(trace.read_text(encoding="utf-8")):
                                key = file, tuple(span), arm
                                hits[key] = hits.get(key, False) or hit
                    if return_trace is not None and proc.returncode == 0 and trace.is_file():
                        try:
                            points = read_points(trace)
                        except (OSError, ValueError, TypeError):
                            pass
                output.seek(0)
                problem = results(case, name, output)
                if not problem and proc.returncode:
                    problem = f"line {case.line}: The test process failed."
            except subprocess.TimeoutExpired:
                if coverage:
                    incomplete.set()
                problem = f"line {case.line}: The test timed out."
        return problem, points

    setting = os.getenv("PLAIN_TEST_WORKERS", "")
    workers = int(setting) if setting.isascii() and setting.isdigit() and len(setting) <= 2 else 1
    workers = workers if 1 <= workers <= 64 else 1
    failed = 0

    def report(case, result):
        nonlocal failed
        problem, points = result
        if return_trace is not None:
            return_trace(case.name, points)
        if outcomes is not None:
            outcomes.append(problem)
            failed += bool(problem)
            return
        print(f"{'FAIL' if problem else 'PASS'} {case.name}")
        if problem:
            failed += 1
            print(f"  {problem}")

    if workers == 1:
        for case in cases:
            report(case, execute(prepare(case)))
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for offset in range(0, len(cases), workers):
                batch = cases[offset:offset + workers]
                tasks = []
                issue = None
                for case in batch:
                    try:
                        tasks.append(prepare(case))
                    except EngError as error:
                        issue = error
                        break
                for case, problem in zip(batch, pool.map(execute, tasks)):
                    report(case, problem)
                if issue is not None:
                    raise issue
    if outcomes is None:
        print(f"{len(cases)} tests, {len(cases) - failed} passed, {failed} failed.")
    if coverage:
        branch_coverage.report(hits, coverage, incomplete=incomplete.is_set())
    return int(failed > 0)
