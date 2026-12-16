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
    save = page.locator('button[formaction="/tap/save"]')
    change = page.locator('button[formaction="/tap/change-language"]')
    assert save.inner_text() == 'Save order'
    page.keyboard.press('Tab')
    assert save.evaluate('e => e === document.activeElement')
    page.keyboard.press('Enter')
    page.get_by_role('heading', name='Saved 1', exact=True).wait_for()
    assert save.evaluate('e => e === document.activeElement')
    page.keyboard.press('Tab')
    assert change.evaluate('e => e === document.activeElement')
    page.keyboard.press('Enter')
    page.get_by_role('button', name='Guardar pedido').wait_for()
    assert change.evaluate('e => e === document.activeElement')
    page.keyboard.press('Shift+Tab')
    assert save.evaluate('e => e === document.activeElement')
    page.keyboard.press('Enter')
    page.get_by_role('heading', name='Saved 2', exact=True).wait_for()
    assert save.evaluate('e => e === document.activeElement')


def run(browser, command, folder, bg):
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
            for width in (375, 1440):
                page = browser.new_page(viewport={'width': width, 'height': 850})
                verify(page, f'http://127.0.0.1:{port}')
                page.close()
                print(command, bg, width, 'passed')
        finally:
            proc.terminate()



if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        folder = Path(tmp)
        src = Path('examples/apps/stable-action.eng').resolve()
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or shutil.which('chromium'))
        python = [sys.executable, str(Path('engc.py').resolve())]
        run(browser, python + ['run', str(src)], folder, 'interpreter')
        for driver in (python, [os.environ['PLAIN_RUST']]):
            binary = folder / ('tokens-' + Path(driver[0]).name)
            subprocess.run(driver + ['build', str(src), '-o', str(binary)], check=True)
            run(browser, [str(binary)], folder, 'native')
        browser.close()
