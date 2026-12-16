"""Genuine isolated app sessions against the public run commands."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlencode, urlsplit

ROOT=Path(__file__).resolve().parents[1]
RUST=os.getenv("PLAIN_OWNED_TEST_RUST")
PY=[sys.executable,ROOT/"engc.py"]
NATIVE=os.getenv("PLAIN_OWNED_NATIVE","1")!="0"

class Visitor:
    def __init__(self, port):
        self.port=port
        self.cookie=""
        self.csrf=""

    def request(self, method, path, body=None, kind=None, token=None):
        with closing(http.client.HTTPConnection("127.0.0.1",self.port,timeout=8)) as c:
            headers={"Cookie":self.cookie}
            if kind: headers["Content-Type"]=kind
            if token is not None: headers["X-Plain-CSRF"]=token
            c.request(method,path,body,headers)
            response=c.getresponse()
            cookie=response.getheader("Set-Cookie")
            if cookie:self.cookie=cookie.split(";",1)[0]
            token_from_server=response.getheader("X-Plain-CSRF")
            if token_from_server:self.csrf=token_from_server
            return response.status,dict(response.getheaders()),response.read().decode()

    def get(self,path):
        return self.request("GET",path)

    def signup(self,email):
        self.get("/sign-up")
        data=urlencode({"_csrf":self.csrf,"_back":"/sign-up","f-newemail":email,"f-newpassword":"fixture-1234"})
        status,headers,_=self.request("POST","/tap/create-account",data,"application/x-www-form-urlencoded")
        assert status==303, (status,headers)

    def patch(self,path,value,csrf=True):
        return self.request("PATCH",path,json.dumps(value),"application/json",self.csrf if csrf else None)

    def save(self,path,value,csrf=True,extra=None):
        data={"value":value}
        if csrf:data["_csrf"]=self.csrf
        if extra:data.update(extra)
        return self.request("POST",path,urlencode(data),"application/x-www-form-urlencoded")

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]

@unittest.skipUnless(RUST or not NATIVE,"requires Rust release compiler for native parity")
class OwnedRecords(unittest.TestCase):
    def cli(self,args,cwd):
        return subprocess.run(args,cwd=cwd,env={**os.environ,"PLAIN_NO_UPDATE_CHECK":"1"},
                              capture_output=True,text=True,timeout=90)

    def smoke(self,port):
        a,b,admin,guest=[Visitor(port) for _ in range(4)]
        admin.signup("admin@example.com")
        a.signup("a@example.com")
        b.signup("b@example.com")
        x,y="/api/orders/a1","/api/orders/b1"
        h,k="/owned/orders/a1","/owned/orders/b1"
        for visitor in (guest,admin):
            for entry in ("/api/orders",x,"/owned/orders",h):
                self.assertEqual(visitor.get(entry)[0],403)
            self.assertEqual(visitor.patch(x,{"status":"forged"})[0],403)
            self.assertEqual(visitor.save(h,"forged")[0],403)
        for visitor,owned,other,code,wrong in ((a,h,k,"a1","b1"),(b,k,h,"b1","a1")):
            status,_,page=visitor.get("/owned/orders")
            self.assertEqual(status,200)
            self.assertIn(code,page)
            self.assertNotIn(wrong,page)
            self.assertEqual(visitor.get(owned)[0],200)
            self.assertEqual(visitor.get(other)[0],404)
            self.assertEqual(visitor.save(other,"forged")[0],404)
            status,_,body=visitor.get("/api/orders")
            self.assertEqual(status,200)
            self.assertEqual([r["code"] for r in json.loads(body)],[code])
            self.assertEqual(visitor.get("/api/orders/"+code)[0],200)
            self.assertEqual(visitor.get("/api/orders/"+wrong)[0],404)
            self.assertEqual(visitor.patch("/api/orders/"+wrong+"?_owned_key="+code,{"status":"forged"})[0],404)
        self.assertEqual(a.save(h+"?_csrf="+a.csrf,"forged",csrf=False)[0],403)
        self.assertEqual(a.save(h,"forged",extra={"courier":"b@example.com"})[0],400)
        self.assertEqual(a.patch(x,{"status":"forged"},csrf=False)[0],403)
        self.assertEqual(a.patch(x+"?_csrf="+a.csrf,{"status":"forged"},csrf=False)[0],403)
        for data in ({"courier":"b@example.com"},{"code":"b1"},{"status":8},{"status":None},
                     {"status":"forged","code":"b1"},{"status":"ok\0rest"}):
            self.assertEqual(a.patch(x,data)[0],400,data)
        self.assertEqual(a.request("PATCH",x,'{"status":"x","status":"y"}',"application/json",a.csrf)[0],400)
        self.assertEqual(a.request("PATCH",x,'{"status":"x"}',"text/plain",a.csrf)[0],415)
        for method in ("POST","PUT","DELETE"):
            self.assertEqual(a.request(method,x,token=a.csrf)[0],405)
        self.assertEqual(json.loads(a.get(x)[2])["status"],"ready")
        self.assertEqual(a.save(h+"?_owned_key=b1","via form")[0],303)
        self.assertEqual(json.loads(a.get(x)[2])["status"],"via form")
        self.assertEqual(json.loads(b.get(y)[2])["status"],"queued")
        status,_,payload=a.patch(x,{"status":"A & <done>"})
        self.assertEqual(status,200)
        self.assertEqual(json.loads(payload),{"code":"a1","courier":"a@example.com","status":"A & <done>"})
        self.assertIn("&lt;done&gt;",a.get(h)[2])
        self.assertEqual(a.get(y)[0],404)
        self.assertEqual(json.loads(b.get(y)[2])["status"],"queued")
        schema=json.loads(guest.get("/openapi.json")[2])
        op=schema["paths"]["/api/orders/{id}"]["patch"]
        self.assertEqual(op["x-plain-access"],"record-owner")
        self.assertFalse(op["requestBody"]["content"]["application/json"]["schema"]["additionalProperties"])

    def test_scoped_operator_routes(self):
        program=ROOT/"examples/owners/dispatch.eng"
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            compat=[PY,[RUST]] if NATIVE else [PY]
            for action in ("check","core","ir","explain","fmt"):
                # Job runs on private copies; fmt can never change the original example.
                src=root/"fixture.eng"
                src.write_bytes(program.read_bytes())
                results=[self.cli([*cli,action,src],root) for cli in compat]
                for result in results:self.assertEqual(result.returncode,0,result.stderr)
                if NATIVE:self.assertEqual(results[0].stdout,results[1].stdout,action)
            for text in ('the app answers "/api/leak" with the orders as json.',
                         'set mirror to the orders.',
                         'on the "Leak" screen\n  for each row in the orders\n    say the status of row.\n  that\'s all.\nthat\'s all.'):
                bad=root/"bad.eng"
                bad.write_text(program.read_text()+text+"\n")
                for cli in compat:
                    p=self.cli([*cli,"check",bad],root)
                    self.assertEqual(p.returncode,1,p.stderr)
                    self.assertIn("only be accessed through its generated record routes",p.stderr)
            identity=root/"identity.eng"
            identity.write_text(program.read_text()+"""on the "Identity" screen
  show a text box "Email" as their email.
