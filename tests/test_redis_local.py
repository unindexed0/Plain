"""Integration against an isolated genuine Redis on loopback."""
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT=Path(__file__).resolve().parents[1]
SERVER=os.getenv("PLAIN_REDIS_TEST_SERVER")
RUST=os.getenv("PLAIN_REDIS_TEST_RUST")
CLIENT=os.getenv("PLAIN_REDIS_TEST_CLIENT")
AUTH="plain-owned-fixture-password"
SETUP='''set endpoint to the environment variable "REDIS_ENDPOINT".
set secret to the environment variable "REDIS_PASSWORD".
'''
GET='read from redis (endpoint, "{key}", 500, secret) into memo.\nsay memo defaulting to "missing".\n'
CATCH='''set started to the current time in milliseconds.
try the following.
  read from redis (endpoint, "durable", 120, secret) into memo.
  say memo defaulting to "missing".
on error
  say the error kind.
  say the error.
that's all.
say (the current time in milliseconds) minus started.
'''

@unittest.skipUnless(SERVER and CLIENT and RUST and sys.platform.startswith("linux"),"needs genuine Redis and Rust release")
class LiveRedis(unittest.TestCase):
    def cmd(self,args,extra=None):
        return subprocess.run(args, env={**self.env,**(extra or {})},capture_output=True,timeout=60)

    def ok(self,args,extra=None):
        p=self.cmd(args,extra)
        self.assertEqual(p.returncode,0,p.stderr)
        return p.stdout

    def admin(self,*args):
        return self.ok([CLIENT,"-h","127.0.0.1","-p",str(self.port),*args],{"REDISCLI_AUTH":AUTH})

    @contextmanager
    def server(self):
        with (self.root/'redis.log').open('ab') as log:
            child=subprocess.Popen([SERVER,"--bind","127.0.0.1","--port",str(self.port),
                     "--protected-mode","yes","--requirepass",AUTH,"--dir",self.root,
                     "--save","","--appendonly","yes","--appendfsync","always"],
                     env=self.env,stdout=log,stderr=log)
            try:
                for _ in range(120):
                    self.assertIsNone(child.poll(),(self.root/'redis.log').read_text())
                    p=self.cmd([CLIENT,"-h","127.0.0.1","-p",str(self.port),"PING"],{"REDISCLI_AUTH":AUTH})
                    if p.returncode==0 and p.stdout==b'PONG\n': break
                    time.sleep(.025)
                else: self.fail("Redis did not become ready")
                yield
            finally:
                child.terminate()
                try: self.assertEqual(child.wait(5),0)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                    raise

    def test_three_paths(self):
        with tempfile.TemporaryDirectory() as d,socket.socket() as sock:
            self.root=Path(d)
            sock.bind(("127.0.0.1",0))
            self.port=sock.getsockname()[1]
            sock.close()
            self.env={**os.environ,"PLAIN_NO_UPDATE_CHECK":"1","TMPDIR":d,
                     "REDIS_ENDPOINT":f"127.0.0.1:{self.port}","REDIS_PASSWORD":AUTH}
            def src(name,body):
                path=self.root/(name+'.eng')
                path.write_text(SETUP+body)
                return path
            normal=src("normal",'''write to redis (endpoint, "empty", "", 5000, 300, secret).
'''+GET.format(key="empty")+'''write to redis (endpoint, "expiring", "caf\u00e9", 900, 300, secret).
'''+GET.format(key="expiring")+'''wait 1000 milliseconds.
'''+GET.format(key="expiring")+'''write to redis (endpoint, "durable", "saved", 60000, 300, secret).
write to redis (endpoint, "removed", "gone", 5000, 300, secret).
delete from redis (endpoint, "removed", 300, secret).
delete from redis (endpoint, "removed", 300, secret).
'''+GET.format(key="removed"))
            catch=src("catch",CATCH)
            persist=src("persist",GET.format(key="durable")+GET.format(key="expiring"))
            bad=src("type",'''read from redis (endpoint, "key", "fast", secret) into memo.
''')
            parallel=src("parallel",'''to find the cached of a destination
  read from redis (destination, "x", 120) into memo.
  give back memo defaulting to "missing".
that's all.
set task to the cached of endpoint, in the background.
say the result of task.
''')
            py=[sys.executable,ROOT/'engc.py']
            for action in ("core","ir","explain","fmt"):
                self.assertEqual(self.ok([*py,action,normal]),self.ok([RUST,action,normal]),action)
            self.assertFalse((self.root/'plain.lock').exists())
            for source,hint in ((bad,b"Redis TTL and timeout"),(parallel,b"would use Redis")):
                pyerr=self.cmd([*py,"check",source]); rserr=self.cmd([RUST,"check",source])
                self.assertEqual((pyerr.returncode,pyerr.stderr),(rserr.returncode,rserr.stderr))
                self.assertEqual(pyerr.returncode,1)
                self.assertIn(hint,pyerr.stderr)
            for target in ('wasm','windows'):
                for cli in (py,[RUST]):
                    p=self.cmd([*cli,'build',normal,'--target',target])
                    self.assertNotEqual(p.returncode,0)
                    self.assertIn(b"use Redis",p.stderr)
            with self.server():
                example=ROOT/'examples/redis/local/cache.eng'
                for cli in (py,[RUST]):
                    self.assertEqual(self.ok([*cli,'run',example]),example.with_suffix('.expected').read_bytes())
            engines={"Python interpreter":lambda p:[*py,"run",p]}
            for mode,cli in (("Python native",py),("Rust native",[RUST])):
                for p in (normal,catch,persist):
                    self.ok([*cli,"build",p,"--profile","debug","-o",self.root/(p.stem+"-"+mode)])
                engines[mode]=lambda p,mode=mode:[self.root/(p.stem+"-"+mode)]
            def caught(result,message):
                kind,text,elapsed=result.splitlines()
                self.assertEqual((kind,text),(b"redis",message))
                return int(elapsed)
            for mode,run in engines.items():
                with self.subTest(mode=mode):
                    with self.server():
                        self.assertEqual(self.admin("FLUSHDB"),b"OK\n")
                        self.assertEqual(self.admin("EXISTS","durable"),b"0\n")
                        self.assertEqual(self.ok(run(normal)),"\ncaf\u00e9\nmissing\nmissing\n".encode())
                        caught(self.ok(run(catch),{"REDIS_PASSWORD":"wrong"}),b"Redis rejected the request.")
                        caught(self.ok(run(catch),{"REDIS_ENDPOINT":"example.com:6379"}),b"Invalid Redis endpoint.")
                    with self.server():
                        self.assertEqual(self.ok(run(persist)),b"saved\nmissing\n")
                        self.assertEqual(self.admin("CLIENT","PAUSE","1200","ALL"),b"OK\n")
                        ms=caught(self.ok(run(catch)),b"Redis request timed out.")
                        self.assertTrue(110<=ms<500,ms)
                        time.sleep(1.3)
                    refusal=caught(self.ok(run(catch)),b"Redis is unavailable.")
                    self.assertLess(refusal,500)
                    print(f"{mode}: real TTL/delete/restart passed; 120ms request measured {ms}ms; refusal {refusal}ms",flush=True)
