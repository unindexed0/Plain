"""Actual native apps, raw RFC 6455 peers and two independent Chromium contexts."""
import contextlib
import http.client
import os
from pathlib import Path
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse

ROOT=Path(__file__).resolve().parents[1]
SOURCE=(ROOT/"examples/apps/websocket-room.eng").read_text()
RUST=Path(sys.argv[1]).resolve()
ASSETS=ROOT/"examples/apps/websocket-room-public"
KEY="dGhlIHNhbXBsZSBub25jZQ=="
ACCEPT="s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


class Visitor:
    def __init__(self,port):
        self.port=port
        self.cookie=""
        self.token=""

    def request(self,path="/home",method="GET",body=None):
        conn=http.client.HTTPConnection("127.0.0.1",self.port,timeout=5)
        headers={"Cookie":self.cookie,"X-Plain-CSRF":self.token}
        if body is not None:
            headers["Content-Type"]="application/x-www-form-urlencoded"
        try:
            conn.request(method,path,body=body,headers=headers)
            r=conn.getresponse()
            raw=r.read()
            if c:=r.getheader("Set-Cookie"):
                self.cookie=c.split(";",1)[0]
            self.token=r.getheader("X-Plain-CSRF") or self.token
            return r.status,raw
        finally:
            conn.close()


class Socket:
    def __init__(self,v,path="/ws/updates",origin=None,token=None,version="13"):
        self.s=socket.create_connection(("127.0.0.1",v.port),timeout=4)
        self.f=self.s.makefile("rb")
        host=f"127.0.0.1:{v.port}"
        origin=origin or "http://"+host
        token=v.token if token is None else token
        req=f"GET {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: {version}\r\nSec-WebSocket-Key: {KEY}\r\nSec-WebSocket-Protocol: plain.live, plain.csrf.{token}\r\nCookie: {v.cookie}\r\n\r\n"
        self.s.sendall(req.encode())
        self.status=int(self.f.readline().split()[1])
        headers={}
        while True:
            line=self.f.readline()
            if line in (b"\r\n",b""):
                break
            k,x=line.split(b":",1)
            headers[k.lower()]=x.strip()
        if self.status==101:
            assert headers[b"sec-websocket-accept"].decode()==ACCEPT
            assert headers[b"sec-websocket-protocol"]==b"plain.live"

    def __enter__(self):return self
    def __exit__(self,*_):
        self.f.close()
        self.s.close()

    def send(self,payload,op=1,masked=True):
        flag=128 if masked else 0
        n=len(payload)
        self.s.sendall(bytes((0x80|op,flag|n))+b"salt"+bytes(b^b"salt"[i%4] for i,b in enumerate(payload))
                       if masked and n<126 else bytes((0x80|op,flag|126))+struct.pack(">H",n)+b"salt"+bytes(b^b"salt"[i%4] for i,b in enumerate(payload))
                       if masked else bytes((0x80|op,n))+payload)

    def receive(self):
        head=self.f.read(2)
        assert len(head)==2,head
        assert head[0]&0x80 and not head[1]&0x80,head
        n=head[1]
        if n==126:n=int.from_bytes(self.f.read(2),"big")
        payload=self.f.read(n)
        assert len(payload)==n
        return head[0]&15,payload

    def close_and_check(self):
        self.send(b"",8)
        assert self.receive()==(8,b"\x03\xe8")
        assert self.f.read(1)==b""


