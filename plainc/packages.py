"""Packages: use "https://example.com/geometry.eng".

The compiler never goes to the network. "plain get program.eng" downloads every file the program uses
by address (and what those files use) into plain-packages/ next to the program and writes the SHA-256
of each into plain.lock. Compiling checks every downloaded file against plain.lock, so a program
builds the same way everywhere. compiler-rs/src/packages.rs does the same."""

import hashlib
import json
import os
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


def write_lock(root, packages, names=None):
    text = json.dumps({"edition": "2026", "packages": dict(sorted(packages.items())),
                       "names": dict(sorted((names or {}).items()))}, indent=2, ensure_ascii=False) + "\n"
    with open(os.path.join(root, LOCK), "w", encoding="utf-8") as f:
        f.write(text)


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
    if version and not all(p.isdigit() for p in version.split(".")):
        raise EngError(f'"{version}" is not a version: write it like "1.2" or "1.2.0".', line, file)
    return f"package:{name}@{version}"


def version_key(v):
    return tuple(int(p) for p in v.split("."))


def fits_version(have, wanted):
    """1.2.5 fits "1.2" and "1"; "" takes any."""
    return not wanted or version_key(have)[:len(version_key(wanted))] == version_key(wanted)


def locked_address(root, main, target, line, file):
    """The address plain.lock recorded for a named package."""
    name, _, wanted = target[len("package:"):].partition("@")
    entry = read_lock(root, "names").get(name)
    if not entry or not fits_version(entry.get("version", "0"), wanted):
        need = f' version "{wanted}"' if wanted else ""
        raise EngError(f'The package "{name}"{need} is not in plain.lock yet. Run: plain get {os.path.basename(main)}',
                       line, file)
    return entry["url"]


def read_index(fetch):
    address = registry()
    try:
        data = json.loads(fetch(address).decode("utf-8"))
    except (OSError, ValueError) as e:
        raise EngError(f"I couldn't read the package registry at {address}: {e}.")
    return data.get("packages", {})


def choose(index, name, wanted, line, file):
    """(version, url, sha256) of the newest version that fits."""
    versions = index.get(name, {}).get("versions", {})
    fitting = sorted((v for v in versions if all(p.isdigit() for p in v.split(".")) and fits_version(v, wanted)),
                     key=version_key)
    if not fitting:
        what = f'version "{wanted}" of the package "{name}"' if wanted else f'package "{name}"'
        raise EngError(f"The registry has no {what}.", line, file)
    v = fitting[-1]
    return v, versions[v]["url"], versions[v]["sha256"]


def search(word, fetch):
    """Lines that describe the packages whose name or description has the word."""
    index = read_index(fetch)
    out = []
    for name in sorted(index):
        info = index[name]
        versions = sorted((v for v in info.get("versions", {}) if all(p.isdigit() for p in v.split("."))),
                          key=version_key)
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


def get(main, fetch, lx):
    """Download everything main uses by address. fetch(url) -> bytes. Gives the number of packages."""
    from .parser import use_target
    from .syntax import split_sentences
    root = os.path.dirname(os.path.abspath(main))
    found, done, names, index = {}, set(), {}, []

    def visit(src, where, url):
        for s in split_sentences(src, where):
            target = use_target(s, lx)
            if target is None:
                continue
            if target.startswith("package:"):
                name, _, wanted = target[len("package:"):].partition("@")
                if not index:
                    index.append(read_index(fetch))
                version, address, digest = choose(index[0], name, wanted, s.line, s.file)
                if name in names and names[name]["version"] != version:
                    raise EngError(f'The package "{name}" is used with versions {names[name]["version"]} and '
                                   f'{version}. Use one version.', s.line, s.file)
                names[name] = {"version": version, "url": address}
                check_address(address, s.line, s.file)
                if address in found:
                    continue
                try:
                    data = fetch(address)
                except OSError as e:
                    raise EngError(f'I couldn\'t download "{address}": {e}.', s.line, s.file)
                if sha256(data) != digest:
                    raise EngError(f'The file of the package "{name}" {version} is not the one the registry lists.',
                                   s.line, s.file)
                found[address] = digest
                path = cached(root, address)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(data)
                visit(data.decode("utf-8"), path, address)
                continue
            if is_address(target) or url:
                address = target if is_address(target) else joined(url, target)
                check_address(address, s.line, s.file)
                if address in found:
                    continue
                try:
                    data = fetch(address)
                except OSError as e:
                    raise EngError(f'I couldn\'t download "{address}": {e}.', s.line, s.file)
                found[address] = sha256(data)
                path = cached(root, address)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(data)
                visit(data.decode("utf-8"), path, address)
            else:
                path = os.path.join(os.path.dirname(where), target)
                key = os.path.abspath(path)
                if key in done:
                    continue
                done.add(key)
                try:
                    with open(path, encoding="utf-8") as f:
                        visit(f.read(), path, None)
                except OSError:
                    raise EngError(f'I can\'t find the file "{target}".', s.line, s.file)

    done.add(os.path.abspath(main))
    with open(main, encoding="utf-8") as f:
        visit(f.read(), main, None)
    write_lock(root, found, names)
    return len(found)


def download(url):
    import urllib.request
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "plain-get"}), timeout=30) as r:
        return r.read()
