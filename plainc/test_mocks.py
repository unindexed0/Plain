"""Read bounded test-only local module substitutions."""
import json
import re
from pathlib import Path

from .errors import EngError

PATH = re.compile(r"[A-Za-z0-9_-]{1,60}\.eng")
BAD = "--mock needs a JSON array of up to 16 [case, imported.eng, replacement.eng] triples."


def parse(args, path):
    if len(args) != 1:
        raise EngError(BAD, 0, path)
    try:
        rows = json.loads(args[0])
        if not isinstance(rows, list) or not 1 <= len(rows) <= 16:
            raise ValueError
        mocks = {}
        for row in rows:
            if not isinstance(row, list) or len(row) != 3 or not all(isinstance(x, str) for x in row):
                raise ValueError
            case, target, replacement = row
            if (not 1 <= len(case.encode()) <= 120 or case in mocks or
                    not PATH.fullmatch(target) or not PATH.fullmatch(replacement) or
                    target.lower() == replacement.lower()):
                raise ValueError
            stub = Path(path).parent / replacement
            if stub.is_symlink() or not stub.is_file():
                raise EngError(f'Mock replacement "{replacement}" must be a regular sibling file.', 0, path)
            with stub.open("rb") as stream:
                body = stream.read(16385)
            if len(body) > 16384:
                raise ValueError
            mocks[case] = (target, body.decode("utf-8"))
        return mocks
    except (OSError, ValueError, RecursionError):
        raise EngError(BAD, 0, path) from None


def validate(mocks, cases, path):
    for name in mocks:
        if sum(c.name == name for c in cases) != 1:
            raise EngError(f'Mock case "{name}" must name exactly one screenless test.', 0, path)
