"""Authored workspace isolation against the real public runtime entrypoints."""
import json
import os
import re
import secrets
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode

from test_owned_records import PY, ROOT, Visitor, free_port

RUST = os.getenv("PLAIN_OWNED_TEST_RUST")
NATIVE = os.getenv("PLAIN_OWNED_NATIVE", "1") != "0"
FORM = "application/x-www-form-urlencoded"
NORTH = "PLAIN_WORKSPACE_TOKEN_ALEX_NORTH"
SOUTH = "PLAIN_WORKSPACE_TOKEN_ALEX_SOUTH"
SAM = "PLAIN_WORKSPACE_TOKEN_SAM"
APP = ROOT / "examples/workspaces/dispatch.eng"


class Browser(Visitor):
    def request(self, method, path, body=None, kind=None, token=None, extra=None):
        import http.client
        from contextlib import closing
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)) as client:
            headers = {"Cookie": self.cookie, **(extra or {})}
            if kind:
                headers["Content-Type"] = kind
            if token is not None:
                headers["X-Plain-CSRF"] = token
            client.request(method, path, body, headers)
            res = client.getresponse()
            if res.getheader("Set-Cookie"):
                self.cookie = res.getheader("Set-Cookie").split(";",1)[0]
            if res.getheader("X-Plain-CSRF"):
                self.csrf = res.getheader("X-Plain-CSRF")
            return res.status, {k.lower():v for k,v in res.getheaders()}, res.read().decode()

    def signin(self, email):
        self.get("/sign-in")
        body = urlencode({"_csrf":self.csrf, "_back":"/sign-in", "f-login":email, "f-password":"fixture-1234"})
        return self.request("POST", "/tap/sign-in", body, FORM)

    def select(self, name, proof, *, token=None, extra=None):
        return self.request("POST", "/workspace",
                            urlencode({"_csrf": self.csrf if token is None else token, "value":name, "proof":proof}),
                            FORM, extra=extra)

    def patch_epoch(self, path, value, epoch):
        return self.request("PATCH", path, json.dumps(value), "application/json", self.csrf,
                            {"X-Plain-Workspace":epoch})

    def events(self, epoch, last=None):
        return self.request("GET","/workspace/events/"+epoch, extra={} if last is None else {"Last-Event-ID":last})


