"""Packages: use "https://example.com/geometry.eng".

The compiler never goes to the network. "plain get program.eng" downloads every file the program uses
by address (and what those files use) into plain-packages/ next to the program and writes the SHA-256
of each into plain.lock. Compiling checks every downloaded file against plain.lock, so a program
builds the same way everywhere. compiler-rs/src/packages.rs does the same."""

from collections import deque
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from .errors import EngError

FOLDER = "plain-packages"
LOCK = "plain.lock"
LOCAL = ("http://127.0.0.1:", "http://localhost:", "http://127.0.0.1/", "http://localhost/")


def is_address(target):
    return target.startswith("https://") or target.startswith(LOCAL)


def joined(base_url, target):
    """A file next to base_url: "https://x.org/lib/a.eng" + "b.eng" -> "https://x.org/lib/b.eng"."""
    return base_url[:base_url.rfind("/") + 1] + target


def check_address(url, line, file):
    rest = url.split("://", 1)[1]
    parts = rest.split("/")
    if (len(parts) < 2 or not url.endswith(".eng") or any(p in ("", ".", "..") for p in parts[1:])
            or any(ch in url for ch in "?#\\ ") or not parts[0]):
        raise EngError(f'"{url}" is not the address of a Plain file. Write it like: '
                       f'use "https://example.com/lib/geometry.eng".', line, file)


def cached(root, url):
    """Where a downloaded file lives: plain-packages/<host>/<path>."""
    rest = url.split("://", 1)[1].replace(":", "_")
    return os.path.join(root, FOLDER, *rest.split("/"))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_lock(root, part="packages"):
    try:
        with open(os.path.join(root, LOCK), encoding="utf-8") as f:
            document = json.load(f)
            table = document.get(part) if isinstance(document, dict) else None
            return table if isinstance(table, dict) else {}
    except (OSError, ValueError):
        return {}


def lock_text(packages, names=None):
    return json.dumps({"edition": "2026", "packages": dict(sorted(packages.items())),
                       "names": dict(sorted((names or {}).items()))}, indent=2, ensure_ascii=False) + "\n"


def write_lock(root, packages, names=None):
    with open(os.path.join(root, LOCK), "w", encoding="utf-8") as f:
        f.write(lock_text(packages, names))


def open_package(root, main, url, line, file):
    """The text of a downloaded file, checked against plain.lock."""
    check_address(url, line, file)
    path = cached(root, url)
    want = read_lock(root).get(url)
    name = os.path.basename(main)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        data = None
    if data is None or want is None:
        raise EngError(f'The package "{url}" is not downloaded yet. Run: plain get {name}', line, file)
    if sha256(data) != want:
        raise EngError(f'The package "{url}" is not the one recorded in plain.lock. If the change is expected, '
                       f'run: plain get {name}', line, file)
    return path, data.decode("utf-8")


# ── the registry: an index of named packages and their versions ──

def registry():
    address = os.environ.get("PLAIN_REGISTRY")
    if address:
        return address
    repo = (Path(__file__).resolve().parents[1] / "release-repository").read_text(encoding="utf-8").strip()
    if not repo:
        raise EngError("This copy of Plain has no default package registry. Set PLAIN_REGISTRY.")
    return f"https://raw.githubusercontent.com/{repo}/main/registry/index.json"


def package_target(name, version, line, file):
    """use the package "geometry" version "1.2" -> "package:geometry@1.2" """
    if not name or not all(c.isalnum() or c in "-_" for c in name) or not name[0].isalnum():
        raise EngError(f'"{name}" is not the name of a package: use letters, digits, "-" and "_".', line, file)
    if version and not is_version(version):
        raise EngError(f'"{version}" is not a version: write it like "1.2" or "1.2.0".', line, file)
    return f"package:{name}@{version}"


def is_version(v):
    return all(p.isascii() and p.isdigit() for p in v.split("."))


def version_key(v):
    parts = (p.lstrip("0") for p in v.split("."))
    return tuple((len(p), p) for p in parts)


def fits_version(have, wanted):
    """1.2.5 fits "1.2" and "1"; "" takes any."""
    return not wanted or version_key(have)[:len(version_key(wanted))] == version_key(wanted)


def locked_address(root, main, target, line, file):
    """The address plain.lock recorded for a named package."""
    name, _, wanted = target[len("package:"):].partition("@")
    entry = read_lock(root, "names").get(name)
    if not isinstance(entry, dict):
        entry = {}
    version = entry.get("version", "0")
    url = entry.get("url")
    if not isinstance(url, str) or not isinstance(version, str) or not is_version(version) or not fits_version(version, wanted):
        need = f' version "{wanted}"' if wanted else ""
        raise EngError(f'The package "{name}"{need} is not in plain.lock yet. Run: plain get {os.path.basename(main)}',
                       line, file)
    return url