that's all.
""")
            for cli in compat:
                p=self.cli([*cli,"check",identity],root)
                self.assertEqual(p.returncode,1,p.stderr)
                self.assertIn("reserves the session identity",p.stderr)
            self.assertFalse((root/"plain.lock").exists())
            direct = root/"python-native"
            build = self.cli([*PY,"build",program,"-o",direct],root)
            self.assertEqual(build.returncode,0,build.stderr)
            executions = [("Python native",[str(direct)])] + [(str(cli[-1]),[*cli,"run",program]) for cli in compat]
            for label, command in executions:
                with self.subTest(entry=label):
                    port=free_port()
                    env={**os.environ,"PORT":str(port),"PLAIN_NO_UPDATE_CHECK":"1","PLAIN_WEB_EXIT_AFTER":"1000","TMPDIR":d}
                    with (root/"site.log").open("w+") as log:
                        p=subprocess.Popen(command,cwd=root,env=env,stdout=log,stderr=log,start_new_session=True)
                        try:
                            for _ in range(500):
                                if p.poll() is not None: break
                                try:
                                    if Visitor(port).get("/health")[0]==200: break
                                except ConnectionRefusedError: time.sleep(.1)
                            else:self.fail("app did not start")
                            self.assertIsNone(p.poll(),(root/"site.log").read_text())
                            self.smoke(port)
                        finally:
                            try:os.killpg(p.pid,signal.SIGTERM)
                            except ProcessLookupError:pass
                            try:p.wait(5)
                            except subprocess.TimeoutExpired:
                                os.killpg(p.pid,signal.SIGKILL)
                                p.wait()
                    print(label+": owner isolation, denial, writes and OpenAPI passed",flush=True)