@unittest.skipUnless(not NATIVE or RUST,"requires configured Rust release compiler")
class Workspaces(unittest.TestCase):
    def exercise(self, port, keys):
        alex, second, sam, guest, impostor, outsider = [Browser(port) for _ in range(6)]
        impostor.signup("alex@example.com")  # stock accounts accept an unverified claimed email
        self.assertEqual(impostor.get("/workspace")[0],200)
        self.assertEqual(json.loads(impostor.get("/workspace")[2])["workspaces"],[])
        self.assertEqual(impostor.select("north","guess")[0],403)
        self.assertEqual(impostor.get("/api/orders/A1")[0],403)
        self.assertEqual(impostor.get("/owned/orders/A1")[0],403)
        self.assertEqual(impostor.events("0"*32)[0],403)
        outsider.signup("not-granted@example.com")
        self.assertEqual(outsider.select("north",keys[NORTH])[0],403)
        self.assertEqual(guest.get("/workspace")[0],403)
        self.assertEqual(guest.get("/api/orders")[0],403)
        for visitor in (alex, second):
            self.assertEqual(visitor.signin("alex@example.com")[0],303)
        sam.signup("sam@example.com")
        north_path, form_path = "/api/orders/A1","/owned/orders/A1"
        self.assertEqual(alex.select("north",keys[NORTH],token="wrong")[0],403)
        self.assertEqual(alex.select("north",keys[SOUTH])[0],403)
        self.assertEqual(alex.select("south",keys[NORTH])[0],403)
        self.assertEqual(sam.select("north",keys[NORTH])[0],403)

        status, _, body = alex.select("north",keys[NORTH])
        self.assertEqual(status,200,body)
        north = json.loads(body)["epoch"]
        self.assertEqual(json.loads(body)["role"],"courier")
        second_epoch=json.loads(second.select("north",keys[NORTH])[2])["epoch"]
        samo=json.loads(sam.select("south",keys[SAM])[2])["epoch"]
        self.assertEqual(json.loads(alex.get(north_path)[2])["status"],"north-ready")
        self.assertEqual([r["code"] for r in json.loads(alex.get("/api/orders")[2])],["A1"])
        self.assertEqual([r["code"] for r in json.loads(sam.get("/api/orders")[2])],["S2"])
        self.assertEqual(sam.get(north_path)[0],404)
        self.assertEqual(sam.patch_epoch(north_path,{"status":"forged"},samo)[0],404)
        self.assertEqual(alex.get("/api/orders/S2?_owned_key=A1")[0],404)
        self.assertEqual(alex.patch_epoch("/api/orders/S2?_owned_key=A1",{"status":"forged"},north)[0],404)
        page=alex.get(form_path)[2]
        self.assertIn("north-ready",page)
        self.assertNotIn("south-ready",page)
        old_form = re.search(r'name="_csrf" value="([^"]+)"', page)[1]
        self.assertNotEqual(old_form,alex.csrf)
        self.assertEqual(alex.patch_epoch(north_path,{"organization":"south"},north)[0],400)
        self.assertEqual(alex.patch_epoch(north_path,{"status":"forged"},"bad")[0],409)
        status, headers, event = alex.events(north)
        self.assertEqual(status,200)
        self.assertEqual(headers["content-type"],"text/event-stream")
        first=re.search(r"^id: (\w+)$",event,re.M)[1]
        self.assertIn("event: workspace\ndata: changed",event)
        self.assertNotIn("data:",alex.events(north,first)[2])
        self.assertEqual(alex.request("POST",form_path,urlencode({"_csrf":old_form,"value":"north-form"}),FORM)[0],303)
        event=alex.events(north,first)[2]
        self.assertIn("event: workspace",event)
        self.assertNotIn("north-form",event)  # no records are included in a notification
        self.assertEqual(alex.patch_epoch(north_path,{"status":"north-api"},north)[0],200)

        new=alex.select("south",keys[SOUTH])
        self.assertEqual(new[0],200,new)
        south=json.loads(new[2])["epoch"]
        self.assertEqual(json.loads(new[2])["role"],"reader")
        self.assertNotEqual(north,south)
        self.assertEqual(alex.events(north,first)[0],409)
        self.assertEqual(sam.events(south)[0],409)
        self.assertEqual(alex.get("/api/orders/S2")[0],404)  # same workspace, other account
        self.assertEqual(alex.patch_epoch(north_path,{"status":"forged"},south)[0],403)
        self.assertEqual(alex.request("POST",form_path,urlencode({"_csrf":old_form,"value":"forged"}),FORM)[0],403)
        page=alex.get(form_path)[2]
        self.assertIn("south-ready",page)
        self.assertNotIn("<form",page)
        self.assertNotIn("north-api",page)
        south_version=re.search(r"^id: (\w+)$",alex.events(south)[2],re.M)[1]
        self.assertEqual(second.patch_epoch(north_path,{"status":"north-after-switch"},second_epoch)[0],200)
        self.assertEqual(alex.events(north,first)[0],409)
        self.assertNotIn("data:",alex.events(south,south_version)[2])
        self.assertEqual(json.loads(alex.get(north_path)[2])["status"],"south-ready")
        self.assertEqual(json.loads(second.get(north_path)[2])["status"],"north-after-switch")
        self.assertEqual(sam.patch_epoch("/api/orders/S2",{"status":"south-owned"},samo)[0],200)
        self.assertNotIn("data:",alex.events(south,south_version)[2])  # no cross-owner signal
        back=json.loads(alex.select("north",keys[NORTH])[2])["epoch"]
        self.assertNotIn(back,(north,south))
        self.assertEqual(alex.events(north)[0],409)
        self.assertEqual(alex.events(south)[0],409)
        self.assertEqual(alex.request("POST",form_path,urlencode({"_csrf":old_form,"value":"forged"}),FORM)[0],403)
        self.assertEqual(alex.patch_epoch(north_path,{"status":"forged"},north)[0],409)
        before=alex.cookie
        self.assertEqual(alex.request("POST","/tap/sign-out",urlencode({"_csrf":alex.csrf}),FORM)[0],303)
        self.assertNotEqual(alex.cookie,before)
        self.assertEqual(alex.events(back)[0],403)
        self.assertEqual(alex.signin("alex@example.com")[0],303)
        self.assertEqual(alex.events(back)[0],403)
        schema=json.loads(alex.get("/openapi.json")[2])["paths"]
        self.assertEqual(schema["/api/orders/{id}"]["patch"]["x-plain-access"],"workspace-record-owner")
        self.assertIn("X-Plain-Workspace",[p["name"] for p in schema["/api/orders/{id}"]["patch"]["parameters"]])
        self.assertIn("text/event-stream",schema["/workspace/events/{epoch}"]["get"]["responses"]["200"]["content"])

    def browser(self, port, keys):
        executable = os.getenv("PLAIN_WORKSPACE_CHROMIUM")
        if not executable:
            return
        from playwright.sync_api import expect, sync_playwright
        origin = f"http://127.0.0.1:{port}"
        updater = Browser(port)
        self.assertEqual(updater.signin("alex@example.com")[0],303)
        source_epoch = json.loads(updater.select("north",keys[NORTH])[2])["epoch"]
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=executable,headless=True,args=[
                "--no-sandbox","--disable-dev-shm-usage","--disable-background-networking",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            try:
                ctx = browser.new_context()
                ctx.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                browser_session=Browser(port)
                self.assertEqual(browser_session.signin("alex@example.com")[0],303)
                ctx.add_cookies([{"name":"plain_id","value":browser_session.cookie.split("=",1)[1],
                                  "url":origin,"httpOnly":True,"sameSite":"Lax"}])
                page = ctx.new_page()
                page.set_default_timeout(8000)
                entered=page.goto(origin+"/workspace")
                self.assertEqual(entered.status,200,page.locator("body").inner_text())
                self.assertIn("text/html",entered.headers["content-type"],page.locator("body").inner_text())
                def switch(name,secret):
                    page.locator('[name="value"]').fill(name)
                    page.locator('[name="proof"]').fill(secret)
                    page.get_by_role("button",name="Switch").click()
                    expect(page.get_by_text(f"Active workspace: {name}.",exact=False)).to_be_visible()
                switch("north",keys[NORTH])
                page.get_by_role("link",name="A1",exact=True).click()
                expect(page.locator('[name="value"]')).to_have_value("north-after-switch")
                north_stream = page.locator("script[data-events]").get_attribute("data-events")
                with page.expect_response(lambda res:res.url==origin+north_stream and res.status==200):
                    self.assertEqual(updater.patch_epoch("/api/orders/A1",{"status":"browser-refresh"},source_epoch)[0],200)
                expect(page.locator('[name="value"]')).to_have_value("browser-refresh",timeout=6000)
                page.get_by_role("link",name="Switch workspace").click()
                switch("south",keys[SOUTH])
                page.get_by_role("link",name="A1",exact=True).click()
                expect(page.get_by_text("south-ready",exact=True)).to_be_visible()
                expect(page.get_by_role("button",name="Save")).to_have_count(0)
                self.assertEqual(ctx.request.get(origin+north_stream).status,409)
                south_stream = page.locator("script[data-events]").get_attribute("data-events")
                self.assertNotEqual(north_stream,south_stream)
                with page.expect_response(lambda res:res.url==origin+south_stream and res.status==200) as response:
                    self.assertEqual(updater.patch_epoch("/api/orders/A1",{"status":"must-not-arrive"},source_epoch)[0],200)
                self.assertNotIn("data:",response.value.text())
                expect(page.get_by_text("south-ready",exact=True)).to_be_visible()
            finally:
                browser.close()
        print("Chromium: live same-workspace refresh and no previous-workspace event after switch",flush=True)

    def test_public_entries(self):
        keys={v:secrets.token_urlsafe(32) for v in (NORTH,SOUTH,SAM)}
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            py_native=root/"python-native"
            env={**os.environ,**keys,"TMPDIR":d,"PLAIN_NO_UPDATE_CHECK":"1","PLAIN_WEB_EXIT_AFTER":"1000"}
            def run(args):
                return subprocess.run(args,cwd=root,env=env,capture_output=True,text=True,timeout=90)
            fixtures = [("interpreter",[*PY,"run",APP])]
            if NATIVE:
                build=run([*PY,"build",APP,"-o",py_native])
                self.assertEqual(build.returncode,0,build.stderr)
                fixtures += [("python-native",[str(py_native)]),("rust-native",[RUST,"run",APP])]
                src=root/"workspace.eng"
                src.write_bytes(APP.read_bytes())
                for action in ("check","core","ir","explain","fmt"):
                    with self.subTest(action=action):
                        py, rs = run([*PY,action,src]),run([RUST,action,src])
                        self.assertEqual(py.returncode,0,py.stderr)
                        self.assertEqual(rs.returncode,0,rs.stderr)
                        self.assertEqual(py.stdout,rs.stdout,action)
                self.assertFalse((root/"plain.lock").exists())
                bad=root/"bad.eng"
                for text,needle in ((APP.read_text().replace("organization \"north\"","organization \"south\""),
                                     "unique address key"),(APP.read_text().replace("courier \"sam@example.com\"","courier \"wrong@example.com\""),
                                     "must be a member"),(APP.read_text()+ 'the app answers "/api/leak" with the orders as json.\n',
                                     "generated record routes")):
                    bad.write_text(text)
                    for cli in (PY,[RUST]):
                        result=run([*cli,"check",bad])
                        self.assertEqual(result.returncode,1,result.stderr)
                        self.assertIn(needle,result.stderr)
                uri = "postgresql://localhost/plain_fixture"
                bad.write_text(APP.read_text().replace("the app keeps orders.",
                    'the app keeps orders.\n'
                    f'the app keeps notes in the database "{uri}".\n'
                    f'remember everything in "{uri}".\n'
                    'a note has a title.'))
                for cli in (PY,[RUST]):
                    result=run([*cli,"ir",bad])
                    self.assertEqual(result.returncode,1,result.stderr)
                    self.assertIn("Shared PostgreSQL memory does not support workspaces.",result.stderr)
            for label,command in fixtures:
                with self.subTest(entry=label):
                    port=free_port()
                    log=root/"server.log"
                    with log.open("w") as f:
                        p=subprocess.Popen(command,cwd=root,env={**env,"PORT":str(port)},stdout=f,stderr=f,start_new_session=True)
                        try:
                            for _ in range(500):
                                if p.poll() is not None:
                                    self.fail(log.read_text())
                                try:
                                    if Browser(port).get("/health")[0]==200:
                                        break
                                except ConnectionRefusedError:
                                    time.sleep(.1)
                            else:
                                self.fail(log.read_text())
                            self.exercise(port,keys)
                            self.browser(port,keys)
                            print(label+": same-number tenant isolation, role switch, old SSE revocation, and denial passed",flush=True)
                        finally:
                            try:
                                os.killpg(p.pid,signal.SIGTERM)
                            except ProcessLookupError:
                                pass
                            try:
                                p.wait(5)
                            except subprocess.TimeoutExpired:
                                os.killpg(p.pid,signal.SIGKILL)
                                p.wait()
