"""Exercise authored Dispatch routes through compiled native apps, on loopback."""
import os, socket, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.request import urlopen
from playwright.sync_api import expect, sync_playwright

STOPS={"DLV-1048":"Fable Pharmacy","DLV-1047":"Lark & Loom","DLV-1046":"Juniper Coffee"}

def verify(browser, base, width, script):
    context=browser.new_context(viewport={"width":width,"height":800},java_script_enabled=script,reduced_motion="reduce")
    foreign=[]
    def guard(route):
        if route.request.url.startswith(base+"/"):
            route.continue_()
        else:
            foreign.append(route.request.url)
            route.abort()
    context.route("**/*",guard)
    try:
        page=context.new_page()
        page.goto(base)
        expect(page.get_by_role("heading",name="Dispatch route")).to_be_visible()
        if script:
            expect(page.locator("[data-route-visual]")).to_be_visible()
            points=[tuple(map(float, xy.split(","))) for xy in
                    page.locator("[data-route-visual] polyline").get_attribute("points").split()]
            assert len(points)==3
            for got,wanted in zip(points,[(14,14),(50,86),(86,38)]):
                assert all(abs(x-y)<1e-6 for x,y in zip(got,wanted)),points
            assert page.locator(".route-marker").all_text_contents()==list(STOPS)
            pixels=page.locator(".route-marker").evaluate_all(
                "(nodes)=>nodes.map(n=>[n.getBoundingClientRect().x,n.getBoundingClientRect().y])")
            assert len(set(map(tuple,pixels)))==3,pixels
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        else:
            expect(page.locator("[data-route-visual]")).to_be_hidden()
            expect(page.locator(".route-marker")).to_have_count(0)
        for ref,customer in STOPS.items():
            scope=page.locator("[data-route-visual]" if script else "[data-route-map] ol")
            anchor=scope.get_by_role("link",name=ref,exact=True)
            assert anchor.get_attribute("href")==f"/delivery/{ref}"
            anchor.focus()
            assert anchor.evaluate("n=>document.activeElement===n")
            anchor.press("Enter")
            heading=page.get_by_role("heading",name=customer)
            expect(heading).to_be_visible()
            assert page.url.endswith(f"/delivery/{ref}")
            if script:
                expect(heading).to_be_focused()
            page.get_by_role("link",name="Back to Dispatch route").press("Enter")
            expect(page.get_by_role("heading",name="Dispatch route")).to_be_visible()
        page.get_by_role("link",name="Invalid coordinate example").press("Enter")
        expect(page.get_by_role("heading",name="Invalid route")).to_be_visible()
        expect(page.locator("[data-route-visual]")).to_be_hidden()
        expect(page.locator("[data-route-map] strong")).to_contain_text("Latitude must be -90 to 90")
        if script: expect(page.locator("[data-route-note]")).to_contain_text("Invalid route coordinates for DLV-1048")
        expect(page.locator("[data-route-map] ol a")).to_have_attribute("href","/delivery/DLV-1048")
        assert not foreign,foreign
    finally:
        context.close()

def run(executable,browser):
    with socket.socket() as s:
        s.bind(("127.0.0.1",0)); port=s.getsockname()[1]
    base=f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as d:
        p=subprocess.Popen([str(Path(executable).resolve())],cwd=d,
                            env={**os.environ,"PORT":str(port),"PLAIN_WEB_EXIT_AFTER":"400"},
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    with urlopen(base+"/health",timeout=.3): break
                except OSError: time.sleep(.05)
            else: raise AssertionError("native app unavailable")
            for width in [390,1250]:
                for script in [True,False]:
                    verify(browser,base,width,script)
                    print(executable,width,"SVG" if script else "no JS fallback",
                          "route, exact order links, keyboard and invalid coordinate passed",flush=True)
        finally:
            p.terminate(); p.wait(timeout=10)

with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=str(Path(sys.argv[1]).resolve()),
                              args=["--no-sandbox","--disable-dev-shm-usage","--disable-background-networking"])
    try:
        for exe in sys.argv[2:]: run(exe,browser)
    finally: browser.close()
