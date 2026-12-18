"""Build versioned Plain documentation with exact local commits and compilers."""
import argparse
from hashlib import sha256
from html import escape
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
MANIFEST = SITE / "docs-versions.json"


def git(repository, *args, **kwargs):
    return subprocess.run(["git", "-C", repository, *args], capture_output=True, **kwargs)


def snapshot_args(parser):
    parser.add_argument("--repository", type=Path, default=ROOT, help="Local repository containing the documented versions.")
    parser.add_argument("--snapshot", action="append", default=[], metavar="VERSION=REF",
                        help="Use an independently verified local revision when the tag is absent.")


def selected_versions(repository, values):
    spec = json.loads(MANIFEST.read_text(encoding="utf-8"))
    versions = spec["versions"]
    ids = {v["id"] for v in versions}
    for topic in spec["topics"]:
        limitations = topic.get("runtime_limitations", {})
        if not isinstance(limitations, dict) or any(
            name not in ids or not isinstance(note, str) or not note.strip()
            for name, note in limitations.items()
        ):
            raise ValueError(f"{topic['id']}: runtime limitations need known versions and nonempty text.")
    overrides = {}
    for item in values:
        name, _, ref = item.partition("=")
        if name not in ids or not ref or name in overrides:
            raise ValueError("Each supplied snapshot needs a unique documented VERSION=REF.")
        overrides[name] = ref

    def resolve(ref):
        response = git(repository, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}", text=True)
        return response.stdout.strip() if response.returncode == 0 else None

    selected = []
    for version in versions:
        ident = version["id"]
        named = resolve(version["ref"])
        revision = resolve(overrides[ident]) if ident in overrides else named
        if not revision or (ident.startswith("v") and named and named != revision):
            raise ValueError(f"Missing or mismatched local source for documentation version {ident}.")
        selected.append({**version, "revision": revision})
    return selected, spec["topics"]


def checkout(repository, version, cache):
    revision = version["revision"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Each documented version needs a full pinned Git revision.")
    archive = git(repository, "archive", "--format=tar", revision)
    if archive.returncode:
        raise ValueError(f"Local release snapshot unavailable: {version['id']}.")
    src = cache / revision / "source"
    with tarfile.open(fileobj=BytesIO(archive.stdout)) as tar:
        members = tar.getmembers()
        if any(not f.isdir() and not f.isfile() for f in members):
            raise ValueError("Nonregular file in documentation source snapshot.")
        if not src.exists():
            src.mkdir(parents=True)
            tar.extractall(src, filter="data")
        actual = {path.relative_to(src).as_posix() for path in src.rglob("*") if path.is_file() or path.is_symlink()}
        expected = {f.name for f in members if f.isfile()}
        if actual != expected:
            raise ValueError(f"Unexpected files in cached source snapshot {version['id']}.")
        for f in members:
            if f.isfile():
                path = src / f.name
                if path.is_symlink() or path.read_bytes() != tar.extractfile(f).read():
                    raise ValueError(f"Changed file in cached source snapshot: {f.name}.")
    return src


def compile_tools(version, src, cache):
    target = cache / version["revision"] / "target"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PLAIN_")}
    env.update(CARGO_TARGET_DIR=str(target.resolve()), LC_ALL="C", TZ="UTC", PYTHONDONTWRITEBYTECODE="1")
    if re.fullmatch(r"v[0-9]+\.[0-9]+(?:\.[0-9]+)?", version["id"]):
        env["PLAIN_RELEASE_TAG"] = version["id"]
    build = ["cargo", "build", "--offline", "--locked", "--release", "--manifest-path", "compiler-rs/Cargo.toml"]
    subprocess.run(build, cwd=src, env=env, check=True, timeout=360)
    rust = target / "release/plain"
    tools = ([sys.executable, str(src / "engc.py")], [str(rust.resolve())])
    native_version = subprocess.check_output([*tools[1], "--version"], cwd=src, env=env, text=True,
                                             timeout=20).strip()
    if "edition 2026" not in native_version:
        raise ValueError(f"{version['id']}: expected edition 2026.")
    return tools, env, ["Python reference from the pinned source", native_version]


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def version_nav(versions, current, topic):
    links = []
    for v in versions:
        active = ' aria-current="page"' if v["id"] == current else ""
        links.append(f'<a href="../{v["id"]}/{topic}.html"{active}>{escape(v["label"])}</a>')
    return '<nav aria-label="Documentation version">' + " ".join(links) + "</nav>"


def page(title, version, topic, versions, body, js=False):
    prefix = "../"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} | Plain documentation</title>
