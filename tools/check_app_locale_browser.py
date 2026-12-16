"""Run from repo root with CHROMIUM and PLAIN_RUST executable paths."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright


def verify(page, url):
    page.goto(url + '/home')
    picker = page.get_by_role('combobox', name='Language')
    picker.wait_for()
    save = page.locator('button[formaction="/tap/save"]')
    for word in ('1 order', '2 orders', '5 orders', '12,345.5', 'Dec 16, 2026',
                 'Help with orders', '2026-02-30', 'Save'):
        page.get_by_text(word, exact=True).wait_for()
    save.focus()
    page.keyboard.press('Enter')
    page.get_by_role('heading', name='Saved 1', exact=True).wait_for()
    assert save.evaluate('e => e === document.activeElement')
    page.keyboard.press('Shift+Tab')
    assert picker.evaluate('e => e === document.activeElement')
    page.keyboard.press('ArrowDown')
    for word in ('1 \u0437\u0430\u043a\u0430\u0437',
                 '2 \u0437\u0430\u043a\u0430\u0437\u0430',
                 '5 \u0437\u0430\u043a\u0430\u0437\u043e\u0432',
                 '12 345,5', '16 \u0434\u0435\u043a. 2026 \u0433.',
                 'Help with orders', '2026-02-30',
                 '\u0421\u043e\u0445\u0440\u0430\u043d\u0438\u0442\u044c'):
        page.get_by_text(word, exact=True).wait_for()
    assert picker.evaluate('e => e === document.activeElement')
    assert page.locator('html').get_attribute('lang') == 'ru'
    page.keyboard.press('Tab')
    assert save.evaluate('e => e === document.activeElement')
    page.keyboard.press('Enter')
    page.get_by_role('heading', name='Saved 2', exact=True).wait_for()
    assert save.evaluate('e => e === document.activeElement')
    page.get_by_text('5 \u0437\u0430\u043a\u0430\u0437\u043e\u0432', exact=True).wait_for()
    page.reload()
    assert picker.input_value() == 'ru'


def verify_unavailable(browser, url):
    page = browser.new_page()
    page.route("**/locale-orders.json", lambda route: route.fulfill(status=404))
    with page.expect_response("**/locale-orders.json"):
        page.goto(url + '/home')
    page.get_by_text('Save order', exact=True).wait_for()
    assert page.get_by_role('combobox', name='Language').count() == 0
    page.get_by_role('button', name='Save order').click()
    page.get_by_role('heading', name='Saved 1', exact=True).wait_for()
    page.close()

    page = browser.new_page(java_script_enabled=False)
    page.goto(url + '/home')
    page.get_by_role('button', name='Save order').click()
    page.get_by_role('heading', name='Saved 1', exact=True).wait_for()
    page.close()


def run(browser, command, folder, mode):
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
            url = f'http://127.0.0.1:{port}'
            for width in (375, 1440):
                page = browser.new_page(viewport={'width': width, 'height': 850})
                verify(page, url)
                page.close()
                print(command, mode, width, 'passed')
            verify_unavailable(browser, url)
            print(command, mode, 'missing catalog and no-JavaScript fallback passed')
        finally:
            proc.terminate()



if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        folder = Path(tmp)
        src = Path('examples/apps/localized-orders.eng').resolve()
        (folder / 'public').mkdir()
        for filename in ('locale-orders.css', 'locale-orders.json'):
            shutil.copy(src.parent / 'public' / filename, folder / 'public' / filename)
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or shutil.which('chromium'))
        python = [sys.executable, str(Path('engc.py').resolve())]
        run(browser, python + ['run', str(src)], folder, 'interpreter')
        for driver in (python, [os.environ['PLAIN_RUST']]):
            binary = folder / ('tokens-' + Path(driver[0]).name)
            subprocess.run(driver + ['build', str(src), '-o', str(binary)], check=True)
            run(browser, [str(binary)], folder, 'native')
        browser.close()
