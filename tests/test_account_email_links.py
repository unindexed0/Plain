"""Local-only end-to-end account links. Uses real app HTTP, SMTP and test-only clock."""
import concurrent.futures
import contextlib
import email
import email.policy
import http.client
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit, urlencode

ROOT=Path(__file__).resolve().parents[1]
RUST=os.getenv("PLAIN_ACCOUNT_TEST_RUST")
USE_NATIVE=os.getenv("PLAIN_ACCOUNT_TEST_NATIVE","1")!="0"
PY=[sys.executable, ROOT/"engc.py"]

class MailHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 Local fixture SMTP\r\n")
        while True:
            line=self.rfile.readline(4096)
            op=line.partition(b" ")[0].strip().upper()
            if not op: return
            if op in (b"EHLO",b"HELO",b"MAIL",b"RCPT",b"RSET",b"NOOP"):
                self.wfile.write(b"250 OK\r\n")
            elif op==b"DATA":
                self.wfile.write(b"354 End with dot\r\n")
                buf=bytearray()
                while True:
                    row=self.rfile.readline(16384)
                    if row==b".\r\n": break
                    if not row or len(buf)>65536: return
                    buf.extend(row[1:] if row.startswith(b"..") else row)
                self.server.inbox.put(email.message_from_bytes(buf,policy=email.policy.default))
                self.wfile.write(b"250 Stored in local inbox\r\n")
            elif op==b"QUIT":
                self.wfile.write(b"221 Bye\r\n")
                return
            else: self.wfile.write(b"500 Unknown command\r\n")

class Browser:
    def __init__(self,port):
        self.port=port
        self.cookie=""
        self.csrf=""
        self.tls=ssl.create_default_context(cafile=str(self.__class__.cafile))

    def request(self,path,body=None,csrf=True):
        u=urlsplit(path)
        if u.scheme:
            assert (u.scheme,u.hostname,u.port)==("https","127.0.0.1",self.port)
            path=u.path+("?" + u.query if u.query else "")
        with contextlib.closing(http.client.HTTPSConnection("127.0.0.1",self.port,context=self.tls,timeout=8)) as conn:
            headers={"Cookie": self.cookie}
            if body is not None:
                body=dict(body)
                if csrf: body["_csrf"]=self.csrf
                body=urlencode(body)
                headers["Content-Type"]="application/x-www-form-urlencoded"
            conn.request("GET" if body is None else "POST",path,body,headers)
            r=conn.getresponse()
            cookie=r.getheader("Set-Cookie")
            if cookie: self.cookie=cookie.split(";",1)[0]
            csrf_value=r.getheader("X-Plain-CSRF")
            if csrf_value: self.csrf=csrf_value
            return r.status,dict(r.getheaders()),r.read().decode()

    def tap(self,label,back,fields=None,csrf=True):
        return self.request("/tap/"+label,{"_back":back,**(fields or {})},csrf=csrf)

    def page(self,path):
        code,headers,html=self.request(path)
        steps=0
        while code in (302,303):
            steps+=1
            assert steps<5,headers
            code,headers,html=self.request(headers["Location"])
        assert code==200,(code,html[:300])
        return html

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]

@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("openssl") and shutil.which("gcc")
                     and (RUST or not USE_NATIVE),"needs Linux, OpenSSL, GCC and Rust release")
