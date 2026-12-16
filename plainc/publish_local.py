"""Explicit loopback-only publication, separate from index preparation."""
import hashlib
import http.client
import json
import os
import re

from .core import FuncDef
from .errors import EngError
from .parser import starts_with_word
from .syntax import split_sentences

LIMIT = 1024 * 1024

def identifiers(name, version):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name):
        raise EngError("Invalid package name.")
    if (len(version) > 64 or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){0,7}", version)
            or any(int(p) >= 2**64 for p in version.split("."))):
        raise EngError("Use a canonical dotted numeric version.")

def validate(body, file, compile_source):
    if not 1 <= len(body) <= LIMIT:
        raise EngError("Supply a nonempty UTF-8 Plain file no larger than 1 MiB.")
    try:
        src = body.decode("utf-8")
    except UnicodeError:
        raise EngError("Supply a nonempty UTF-8 Plain file no larger than 1 MiB.") from None
    for s in split_sentences(src, file):
        if starts_with_word(s.text, "use"):
            raise EngError("Local publishing requires a self-contained package without imports.", s.line, file)
    p = compile_source(src, file)
    if (any(not isinstance(s, FuncDef) for s in p.prog)
            or not (p.funcs.sigs or any(k.line for k in p.types.kinds.by_name.values()))):
        raise EngError("A package needs definitions or kinds and no executable top-level sentences.")

def publish(file, args, compile_source):
    flags = dict(zip(args[::2], args[1::2]))
    if len(args) != 6 or set(flags) != {"--name", "--version", "--upload-local"}:
        raise EngError("Write: publish FILE --name N --version V --upload-local LOOPBACK_INDEX_URL.")
    name, version = flags["--name"], flags["--version"]
    identifiers(name, version)
    host = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/index\.json", flags["--upload-local"])
    if not host or int(host[1]) > 65535:
        raise EngError("Local uploads require http://127.0.0.1:PORT/index.json.")
    token = os.environ.get("PLAIN_REGISTRY_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise EngError("Set PLAIN_REGISTRY_TOKEN to a local publisher credential.")
    if not file.endswith(".eng") or token in file or token in name:
        raise EngError("Choose a Plain .eng source file and package name without credentials.")
    with open(file, "rb") as f:
        body = f.read(LIMIT + 1)
    if token.encode() in body:
        raise EngError("The package source contains the publisher credential.")
    validate(body, file, compile_source)
    connection = http.client.HTTPConnection("127.0.0.1", int(host[1]), timeout=5)
    try:
        connection.request("PUT", f"/packages/{name}/{version}/{name}.eng", body,
                           {"Authorization": "Bearer " + token})
        response = connection.getresponse()
        if response.status != 201:
            raise EngError(f"The local registry refused publication (HTTP {response.status}).")
        result = json.loads(response.read(8193))
    except (OSError, http.client.HTTPException, ValueError):
        raise EngError("Could not confirm publication with the local registry; check its index.") from None
    finally:
        connection.close()
    digest = hashlib.sha256(body).hexdigest()
    if result != {"sha256": digest}:
        raise EngError("The local registry did not confirm the source SHA-256; check its index.")
    return f"Published {name} {version} (SHA-256 {digest})."
