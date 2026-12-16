"""Run from the root: python tests/window_browser.py ./window (or python engc.py run examples/apps/window.eng)."""
import os, subprocess, sys, time, socket
from urllib.request import urlopen
from playwright.sync_api import sync_playwright

with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
list_mode = os.getenv("RECORD_LIST") == "1"
row_selector = "ul > li" if list_mode else "tbody tr"
link_selector = "ul > li > span > a" if list_mode else "tbody a"
proc = subprocess.Popen(sys.argv[1:], env=dict(os.environ, PORT=str(port), PLAIN_WEB_EXIT_AFTER="40"))
try:
    for _ in range(100):
        try:
            with urlopen(f"http://127.0.0.1:{port}/health", timeout=.3):
                break
        except OSError:
            time.sleep(.05)
    else:
        raise AssertionError("app unavailable")
    with sync_playwright() as w:
        browser = w.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        for width in (390, 1440):
            page = browser.new_page(viewport=dict(width=width, height=800))
            page.on("pageerror", lambda error: print(error))
            page.set_default_timeout(5000)
            page.add_init_script("""
                window.peak = 0;
                new MutationObserver(() => {
                  window.peak = Math.max(window.peak, document.querySelectorAll("ROW_SELECTOR").length);
                }).observe(document, {childList:true, subtree:true});
            """.replace("ROW_SELECTOR", row_selector))
            page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
            pane = page.locator(".windowed")
            print(width, page.locator(row_selector).count(), "initial")
            pane.focus()
            rows = page.locator(row_selector)
            chosen = page.locator("li[data-selected=true] a" if list_mode else "tr[aria-selected=true] a")
            for portion in (0, .5, 1, .25):
                pane.evaluate("(p,f) => p.scrollTop = p.scrollHeight*f", portion)
                page.wait_for_timeout(120)
                print(portion, rows.count(), page.locator(link_selector).first.inner_text())
                assert rows.count() <= 21
                if portion == 1:
                    assert page.locator(link_selector).last.inner_text() == "s- 10000"
            page.locator(link_selector).nth(6).focus()
            page.keyboard.press("ArrowDown")
            key = chosen.get_attribute("href")
            assert chosen.evaluate("a => a===document.activeElement")
            pane.evaluate("p=>p.scrollTop=0")
            page.wait_for_timeout(150)
            assert not chosen.count()
            sort = page.locator(".list-heads button" if list_mode else "th button").last
            for _ in range(2):
                sort.press("Enter")
                assert chosen.get_attribute("href") == key and rows.count() <= 21
                assert sort.evaluate("a=>a===document.activeElement")
            search = page.locator(".search")
            search.fill("absent")
            assert page.locator(".none").is_visible()
            search.fill("S- 10000")
            assert page.locator(link_selector).count() == 1
            search.fill("")
            assert chosen.get_attribute("href") == key
            peak = page.evaluate("window.peak")
            print("peak including initial parse", peak)
            assert 1 <= peak <= 21
            chosen.press("Enter")
            page.wait_for_url("**"+key)
            print("PASS", width, key)
            page.go_back(wait_until="domcontentloaded")
            pane.wait_for()
            assert 1 <= page.locator(row_selector).count() <= 21
            page.close()
        page = browser.new_page(java_script_enabled=False)
        page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
        static_rows = "ul li" if list_mode else row_selector
        static_links = "ul li a" if list_mode else link_selector
        assert page.locator(static_rows).count() == 10000
        last = page.locator(static_links).last
        assert last.inner_text() == "s- 10000"
        key = last.get_attribute("href")
        last.click()
        page.wait_for_url("**"+key)
        print("PASS static fallback with JavaScript disabled")

finally:
    proc.terminate()
    proc.wait(timeout=5)
