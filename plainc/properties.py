"""Bounded integer-list property checks through the screenless test runner."""
import json
import os

from .errors import EngError

MARKER = "{{sample}}"
OPTIONS = "Property options are --seed 0..4294967295, --cases 2..100, and --replay with a JSON integer list."


def options(args, path):
    seed, count, replay = 0, 20, None
    seen = set()
    for i in range(0, len(args), 2):
        key = args[i]
        try:
            raw = args[i + 1]
            if key in seen:
                raise ValueError
            seen.add(key)
            if key == "--replay":
                replay = json.loads(raw)
                if not isinstance(replay, list) or len(replay) > 12 or any(
                    type(v) is not int or not -99 <= v <= 99 for v in replay
                ):
                    raise ValueError
            elif key in ("--seed", "--cases") and raw.isascii() and raw.isdecimal() and len(raw) <= 10:
                n = int(raw)
                if key == "--seed" and 0 <= n <= 4294967295:
                    seed = n
                elif key == "--cases" and 2 <= n <= 100:
                    count = n
                else:
                    raise ValueError
            else:
                raise ValueError
        except (IndexError, ValueError, RecursionError):
            raise EngError(OPTIONS, 0, path) from None
    return seed, count, replay


def samples(seed, count):
    # Deliberately fixed 32-bit generator shared with the native frontend.
    def draw():
        nonlocal seed
        seed = (1664525 * seed + 1013904223) & 0xffffffff
        return seed

    yield []
    yield [1, 2]
    for _ in range(count - 2):
        yield [draw() % 199 - 99 for _ in range(1 + draw() % 12)]


def smaller(row):
    for i in range(len(row)):
        yield row[:i] + row[i + 1:]
    for i, value in enumerate(row):
        if value:
            yield row[:i] + [0] + row[i + 1:]
        if abs(value) > 1:
            yield row[:i] + [1 if value > 0 else -1] + row[i + 1:]


def run_property(path, args, compile_source):
    from .app import is_screen_header
    from .app_tests import split_tests, split_sentences
    from .unit_tests import run_units
    from pathlib import Path

    seed, count, replay = options(args, path)
    template = Path(path).read_text(encoding="utf-8")
    if template.count(MARKER) != 1 or any(c in path for c in "\r\n"):
        raise EngError("A property template needs exactly one {{sample}} placeholder and a replayable path.", 0, path)

    def fails(row):
        expr = f'"{json.dumps(row, separators=(",", ":"))}" as a list of numbers'
        source = template.replace(MARKER, expr)
        code, cases = split_tests(split_sentences(source, path))
        if (any(is_screen_header(s.text) for s in code) or len(cases) != 1 or
                len(cases[0].steps) != 1 or cases[0].steps[0].kind != "equal"):
            raise EngError("A property template needs one screenless test with one equality expectation.", 0, path)
        outcomes = []
        run_units(source, path, cases, compile_source, outcomes=outcomes)
        problem, = outcomes
        if not problem:
            return False
        if ": Expected " in problem and ", got " in problem:
            return True
        raise EngError(problem, 0, path)

    for i, row in enumerate(samples(seed, count) if replay is None else [replay], 1):
        if fails(row):
            smallest = row
            if replay is None:
                while True:
                    next_row = next((x for x in smaller(smallest) if fails(x)), None)
                    if next_row is None:
                        break
                    smallest = next_row
            quote = lambda x: "'" + x.replace("'", "'\"'\"'") + "'"
            print(f"FAIL Property: seed {seed}, case {i}, input {row}, counterexample {smallest}")
            # Keep the path that was compiled: resolving a symlink can change where
            # relative imports are looked up. Do not normalize symlink/.. chains either.
            replay_path = path if os.path.isabs(path) else os.path.join(os.getcwd(), path)
            print(f"Replay (POSIX shell): plain test {quote(replay_path)} --property "
                  f"--seed {seed} --replay {quote(json.dumps(smallest))}")
            return 1
    print(f"PASS Property: {i} cases (seed {seed})")
    return 0
