"""Declarative seed files for a single test working directory."""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import tempfile

from .errors import EngError


def parse(args, path):
    if not args:
        return []
    try:
        if len(args) != 2 or args[0] != "--fixtures" or len(args[1].encode()) > 32768:
            raise ValueError
        rows = json.loads(args[1])
        if not isinstance(rows, list) or len(rows) > 16:
            raise ValueError
        seen = set()
        for pair in rows:
            if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(v, str) for v in pair):
                raise ValueError
            name, data = pair
            if (not re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.txt", name) or name.lower() in seen
                    or re.fullmatch(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])\.txt", name.lower())
                    or len(data.encode()) > 4096 or "\0" in data):
                raise ValueError
            seen.add(name.lower())
        return rows
    except (ValueError, RecursionError):
        raise EngError('Expected --fixtures [["state.txt","fresh"]]: up to 16 unique simple .txt names and text up to 4096 bytes each (32768 bytes total JSON).', 0, path) from None


@contextmanager
def seeded(prefix, fixtures, path, line):
    with tempfile.TemporaryDirectory(prefix=prefix) as working:
        for name, data in fixtures:
            try:
                with (Path(working) / name).open("xb") as out:
                    out.write(data.encode())
            except OSError as err:
                raise EngError(f"Cannot prepare fixture {name}: {err}", line, path) from None
        yield working
