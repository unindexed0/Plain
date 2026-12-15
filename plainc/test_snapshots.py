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


def canonical_number(raw):
    mantissa, _, power = raw.lower().partition("e")
    unsigned = mantissa.removeprefix("-")
    whole, _, fraction = unsigned.partition(".")
    digits = (whole + fraction).lstrip("0")
    power = power.lstrip("+")
    negative_power = power.startswith("-")
    magnitude = power.removeprefix("-").lstrip("0")
    if len(magnitude) > 6:
        raise ValueError("snapshot exponent is out of range")
    exponent = int(magnitude or "0") * (-1 if negative_power else 1)
    if not digits:
        return "0"
    point = len(digits) + exponent - len(fraction)
    if abs(point - 1) > 999999:
        raise ValueError("canonical snapshot exponent is out of range")
    digits = digits.rstrip("0")
    sign = "-" if mantissa.startswith("-") else ""
    if -5 <= point <= 16:
        if point <= 0:
            return sign + "0." + "0" * -point + digits
        if point >= len(digits):
            return sign + digits + "0" * (point - len(digits))
        return sign + digits[:point] + "." + digits[point:]
    tail = "." + digits[1:] if len(digits) > 1 else ""
    return f"{sign}{digits[0]}{tail}e{point - 1}"


class JsonNumber(str):
    """Keep numeric source tokens until writing; never round to float."""


def encode_json(value, depth=0):
    if depth > 127:
        raise ValueError("snapshot JSON is too deeply nested")
    if isinstance(value, JsonNumber):
        return canonical_number(value)
    if isinstance(value, list):
        return "[" + ",".join(encode_json(item, depth + 1) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(encode_json(key, depth + 1) + ":" + encode_json(value[key], depth + 1)
                              for key in sorted(value)) + "}"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def reject_constant(_):
    raise ValueError("nonfinite JSON number")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def normalized_json(raw, name):
    try:
        value = json.loads(raw, parse_int=JsonNumber, parse_float=JsonNumber,
                           parse_constant=reject_constant, object_pairs_hook=unique_object)
        result = encode_json(value) + "\n"
        result.encode("utf-8")  # Reject lone surrogates, including ones inside quoted Unicode escapes.
        return result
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
            if len(expected.encode()) > 1048576:
                raise ValueError(f"Snapshot {name} is larger than 1 MiB.")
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
