"""Check version selection and actual source downloads in the existing site."""
import argparse
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import selectors
import sqlite3
import subprocess
import tempfile
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

import playground
import version_docs

ROOT = Path(__file__).resolve().parents[1]


def verify(browser, origin, docs):
    with browser.new_context(viewport={"width": 1100, "height": 760}) as ctx:
        ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(origin)
        page.get_by_role("link", name="Versioned docs").click()
        expect(page.get_by_role("heading", name="Versioned documentation")).to_be_visible()
        search = page.get_by_role("searchbox", name="Search syntax, API, and examples")
        search.fill("nothing in this catalog")
        expect(page.get_by_role("status")).to_have_text("No matches.")
        search.fill("Assign courier")
        expect(search).to_be_focused()
        page.get_by_role("link", name="Assign courier", exact=True).click()

        releases = ("development", "v0.5")
        for version in releases:
            if version == "v0.5":
                page.get_by_role("link", name="v0.5 release", exact=True).click()
            assert urlsplit(page.url).path == f"/docs/{version}/assign-courier.html"
            expect(page.get_by_role("heading", name="Assign courier")).to_be_visible()
            expect(page.get_by_text("Checked by the Python and Rust compilers", exact=False)).to_be_visible()
            response = ctx.request.get(origin + f"/docs/{version}/verification.json")
            assert response.ok
            report = response.json()
            assert report["id"] == version and report["edition"] == "2026"
            example = next(e for e in report["examples"] if e["topic"] == "assign-courier")
            limitation = page.locator("#runtime-limitation")
            if version == "v0.5":
                expect(limitation).to_be_visible()
                expect(limitation).to_contain_text("A live refresh can reset the selected courier")
                expect(limitation).to_contain_text(example["runtime_limitation"])
            else:
                expect(limitation).to_have_count(0)
                assert "runtime_limitation" not in example
            assert example["result"] == "checked with both compilers"
            expect(page.get_by_text("plain run examples/apps/dispatch.eng", exact=True)).to_be_visible()
            relative = page.locator("#example-source").get_attribute("href")
            assert relative == "source/examples/apps/dispatch.eng"
            response = ctx.request.get(origin + f"/docs/{version}/{relative}")
            assert response.ok
            body = response.body()
            assert body == (docs / version / relative).read_bytes()
            assert sha256(body).hexdigest() == example["sha256"]
            assert b'when someone taps "Assign courier"' in body
            page.locator("#example-source").click()
            expect(page.locator("body")).to_contain_text('when someone taps "Assign courier"')
            page.go_back()
            expect(page.get_by_role("heading", name="Assign courier")).to_be_visible()
            print(f"Chromium {version}: found and opened checked Dispatch source, SHA-256 {example['sha256']}",
                  flush=True)

        page.get_by_role("link", name="Documentation search").click()
        page.get_by_role("searchbox").fill("app json api")
        page.get_by_role("link", name="App JSON API", exact=True).click()
        expect(page.get_by_role("heading", name="App JSON API")).to_be_visible()
        page.get_by_role("link", name="Documentation search").click()
        page.get_by_role("searchbox").fill("functions and commands")
        page.get_by_role("link", name="Functions and commands", exact=True).click()
        expect(page.get_by_role("heading", name="Functions and commands")).to_be_visible()
        page.get_by_role("link", name="Documentation search").click()
        page.get_by_role("searchbox").fill("reorder cards")
        page.get_by_role("link", name="Reorder cards between lists", exact=True).click()
        expect(page.get_by_text("This example is not available", exact=False)).to_be_visible()
        expect(page.locator("#example-source")).to_have_count(0)
        page.get_by_role("link", name="Development snapshot", exact=True).click()
        assert urlsplit(page.url).path == "/docs/development/reorder-cards.html"
        expect(page.locator("#example-source")).to_be_visible()
        assert not errors, errors
        print("Chromium: syntax/API search; old-version unavailability and corresponding newer page verified", flush=True)


def dispatch(browser, docs, build_cache, work, revisions):
    """Exercise the published example from each exact checked revision."""
    for version in ("development", "v0.5"):
        version_dir = docs / version
        report = json.loads((version_dir / "verification.json").read_text(encoding="utf-8"))
        compiler = build_cache / revisions[version] / "target/release/plain"
        source = version_dir / "source/examples/apps/dispatch.eng"
        assert sha256(source.read_bytes()).hexdigest() == report["examples"][0]["sha256"]
        folder = work / ("dispatch-" + version)
        folder.mkdir()
        executable = folder / "dispatch"
        env = dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="64", PLAIN_LOG_LEVEL="off",
                   NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        subprocess.run([compiler.resolve(), "--edition", "2026", "build", source.resolve(), "-o", executable],
                       cwd=folder, env=env, check=True, timeout=60)
        with subprocess.Popen([executable], cwd=folder, env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, text=True) as process:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stderr, selectors.EVENT_READ)
                    if not selector.select(timeout=10):
                        raise AssertionError("Dispatch did not start.")
                    banner = process.stderr.readline().strip()
                assert banner.startswith("The site is running at http://localhost:"), banner
                port = banner.rsplit(":", 1)[1]
                origin = "http://127.0.0.1:" + port
                with browser.new_context(timezone_id="UTC") as ctx:
                    ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
                    page = ctx.new_page()
                    page.goto(origin + "/sign-up")
                    page.locator("[name=f-newemail]").fill("doc-fixture@example.invalid")
                    page.locator("[name=f-newpassword]").fill("fictional-local-password")
                    page.get_by_role("button", name="Create account").click()
                    expect(page.get_by_role("heading", name="Dispatch board")).to_be_visible(timeout=12000)
                    page.get_by_role("link", name="DLV-1048", exact=True).click()
                    page.locator("select[name=f-central]").select_option(label="Eli Novak")
                    page.get_by_role("button", name="Assign courier", exact=True).click()
                    expect(page.get_by_role("button", name="Start delivery")).to_be_visible(timeout=12000)
                with sqlite3.connect(folder / "dispatch.db") as con:
                    output = con.execute("SELECT status, courier FROM deliveries WHERE reference = ?", ("DLV-1048",)).fetchone()
                assert output == ("Assigned", "Eli Novak"), output
                print(f"Chromium {version}: exact downloadable example persisted a real Assign courier action", flush=True)
            finally:
                process.terminate()
                process.wait(timeout=10)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("docs", type=Path)
    args.add_argument("--chromium", required=True)
    args.add_argument("--build-cache", type=Path, help="Also run the exact Dispatch examples with the cached compilers.")
    version_docs.snapshot_args(args)
    opts = args.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        site = Path(temp) / "site"
        shutil.copytree(ROOT / "site", site, ignore=shutil.ignore_patterns("docs", ".gitignore"))
        shutil.copytree(opts.docs, site / "docs")
        playground.SITE = str(site)
        with ThreadingHTTPServer(("127.0.0.1", 0), playground.Handler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with sync_playwright() as playwright, playwright.chromium.launch(executable_path=opts.chromium) as browser:
                    verify(browser, f"http://127.0.0.1:{server.server_port}", opts.docs)
                    if opts.build_cache:
                        versions, _ = version_docs.selected_versions(opts.repository.resolve(), opts.snapshot)
                        dispatch(browser, opts.docs, opts.build_cache, Path(temp),
                                 {version["id"]: version["revision"] for version in versions})
            finally:
                server.shutdown()
                worker.join(timeout=5)


if __name__ == "__main__":
    main()