def reader_token(url, release=None):
    scope = os.environ.get("PLAIN_REGISTRY_READ_SCOPE", "")
    # Deliberately accept only the registry's literal root index address, no URL aliases.
    if scope != os.environ.get("PLAIN_REGISTRY") or not re.fullmatch(
            r"(https://[A-Za-z0-9.-]+|http://(?:127\.0\.0\.1|localhost))(?::[0-9]{1,5})?/index\.json", scope):
        return None
    expected = scope
    if release:
        name, version = release
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or not re.fullmatch(r"[0-9.]+", version):
            return None
        expected = scope[:-len("index.json")] + f"packages/{name}/{version}/{name}.eng"
    token = os.environ.get("PLAIN_REGISTRY_READ_TOKEN", "")
    return token if url == expected and re.fullmatch(r"[A-Za-z0-9_-]{43}", token) else None


def read_index(fetch):
    address = registry()
    try:
        data = json.loads((download(address, reader_token(address)) if fetch is download else fetch(address)).decode("utf-8"))
    except (OSError, ValueError) as e:
        raise EngError(f"I couldn't read the package registry at {address}: {e}.")
    return data.get("packages", {}) if isinstance(data, dict) else {}


def search(word, fetch):
    """Lines that describe the packages whose name or description has the word."""
    index = read_index(fetch)
    out = []
    for name in sorted(index):
        info = index[name]
        versions = sorted((v for v in info.get("versions", {}) if is_version(v)),
                          key=lambda v: (version_key(v), v))
        text = f"{name} {info.get('description', '')}".lower()
        if word.lower() in text and versions:
            out.append(f"{name} {versions[-1]}: {info.get('description', '')}")
    return out


def publish(path, name, version, url):
    """The entry to add to the registry's index for a file (publishing is a change to the index)."""
    package_target(name, version, 0, "")
    check_address(url, 0, "")
    with open(path, "rb") as f:
        digest = sha256(f.read())
    return json.dumps({name: {"description": "", "versions": {version: {"url": url, "sha256": digest}}}}, indent=2)


MAX_BYTES = 64 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
MAX_SOURCES = 512
MAX_STEPS = 4096
MAX_CHOICES = 256
LIMIT = "Package resolution limit exceeded."


class Solver:
    def __init__(self, main, fetch, lx):
        self.main = os.path.abspath(main)
        self.root = os.path.dirname(self.main)
        self.fetch, self.lx = fetch, lx
        self.index = None
        self.blobs, self.edges = {}, {}
        self.total, self.steps = 0, 0

    def account(self, data):
        self.total += len(data)
        if len(data) > MAX_FILE or self.total > MAX_BYTES:
            raise EngError(LIMIT)

    def check_source(self, url, line, file, release=None):
        if url not in self.blobs:
            if len(self.blobs) >= MAX_SOURCES:
                raise EngError(LIMIT)
            try:
                token = reader_token(url, release) if release is not None else None
                data = download(url, token) if token is not None and self.fetch is download else self.fetch(url)
            except OSError:
                raise EngError(f'I couldn\'t download "{url}".', line, file) from None
            self.account(data)
            self.blobs[url] = (sha256(data), data)
        return self.blobs[url]

    def load(self, remote, place, line, file):
        if (remote, place) in self.edges:
            return self.edges[remote, place]
        from .parser import use_target
        from .syntax import split_sentences
        if len(self.edges) >= MAX_SOURCES:
            raise EngError(LIMIT)
        if remote:
            _, data = self.check_source(place, line, file)
        else:
            try:
                with open(place, "rb") as source:
                    data = source.read(MAX_FILE + 1)
            except OSError:
                raise EngError(f'I can\'t find the file "{place}".', line, file) from None
            self.account(data)
        try:
            text = data.decode("utf-8")
        except UnicodeError:
            raise EngError("Package source is not UTF-8.", line, file) from None
        display = cached(self.root, place) if remote else place
        self.edges[remote, place] = edges = [(t, s.line, s.file) for s in split_sentences(text, display)
                                            if (t := use_target(s, self.lx)) is not None]
        return edges

    def candidates(self, name, requirements):
        if self.index is None:
            self.index = read_index(self.fetch)
        info = self.index.get(name, {}) if isinstance(self.index, dict) else {}
        versions = info.get("versions", {}) if isinstance(info, dict) else {}
        if not isinstance(versions, dict):
            return []
        matches = [v for v in versions if is_version(v) and all(fits_version(v, w) for w, _ in requirements)]
        return sorted(matches, key=lambda v: (version_key(v), v), reverse=True)

    def selection(self, chosen):
        self.steps += 1
        if self.steps > MAX_STEPS or len(chosen) > MAX_CHOICES:
            raise EngError(LIMIT)
        needs, found = {}, {}
        seen = {(False, self.main)}
        queue = deque([(self.main, False, os.path.basename(self.main), 0, "")])
        while queue:
            place, remote, chain, line, file = queue.popleft()
            for target, line, file in self.load(remote, place, line, file):
                if target.startswith("package:"):
                    name, _, wanted = target[len("package:"):].partition("@")
                    there = f"{chain} -> {name}@{wanted or '*'}"
                    needs.setdefault(name, set()).add((wanted, there))
                    if name not in chosen:
                        continue
                    version = chosen[name]
                    entry = self.index[name]["versions"][version]
                    if not isinstance(entry, dict):
                        raise EngError(f'The registry entry for package "{name}" {version} is invalid.', line, file)
                    address, expected = entry.get("url"), entry.get("sha256")
                    if not isinstance(address, str) or not is_address(address):
                        raise EngError(f'The registry entry for package "{name}" {version} has an invalid address.', line, file)
                    check_address(address, line, file)
                    digest, _ = self.check_source(address, line, file, (name, version))
                    if digest != expected:
                        raise EngError(f'The file of the package "{name}" {version} is not the one the registry lists.',
                                       line, file)
                    found[name] = {"version": version, "url": address}
                    next_remote, next_place = True, address
                elif is_address(target) or remote:
                    next_remote, next_place = True, target if is_address(target) else joined(place, target)
                    check_address(next_place, line, file)
                    there = f"{chain} -> {target}"
                else:
                    next_remote, next_place = False, os.path.abspath(os.path.join(os.path.dirname(place), target))
                    there = f"{chain} -> {target}"
                if (next_remote, next_place) not in seen:
                    seen.add((next_remote, next_place))
                    queue.append((next_place, next_remote, there, line, file))
        pending = None
        for name in sorted(needs):
            wanted = needs[name]
            candidates = self.candidates(name, wanted)
            if not candidates or (name in chosen and chosen[name] not in candidates):
                header = f'The package "{name}" has no version that satisfies all requirements:'
                prefixes = {prefix for prefix, _ in wanted}
                if not candidates and len(prefixes) == 1:
                    prefix = next(iter(prefixes))
                    what = f'version "{prefix}" of the package "{name}"' if prefix else f'package "{name}"'
                    header = f"The registry has no {what}."
                return None, header + "\n" + "\n".join(f"  {origin}" for origin in sorted({s for _, s in wanted}))
            if pending is None and name not in chosen:
                pending = (name, candidates)
        if pending is not None:
            name, candidates = pending
            first = None
            for version in candidates:
                result, reason = self.selection({**chosen, name: version})
                if result is not None:
                    return result, None
                if first is None:
                    first = reason
            return None, first
        files = {url: self.blobs[url] for remote, url in seen if remote}
        return (files, found), None


