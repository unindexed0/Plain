"""Restore the checked dependency graph from an existing lock."""
import ctypes
import json
import os
import platform
import sys
import tempfile
from urllib.request import Request, urlopen
from pathlib import Path
import re

from plainc import packages
from plainc.parser import use_target
from plainc.syntax import split_sentences


MAX_FILES = 128
MAX_BYTES = 8 * 1024 * 1024
USAGE = "Write: get --locked FILE."


def download(url):
    try:
        with urlopen(Request(url, headers={"User-Agent": "plain-get"}), timeout=30) as response:
            return response.read(MAX_BYTES + 1)
    except OSError:
        raise ValueError(f"Could not read locked address: {url}.") from None


def limited_read(path, message):
    try:
        with path.open("rb") as stream:
            value = stream.read(MAX_BYTES + 1)
    except OSError:
        raise ValueError(message) from None
    if len(value) > MAX_BYTES:
        raise ValueError("Locked restore size limit exceeded.")
    return value


def restore(main, fetch, lexicon):
    if sys.platform != "linux" or platform.libc_ver()[0] != "glibc":
        raise ValueError("Locked restore requires GNU/Linux.")
    root = main.parent.resolve()
    lock_path = root / packages.LOCK
    lock_bytes = limited_read(lock_path, "Could not read plain.lock.")
    try:
        lock = json.loads(lock_bytes)
        if type(lock) is not dict or type(lock.get("names")) is not dict or type(lock.get("packages")) is not dict:
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("Invalid plain.lock.") from None
    if lock.get("edition") != "2026":
        raise ValueError("Unsupported lock edition.")
    names, digests = lock["names"], lock["packages"]
    local, staged, destinations = set(), {}, {}
    total = 0
    cache = root / packages.FOLDER
    if os.path.lexists(cache):
        raise ValueError("Locked restore requires a missing plain-packages directory.")

    def visit_local(file):
        nonlocal total
        data = limited_read(file, "Could not read locked project source.")
        total += len(data)
        if total > MAX_BYTES:
            raise ValueError("Locked restore size limit exceeded.")
        try:
            text = data.decode("utf-8")
        except UnicodeError:
            raise ValueError("Invalid UTF-8 in locked project source.") from None
        visit(text, file)

    def visit(text, file, source_url=None):
        nonlocal total
        if len(local) + len(staged) >= MAX_FILES:
            raise ValueError("Locked restore file limit exceeded.")
        if source_url is None:
            if file in local:
                return
            local.add(file)
        for sentence in split_sentences(text, str(file)):
            target = use_target(sentence, lexicon)
            if target is None:
                continue
            if target.startswith("package:"):
                name, _, wanted = target[len("package:"):].partition("@")
                row = names.get(name)
                if (type(row) is not dict or type(row.get("version")) is not str
                        or type(row.get("url")) is not str or re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", row["version"]) is None
                        or not packages.fits_version(row["version"], wanted)):
                    raise ValueError(f"No matching locked version for package {name}.")
                address = row["url"]
            elif packages.is_address(target):
                address = target
            elif source_url is not None:
                address = packages.joined(source_url, target)
            else:
                path = (file.parent / target).resolve()
                if path not in local:
                    visit_local(path)
                continue
            if not packages.is_address(address):
                raise ValueError("Unsupported locked address.")
            packages.check_address(address, sentence.line, sentence.file)
            expected = digests.get(address)
            if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
                raise ValueError("No valid digest for locked address.")
            if address in staged:
                continue
            path = Path(packages.cached(str(root), address))
            relative = path.relative_to(cache)
            if not relative.parts or ".." in relative.parts:
                raise ValueError("Unsafe locked cache destination.")
            if path in destinations:
                raise ValueError("Two locked addresses share a cache location.")
            data = fetch(address)
            total += len(data)
            if total > MAX_BYTES:
                raise ValueError("Locked restore size limit exceeded.")
            if packages.sha256(data) != expected:
                raise ValueError(f"SHA-256 mismatch for {address}.")
            destinations[path] = address
            staged[address] = (path, data)
            try:
                text = data.decode("utf-8")
            except UnicodeError:
                raise ValueError("Invalid UTF-8 in locked package.") from None
            visit(text, path, address)

    entry = root / main.name
    visit_local(entry)
    if not staged:
        return 0
    with tempfile.TemporaryDirectory(prefix=".plain-locked-", dir=root) as scratch:
        pending = Path(scratch) / "cache"
        for path, data in staged.values():
            target = pending / path.relative_to(cache)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        if limited_read(lock_path, "Could not read plain.lock.") != lock_bytes:
            raise ValueError("plain.lock changed during locked restore.")
        try:
            rename = ctypes.CDLL(None, use_errno=True).renameat2
        except AttributeError:
            raise ValueError("Could not publish locked cache without replacing it.") from None
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        if rename(-100, os.fsencode(pending), -100, os.fsencode(cache), 1) != 0:
            raise ValueError("Could not publish locked cache without replacing it.")
    return len(staged)
