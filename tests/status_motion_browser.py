"""Real compiled app and Chromium; pass Chromium and one or more app executables."""
import os, shutil, socket, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.request import urlopen
from playwright.sync_api import sync_playwright, expect

def run(executable, browser, reduced, size, stock=False):
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        port=s.getsockname()[1]
    base=f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as tmp:
        public=Path(tmp)/"public"
        public.mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1]/"examples/status-motion/public/motion.css", public/"motion.css")
        proc=subprocess.Popen([str(Path(executable).resolve())],cwd=tmp,
            env={**os.environ,"PORT":str(port),"PLAIN_WEB_EXIT_AFTER":"100"},
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for i in range(100):
                try:
                    with urlopen(base+"/health",timeout=.3): break
                except OSError: time.sleep(.05)
            else: raise AssertionError("app unavailable")
            ctx=browser.new_context(viewport={"width":size,"height":800}, reduced_motion=reduced)
            ctx.route("**/*",lambda r:r.continue_() if r.request.url.startswith(base+"/") else r.abort())
            try:
                page=ctx.new_page()
                page.add_init_script("""window.effects=[]; const animate=Element.prototype.animate;
                    Element.prototype.animate=function(...args){const a=animate.apply(this,args);
                    effects.push([this,a]); return a}""")
                page.goto(base)
                btn=page.get_by_role("button",name="Ship first order")
                btn.focus()
                page.evaluate("""() => { const rows=document.querySelectorAll('tbody tr');
                    window.old=[document.querySelector('main'),rows[0],rows[1],rows[0].querySelector('.badge'),
                    rows[1].querySelector('.badge'),document.activeElement];
                    window.before=old[4].outerHTML;
                    window.colors=[getComputedStyle(old[3],"::before").backgroundColor,
                    getComputedStyle(old[4],"::before").backgroundColor]; }""")
                btn.press("Enter")
                expect(page.locator("tbody tr").nth(0).locator(".badge")).to_have_text("Shipped")
                if stock:
                    assert page.evaluate("!old[0].isConnected && effects.length===0")
                    print(executable,"stock main replacement observed",flush=True)
                    return
                assert page.evaluate("""() => {const rows=document.querySelectorAll('tbody tr');
                    return old[0]===document.querySelector('main')&&old[1]===rows[0]&&old[2]===rows[1]&&
                    old[3]===rows[0].querySelector('.badge')&&old[4]===rows[1].querySelector('.badge')&&
                    old[4].outerHTML===before&&old[5]===document.activeElement;}""")
                page.wait_for_function("""() => getComputedStyle(old[3],'::before').backgroundColor!==colors[0] &&
                    getComputedStyle(old[4],'::before').backgroundColor===colors[1]""")
                state=page.evaluate("effects.map(([node,a]) => [node===old[3],a.effect.getTiming().duration])")
                assert state==([[True,160]] if reduced=="no-preference" else []),state
                if reduced=="reduce": assert page.evaluate("old[3].getAnimations({subtree:true}).length===0")
                flag=page.get_by_role("button",name="Flag order",exact=True)
                flag.focus()
                page.evaluate("window.flagFocus=document.activeElement")
                flag.press("Enter")
                added=page.locator('main .badge[data-v="Flagged"]')
                expect(added).to_have_count(1)
                assert page.evaluate("""() => old[0].isConnected && old[4].isConnected &&
                    document.activeElement===flagFocus""")
                entered=page.evaluate("""() => effects.slice(%d).map(([target, effect]) =>
                    [target.matches('main .badge[data-v=Flagged]'), effect.effect.getTiming().duration])""" % len(state))
                assert entered==([[True,160]] if reduced=="no-preference" else []),entered
                clear=page.get_by_role("button",name="Clear flag",exact=True)
                clear.focus()
                page.evaluate("window.clearFocus=document.activeElement")
                clear.press("Enter")
                expect(added).to_have_count(0)
                assert page.evaluate("""() => old[0].isConnected && old[4].isConnected &&
                    document.activeElement===clearFocus""")
                exited=page.evaluate("""() => effects.slice(%d).map(([target, effect]) =>
                    [target.hasAttribute('data-badge-exit'),target.hasAttribute('inert'),
                    target.getAttribute('aria-hidden'),effect.effect.getTiming().duration])""" % (len(state)+len(entered)))
                assert exited==([[True,True,"true",160]] if reduced=="no-preference" else []),exited
                expect(page.locator("[data-badge-exit]")).to_have_count(0)
                page.get_by_role("button",name="Add order").click()
                expect(page.get_by_text("C-3",exact=True)).to_be_visible()
                assert page.evaluate("old[0]!==document.querySelector('main')")
                print(executable,reduced,size,"badge value/insertion/removal, identity/focus/motion and fallback passed",flush=True)
            finally: ctx.close()
        finally:
            proc.terminate(); proc.wait(timeout=10)

with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=str(Path(sys.argv[1]).resolve()),
                              args=["--no-sandbox","--disable-dev-shm-usage","--disable-background-networking"])
    try:
        for exe in sys.argv[2:]:
            if exe.startswith("--stock="):
                run(exe.split("=",1)[1],browser,"no-preference",1250,True)
            else:
                for mode in ("no-preference","reduce"):
                    for size in (1250,390):
                        run(exe,browser,mode,size)
    finally: browser.close()
