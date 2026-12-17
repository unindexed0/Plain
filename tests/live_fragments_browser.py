"""Run with a loopback app executable or python engc.py run examples/apps/live-fragments.eng."""
import os
import socket
import subprocess
import sys
import time

from playwright.sync_api import expect, sync_playwright

MT = "application/vnd.plain.fragments+json"


with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
process = subprocess.Popen(sys.argv[1:], env=dict(os.environ, PORT=str(port), PLAIN_WEB_EXIT_AFTER="150"))
url = f"http://127.0.0.1:{port}"
try:
    deadline = time.monotonic() + 15
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.1):
                break
        except OSError:
            if time.monotonic() > deadline or process.poll() is not None:
                raise RuntimeError("Plain app did not start")
            time.sleep(.05)
    with sync_playwright() as w:
        browser = w.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        for width in (390, 1440):
            left = browser.new_context(viewport={"width": width, "height": 780})
            right = browser.new_context()
            observer, editor = left.new_page(), right.new_page()
            observer.set_default_timeout(9000)
            errors = []
            observer.on("pageerror", lambda e: errors.append(str(e)))
            sse = lambda r: r.url.endswith("/events") and "text/event-stream" in r.headers.get("content-type", "")
            with observer.expect_response(sse):
                initial = observer.goto(url, wait_until="domcontentloaded")
            editor.goto(url, wait_until="domcontentloaded")
            assert left.cookies()[0]["value"] != right.cookies()[0]["value"]
            full_size = len(initial.body())
            route = observer.url
            status = observer.locator('[data-plain-fragment="order-status"] b')
            old = status.inner_text()
            expected = "Shipped" if old == "Packed" else "Packed"
            station = observer.locator('[data-plain-fragment="packing-station"] b')
            manifest = observer.locator("template[data-plain-manifest]").get_attribute("data-plain-manifest")
            unchanged = observer.request.get(route, headers={"X-Plain-Fragments": manifest})
            assert unchanged.headers["content-type"] == MT and unchanged.json()["changes"] == []
            malformed = observer.request.get(route, headers={"X-Plain-Fragments": "ordinary malformed manifest"})
            assert malformed.status == 200 and "text/html" in malformed.headers["content-type"]
            wrong_id = observer.request.get(route, headers={"X-Plain-Fragments": manifest.replace("packing-station", "unknown")})
            assert wrong_id.status == 200 and "text/html" in wrong_id.headers["content-type"]
            search = observer.locator("input[type=search]")
            search.fill("Order")
            search.focus()
            search.evaluate("n => { n.setSelectionRange(1, 4, 'backward'); window.scrollTo(0, 780); }")
            observer.wait_for_function("window.scrollY >= 740")
            before = observer.evaluate("window.scrollY")
            observer.evaluate("window.keptStation = document.querySelector('[data-plain-fragment=packing-station] b');"
                              "window.keptSearch = document.querySelector('input[type=search]')")
            responses = []
            observer.on("response", lambda r: responses.append(r) if r.url == route else None)
            with observer.expect_response(lambda r: r.url == route and r.headers.get("content-type") == MT) as partial:
                editor.get_by_role("button", name="Advance order").click()
            payload = partial.value.json()
            assert [x["id"] for x in payload["changes"]] == ["order-status"], payload
            assert expected in payload["changes"][0]["html"] and "North" not in partial.value.text()
            assert len(partial.value.body()) < full_size / 20
            observer.wait_for_function("(expected) => document.querySelector('[data-plain-fragment=order-status] b').textContent === expected",
                                       arg=expected)
            assert len(responses) == 1, [(r.url, r.headers.get("content-type")) for r in responses]
            assert search.evaluate("n => n===window.keptSearch && n===document.activeElement && n.value==='Order' && "
                                   "n.selectionStart===1 && n.selectionEnd===4 && n.selectionDirection==='backward'")
            assert station.evaluate("n => n === window.keptStation")
            assert observer.evaluate("window.scrollY") == before
            old_title = observer.locator("h1").inner_text()
            expected_title = "Dispatch board" if old_title == "Orders" else "Orders"
            with observer.expect_response(lambda r: r.url == route and "text/html" in r.headers.get("content-type", "") and
                                                     "x-plain-fragments" in r.request.headers):
                editor.get_by_role("button", name="Rename board").click()
            assert search.evaluate("n => n===document.activeElement")
            assert observer.locator("h1").inner_text() == old_title
            observer.keyboard.press("Tab")
            observer.wait_for_function("(expected) => document.querySelector('h1').textContent === expected",
                                       arg=expected_title)
            # Focus may change after the full refresh starts but before it returns.
            held = []

            def delay_full_refresh(request_route):
                if not held and "x-plain-fragments" not in request_route.request.headers:
                    held.append(request_route)
                else:
                    request_route.continue_()

            observer.route(route, delay_full_refresh)
            with observer.expect_request(lambda r: r.url == route and "x-plain-fragments" not in r.headers):
                editor.get_by_role("button", name="Rename board").click()
            deadline = time.monotonic() + 2
            while not held and time.monotonic() < deadline:
                observer.wait_for_timeout(20)
            assert len(held) == 1
            search.fill("Order2")
            search.focus()
            expect(search).to_be_focused()
            with observer.expect_response(lambda r: r.url == route and "x-plain-fragments" not in r.request.headers):
                held[0].continue_()
            expect(observer.locator("body")).not_to_have_attribute("aria-busy", "true")
            expect(search).to_be_focused()
            expect(search).to_have_value("Order2")
            expect(observer.locator("h1")).to_have_text(expected_title)
            observer.keyboard.press("Tab")
            expect(observer.locator("h1")).to_have_text(old_title)
            assert not errors, errors
            print(f"PASS delayed refresh at {width}px: search retained; update applied after focus left")
            print(f"PASS {width}px: SSE fetched one changed fragment, {len(partial.value.body())}/{full_size} bytes; "
                  f"search focus and backward selection retained, scroll {before}px unchanged; structural fallback after Tab")
            left.close()
            right.close()
finally:
    process.terminate()
    process.wait(timeout=5)
