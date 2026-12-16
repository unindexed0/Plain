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


@contextmanager
def seeded_file_descriptor(working, basename, path, line):
    """Own a descriptor for one existing seed until the child is reaped.

    This is preparation only. Callers must pass only this descriptor at exec
    and must not admit file effects until runtime dispatch uses it exclusively.
    """
    import os
    import stat

    error = "Cannot bind a regular test fixture descriptor"
    if (os.name != "posix" or os.open not in os.supports_dir_fd
            or not all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.txt", basename)):
        raise EngError(error, line, path)
    fd = None
    try:
        try:
            directory = os.open(working, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(basename, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            finally:
                os.close(directory)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("not a single-link regular file")
        except (OSError, ValueError) as exc:
            raise EngError(error, line, path) from exc
        yield fd
    finally:
        if fd is not None:
            os.close(fd)
