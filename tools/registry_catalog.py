"""Build a reproducible, portable static site; this command never contacts a server."""
import argparse
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "registry"
LICENSE = "MIT OR Apache-2.0"


def page(title, prefix, content, search=False):
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} | Plain packages</title>
<link rel="stylesheet" href="{prefix}assets/catalog.css">
{f'<script defer src="{prefix}assets/catalog.js"></script>' if search else ''}
</head>
<body>
<header><a href="{prefix}index.html">Plain package catalog</a></header>
<main>
{content}
</main>
</body>
</html>
"""


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def build(destination, loopback=None):
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose a new output directory.")
    if loopback:
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", loopback)
        if not match or int(match[1]) > 65535:
            raise ValueError("Loopback registry must be http://127.0.0.1:<port>.")
    index_bytes = (REGISTRY / "index.json").read_bytes()
    index = json.loads(index_bytes)
    cards = []
    with tempfile.TemporaryDirectory(prefix=".plain-catalog-", dir=destination.parent) as temp:
        site = Path(temp) / "catalog"
        shutil.copytree(REGISTRY / "catalog-assets", site / "assets")
        for filename in ("LICENSE-APACHE", "LICENSE-MIT"):
            write(site / "licenses" / filename, (ROOT / filename).read_bytes())
        for name, package in sorted(index["packages"].items()):
            if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
                raise ValueError(f"Unsupported starter package name: {name}")
            description = package["description"]
            example_root = REGISTRY / "catalog-examples"
            versions = package["versions"]
            if not versions or any(not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v) for v in versions):
                raise ValueError(f"{name}: expected concrete three-part versions.")
            ordered = sorted(versions, key=lambda v: tuple(map(int, v.split("."))), reverse=True)
            href = f"packages/{name}/{ordered[0]}/index.html"
            links = " &middot; ".join(f'<a href="packages/{name}/{v}/index.html">{v}</a>' for v in ordered)
            terms = escape((name + " " + description).lower(), quote=True)
            cards.append(f"""<section data-package="{name}" data-search="{terms}">
<h2><a href="{href}">{name}</a></h2>
<p>{escape(description)}</p>
<p>Versions: {links}</p>
</section>""")
            for version in ordered:
                entry = versions[version]
                relative = f"packages/{name}/{version}/{name}.eng"
                data = (REGISTRY / relative).read_bytes()
                digest = sha256(data).hexdigest()
                if digest != entry["sha256"]:
                    raise ValueError(f"Digest mismatch for {name} {version}; regenerate the package index.")
                if loopback:
                    entry["url"] = f"{loopback}/{relative}"
                version_example = example_root / f"{name}-{version}.eng"
                if not version_example.is_file():
                    version_example = example_root / f"{name}.eng"
                body = version_example.read_text(encoding="utf-8").strip() + "\n"
                snippet = f'use the package "{name}" version "{version}".\n\n' + body
                prefix = "../../../"
                all_versions = " &middot; ".join(f'<a href="../{v}/index.html">{v}</a>' for v in ordered)
                title = f"{name} {version}"
                note = next(iter(data.decode("utf-8").splitlines()), "")
                details = note.split(":", 2)[-1].strip() if note.startswith(f"Note: {name}:") else description
                install = "plain get example.eng\nplain check example.eng"
                content = f"""<h1>{title}</h1>
<p>{escape(details)}</p>
<p>Versions: {all_versions}</p>
<h2>License</h2>
<p>{LICENSE}: <a href="{prefix}licenses/LICENSE-MIT">MIT text</a> or
<a href="{prefix}licenses/LICENSE-APACHE">Apache 2.0 text</a>.</p>
<h2>Example</h2>
<p><a href="example.eng" download>Download example.eng</a></p>
<pre><code id="example">{escape(snippet)}</code></pre>
<p>From the folder containing the example:</p>
<pre><code>{install}</code></pre>
<h2>Package source</h2>
<p><a href="{name}.eng" download>{name}.eng</a></p>
<p class="digest">SHA-256: <code>{digest}</code></p>"""
                out = site / relative
                write(out, data)
                write(out.parent / "index.html", page(title, prefix, content))
                write(out.parent / "example.eng", snippet)
        body = """<h1>Find a package</h1>
<label for="search">Search packages</label>
<input type="search" id="search" placeholder="Example: median">
<p id="results" role="status"></p>
<noscript><p>Search needs JavaScript. All packages are listed below.</p></noscript>
""" + "\n".join(cards)
        write(site / "index.html", page("Catalog", "", body, search=True))
        if loopback:
            write(site / "index.json", json.dumps(index, ensure_ascii=False, indent=2) + "\n")
        else:
            write(site / "index.json", index_bytes)
        site.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New output directory")
    parser.add_argument("--loopback-origin", help="Rebase only the generated index to a local test server.")
    options = parser.parse_args()
    try:
        build(options.destination, options.loopback_origin)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