@contextlib.contextmanager
def launch(label,cli,source,folder):
    p=folder/"room.eng"
    p.write_text(source)
    shutil.copytree(ASSETS,folder/ASSETS.name)
    env={**os.environ,"PORT":"0","PLAIN_WEB_THREADS":"2","PLAIN_WEB_EXIT_AFTER":"600","PLAIN_NO_UPDATE_CHECK":"1"}
    if label=="reference":
        cmd=[*cli,"run",str(p)]
    else:
        exe=folder/"room"
        r=subprocess.run([*cli,"build",str(p),"-o",str(exe)],env=env,capture_output=True,timeout=50)
        assert r.returncode==0,(label,r.stderr)
        cmd=[str(exe)]
    proc=subprocess.Popen(cmd,cwd=folder,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        assert select.select([proc.stderr],[],[],5)[0]
        line=proc.stderr.readline()
        port=re.search(rb"site is running at http://localhost:(\d+)",line)
        assert port,(label,line,proc.poll())
        yield int(port[1]),proc
    finally:
        if proc.poll() is None:proc.terminate()
        try:proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill();proc.communicate()


def raw(port):
    first,second=Visitor(port),Visitor(port)
    assert first.request()[0]==second.request()[0]==200
    assert first.cookie!=second.cookie
    with Socket(first,origin="http://localhost:1") as s:assert s.status==403
    with Socket(first,token="incorrect") as s:assert s.status==403
    with Socket(first,version="12") as s:assert s.status==400
    with Socket(Visitor(port)) as s:assert s.status==403
    with Socket(first) as a, Socket(second) as b:
        assert a.status==b.status==101
        a.send("first \u2192 second".encode()); assert b.receive()==(1,"first \u2192 second".encode())
        b.send(b"second to first");assert a.receive()==(1,b"second to first")
        a.send(b"ping",9);assert a.receive()==(10,b"ping")
        a.close_and_check()
        b.send(b"not masked",masked=False)
        assert b.receive()==(8,b"\x03\xea")
    with Socket(first) as max_frame:
        assert max_frame.status==101
        max_frame.send(b"x"*1025)
        assert max_frame.receive()==(8,b"\x03\xf1")
    with Socket(first) as invalid:
        assert invalid.status==101
        invalid.send(b"\xed\xa0\x80")
        assert invalid.receive()==(8,b"\x03\xef")


def role(port):
    operator,member=Visitor(port),Visitor(port)
    for v in (operator,member):
        assert v.request()[0]==200
        with Socket(v) as denied:assert denied.status==403
    for v,name in ((operator,"operator"),(member,"member")):
        assert v.request("/sign-up")[0]==200
        form=urllib.parse.urlencode({"f-newemail":name+"@example.test","f-newpassword":"test-only-local","_back":"/sign-up"})
        assert v.request("/tap/create-account","POST",form)[0]==303
    with Socket(member) as denied:assert denied.status==403
    with Socket(operator) as s:
        assert s.status==101
        assert operator.request("/tap/sign-out","POST","_back=%2Fsign-in")[0]==303
        assert s.receive()==(8,b"\x03\xf0"),"session rotation revoked subscription"
        assert s.f.read(1)==b""


def sse(port):
    v=Visitor(port);assert v.request()[0]==200
    events=http.client.HTTPConnection("127.0.0.1",port,timeout=4)
    try:
        events.request("GET","/events",headers={"Cookie":v.cookie})
        r=events.getresponse()
        assert r.status==200 and r.getheader("Content-Type")=="text/event-stream"
        assert r.readline().strip()==b"retry: 2000"
        assert r.readline()==b"\n"
        initial=int(r.readline().split()[1]);assert r.readline()==b"\n"
        assert v.request("/tap/mark","POST","_back=%2Fhome")[0]==303
        changed=int(r.readline().split()[1])
        assert changed==initial+1,(initial,changed)
    finally:
        events.close()


def browsers(port):
    chromium=os.environ.get("PLAIN_TEST_CHROMIUM")
    if not chromium:
        return False
    from playwright.sync_api import sync_playwright
    site=f"http://127.0.0.1:{port}"
    with sync_playwright() as pw, contextlib.ExitStack() as ctx:
        engine=pw.chromium.launch(executable_path=chromium,headless=True,
            args=["--no-sandbox","--disable-dev-shm-usage","--disable-background-networking",
                  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        ctx.callback(engine.close)
        a,b=(engine.new_context() for _ in range(2))
        for c in (a,b):
            c.route("**/*",lambda r:r.continue_() if r.request.url.startswith(site+"/") else r.abort())
        pa,pb=a.new_page(),b.new_page()
        for page in (pa,pb):
            page.goto(site+"/room.html")
            page.wait_for_function("document.querySelector('#status').textContent === 'Connected'")
            page.evaluate("window.wsTestDocument = 197")
        assert a.cookies()[0]["value"]!=b.cookies()[0]["value"]
        pa.locator("#message").fill("from browser A");pa.locator("#submit").click()
        pb.locator('[data-kind="received"]').get_by_text("from browser A").wait_for()
        pb.locator("#message").fill("from browser B");pb.locator("#submit").click()
        pa.locator('[data-kind="received"]').get_by_text("from browser B").wait_for()
        assert pa.evaluate("window.wsTestDocument")==pb.evaluate("window.wsTestDocument")==197
        v=Visitor(port);assert v.request()[0]==200
        for _ in range(14):
            peer=ctx.enter_context(Socket(v));assert peer.status==101
        with Socket(v) as full:assert full.status==503
        a.close()
        deadline=time.monotonic()+3
        while True:
            peer=Socket(v)
            if peer.status==101:break
            peer.__exit__()
            assert time.monotonic()<deadline,"closing browser did not release subscription"
            time.sleep(.02)
        ctx.enter_context(peer);peer.send(b"after browser close")
        pb.locator('[data-kind="received"]').get_by_text("after browser close").wait_for()
        assert pb.evaluate("window.wsTestDocument")==197
    return True


for label,cli in (("Python",[sys.executable,"-B",str(ROOT/"engc.py")]),("Rust",[str(RUST)])):
    if os.environ.get("WS_FRONTEND","both") not in ("both",label.lower()):continue
    with tempfile.TemporaryDirectory() as d:
        with launch(label,cli,SOURCE,Path(d)) as (port,proc):
            raw(port);sse(port);verified=browsers(port)
            v=Visitor(port)
            assert v.request()[0]==200
            with Socket(v) as a, Socket(v) as b:
                assert a.status==b.status==101
                proc.terminate()
                for socket_ in (a,b):
                    assert socket_.receive()==(8,b"\x03\xe9")
                    assert socket_.f.read(1)==b""
            assert proc.wait(timeout=5)==0
    account=SOURCE.replace("The app opens a WebSocket",'The app has accounts with the roles "operator" and "member".\nThe app opens a WebSocket').replace('at "/ws/updates".','at "/ws/updates" for "operator".')
    with tempfile.TemporaryDirectory() as d:
        with launch(label,cli,account,Path(d)) as (port,_):role(port)
    print(label+": bidirectional text/control, access, reserved slot reap, normal shutdown, peer isolation and SSE",
          "+ 2 real browser contexts without reload" if verified else "(browser proof not run)")
