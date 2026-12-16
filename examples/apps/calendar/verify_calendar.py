"""Exercise the real calendar, browser transport and lifecycle on Loopback."""
import argparse
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import sys
import tempfile

from playwright.sync_api import expect, sync_playwright

from prepare_assets import prepare

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def verify(browser, origin, width):
    with browser.new_context(viewport={"width": width, "height": 820}, timezone_id="UTC") as ctx:
        page = ctx.new_page()
        requests, errors, script_requests = [], [], []

        def requested(req):
            if req.method == "POST":
                requests.append((req.url, req.post_data))
            if req.resource_type == "script":
                script_requests.append(req.url)

        page.on("request", requested)
        page.on("pageerror", lambda err: errors.append(str(err)))
        response = page.goto(origin + "/booking")
        assert "script-src 'self'" in response.headers["content-security-policy"]
        host = page.locator(".plain-component")
        expect(host.locator(".ui-datepicker")).to_have_count(1)
        assert page.evaluate("jQuery.ui.version") == "1.13.2"
        assert page.evaluate("jQuery.fn.jquery") == "3.6.1"
        initial = page.evaluate("""() => {
          const host = document.querySelector(".plain-component");
          return jQuery.datepicker.formatDate("yy-mm-dd", jQuery(host).datepicker("getDate"));
        }""")
        assert initial == "2030-06-15"
        page.evaluate("""() => {
          const datepicker = jQuery.fn.datepicker;
          window.componentUpdates = [];
          jQuery.fn.datepicker = function (...args) {
            if (args[0] === "setDate") componentUpdates.push(args[1]);
            return datepicker.apply(this, args);
          };
        }""")
        day = lambda n: host.locator(f'a[data-date="{n}"]')

        # An unavailable day is not interactive, and the actual inline calendar fits its viewport.
        expect(day(18)).to_have_count(0)
        assert host.locator(".ui-datepicker").bounding_box()["width"] <= width
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/book-date")) as saved:
            day(16).focus()
            page.keyboard.press("Enter")
        assert saved.value.status == 200
        expect(page.locator("[data-picker-event] output")).to_have_text("Choice saved.")
        assert page.evaluate("componentUpdates") == ["2030-06-16"]
        expect(day(16)).to_be_focused()
        page.evaluate("""() => {
          const node = document.querySelector(".plain-component");
          window.oldCalendar = [node, jQuery(node).datepicker("option", "onSelect")];
        }""")

        page.get_by_role("link", name="Summary").click()
        expect(page.get_by_role("heading", name="Booking summary")).to_be_focused()
        expect(page.locator("main")).to_contain_text("2030-06-16")
        expect(page.locator(".stat b")).to_have_text("1")
        assert page.evaluate("""() => {
          const [old] = oldCalendar;
          return !old.isConnected && !jQuery.data(old, "datepicker") && old.childElementCount === 0;
        }""")
        page.get_by_role("link", name="Booking").click()
        expect(page.get_by_role("heading", name="Choose a date")).to_be_focused()
        expect(host.locator(".ui-datepicker")).to_have_count(1)
        assert page.evaluate("""() => {
          const node = document.querySelector(".plain-component");
          return node !== oldCalendar[0] &&
            jQuery.datepicker.formatDate("yy-mm-dd", jQuery(node).datepicker("getDate")) === "2030-06-16";
        }""")
        page.evaluate("oldCalendar[1]('2030-06-15')")
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/book-date")) as saved:
            day(17).click()
        assert saved.value.status == 200
        expect(page.locator("[data-picker-event] output")).to_have_text("Choice saved.")
        page.get_by_role("link", name="Summary").click()
        expect(page.locator("main")).to_contain_text("2030-06-17")
        expect(page.locator(".stat b")).to_have_text("2")
        assert page.evaluate("componentUpdates") == ["2030-06-16", "2030-06-17"]
        assert requests == [(origin + "/__plain_picker/book-date", "key=booking&value=2030-06-16"),
                            (origin + "/__plain_picker/book-date", "key=booking&value=2030-06-17")], requests
        assert script_requests == [origin + "/components/calendar.js"], script_requests
        assert not errors, errors
        print(f"{width}px: genuine datepicker, keyboard focus, stale callback refused, "
              "remount used current props, 2 picks/2 POSTs, 1 local script load", flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--installed", type=Path, default=Path("/usr/share/javascript"))
    p.add_argument("--chromium", required=True)
    p.add_argument("--rust", type=Path, default=ROOT / "compiler-rs/target/release/plain")
    opt = p.parse_args()
    env = dict(os.environ, PORT="0", PLAIN_EXPERIMENTAL_KEYED_PICKER="1", NO_PROXY="127.0.0.1,localhost",
               no_proxy="127.0.0.1,localhost")
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as playwright:
        work = Path(temp)
        shutil.copytree(HERE / "public", work / "public")
        prepare(opt.installed, work / "public")
        program = HERE / "calendar.eng"
        python = [sys.executable, str(ROOT / "engc.py")]
        rust = [str(opt.rust.resolve())]
        for declarations in (
            'the app uses the component script "calendar.css".\n',
            'the app uses the component script "one.js".\nthe app uses the component script "two.js".\n',
        ):
            invalid = work / "invalid.eng"
            invalid.write_text(declarations + "on the \"Home\" screen\n  show \"Hello\".\nthat's all.\n",
                               encoding="ascii")
            results = [subprocess.run([*compiler, "check", invalid], env=env, cwd=work,
                                      capture_output=True, text=True) for compiler in (python, rust)]
            assert all(r.returncode == 1 for r in results)
            assert results[0].stderr == results[1].stderr
            assert "Choose one local component script filename" in results[0].stderr
        print("Invalid filename and duplicate declaration rejected by both compilers.", flush=True)
        commands = {"interpreter": [*python, "run", program]}
        for mode, compiler in [("python-native", python), ("rust-native", rust)]:
            exe = work / mode
            subprocess.run([*compiler, "build", program, "-o", exe], env=env, cwd=work, check=True)
            commands[mode] = [exe]
        for mode, command in commands.items():
            with subprocess.Popen(command, cwd=work, env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, text=True) as server:
                try:
                    with selectors.DefaultSelector() as selector:
                        selector.register(server.stderr, selectors.EVENT_READ)
                        if not selector.select(timeout=10):
                            raise RuntimeError(f"{mode} did not start.")
                        port = server.stderr.readline().strip().rsplit(":", 1)[-1]
                        assert port.isdigit(), port
                    with playwright.chromium.launch(executable_path=opt.chromium) as browser:
                        for width in (1200, 390):
                            print(mode, end=" ", flush=True)
                            verify(browser, f"http://127.0.0.1:{port}", width)
                finally:
                    server.terminate()
                    server.wait(timeout=10)


if __name__ == "__main__":
    main()
