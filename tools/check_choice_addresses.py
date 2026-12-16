"""Run the compiled inline addresses example in real Chromium; CHROME is executable."""
import os
import re
import subprocess
import sys
from playwright.sync_api import sync_playwright

server = subprocess.Popen([sys.argv[1]], env={**os.environ, 'PORT':'0', 'PLAIN_WEB_EXIT_AFTER':'500'},
                          stderr=subprocess.PIPE)
try:
    base = 'http://127.0.0.1:' + re.search(r'localhost:(\d+)', server.stderr.readline().decode())[1]
    with sync_playwright() as w:
        browser = w.chromium.launch(executable_path=os.environ['CHROME'])
        for width in (375, 1280):
            page = browser.new_page(viewport={'width': width, 'height': 800})
            page.set_default_timeout(10000)
            page.goto(base)
            page.get_by_role('button', name='Add address').click()
            first = page.locator('[name="rAddress%201|f-edit-address-street"]')
            first.wait_for()
            page.get_by_role('button', name='Add address').click()
            second = page.locator('[name="rAddress%202|f-edit-address-street"]')
            second.wait_for()
            assert page.locator('main form').count() == 1
            city1 = page.locator('[name="rAddress%201|f-edit-address-city"]')
            city2 = page.locator('[name="rAddress%202|f-edit-address-city"]')
            confirm2 = page.locator('[name="rAddress%202|f-edit-address-confirmation"]')
            confirm1 = page.locator('[name="rAddress%201|f-edit-address-confirmation"]')
            choice1 = page.locator('[name="rAddress%201|f-edit-address-category"]')
            assert confirm1.is_hidden() and confirm1.is_disabled()
            choice1.select_option('office')
            assert confirm1.is_visible() and confirm1.is_enabled()
            first.fill('Ignored mismatched row')
            city1.fill('Harbor')
            confirm1.fill('Lumen')
            assert page.evaluate('''async () => {
                const data = new URLSearchParams(new FormData(document.querySelector('main form')));
                const r = await fetch('/tap/save/rAddress%201', {method:'POST', body:data});
                const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
                return doc.querySelector('[aria-invalid=true]')?.name === 'rAddress%201|f-edit-address-confirmation';
            }''')
            choice1.select_option('home')
            assert confirm1.is_hidden() and confirm1.is_disabled()
            first.fill('Pine')
            city1.fill('Harbor')
            page.locator('button[formaction="/tap/save/rAddress%201"]').click()
            page.locator('body:not([aria-busy])').wait_for()
            page.reload()
            assert first.input_value() == 'Pine'
            second.fill('Oak')
            city2.fill('Lumen')
            confirm2.fill('Harbor')
            assert confirm2.get_attribute('aria-invalid') == 'true'
            page.locator('button[formaction="/tap/save/rAddress%202"]').press('Enter')
            page.locator('[name="rAddress%202|f-edit-address-confirmation"][aria-invalid=true]:focus').wait_for()
            assert page.evaluate('''async () => {
                const form = document.querySelector('main form');
                const data = new URLSearchParams(new FormData(form));
                const r = await fetch('/tap/save/rAddress%202', {method:'POST', body:data});
                const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
                return doc.querySelector('[aria-invalid=true]')?.name === 'rAddress%202|f-edit-address-confirmation';
            }''')
            page.reload()
            assert second.input_value() == 'Oak' and first.input_value() == 'Pine'
            page.locator('button[formaction="/tap/remove/rAddress%202"]').click()
            second.wait_for(state='detached')
            assert first.input_value() == 'Pine' and city1.input_value() == 'Harbor'
            print(width, 'live choice passed', flush=True)
            page.close()
        page = browser.new_page(java_script_enabled=False)
        page.goto(base)
        page.get_by_role('button', name='Add address').click()
        choice = page.locator('[name="rAddress%201|f-edit-address-category"]')
        show = page.get_by_role('button', name='Show fields')
        confirm = page.locator('[name="rAddress%201|f-edit-address-confirmation"]')
        assert confirm.is_hidden()
        choice.select_option('office')
        assert confirm.is_hidden()
        show.press("Enter")
        assert confirm.is_visible() and choice.input_value() == 'office'
        choice.select_option('home')
        show.press("Enter")
        assert confirm.is_hidden() and choice.input_value() == 'home'
        print('no-JS staged visibility passed', flush=True)
finally:
    server.terminate()
    server.wait()