class AccountLinks(unittest.TestCase):
    def ok(self,args,**kwargs):
        p=subprocess.run(args,capture_output=True,text=True,timeout=90,**kwargs)
        self.assertEqual(p.returncode,0,(args,p.stdout,p.stderr))
        return p.stdout

    def test_actual_app(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            self.ok(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","2",
                     "-subj","/CN=127.0.0.1","-addext","subjectAltName=IP:127.0.0.1","-keyout","key.pem","-out","cert.pem"],cwd=root)
            Browser.cafile = root/"cert.pem"
            self.ok(["gcc","-shared","-fPIC",ROOT/"tests/fixtures/auth-links/clock.c","-ldl","-o","clock.so"],cwd=root)
            src=root/"app.eng"
            src.write_text('the app uses HTTPS with the certificate "cert.pem" and the key "key.pem".\n'
                           +(ROOT/"examples/auth-links/app.eng").read_text().replace(
                              "accounts with email links.",'accounts with email links with the roles "admin" and "member".',1)
                           +'\nonly someone whose role is "admin" can open the "Admin" screen.\n'
                            'on the "Admin" screen\n  show a heading "Owner access".\nthat\'s all.\n')
            if USE_NATIVE:
                for action in ("check","core","ir","explain","fmt"):
                    self.assertEqual(self.ok([*PY,action,src],cwd=root),self.ok([RUST,action,src],cwd=root),action)
                self.assertFalse((root/"plain.lock").exists())
            stock=root/"stock.eng"
            stock.write_text(src.read_text().replace(" with email links","",1))
            commands=[("Python interpreter",[*PY,"run",src],[*PY,"run",stock])]
            if USE_NATIVE:
                native=root/"python-native"
                ordinary=root/"python-stock"
                self.ok([*PY,"build",src,"-o",native],cwd=root)
                self.ok([*PY,"build",stock,"-o",ordinary],cwd=root)
                commands += [("Python native",[native],[ordinary]),("Rust CLI native",[RUST,"run",src],[RUST,"run",stock])]
                conditions=[
                    (src.read_text().replace('with the roles "admin" and "member".','with the roles "admin" and "member" in the database "accounts.db".',1),
                     "require an in-memory app",{}),
                    (src.read_text()+'remember everything in "postgresql://127.0.0.1/auth_fixture".\n',
                     "require an in-memory app",{}),
                    (src.read_text()+'the app serves "/api/orders" as owned "orders" keyed by "code" owned by "courier" editing "status".\n',
                     "cannot be combined with owned or workspace records.",{}),
                    (src.read_text()+'the app opens a WebSocket room at "/ws/updates".\n',
                     "cannot be combined with WebSocket rooms.",{}),
                    (src.read_text()+'set their authversion to 0.\n',
                     "reserve account and session identity state.",{}),
                    (src.read_text(),"cannot be combined with the OIDC preview.",{"PLAIN_EXPERIMENTAL_OIDC":"1"}),
                ]
                for text, reason, variant in conditions:
                    bad=root/"negative.eng"
                    bad.write_text(text)
                    for cli in (PY,[RUST]):
                        result=subprocess.run([*cli,"ir",bad],cwd=root,env={**os.environ,**variant},
                                              capture_output=True,text=True,timeout=20)
                        self.assertEqual(result.returncode,1,result.stderr)
                        self.assertIn(reason,result.stderr)
            for name,command,stock_command in commands:
                with self.subTest(name=name),socketserver.ThreadingTCPServer(("127.0.0.1",0),MailHandler) as smtp:
                    smtp.inbox=queue.Queue()
                    thread=threading.Thread(target=smtp.serve_forever,daemon=True)
                    thread.start()
                    http_port=port()
                    mark=root/"offset"
                    mark.write_text("0")
                    env={**os.environ,"PORT":str(http_port),"PLAIN_NO_UPDATE_CHECK":"1","PLAIN_WEB_EXIT_AFTER":"1000",
                         "TMPDIR":d,"PLAIN_PUBLIC_ORIGIN":f"https://127.0.0.1:{http_port}",
                         "SMTP_URL":f"smtp://127.0.0.1:{smtp.server_address[1]}",
                         "SMTP_FROM":"accounts@local.invalid","PLAIN_TEST_AUTH_CLOCK":str(mark),
                         "LD_PRELOAD":str(root/"clock.so")}
                    with (root/"app.log").open("w+") as log:
                        p=subprocess.Popen(command,cwd=root,env=env,stdout=log,stderr=log,start_new_session=True)
                        try:
                            for _ in range(550):
                                if p.poll() is not None: break
                                try: Browser(http_port).page("/"); break
                                except (ConnectionRefusedError,ssl.SSLError): time.sleep(.1)
                            else: self.fail("HTTPS fixture did not listen")
                            self.assertIsNone(p.poll(),(root/"app.log").read_text())
                            self.flows(http_port,smtp.inbox,mark)
                            log.flush()
                            self.assertNotIn("?token=", (root/"app.log").read_text())
                        finally:
                            import signal
                            try: os.killpg(p.pid,signal.SIGTERM)
                            except ProcessLookupError: pass
                            try: p.wait(4)
                            except subprocess.TimeoutExpired:
                                os.killpg(p.pid,signal.SIGKILL)
                                p.wait()
                            smtp.shutdown()
                            thread.join(3)
                    stock_port=port()
                    with (root/"stock.log").open("w+") as log:
                        p=subprocess.Popen(stock_command,cwd=root,env={**env,"PORT":str(stock_port)},stdout=log,stderr=log,start_new_session=True)
                        try:
                            for _ in range(550):
                                if p.poll() is not None: break
                                try: Browser(stock_port).page("/"); break
                                except (ConnectionRefusedError,ssl.SSLError): time.sleep(.1)
                            self.assertIsNone(p.poll(),(root/"stock.log").read_text())
                            ordinary=Browser(stock_port)
                            ordinary.page("/sign-up")
                            self.assertEqual(ordinary.tap("create-account","/sign-up",
                                {"f-newemail":"legacy@local.invalid","f-newpassword":"legacy-pass-123"})[0],303)
                            self.assertIn("Protected notes",ordinary.page("/private"))
                            self.assertEqual(ordinary.request("/email-links")[0],404)
                        finally:
                            try: os.killpg(p.pid,signal.SIGTERM)
                            except ProcessLookupError: pass
                            try: p.wait(4)
                            except subprocess.TimeoutExpired:
                                os.killpg(p.pid,signal.SIGKILL)
                                p.wait()
                    print(name+": verified TLS, both SMTP emails, purpose, password ownership, replay, expiry, revoked sessions and stock login passed",flush=True)

    def flows(self,port,inbox,mark):
        b=Browser(port)
        address="reader@local.invalid"
        def tap(browser,label,path,fields=None):
            browser.page(path)
            code,headers,html=browser.tap(label,path,fields)
            if code in (302,303): html=browser.page(headers["Location"])
            if code not in (200,302,303): self.fail((code,html[:300]))
            return html
        def mail(label,subject,recipient):
            result=tap(b,label,"/email-links",{"f-linkemail":recipient})
            self.assertIn("If the address is eligible",result)
            msg=inbox.get(timeout=4)
            self.assertEqual(str(msg["Subject"]),subject)
            self.assertEqual(str(msg["To"]),recipient)
            url=msg.get_body(preferencelist=("plain",)).get_content().strip()
            self.assertRegex(url,r"^https://127\.0\.0\.1:\d+/receive-(confirmation|reset)\?token=[a-f0-9]{64}$")
            return url
        def use(browser,url,stage,action,fields=None):
            if action == "confirm-address" and fields is None:
                fields={"f-confirmationpassword":"mailbox-pass-321"}
            code,head,_=browser.request(url)
            self.assertEqual(code,303,(code,head))
            self.assertEqual(head["Referrer-Policy"],"no-referrer")
            self.assertEqual(urlsplit(head["Location"]).path,stage)
            self.assertFalse(urlsplit(head["Location"]).query)
            return tap(browser,action,stage,fields)
        def advance(seconds):
            nextfile=mark.with_suffix(".new")
            nextfile.write_text(str(seconds))
            nextfile.replace(mark)
        def signup(addr):
            self.assertIn("Account created",tap(b,"create-account","/sign-up",{"f-newemail":addr,"f-newpassword":"old-pass-123"}))
        def signin(browser,passw):
            return tap(browser,"sign-in","/sign-in",{"f-login":address,"f-password":passw})
        signup("unconfirmed-first@local.invalid")
        signup(address)
        self.assertIn("The email or the password is wrong",signin(b,"old-pass-123"))
        confirm=mail("send-confirmation","Confirm your email",address)
        advance(86401)
        self.assertIn("invalid, used, or expired",use(Browser(port),confirm,"/confirm-email","confirm-address"))
        confirm=mail("send-confirmation","Confirm your email",address)
        bad=confirm.replace("receive-confirmation","receive-reset")
        self.assertIn("invalid, used, or expired",use(Browser(port),bad,"/reset-password","change-password",{"f-replacement":"not-authorized"}))
        scanner=Browser(port)
        self.assertEqual(scanner.request(confirm)[0],303)
        self.assertIn("Email confirmed",use(b,confirm,"/confirm-email","confirm-address"))
        self.assertIn("invalid, used, or expired",use(scanner,confirm,"/confirm-email","confirm-address"))
        self.assertIn("The email or the password is wrong",signin(Browser(port),"old-pass-123"))
        signin(b,"mailbox-pass-321")
        self.assertIn("Protected notes",b.page("/private"))
        self.assertIn("Owner access",b.page("/admin"))
        reset=mail("send-reset","Reset your password",address)
        advance(87302)
        self.assertIn("invalid, used, or expired",use(Browser(port),reset,"/reset-password","change-password",{"f-replacement":"not-authorized"}))
        reset=mail("send-reset","Reset your password",address)
        bad=reset.replace("receive-reset","receive-confirmation")
        self.assertIn("invalid, used, or expired",use(Browser(port),bad,"/confirm-email","confirm-address"))
        a,c=Browser(port),Browser(port)
        for browser in (a,c):
            self.assertEqual(browser.request(reset)[0],303)
            browser.page("/reset-password")
        code,_,_=a.tap("change-password","/reset-password",{"f-replacement":"not-authorized"},csrf=False)
        self.assertEqual(code,403)
        barrier=threading.Barrier(2)
        def apply(browser):
            barrier.wait(timeout=3)
            return tap(browser,"change-password","/reset-password",{"f-replacement":"new-pass-456"})
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            outcomes=list(pool.map(apply,(a,c)))
        self.assertEqual(sum("Password changed" in x for x in outcomes),1)
        self.assertEqual(sum("invalid, used, or expired" in x for x in outcomes),1)
        self.assertNotIn("Protected notes",b.page("/private"))
        self.assertIn("The email or the password is wrong",signin(b,"mailbox-pass-321"))
        signin(b,"new-pass-456")
        self.assertIn("Protected notes",b.page("/private"))