<link rel="stylesheet" href="{prefix}version-docs.css">
{f'<script defer src="{prefix}version-docs.js"></script>' if js else ''}
</head><body><header>
<a href="../../index.html">Plain</a> &middot; <a href="index.html">Documentation search</a>
{version_nav(versions, version['id'], topic)}
</header><main>
{body}
</main></body></html>
"""


def reference_entries(text):
    """List authored headings and prose, not partial fenced code samples."""
    headings, current, fenced = [], None, False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            if current and fenced:
                current[1].append("")
            continue
        if fenced:
            continue
        match = re.fullmatch(r"#{1,4} (.+)", line)
        if match:
            current = (match[1], [])
            headings.append(current)
        elif current:
            current[1].append(line.strip())
    return headings


def render_version(destination, version, versions, topics, source, tools, env, names):
    output = destination / version["id"]
    index, evidence = [], []
    for topic in topics:
        rel = Path(topic["source"])
        if not re.fullmatch(r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.eng", topic["source"]):
            raise ValueError("Examples must be local .eng files.")
        ident = topic["id"]
        title = escape(topic["title"])
        body = f"<h1>{title}</h1>"
        example = source / rel
        if example.is_file():
            data = example.read_bytes()
            text = data.decode("utf-8")
            if topic.get("witness") and topic["witness"] not in text:
                raise ValueError(f"{version['id']}: expected demonstration missing from {rel}.")
            results = [subprocess.run([*tool, "--edition", "2026", "check", str(rel)], cwd=source, env=env,
                                      check=True, capture_output=True, text=True, timeout=60)
                       for tool in tools]
            if any(p.stdout != results[0].stdout or p.stderr != results[0].stderr for p in results):
                raise ValueError(f"{version['id']}: compiler disagreement for {rel}.")
            digest = sha256(data).hexdigest()
            body += f"""<p>Checked by the Python and Rust compilers from this exact revision.</p>