def install(root, files, names):
    """Stage the checked graph, then replace the cache and atomically replace the lock."""
    root = Path(root)
    previous_cache = root / FOLDER
    stage = Path(tempfile.mkdtemp(prefix=".plain-get-", dir=root))
    pending, previous = stage / "cache", stage / "previous"
    old, installed, keep = False, False, False
    try:
        for url, (_, body) in sorted(files.items()):
            relative = Path(cached("", url)).relative_to(FOLDER)
            if not relative.parts or ".." in relative.parts:
                raise EngError("Unsafe package cache location.")
            path = pending / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                raise EngError("Two package addresses share a cache location.")
            path.write_bytes(body)
        lock = stage / LOCK
        lock.write_bytes(lock_text({url: digest for url, (digest, _) in files.items()}, names).encode("utf-8"))
        if files:
            if os.path.lexists(previous_cache):
                os.rename(previous_cache, previous)
                old = True
            os.rename(pending, previous_cache)
            installed = True
        os.replace(lock, root / LOCK)
    except OSError as error:
        try:
            if installed:
                os.rename(previous_cache, pending)
            if old:
                os.rename(previous, previous_cache)
        except OSError:
            keep = True
            raise EngError(f"Could not restore the previous package cache; stage retained at {stage}.") from None
        raise EngError(f"Could not install packages: {error}.") from None
    finally:
        if not keep:
            shutil.rmtree(stage, ignore_errors=True)


def get(main, fetch, lx):
    """Resolve the reachable graph before changing plain.lock or the package cache."""
    solver = Solver(main, fetch, lx)
    result, reason = solver.selection({})
    if result is None:
        raise EngError(reason)
    files, names = result
    try:
        install(solver.root, files, names)
    except OSError as error:
        raise EngError(f"Could not install packages: {error}.") from None
    return len(files)


def download(url, token=None):
    import urllib.request
    request = urllib.request.Request(url, headers={"User-Agent": "plain-get"})
    if token is None:
        with urllib.request.urlopen(request, timeout=30) as r:
            return r.read(MAX_FILE + 1)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    request.add_header("Authorization", "Bearer " + token)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=30) as r:
            return r.read(MAX_FILE + 1)
    except (OSError, ValueError, UnicodeError):
        raise OSError("Authenticated registry request failed") from None
