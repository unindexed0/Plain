"""Make registry/index.json from the packages in registry/packages/<name>/<version>/<name>.eng:
python3 tools/registry.py. Each version's address is where the file is in this repository on GitHub, and its
SHA-256 is that of the file; the description is the first "Note:" line, after "name:". A test checks the index is
up to date. Adding a package or a version: put the file there, run this, and commit both."""

import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY = os.path.join(ROOT, "registry")


def version_key(v):
    return tuple(int(p) for p in v.split("."))


def index():
    packages = {}
    with open(os.path.join(ROOT, "release-repository"), encoding="utf-8") as f:
        repo = f.read().strip()
    base = f"https://raw.githubusercontent.com/{repo}/main/registry/packages" if repo else "packages"
    folder = os.path.join(REGISTRY, "packages")
    for name in sorted(os.listdir(folder)):
        versions, description = {}, ""
        for version in sorted(os.listdir(os.path.join(folder, name)), key=version_key):
            path = os.path.join(folder, name, version, name + ".eng")
            with open(path, "rb") as f:
                data = f.read()
            versions[version] = {"url": f"{base}/{name}/{version}/{name}.eng", "sha256": hashlib.sha256(data).hexdigest()}
            first = data.decode("utf-8").split("\n", 1)[0]
            m = re.match(rf"Note:\s*{re.escape(name)}:\s*(.*)", first)
            if m:
                description = m.group(1).strip()     # the newest version's words
        packages[name] = {"description": description, "versions": versions}
    return json.dumps({"packages": packages}, indent=2, ensure_ascii=False) + "\n"


def main():
    path = os.path.join(REGISTRY, "index.json")
    text = index()
    if "--check" in sys.argv:
        with open(path, encoding="utf-8") as f:
            same = f.read() == text
        print("registry/index.json is up to date." if same else "registry/index.json is out of date: run tools/registry.py")
        return 0 if same else 1
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"wrote registry/index.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
