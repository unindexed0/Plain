"""Prove source hot reload, log-in continuity, and last-good failure in Chromium."""
import argparse
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/dev_reload"


def log_contains(path, match, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if match in path.read_text(encoding="utf-8"):
            return
        time.sleep(.1)
    raise AssertionError(path.read_text(encoding="utf-8"))


def atomic_edit(path, text):
    draft = path.with_suffix(".new")
    draft.write_text(text, encoding="utf-8")
    os.replace(draft, path)


def verify(browser, origin, project, logfile):
    with browser.new_context(timezone_id="UTC") as context:
        page = context.new_page()
        routes = []
        page.on("framenavigated", lambda frame: routes.append(frame.url) if frame is page.main_frame else None)
        page.goto(origin + "/sign-up")
        page.locator("[name=f-newemail]").fill("local-fixture@example.invalid")
        page.locator("[name=f-newpassword]").fill("fictional-local-pass")
        page.get_by_role("button", name="Create account").click()
        expect(page.get_by_role("heading", name="Original board")).to_be_visible(timeout=12000)
        expect(page.locator("main")).to_contain_text("Signed in as local-fixture@example.invalid")
        initial_cookie = next(c["value"] for c in context.cookies() if c["name"] == "plain_id")
        initial_token = page.locator("input[name=_csrf]").input_value()

        def add(value):
            page.locator("[name=f-draft]").fill(value)
            page.get_by_role("button", name="Add", exact=True).click()
            expect(page.get_by_text(value, exact=True)).to_be_visible(timeout=12000)

        add("Note before edit")
        generation = context.request.get(origin + "/__plain_dev/generation").text()
        assert generation == "1"
        before = len(routes)
        imported = project / "headline.eng"
        original = imported.read_text(encoding="utf-8")
        atomic_edit(imported, 'use export headline.\nto find headline of a text, give back (1 plus .\n')
        log_contains(logfile, "Reload rejected:")
        assert context.request.get(origin + "/__plain_dev/generation").text() == generation
        assert "Original board" in context.request.get(origin + "/notes").text()
        assert len(routes) == before
        add("Note while source invalid")

        atomic_edit(imported, original.replace("Original board", "Imported heading updated"))
        expect(page.get_by_role("heading", name="Imported heading updated")).to_be_visible(timeout=45000)
        assert context.request.get(origin + "/__plain_dev/generation").text() != generation
        assert len(routes) > before and routes[-1].endswith("/notes")
        expect(page.locator("main")).to_contain_text("Signed in as local-fixture@example.invalid")
        for value in ("Note before edit", "Note while source invalid"):
            expect(page.get_by_text(value, exact=True)).to_be_visible()
        assert next(c["value"] for c in context.cookies() if c["name"] == "plain_id") == initial_cookie
        assert page.locator("input[name=_csrf]").input_value() == initial_token

        source = project / "board.eng"
        fresh = source.read_text(encoding="utf-8")
        generation = context.request.get(origin + "/__plain_dev/generation").text()
        blocked = fresh.replace('reply "Ready.".', 'reply with status 503.\n  reply "Not ready.".')
        atomic_edit(source, blocked)
        log_contains(logfile, "Candidate readiness returned HTTP 503.", timeout=45)
        assert context.request.get(origin + "/__plain_dev/generation").text() == generation
        assert "Imported heading updated" in context.request.get(origin + "/notes").text()
        add("Note while readiness rejected")

        updated = fresh.replace('show a heading (headline of "board").', 'show a heading "Entry heading updated".')
        atomic_edit(source, updated.replace('reply "Ready.".', 'wait 2 seconds.\n  reply "Ready.".' ))
        log_contains(logfile, "Probing development generation 5.", timeout=45)
        assert context.request.get(origin + "/__plain_dev/generation").text() == generation
        add("Note during candidate startup")
        log_contains(logfile, "Development state moved during candidate readiness; retrying handoff.", timeout=45)
        expect(page.get_by_role("heading", name="Entry heading updated")).to_be_visible(timeout=45000)
        assert next(c["value"] for c in context.cookies() if c["name"] == "plain_id") == initial_cookie
        expect(page.locator("main")).to_contain_text("Signed in as local-fixture@example.invalid")
        for value in ("Note before edit", "Note while source invalid", "Note while readiness rejected", "Note during candidate startup"):
            expect(page.get_by_text(value, exact=True)).to_be_visible()
        assert not (project / "sessions.json").exists() and not (project / "notes.db").exists()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--chromium", required=True)
    p.add_argument("--rust", type=Path, default=ROOT / "compiler-rs/target/release/plain")
    p.add_argument("--mode", choices=("interpreter", "python-native", "rust-native"), action="append")
    opt = p.parse_args()
    env = dict(os.environ, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    with sync_playwright() as playwright, playwright.chromium.launch(executable_path=opt.chromium) as browser:
        for mode in opt.mode or ("interpreter", "python-native", "rust-native"):
            with tempfile.TemporaryDirectory() as temp:
                project = Path(temp) / "worktree"
                shutil.copytree(EXAMPLE, project)
                logfile = Path(temp) / "dev.log"
                command = [sys.executable, ROOT / "tools/dev_reload.py", project / "board.eng",
                           "--mode", mode, "--rust", opt.rust.resolve()]
                with logfile.open("w", encoding="utf-8") as log, subprocess.Popen(
                        command, env=env, stdout=subprocess.PIPE, stderr=log, text=True) as server:
                    try:
                        with selectors.DefaultSelector() as selector:
                            selector.register(server.stdout, selectors.EVENT_READ)
                            if not selector.select(timeout=65):
                                raise AssertionError("Development proxy did not start.")
                            line = server.stdout.readline().strip()
                        match = re.fullmatch(r"Plain development server: (http://127\.0\.0\.1:[0-9]+)", line)
                        assert match, (line, logfile.read_text(encoding="utf-8"))
                        verify(browser, match[1], project, logfile)
                        print(f"{mode}: automatic import/root reload, same signed-in cookie and CSRF, "
                              "4 kept notes retained including a write during readiness, last-good failure", flush=True)
                    finally:
                        if server.poll() is None:
                            server.send_signal(signal.SIGINT)
                        try:
                            server.wait(timeout=12)
                        except subprocess.TimeoutExpired:
                            server.kill()
                            server.wait()
                        print(logfile.read_text(encoding="utf-8"), end="", flush=True)


if __name__ == "__main__":
    main()
