"""Named screen and local response snapshots."""
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .errors import EngError


def valid(name):
    return (re.fullmatch(r"[A-Za-z0-9_-]{1,60}", name) is not None
            and re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", name.lower()) is None)


def normalized_json(raw, name):
    try:
        return json.dumps(json.loads(raw), ensure_ascii=False, allow_nan=False, sort_keys=True,
                          separators=(",", ":")) + "\n"
    except (ValueError, RecursionError):
        raise ValueError(f"Snapshot {name} requires valid JSON.") from None


class Snapshots:
    def __init__(self, file, update, names):
        self.folder = Path(file).absolute().parent
        self.update = update
        self.content = None
        if len({name.lower() for name in names}) != len(names):
            raise EngError("Snapshot names must be unique within a test file, ignoring case and format.", 0, file)
        if update is not None and (not valid(update) or names.count(update) != 1):
            raise EngError("Use --update-snapshot NAME with one matching snapshot.", 0, file)

    def check(self, name, actual, kind="txt"):
        if len(actual.encode()) > 1048576:
            raise ValueError(f"Snapshot {name} is larger than 1 MiB.")
        if kind == "json":
            actual = normalized_json(actual, name)
            if len(actual.encode()) > 1048576:
                raise ValueError(f"Snapshot {name} is larger than 1 MiB.")
        if self.update == name:
            self.content = (actual, kind)
            return
        filename = self.folder / f"{name}.snapshot.{kind}"
        try:
            if not stat.S_ISREG(filename.lstat().st_mode):
                raise ValueError(f"Snapshot {name} must be a regular file.")
            with filename.open("rb") as stream:
                data = stream.read(1048577)
        except FileNotFoundError:
            raise ValueError(f"Snapshot {name} is missing; use --update-snapshot {name}.") from None
        if len(data) > 1048576:
            raise ValueError(f"Snapshot {name} is larger than 1 MiB.")
        try:
            expected = data.decode()
        except UnicodeDecodeError:
            raise ValueError(f"Snapshot {name} must be UTF-8.") from None
        if kind == "json":
            expected = normalized_json(expected, name)
        if expected != actual:
            from .app_tests import describe
            raise ValueError(f"Snapshot {name} differs.\n- {describe(expected)}\n+ {describe(actual)}")

    def save(self):
        if self.content is None:
            return
        name = self.update
        content, kind = self.content
        filename = self.folder / f"{name}.snapshot.{kind}"
        if filename.is_symlink() or (filename.exists() and not filename.is_file()):
            raise ValueError(f"Snapshot {name} must be a regular file.")
        handle, tmp = tempfile.mkstemp(prefix=".plain-snapshot-", dir=self.folder)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(content.encode())
            os.replace(tmp, filename)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
