"""Run from repo root with CHROMIUM and PLAIN_RUST executable paths."""
from pathlib import Path
import re
import json
import os
import shutil
import subprocess
import sys
import tempfile

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "examples/apps/reorder/board.eng"
ROUTE = "**/__plain_move/board"


def verify(context, url):
    page = context.new_page()
    page.goto(url + "/home")
    moves = []
    page.on("request", lambda req: moves.append(req.post_data) if "/__plain_move/" in req.url else None)
    status = page.locator(".reorder-status")
    queue = page.locator('[data-reorder-lane="queue"] .card strong')
    done = page.locator('[data-reorder-lane="done"] .card strong')

    def expect_lists(wanted_queue, wanted_done):
        assert queue.all_text_contents() == wanted_queue
        assert done.all_text_contents() == wanted_done

    def handle(key):
        return page.get_by_role("button", name="Move " + key, exact=True)

    def idle(key, announcement):
        expect(status).to_have_text(announcement, timeout=5000)
        assert handle(key).evaluate("el => el === document.activeElement")

    handle("Alpha").wait_for()
    expect_lists(["Alpha", "Bravo", "Charlie"], ["Delta"])
    page.keyboard.press("Tab")
    assert page.locator("summary").first.evaluate("el => el === document.activeElement")
    page.keyboard.press("Tab")
    assert handle("Alpha").evaluate("el => el === document.activeElement")
    page.keyboard.press("Tab")
    assert handle("Bravo").evaluate("el => el === document.activeElement")
    page.keyboard.press("Space")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Escape")
    idle("Bravo", "Move canceled.")
    expect_lists(["Alpha", "Bravo", "Charlie"], ["Delta"])
    assert not moves

    page.keyboard.press("Enter")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Enter")
    idle("Bravo", "Card moved to queue, position 1.")
    expect_lists(["Bravo", "Alpha", "Charlie"], ["Delta"])
    assert "source=queue&source_position=2&target=queue&target_position=1&revision=1" in moves[-1]

    grab = handle("Alpha").bounding_box()
    hit = page.locator('[data-reorder-lane="done"] .card').first.bounding_box()
    page.mouse.move(grab["x"] + 5, grab["y"] + 5)
    page.mouse.down()
    page.mouse.move(hit["x"] + 10, hit["y"] + 4, steps=4)
    page.mouse.up()
    idle("Alpha", "Card moved to done, position 1.")
    expect_lists(["Bravo", "Charlie"], ["Alpha", "Delta"])
    assert "source=queue&source_position=2&target=done&target_position=1&revision=2" in moves[-1]

    grab = handle("Charlie").bounding_box()
    hit = page.locator('[data-reorder-lane="done"] .card').last.bounding_box()
    cdp = context.new_cdp_session(page)
    for method, coords in (
        ("touchStart", [{"x": grab["x"] + 5, "y": grab["y"] + 5}]),
        ("touchMove", [{"x": hit["x"] + 10, "y": hit["y"] + hit["height"] - 2}]),
        ("touchEnd", []),
    ):
        cdp.send("Input.dispatchTouchEvent", {"type": method, "touchPoints": coords})
    idle("Charlie", "Card moved to done, position 3.")
    expect_lists(["Bravo"], ["Alpha", "Delta", "Charlie"])
    assert "source=queue&source_position=2&target=done&target_position=3&revision=3" in moves[-1]

    handle("Bravo").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    idle("Bravo", "Card moved to done, position 2.")
    expect_lists([], ["Alpha", "Bravo", "Delta", "Charlie"])
    assert "source=queue&source_position=1&target=done&target_position=2&revision=4" in moves[-1]

    # Missing token and stale positions have no effect, even if sent directly.
    token = page.locator('main input[name="_csrf"]').input_value()
    target = url + "/__plain_move/board"
    stale = dict(source="done", target="queue", source_position=1, target_position=1, revision=1, key="Alpha")
    assert page.request.post(target, form=stale).status == 403
    assert page.request.post(target, form=stale, headers={"X-Plain-CSRF": token}).status == 409
    assert page.request.post(target, form=dict(stale, revision=5, target_position=2),
                             headers={"X-Plain-CSRF": token}).status == 400
    page.reload()
    handle("Bravo").wait_for()
    expect_lists([], ["Alpha", "Bravo", "Delta", "Charlie"])
    assert page.get_by_text(re.compile(r"Bravo\s*:\s*queue 1 -> done 2")).count() == 1

    handle("Alpha").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("Enter")
    idle("Alpha", "Card moved to queue, position 1.")
    expect_lists(["Alpha"], ["Bravo", "Delta", "Charlie"])
    assert "source=done&source_position=1&target=queue&target_position=1&revision=5" in moves[-1]
    return page


def run(browser, command, folder, width):
    env = dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="100")
    context = browser.new_context(viewport={"width": width, "height": 1000}, has_touch=True)
    with subprocess.Popen(command, cwd=folder, env=env, stderr=subprocess.PIPE, text=True) as process:
        try:
            line = process.stderr.readline()
            port = int(line.strip().rsplit(":", 1)[1])
            url = f"http://127.0.0.1:{port}"
            # A synthetic 19-digit cookie, not an authored Plain number, exercises the
            # native local-restore boundary deterministically on this isolated board.
            context.add_cookies([{"name": "plain_id", "value": "4000000000000000099",
                                  "url": url, "httpOnly": True}])
            page = verify(context, url)
            disk = json.loads((folder / "board.json").read_text())
            ident = next(cookie["value"] for cookie in context.cookies() if cookie["name"] == "plain_id")
            saved = disk["users"][ident]
            assert saved["version"] == 6 and saved["queue"] == ["Alpha"]
            assert saved["finishedcards"] == ["Bravo", "Delta", "Charlie"]
        finally:
            process.terminate()
    with subprocess.Popen(command, cwd=folder, env=dict(env, PORT=str(port)),
                          stderr=subprocess.PIPE, text=True) as process:
        try:
            assert str(port) in process.stderr.readline()
            page.reload()
            page.get_by_role("button", name="Move Alpha", exact=True).wait_for(timeout=5000)
            original = page.locator('[data-reorder-lane="queue"] .card strong').all_text_contents()
            assert original == ["Alpha"], original
            assert page.locator('[data-reorder-lane="done"] .card strong').all_text_contents() == [
                "Bravo", "Delta", "Charlie"]
        finally:
            context.close()
            process.terminate()
    print(f"{command[0]} at {width}px: keyboard, Escape, mouse, touch, protected POST, focus and persisted restart passed",
          flush=True)


if __name__ == "__main__":
    py = [sys.executable, str(ROOT / "engc.py")]
    rust = [os.environ["PLAIN_RUST"]]
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM") or shutil.which("chromium"))
        commands = [py + ["run", str(SRC)]]
        if not os.getenv("PLAIN_INTERPRETER_ONLY"):
            for name, driver in [("py", py), ("rs", rust)]:
                binary = root / name
                subprocess.run(driver + ["build", str(SRC), "-o", str(binary)], check=True)
                commands.append([str(binary)])
        for i, command in enumerate(commands):
            for width in (375, 1440):
                folder = root / f"{i}-{width}"
                folder.mkdir()
                shutil.copytree(SRC.parent / "public", folder / "public")
                run(browser, command, folder, width)
        browser.close()