<p><a id="example-source" href="source/{rel.as_posix()}">Open complete example source</a>
&middot; <code>{escape(rel.as_posix())}</code></p>
<p>From a checkout of this revision: <code>plain run {escape(rel.as_posix())}</code>.</p>
<p>Source SHA-256: <code>{digest}</code></p>"""
            limitation = topic.get("runtime_limitations", {}).get(version["id"])
            if limitation:
                body += f'<aside id="runtime-limitation"><strong>Known runtime limitation:</strong> {escape(limitation)}</aside>'
            if topic.get("witness"):
                body += f"<pre><code>{escape(topic['witness'])}</code></pre>"
            put(output / "source" / rel, data)
            # Bundle adjacent checked-in public assets, if this example has any.
            for asset in sorted((example.parent / "public").rglob("*")):
                if asset.is_file():
                    put(output / "source" / asset.relative_to(source), asset.read_bytes())
            evidence.append(dict(topic=ident, source=rel.as_posix(), sha256=digest, result="checked with both compilers"))
            if limitation:
                evidence[-1]["runtime_limitation"] = limitation
            print(f"{version['id']} {rel}: {results[0].stdout.strip()}", flush=True)
        else:
            body += ("<p>This example is not available in this documented revision: "
                     "its source file is absent. Switch to another version to see whether it has a verified example.</p>")
            evidence.append(dict(topic=ident, source=rel.as_posix(), result="source absent"))
        terms = escape(" ".join((topic["title"], topic["category"], topic["tags"])).lower(), quote=True)
        index.append(f'<li data-doc-search="{terms}"><a href="{ident}.html">{title}</a> '
                     f'<span class="badge">{escape(topic["category"])}</span></li>')
        put(output / f"{ident}.html", page(topic["title"], version, ident, versions, body))
    for filename, identity in (("SPEC.md", "reference"), ("AGENTS.md", "guide")):
        text = (source / filename).read_text(encoding="utf-8")
        put(output / "source" / filename, text)
        body = [f'<h1>{identity.title()}</h1><p><a href="source/{filename}">Original source at this revision</a></p>']
        for i, (title, prose) in enumerate(reference_entries(text), 1):
            tag = f"section-{i}"
            paragraphs = [" ".join(lines.splitlines()) for lines in "\n".join(prose).split("\n\n") if lines.strip()]
            rendered = "".join(f"<p>{escape(paragraph.strip())}</p>" for paragraph in paragraphs)
            body.append(f'<section id="{tag}"><h2>{escape(title)}</h2>{rendered}</section>')
            keywords = escape(" ".join([title, *paragraphs, "syntax API"]).lower(), quote=True)
            index.append(f'<li data-doc-search="{keywords}"><a href="{identity}.html#{tag}">'
                         f'{escape(title)}</a> <span class="badge">{identity}</span></li>')
        put(output / f"{identity}.html", page(identity.title(), version, identity, versions, "\n".join(body)))
    body = f"""<h1>Versioned documentation</h1>
<p>{escape(version['label'])} &middot; Edition 2026</p>
<p><a href="reference.html">Syntax and API reference</a> &middot; <a href="guide.html">Guide</a></p>
<label for="doc-search">Search syntax, API, and examples</label><br>
<input type="search" id="doc-search" placeholder="Assign courier">
<p id="doc-count" role="status"></p>
<noscript><p>All entries are listed below. JavaScript filters this list.</p></noscript>
<ul>{''.join(index)}</ul>"""
    put(output / "index.html", page("Search", version, "index", versions, body, True))
    put(output / "verification.json", json.dumps(dict(id=version["id"], label=version["label"], edition="2026", compilers=names,
                                                       examples=evidence), indent=2) + "\n")


def build(destination, cache, repository, overrides):
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose a new output directory.")
    versions, topics = selected_versions(repository, overrides)
    for group in (versions, topics):
        ids = [row["id"] for row in group]
        if len(ids) != len(set(ids)) or any(not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", s) for s in ids):
            raise ValueError("Version and topic identifiers must be unique path segments.")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".plain-docs-") as temp:
        output = Path(temp) / "docs"
        for filename in ("version-docs.css", "version-docs.js"):
            put(output / filename, (SITE / filename).read_bytes())
        for version in versions:
            snapshot = checkout(repository, version, cache)
            tools, env, names = compile_tools(version, snapshot, cache)
            render_version(output, version, versions, topics, snapshot, tools, env, names)
        put(output / "index.html", '<!doctype html><meta charset="utf-8"><title>Plain documentation</title>'
            '<h1>Choose a documented version</h1><ul>' + "".join(
                f'<li><a href="{v["id"]}/index.html">{escape(v["label"])}</a></li>' for v in versions) + '</ul>')
        output.rename(destination)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("--cache", type=Path, help="Reuse verified local source snapshots and Cargo build cache.")
    snapshot_args(cli)
    options = cli.parse_args()
    try:
        if options.cache:
            build(options.output, options.cache.resolve(), options.repository.resolve(), options.snapshot)
        else:
            with tempfile.TemporaryDirectory(prefix="plain-doc-build-") as tmp:
                build(options.output, Path(tmp), options.repository.resolve(), options.snapshot)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        cli.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
