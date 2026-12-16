"""Run from the repository root with Playwright and Chromium installed."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

from playwright.sync_api import sync_playwright


def verify(page, url):
    page.goto(url + '/home')
    query = page.locator('[name=f-query]')
    query.fill('Art')
    for width, limit, beside in [(1200, None, True), (1200, 535, False),
                                 (1200, 536, True), (390, None, False)]:
        page.set_viewport_size({'width': width, 'height': 800})
        grid = page.locator('.cols')
        grid.evaluate('(el, size) => el.style.maxWidth = size', f'{limit}px' if limit else '')
        filters = grid.locator('.row').bounding_box()
        table = grid.locator('.table').bounding_box()
        print(width, limit, filters, table, flush=True)
        axis, extent = ('x', 'width') if beside else ('y', 'height')
        assert abs(table[axis] - filters[axis] - filters[extent] - 16) < 1
        assert grid.evaluate('e => e.scrollWidth <= e.clientWidth')
        assert query.evaluate('e => e === document.activeElement')
        order = ["[formaction='/tap/apply']", ".table .search", "th button", "[href='/course/Dance']"]
        for selector in order:
            page.keyboard.press('Tab')
            assert page.locator(selector + ':focus').count(), selector
        for _ in order:
            page.keyboard.press('Shift+Tab')
        assert query.evaluate('e => e === document.activeElement')
    for width in (390, 1200):
        page.set_viewport_size({'width': width, 'height': 800})
        for density in ('', 'compact', 'spacious'):
            page.locator('body').evaluate("(e, d) => { e.classList.remove('compact', 'spacious'); if(d) e.classList.add(d); }", density)
            grid.evaluate("e => e.style.setProperty('--plain-gap', '27px')")
            assert grid.evaluate('e => getComputedStyle(e).gap') == '27px', (width, density)
            assert grid.locator('.row').evaluate('e => getComputedStyle(e).gap') != '27px'
        grid.evaluate("e => e.style.removeProperty('--plain-gap')")
        page.locator('body').evaluate("e => e.classList.remove('compact', 'spacious')")
        assert query.evaluate('e => e === document.activeElement')
    page.set_viewport_size({'width': 390, 'height': 800})
    page.keyboard.press('Tab')
    print(page.evaluate("document.activeElement.outerHTML"),flush=True)
    page.keyboard.press('Enter')
    page.locator("[href='/course/Dance']").wait_for(state='detached', timeout=3000)
    assert page.locator("[formaction='/tap/apply']:focus").count()
    page.keyboard.press('Tab')
    print(page.evaluate("document.activeElement.outerHTML"),flush=True)
    page.keyboard.press('Tab')
    print(page.evaluate("document.activeElement.outerHTML"),flush=True)
    assert page.locator("[href='/course/Art']:focus").count()


if __name__ == '__main__':
    folder = Path('examples/apps/courses').resolve()
    with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or shutil.which('chromium'))
        for compiler in ([sys.executable, 'engc.py'], [os.getenv('RUST_PLAIN', 'compiler-rs/target/release/plain')]):
            print("python compiler" if compiler[0] == sys.executable else "rust compiler", flush=True)
            source = str(folder / 'courses.eng')
            exe = str(Path(work) / 'courses')
            subprocess.run([*compiler, 'build', source, '-o', exe], check=True)
            commands = [[exe]]
            if compiler[0] == sys.executable:
                commands.insert(0, [sys.executable, str(Path('engc.py').resolve()), 'run', source])
            for command in commands:
                print("native" if len(command) == 1 else "interpreter", flush=True)
                server = subprocess.Popen(command, cwd=folder, env=dict(os.environ, PORT='0'),
                                          stderr=subprocess.PIPE, text=True)
                try:
                    port = server.stderr.readline().strip().rsplit(':', 1)[-1]
                    page = browser.new_page()
                    verify(page, 'http://127.0.0.1:' + port)
                    page.close()
                finally:
                    server.kill()
                    server.wait()
        browser.close()
