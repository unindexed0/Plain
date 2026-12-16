"""Pause delivery of actual Dispatch HTTP responses and inspect optimistic UI."""
import argparse
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.make_optimistic_dispatch import compose

ENV = {**os.environ, "PLAIN_EXPERIMENTAL_KEYED_PICKER":"1",
       "PLAIN_EXPERIMENTAL_OPTIMISTIC_PICKER":"1", "PLAIN_NO_UPDATE_CHECK":"1",
       "PORT":"0", "PLAIN_WEB_EXIT_AFTER":"100"}
PY = [sys.executable, "-B", str(ROOT/"engc.py")]


def snapshot(folder):
    with sqlite3.connect(str(folder/"dispatch.db")) as db:
        return dict((key, (who, status)) for key, who, status in db.execute(
            "SELECT reference, courier, status FROM deliveries"))


def signup(ctx, root, name):
    page = ctx.new_page()
    page.set_default_timeout(8000)
    page.goto(root+"/sign-up")
    page.locator('input[name="f-newemail"]').fill(name+"@example.test")
    page.locator('input[name="f-newpassword"]').fill("test-only-password")
    page.get_by_role("button", name="Create account").click()
    page.get_by_role("heading", name="Dispatch board").wait_for()
    page.goto(root+"/board")
    return page


def browser_case(browser, command, folder, width):
    with subprocess.Popen(command, cwd=folder, env=ENV, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, text=True) as app:
        try:
            line = app.stderr.readline()
            port = re.search(r"http://localhost:(\d+)", line)[1]
            origin = f"http://127.0.0.1:{port}"
            url = origin+"/__plain_picker/optimistic-assign"
            ctx = browser.new_context(viewport={"width":width,"height":850}, is_mobile=width<400, has_touch=width<400)
            pending = []
            def route_request(route):
                if route.request.url == url and route.request.method == "POST":
                    # Let the real app finish the request. Only delivery of its
                    # exact status, headers and response body is held.
                    response = route.fetch(max_redirects=0)
                    pending.append((route, response))
                elif route.request.url.startswith(origin+"/"):
                    route.continue_()
                else:
                    route.abort()
            ctx.route("**/*", route_request)
            page = signup(ctx, origin, "dispatcher")
            page.get_by_role("link", name="Quick assignment").click()
            page.get_by_role("heading", name="Quick assignment", exact=True).wait_for()
            first = page.locator('[data-keyed-picker="DLV-1048"]')
            adjacent = page.locator('[data-keyed-picker="DLV-1047"]')
            order = page.locator("[data-keyed-picker]").evaluate_all("nodes => nodes.map(x => x.dataset.keyedPicker)")
            assert order.count("DLV-1048") == order.count("DLV-1047") == 1, order
            before = snapshot(folder)
            assert before["DLV-1048"] == before["DLV-1047"] == ("Unassigned","Unassigned")
            second = adjacent.get_by_role("combobox")
            second.select_option("Nina Park")
            one = first.get_by_role("combobox")
            current = first.locator("[data-picker-display]")
            save = first.get_by_role("button")

            def start(choice):
                one.select_option(choice)
                save.focus()
                save.press("Enter")
                first.get_by_text("Saving\u2026", exact=True).wait_for()
                assert current.inner_text() == choice and first.get_attribute("data-picker-pending") == ""
                assert second.input_value() == "Nina Park"
                assert save.evaluate("node => node === document.activeElement")
                save.press("Enter")  # observe that this instance admits no duplicate while pending
                for _ in range(40):
                    if pending:
                        break
                    page.wait_for_timeout(25)
                assert len(pending) == 1
                route, response = pending.pop()
                assert parse_qs(route.request.post_data) == {"key":["DLV-1048"],"value":[choice]}
                assert first.get_attribute("data-picker-pending") == ""
                return route, response

            route, response = start("Eli Novak")
            assert response.status == 200 and response.json()["confirmed"] == "Eli Novak"
            expected = {**before, "DLV-1048":("Eli Novak","Assigned")}
            assert snapshot(folder) == expected
            route.fulfill(response=response)
            first.get_by_text("Choice saved.", exact=True).wait_for()
            assert current.inner_text() == "Eli Novak" and second.input_value() == "Nina Park"
            assert save.evaluate("node => node === document.activeElement")
            route, rejection = start("Amara Ellis")
            assert rejection.status == 409 and rejection.json()["reason"] == "This delivery is already assigned."
            assert snapshot(folder) == expected
            route.fulfill(response=rejection)
            first.get_by_text("This delivery is already assigned.", exact=True).wait_for()
            assert current.inner_text() == "Eli Novak" and one.input_value() == "Eli Novak"
            assert second.input_value() == "Nina Park" and not pending
            assert save.evaluate("node => node === document.activeElement")
            assert page.locator("[data-keyed-picker]").evaluate_all("nodes => nodes.map(x => x.dataset.keyedPicker)") == order
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert ctx.request.post(url, form={"key":"DLV-1047","value":"Nina Park"}).status == 403
            observer = browser.new_context()
            observer.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
            viewer = signup(observer, origin, "observer")
            assert viewer.get_by_role("link", name="Quick assignment").count() == 0
            token = viewer.locator('input[name="_csrf"]').first.input_value()
            assert observer.request.post(url, form={"key":"DLV-1047","value":"Nina Park"},
                                         headers={"X-Plain-CSRF":token}).status == 403
            observer.close()
            assert snapshot(folder) == expected
            ctx.close()
        finally:
            app.terminate()
            app.wait(timeout=8)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rust", type=lambda p: Path(p).resolve())
    parser.add_argument("--reference-only", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="plain-optimistic-") as directory, sync_playwright() as p:
        tmp = Path(directory)
        source = tmp/"dispatch.eng"
        source.write_text(compose(), encoding="utf-8")
        modes = [("interpreter", [*PY, "run", str(source)])]
        if not args.reference_only:
            for label, cli in (("Python native", PY), ("Rust native", [str(args.rust)])):
                exe = tmp/("dispatch-"+label.replace(" ","-"))
                subprocess.run([*cli, "build", source, "-o", exe], cwd=ROOT, env=ENV, check=True, timeout=100)
                modes.append((label,[str(exe)]))
        browser = p.chromium.launch(headless=True, executable_path=os.environ.get("PLAIN_TEST_CHROMIUM","/usr/bin/chromium"))
        for i, (label, cmd) in enumerate(modes):
            for width in (360, 1250):
                work = tmp/f"{i}-{width}"
                work.mkdir()
                browser_case(browser, cmd, work, width)
                print(f"{label} {width}px: real 200+409 held, immediate optimistic value and pending, "
                      "server confirmation/rollback with reason, adjacent draft, focus, stable order and role checks", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
