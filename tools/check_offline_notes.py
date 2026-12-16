"""Browser acceptance for the explicit Plain offline-notes reference app."""
import argparse
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/apps/offline"
ACCOUNTS = ("alpha@example.invalid", "beta@example.invalid")
PASSWORD = "fixture-password-12"


def run(command, browser, width):
    with tempfile.TemporaryDirectory(prefix="plain-offline-browser-") as folder:
        shutil.copytree(EXAMPLE, folder, dirs_exist_ok=True)
        server = subprocess.Popen(command, cwd=folder, env={**os.environ, "PORT": "0", "PLAIN_WEB_EXIT_AFTER": "1000"},
                                  stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True)
        ready = queue.Queue()

        def logs():
            for line in server.stderr:
                match = re.search(r"localhost:(\d+)", line)
                if match:
                    ready.put(match[1])

        threading.Thread(target=logs, daemon=True).start()
        try:
            base = "http://127.0.0.1:" + ready.get(timeout=15)
            exercise(browser, base, width)
            data = json.loads((Path(folder) / "offline-memory.json").read_bytes())
            notes = data["globals"]["entries"]
            assert len(data["globals"]["receipts"]) == 4
            assert [(n["owner"], n["content"], n["revision"]) for n in notes] == [
                (ACCOUNTS[0], "take my newer edit", 4)]
            print(width, "offline reload, acknowledgement retry, conflict choice and account isolation passed", flush=True)
        finally:
            server.terminate()
            server.wait(timeout=10)
            server.stderr.close()


def exercise(browser, base, width):
    one = browser.new_context(viewport={"width": width, "height": 800})
    other = browser.new_context(viewport={"width": width, "height": 800})
    a = one.new_page()
    b = other.new_page()


    def account(page, email, signup):
        page.goto(base + ("/sign-up" if signup else "/sign-in"))
        page.get_by_label("Email").fill(email)
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Create account" if signup else "Sign in", exact=True).click()
        page.wait_for_url(base + "/home")

    def shell(page):
        page.goto(base + "/offline/index.html")
        expect(page.get_by_role("status")).to_have_text("All notes synced.")

    def queue_note(page, text, edit=False):
        if edit:
            page.get_by_role("button", name="Edit", exact=True).click()
            expect(page.get_by_role("textbox", name="Note")).to_be_focused()
        page.get_by_role("textbox", name="Note").fill(text)
        page.get_by_role("button", name="Queue edit" if edit else "Queue note").press("Enter")
        expect(page.get_by_role("textbox", name="Note")).to_be_focused()

    account(a, ACCOUNTS[0], True)
    shell(a)
    a.wait_for_function("() => Boolean(navigator.serviceWorker.controller)")
    assert a.evaluate('''async () => {
        const cache = await caches.open("plain-offline-notes-shell-v1");
        const entries = await cache.keys();
        if (entries.length !== 3) return false;
        for (const request of entries) {
            if (!new URL(request.url).pathname.startsWith("/offline/")) return false;
            const response = await cache.match(request);
            if (response.headers.has("X-Plain-CSRF")) return false;
        }
        return !sessionStorage.getItem("plain:offline-notes:v1").includes("@example.invalid");
    }''')
    one.set_offline(True)
    queue_note(a, "made offline")
    expect(a.get_by_text("Pending: made offline", exact=True)).to_be_visible()
    a.reload()
    expect(a.get_by_text("Pending: made offline", exact=True)).to_be_visible()

    seen = []
    def drop_ack(route):
        data = route.request.post_data_json
        if data["action"] == "create" and not seen:
            result = route.fetch()
            assert result.status == 200
            seen.append(data["operation"])
            route.abort()
        else:
            route.continue_()

    a.route("**/api/offline-notes", drop_ack)
    one.set_offline(False)
    expect(a.get_by_role("status")).to_have_text("Not synced. Changes remain queued.")
    assert len(seen) == 1
    expect(a.get_by_text("Pending: made offline", exact=True)).to_be_visible()
    a.reload()
    expect(a.get_by_role("status")).to_have_text("All notes synced.")
    expect(a.get_by_text("made offline", exact=True)).to_have_count(1)
    a.unroute("**/api/offline-notes", drop_ack)

    account(b, ACCOUNTS[0], False)
    shell(b)
    one.set_offline(True)
    queue_note(a, "older device edit", True)
    queue_note(b, "other device first", True)
    expect(b.get_by_text("other device first", exact=True)).to_be_visible()
    one.set_offline(False)
    expect(a.get_by_role("heading", name="Conflicting changes")).to_be_visible()
    expect(a.get_by_text("Server: other device first", exact=True)).to_be_visible()
    a.get_by_role("button", name="Keep server version").click()
    expect(a.get_by_role("status")).to_have_text("All notes synced.")
    expect(a.get_by_text("other device first", exact=True)).to_be_visible()

    one.set_offline(True)
    queue_note(a, "take my newer edit", True)
    queue_note(b, "other device second", True)
    expect(b.get_by_text("other device second", exact=True)).to_be_visible()
    one.set_offline(False)
    expect(a.get_by_role("heading", name="Conflicting changes")).to_be_visible()
    a.get_by_role("button", name="Use my edit").press("Enter")
    expect(a.get_by_role("status")).to_have_text("All notes synced.")
    expect(a.get_by_text("take my newer edit", exact=True)).to_be_visible()

    # Hold the final edit at the client, then switch accounts in another tab.
    a.route("**/api/offline-notes", lambda route: route.abort()
            if route.request.post_data_json["action"] == "edit" else route.continue_())
    queue_note(a, "never for beta", True)
    expect(a.get_by_text("Pending: never for beta", exact=True)).to_be_visible()
    same_profile = one.new_page()
    same_profile.goto(base + "/sign-in")
    same_profile.get_by_role("button", name="Sign out").click()
    expect(a.get_by_text("Pending: never for beta", exact=True)).to_have_count(0)
    account(same_profile, ACCOUNTS[1], True)
    shell(same_profile)
    expect(same_profile.locator("#records li")).to_have_count(0)
    shell(a)
    expect(a.locator("#records li")).to_have_count(0)
    assert a.evaluate('''async owner => {
        const home = await fetch("/home", {cache: "no-store"});
        const csrf = home.headers.get("X-Plain-CSRF");
        const response = await fetch("/api/offline-notes", {method:"POST",
            headers:{"Content-Type":"application/json","X-Plain-CSRF":csrf},
            body:JSON.stringify({action:"create",scope:owner,operation:"a".repeat(32),
                                 key:"b".repeat(32),base:0,content:"stale account request"})});
        return response.status === 403 && !(await response.text()).includes("take my newer edit");
    }''', ACCOUNTS[0])
    one.close()
    other.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--chrome", required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--native")
    group.add_argument("--reference", action="store_true")
    args = p.parse_args()
    import sys
    cmd = [str(Path(args.native).resolve())] if args.native else [sys.executable, str(ROOT / "engc.py"), "run", "notes.eng"]
    with sync_playwright() as w:
        browser = w.chromium.launch(executable_path=args.chrome, args=["--disable-background-networking"])
        for width in (375, 1280):
            run(cmd, browser, width)
