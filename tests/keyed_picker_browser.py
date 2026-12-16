"""Real Chromium acceptance for two visible, locally stateful courier pickers."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def check(browser, command, label, width, priority):
    keys, values, event = ((("TKT-1048", "TKT-2056"), ("Normal", "Urgent", "Follow  up"), "prioritize") if priority
                           else (("DLV-1048", "DLV-2056"), ("Unassigned", "Eli", "Sam"), "assign"))
    default, first, second = values
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "PORT":"0", "PLAIN_WEB_EXIT_AFTER":"40",
               "PLAIN_NO_UPDATE_CHECK":"1", "PLAIN_EXPERIMENTAL_KEYED_PICKER":"1"}
        with subprocess.Popen(command, env=env, cwd=folder, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, text=True) as app:
            try:
                line = app.stderr.readline()
                port = re.search(r"http://localhost:(\d+)", line)[1]
                origin = f"http://127.0.0.1:{port}"
                context = browser.new_context(viewport={"width": width, "height": 780},
                                              is_mobile=width < 400, has_touch=width < 400)
                context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                page = context.new_page()
                page.goto(origin+"/")
                one, two = [page.locator(f'[data-keyed-picker="{key}"]') for key in keys]
                a, b = one.locator("select"), two.locator("select")
                a.focus()
                a.press("ArrowDown")
                assert a.input_value() == first and b.input_value() == default
                b.select_option(second)
                assert a.input_value() == first and b.input_value() == second
                save = one.get_by_role("button")
                save.focus()
                save.press("Enter")
                one.get_by_text("Choice saved.").wait_for()
                assert save.evaluate("node => node === document.activeElement")
                page.locator("body").evaluate("node => { node.tabIndex = -1; node.focus(); }")
                page.wait_for_timeout(150)  # let a pending live refresh try before asserting the dirty draft
                assert b.input_value() == second and not two.locator("output").inner_text()
                page.reload()
                assert a.input_value() == first and b.input_value() == default
                b.select_option(second)
                two.get_by_role("button").click()
                two.get_by_text("Choice saved.").wait_for()
                page.reload()
                assert a.input_value() == first and b.input_value() == second
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                endpoint = origin+"/__plain_picker/"+event
                form = {"key":keys[0],"value":second}
                assert context.request.post(endpoint, form=form).status == 403
                token = page.locator('input[name="_csrf"]').first.input_value()
                assert context.request.post(endpoint, form={**form,"key":"unknown"},
                                            headers={"X-Plain-CSRF":token}).status == 404
                assert context.request.post(endpoint, form={**form,"value":"phantom"},
                                            headers={"X-Plain-CSRF":token}).status == 400
                page.reload()
                assert a.input_value() == first and b.input_value() == second
                print(f"{label} at {width}px: independent drafts, exact keyed records stored, keyboard focus, invalid event denied", flush=True)
                context.close()
            finally:
                app.terminate()
                app.wait(timeout=7)


if __name__ == "__main__":
    priority = "--priority" in sys.argv
    names = [x for x in sys.argv[1:] if x != "--priority"]
    source = "keyed-priorities.eng" if priority else "keyed-couriers.eng"
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("PLAIN_TEST_CHROMIUM", "/usr/bin/chromium"), headless=True)
        commands = [("reference",[sys.executable,str(ROOT/"engc.py"),"run",str(ROOT/"examples/web"/source)])]
        commands.extend((Path(exe).name,[str(Path(exe).resolve())]) for exe in names)
        for name, command in commands:
            for width in (360, 1250):
                check(browser, command, name, width, priority)
        browser.close()
