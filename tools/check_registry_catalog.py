"""Verify the generated static catalog in Chromium and Plain against loopback."""
import argparse
from functools import partial
from hashlib import sha256
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from urllib.parse import urljoin

from playwright.sync_api import expect, sync_playwright

from registry_catalog import build, ROOT, REGISTRY


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, _format, *args):
        pass


def browser_check(driver, origin, width, query):
    with driver.new_context(viewport={"width": width, "height": 780}, locale="en") as ctx:
        ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(origin + "/")
        search = page.get_by_role("searchbox", name="Search packages")
        search.fill("unmatched")
        expect(page.get_by_role("status")).to_have_text("No packages match.")
        search.fill(query)
        expect(page.get_by_role("status")).to_have_text("1 package")
        expect(search).to_be_focused()
        expect(page.locator("section[data-package]:visible")).to_have_count(1)
        page.get_by_role("link", name="stats", exact=True).click()
        expect(page.get_by_role("heading", name="stats 1.1.0")).to_be_visible()
        snippets = {}
        for version in ("1.1.0", "1.0.0"):
            if version == "1.0.0":
                page.get_by_role("link", name=version, exact=True).click()
            expect(page.get_by_role("heading", name="stats " + version)).to_be_visible()
            expect(page.get_by_text("MIT OR Apache-2.0", exact=False)).to_be_visible()
            for label, filename in (("MIT text", "LICENSE-MIT"), ("Apache 2.0 text", "LICENSE-APACHE")):
                href = page.get_by_role("link", name=label).get_attribute("href")
                target = urljoin(page.url, href)
                assert target.startswith(origin + "/")
                assert ctx.request.get(target).body() == (ROOT / filename).read_bytes()
            shown = page.locator("#example").text_content()
            assert shown == f'use the package "stats" version "{version}".\n\nsay the median of (3, 1 and 2).\n'
            download = ctx.request.get(page.url.replace("index.html", "example.eng"))
            assert download.ok and download.body() == shown.encode()
            snippets[version] = shown
        assert not errors, errors
        print(f"Chromium {width}px {query!r}: search finds only stats; both versions, licenses and snippets verified", flush=True)
        return snippets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--chromium", required=True)
    parser.add_argument("--rust", type=Path, default=ROOT / "compiler-rs/target/release/plain")
    opt = parser.parse_args()
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        source = (REGISTRY / "index.json").read_bytes()
        public = work / "public"
        build(public)
        build(work / "repeat")
        assert (public / "index.json").read_bytes() == source
        snapshot = lambda p: {str(f.relative_to(p)): f.read_bytes() for f in p.rglob("*") if f.is_file()}
        assert snapshot(public) == snapshot(work / "repeat")
        try:
            build(public)
        except ValueError:
            pass
        else:
            raise AssertionError("Expected an existing output to be refused.")
        assert snapshot(public) == snapshot(work / "repeat")
        try:
            build(work / "bad", "http://localhost:8000")
        except ValueError:
            pass
        else:
            raise AssertionError("Expected an unsupported test origin to be refused.")
        site = work / "test-catalog"
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=site)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            try:
                build(site, origin)
                assert (REGISTRY / "index.json").read_bytes() == source
                normal, local = snapshot(public), snapshot(site)
                assert normal.keys() == local.keys()
                assert all(v == local[k] for k, v in normal.items() if k != "index.json")
                with sync_playwright() as p, p.chromium.launch(executable_path=opt.chromium) as browser:
                    snippets = browser_check(browser, origin, 1200, "median")
                    assert snippets == browser_check(browser, origin, 390, "MEDIAN")
                index = json.loads((site / "index.json").read_text(encoding="utf-8"))
                assert all(v["url"].startswith(origin + "/packages/") for info in index["packages"].values()
                           for v in info["versions"].values())
                env = dict(os.environ, PLAIN_REGISTRY=origin + "/index.json", LC_ALL="C", TZ="UTC",
                           NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
                for name, info in sorted(index["packages"].items()):
                    for version, metadata in sorted(info["versions"].items()):
                        artifact = site / "packages" / name / version / "example.eng"
                        if name == "stats":
                            assert artifact.read_text(encoding="utf-8") == snippets[version]
                        locks = []
                        for command in ([sys.executable, str(ROOT / "engc.py")], [str(opt.rust.resolve())]):
                            folder = Path(tempfile.mkdtemp(dir=work))
                            example = folder / artifact.name
                            example.write_bytes(artifact.read_bytes())
                            for action in ("get", "check"):
                                subprocess.run([*command, action, example.name], check=True, cwd=folder, env=env)
                            lock = (folder / "plain.lock").read_bytes()
                            locks.append(lock)
                            locked = json.loads(lock)
                            assert locked["names"][name]["version"] == version
                            assert locked["packages"] == {metadata["url"]: metadata["sha256"]}
                            relative = metadata["url"].split("://", 1)[1].replace(":", "_")
                            assert sha256((folder / "plain-packages" / relative).read_bytes()).hexdigest() == metadata["sha256"]
                            if name == "stats":
                                output = subprocess.check_output([*command, "run", example.name], cwd=folder, env=env)
                                assert output == b"2.0\n", output
                        assert locks[0] == locks[1]
                        print(f"{name} {version}: Python and Rust get/check succeeded, byte-identical plain.lock "
                              f"SHA-256 {sha256(locks[0]).hexdigest()}", flush=True)
            finally:
                server.shutdown()
                thread.join(timeout=5)


if __name__ == "__main__":
    main()
