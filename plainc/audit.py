"""Offline, read-only audit of named packages in the 2026 lock."""
from collections import deque
import json
import os
import re
from pathlib import Path

from .errors import EngError
from .packages import cached, check_address, is_address, joined, sha256
from .parser import use_target
from .syntax import Lexicon, split_sentences

LIMIT = 4 * 1024 * 1024
ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
VERSION = r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,7}"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    with open(path, "rb") as f:
        data = f.read(LIMIT + 1)
    require(len(data) <= LIMIT, "An audit input exceeds 4 MiB.")
    return data


def document(path, label):
    def distinct(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate JSON key.")
            result[key] = value
        return result
    try:
        value = json.loads(read(path).decode("utf-8"), object_pairs_hook=distinct,
                           parse_constant=lambda _: require(False, "Invalid JSON number."))
        def bounded(node, level):
            require(level <= 16, "JSON input is too deep.")
            if isinstance(node, str):
                node.encode("utf-8")  # Reject lone surrogates, as the Rust decoder does.
            elif isinstance(node, dict):
                for key, val in node.items():
                    key.encode("utf-8")
                    bounded(val, level + 1)
            elif isinstance(node, list):
                for val in node:
                    bounded(val, level + 1)
        bounded(value, 0)
        return value
    except (OSError, ValueError, RecursionError):
        raise ValueError(f"Invalid or unreadable {label}.") from None


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def valid_url(url):
    if not isinstance(url, str) or not is_address(url) or not all(33 <= ord(c) <= 126 for c in url):
        return False
    try:
        check_address(url, 0, "")
    except EngError:
        return False
    host = url.split("://", 1)[1].split("/", 1)[0]
    return host not in (".", "..") and "@" not in host


def resolved(path):
    try:
        return Path(path).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None


def fields(value, *keys):
    return isinstance(value, dict) and set(value) == set(keys)


def audit(main, feed):
    root = os.path.dirname(os.path.abspath(main))
    lock = document(Path(root) / "plain.lock", "plain.lock")
    bad_lock = "Invalid plain.lock package inventory."
    require(fields(lock, "edition", "packages", "names") and lock["edition"] == "2026"
            and isinstance(lock["packages"], dict) and isinstance(lock["names"], dict), bad_lock)
    packages, names = lock["packages"], lock["names"]
    require(all(valid_url(url) and matches(r"[0-9a-f]{64}", digest)
                for url, digest in packages.items()), bad_lock)
    by_url = {}
    cache_paths = set()
    for name, entry in names.items():
        require(matches(ID, name) and fields(entry, "version", "url")
                and matches(VERSION, entry["version"]) and valid_url(entry["url"])
                and entry["url"] in packages and entry["url"] not in by_url, bad_lock)
        cache_key = os.path.normcase(cached(root, entry["url"]))
        require(cache_key not in cache_paths, bad_lock)
        cache_paths.add(cache_key)
        by_url[entry["url"]] = name
    require(len(by_url) == len(packages), "Audit requires named packages; the lock contains a URL-only package.")

    db = document(feed, "advisory file")
    bad_db = "Invalid advisory file schema."
    require(fields(db, "schema", "advisories") and type(db["schema"]) is int and db["schema"] == 1
            and isinstance(db["advisories"], list), bad_db)
    advisories = {}
    for item in db["advisories"]:
        require(fields(item, "id", "package", "affected_versions", "fixed_version")
                and matches(ID, item["id"]) and item["id"] not in advisories
                and matches(ID, item["package"]) and isinstance(item["affected_versions"], list)
                and item["affected_versions"] and all(matches(VERSION, v) for v in item["affected_versions"])
                and len(set(item["affected_versions"])) == len(item["affected_versions"])
                and matches(VERSION, item["fixed_version"])
                and item["fixed_version"] not in item["affected_versions"], bad_db)
        advisories[item["id"]] = item

    paths = {}
    queue = deque([(main, None, [os.path.basename(main)], None)])
    seen = {os.path.abspath(main)}
    total_bytes = 0
    lx = Lexicon()
    while queue:
        file, url, path, name = queue.popleft()
        require(len(path) <= 64, "Audit dependency depth exceeds 64.")
        try:
            data = read(file)
            total_bytes += len(data)
            require(total_bytes <= 32 * 1024 * 1024, "Audit sources exceed 32 MiB.")
            if url is not None:
                require(sha256(data) == packages[url], "A cached package does not match plain.lock.")
                paths[name] = path
            targets = [use_target(s, lx) for s in split_sentences(data.decode("utf-8"), file)]
        except (OSError, UnicodeError, EngError, RecursionError):
            raise ValueError("Unreadable dependency source or invalid use sentence.") from None
        for target in targets:
            if target is None:
                continue
            child_url = None
            child_name = None
            if target.startswith("package:"):
                child_name, _, wanted = target[8:].partition("@")
                entry = names.get(child_name)
                require(entry is not None and (not wanted or (matches(VERSION, wanted)
                        and [int(p) for p in entry["version"].split(".")][:len(wanted.split("."))]
                        == [int(p) for p in wanted.split(".")])),
                        "A named import does not match plain.lock. Run plain get again.")
                child_url = entry["url"]
            elif is_address(target) or url is not None:
                child_url = target if is_address(target) else joined(url, target)
                child_name = by_url.get(child_url)
                require(child_name is not None, "An addressed import is not a named package in plain.lock.")
            if child_url is not None:
                child = cached(root, child_url)
                label = child_name + "@" + names[child_name]["version"]
                key = child_url
            else:
                child = os.path.join(os.path.dirname(file), target)
                label = target
                key = os.path.abspath(child)
                require(resolved(child) == resolved(key),
                        "Audit cannot normalize a local import through a symbolic-link parent.")
            if key not in seen:
                require(len(seen) < 4096, "Audit dependency count exceeds 4096.")
                seen.add(key)
                queue.append((child, child_url, path + [label], child_name))
    require(set(paths) == set(names), "plain.lock has packages not reachable from this program. Run plain get again.")

    findings = []
    for identifier, item in sorted(advisories.items()):
        name = item["package"]
        if name in names and names[name]["version"] in item["affected_versions"]:
            findings.append(dict(id=identifier, package=name, version=names[name]["version"],
                                 path=paths[name], fixed_version=item["fixed_version"]))
    return findings


def cli(args):
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    try:
        require(len(args) == 3 and args[1] == "--advisories",
                "Write: plain audit FILE --advisories LOCAL.json [--json].")
        findings = audit(args[0], args[2])
    except ValueError as e:
        if as_json:
            print(json.dumps(dict(ok=False, status="error", message=str(e)), separators=(",", ":"), ensure_ascii=False))
        else:
            print("Audit error: " + str(e))
        return 2
    if as_json:
        print(json.dumps(dict(ok=not findings, status="affected" if findings else "clean",
                              findings=findings), separators=(",", ":"), ensure_ascii=False))
    elif not findings:
        print("No advisories matched the locked named packages.")
    else:
        for finding in findings:
            print(f'{finding["id"]}: {finding["package"]} {finding["version"]} is affected; '
                  f'path: {" -> ".join(finding["path"])}; fixed: {finding["fixed_version"]}.')
    return int(bool(findings))
