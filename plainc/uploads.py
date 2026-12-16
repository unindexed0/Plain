"""Bounded multipart fields and files owned by an app visitor."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

from .errors import EngError

ROOT = Path(".plain-uploads")
PREFIX = "/__plain_upload/"
MAX_BODY = 16_000_000
MAX_FILE = 5_000_000
BAD_FORM = "The file form could not be read."


def parse(content_type, body):
    boundary = re.fullmatch(r'multipart/form-data;\s*boundary="?([a-zA-Z0-9_+-]{1,70})"?', content_type,
                            re.IGNORECASE)
    if not boundary:
        raise EngError(BAD_FORM, kind="upload")
    marker = b"--" + boundary[1].encode("ascii")
    pos, fields, files = 0, {}, {}
    for _ in range(65):
        if body[pos:pos + len(marker)] != marker:
            break
        pos += len(marker)
        if len(body) - pos <= 4 and body[pos:] in (b"--", b"--\r\n"):
            return fields, files
        if body[pos:pos + 2] != b"\r\n":
            break
        end = body.find(b"\r\n\r\n", pos + 2, pos + 8194)
        if end < 0:
            break
        head = body[pos + 2:end].split(b"\r\n")
        options = [line.split(b":", 1)[1].strip() for line in head if line.lower().startswith(b"content-disposition:")]
        disposition = re.fullmatch(rb'form-data; name="([a-zA-Z0-9_-]{1,128})"(?:; filename="([^"\x00-\x1f]{0,255})")?',
                                   options[0]) if len(options) == 1 else None
        if not disposition:
            break
        begin = end + 4
        pos = body.find(b"\r\n" + marker, begin)
        while pos >= 0 and body[pos + 2 + len(marker):pos + 4 + len(marker)] not in (b"\r\n", b"--"):
            pos = body.find(b"\r\n" + marker, pos + 1)
        if pos < 0:
            break
        name = disposition[1].decode("ascii")
        if name in fields or name in files:
            break
        if disposition[2] is None:
            fields[name] = body[begin:pos].split(b"\0", 1)[0].decode("utf-8", "replace")
        else:
            files[name] = (disposition[2].decode("utf-8", "replace"), body[begin:pos])
        pos += 2
    raise EngError(BAD_FORM, kind="upload")


def keep(visitor, file, limit, kinds):
    filename, data = file
    if len(data) > limit:
        raise EngError("The uploaded file is too large.", kind="upload")
    kind = "png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "jpg" if data.startswith(b"\xff\xd8\xff") else ""
    if not kind or kind not in kinds.split(","):
        raise EngError("The uploaded file is not one of the allowed kinds.", kind="upload")
    if os.environ.get("PLAIN_VALIDATE_IMAGES") == "1":
        try:
            python = os.environ.get("PLAIN_PYTHON") or "python3"
            decoded = subprocess.run([python, "-m", "plain_image"], input=data,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     timeout=8).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            decoded = False
        if not decoded:
            raise EngError("The uploaded PNG or JPEG could not be decoded.", kind="upload")
    from .interpreter import new_id
    name = new_id("") + "." + kind
    destination = ROOT / str(visitor) / name
    try:
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(destination, flags, 0o600), "wb") as out:
            try:
                out.write(data)
                out.flush()
            except OSError:
                destination.unlink()
                raise
    except OSError:
        raise EngError("The program couldn't keep the uploaded file.", kind="upload") from None
    shown_name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return json.dumps({"name": shown_name, "size": len(data), "kind": kind, "address": PREFIX + name}, ensure_ascii=False)


def read(visitor, path):
    name = path.removeprefix(PREFIX)
    if not re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{16}\.(?:png|jpg)", name):
        return None
    try:
        with os.fdopen(os.open(ROOT / str(visitor) / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                return None
            data = f.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                return None
    except OSError:
        return None
    return ("image/png" if name.endswith(".png") else "image/jpeg"), data
