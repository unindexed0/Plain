"""From repo root: python3 tools/check_theme_browser.py (Playwright, chromium, release plain and clang)."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

SOURCE = """the app is called "Tokens".
the app uses a THEME theme with the accent color emerald.
the app uses a compact layout.
the app uses sharp corners.
the app uses a serif font.
the app uses the style "look.css".
serve the files in the folder "public".
a habit has a name and a tally (number).
when someone opens the app
  add a new habit with name "Read" and tally 6 to their habits.
that's all.
on the "Home" screen
  show a heading "Today".
  show a card with "Read" and "Six".
  show a stat "Days" with 6.
  show a progress ring of 6 out of 8 with the label "Days".
  in a section "Details" that opens and closes
    show a heading "History".
  that's all.
  show a table of their habits with the columns name and tally.
  show a bar chart of the tally of h by the name of h for every h in their habits.
that's all.
"""
PARTS = '.card,.stat,.ring,.fold,.table .scroll,.chart'
CUSTOM = 'h1 { font-size: 31px }'
OVERRIDE = ':root { --shadow-1: 0 3px 7px red; }'
STD_SHADOW = 'rgba(0, 0, 0, 0.06) 0px 1px 2px 0px'
RED_SHADOW = 'rgb(255, 0, 0) 0px 3px 7px 0px'


def verify(page, url, bg, initial_shadow):
    page.goto(url + '/home')
    assert page.locator('body').evaluate('b => getComputedStyle(b).backgroundColor') == bg
    assert page.locator('h1').first.evaluate('h => getComputedStyle(h).fontSize') == '31px'
    parts = page.locator(PARTS)
    assert parts.count() == 6
    assert parts.evaluate_all('els => els.every(e => getComputedStyle(e).borderRadius === "8px")')
    assert page.locator('.card').evaluate('e => getComputedStyle(e).paddingLeft') == '14px'
    assert 'Georgia' in page.locator('body').evaluate('e => getComputedStyle(e).fontFamily')
    assert parts.evaluate_all('els => els.map(e => getComputedStyle(e).boxShadow)') == [initial_shadow] * 6
    summary = page.locator('summary')
    page.keyboard.press('Tab')
    assert summary.evaluate('e => e === document.activeElement')
    page.keyboard.press('Enter')
    assert page.locator('.fold[open]').count() == 1
    for shadow, expected in [('0 3px 7px red', RED_SHADOW), ('none', 'none'), ('', initial_shadow)]:
        page.evaluate("v => document.documentElement.style.setProperty('--shadow-1',v)", shadow)
        actual = parts.evaluate_all('els => els.map(e => getComputedStyle(e).boxShadow)')
        assert actual == [expected] * 6, actual
        assert summary.evaluate('e => e === document.activeElement')


def run(browser, command, folder, bg, label):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, PORT=str(port), PLAIN_WEB_EXIT_AFTER='100')
    with subprocess.Popen(command, cwd=folder, env=env) as proc:
        try:
            for _ in range(200):
                if proc.poll() is not None:
                    raise RuntimeError(command)
                try:
                    with socket.create_connection(('127.0.0.1', port), .1):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                raise RuntimeError('App did not start before the deadline')
            for css, initial_shadow in ((CUSTOM, STD_SHADOW), (CUSTOM + '\n' + OVERRIDE, RED_SHADOW)):
                (folder / 'public/look.css').write_text(css)
                for width in (375, 1440):
                    page = browser.new_page(viewport={'width': width, 'height': 850})
                    verify(page, f'http://127.0.0.1:{port}', bg, initial_shadow)
                    page.close()
                    print(label, bg, width, 'stylesheet override' if css != CUSTOM else 'default token', 'passed', flush=True)
        finally:
            proc.terminate()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        folder = Path(tmp)
        (folder / 'public').mkdir()
        (folder / 'public/look.css').write_text('h1 { font-size: 31px }')
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or shutil.which('chromium'))
        for theme, bg in [('light', 'rgb(245, 246, 248)'), ('dark', 'rgb(11, 11, 13)')]:
            src = folder / 'tokens.eng'
            src.write_text(SOURCE.replace('THEME', theme))
            python = [sys.executable, str(Path('engc.py').resolve())]
            run(browser, python + ['run', str(src)], folder, bg, 'interpreter')
            for label, driver in (('python-native', python), ('rust-native', [os.getenv('RUST_PLAIN', 'compiler-rs/target/release/plain')])):
                binary = folder / ('tokens-' + Path(driver[0]).name)
                subprocess.run(driver + ['build', str(src), '-o', str(binary)], check=True)
                run(browser, [str(binary)], folder, bg, label)
        browser.close()
