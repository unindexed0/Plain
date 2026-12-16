"""Real Garage loopback acceptance: supply patched plain and verified Garage."""
from contextlib import contextmanager
from http.cookiejar import CookieJar
import os
from pathlib import Path
import re
import secrets
import selectors
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from xml.etree import ElementTree

root=Path(__file__).resolve().parents[1]
plain=Path(sys.argv[1]).resolve(strict=True)
server=Path(sys.argv[2]).resolve(strict=True)
compilers=(("Python",[sys.executable,str(root/"engc.py")]),("Rust",[str(plain)]))
src=root/"examples/apps/uploads.eng"
png=b"\x89PNG\r\n\x1a\n\0test"
base={k:v for k,v in os.environ.items() if k!="PLAIN_UPLOAD_BACKEND" and not k.startswith("PLAIN_UPLOAD_S3_")}
base|={"PLAIN_NO_UPDATE_CHECK":"1","PORT":"0","PLAIN_WEB_EXIT_AFTER":"32"}


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:p.wait(timeout=4)
        except subprocess.TimeoutExpired:p.kill();p.wait()


@contextmanager
def garage(work):
    s3,rpc=port(),port()
    while rpc==s3:rpc=port()
    config=work/"garage.toml"
    config.write_text(f'''metadata_dir="{work/"meta"}"
data_dir="{work/"data"}"
db_engine="sqlite"
replication_factor=1
rpc_bind_addr="127.0.0.1:{rpc}"
rpc_public_addr="127.0.0.1:{rpc}"
rpc_secret="{secrets.token_hex(32)}"
[s3_api]
s3_region="garage"
api_bind_addr="127.0.0.1:{s3}"
root_domain=".s3.garage.localhost"
''')
    config.chmod(0o600)
    prefix=[server,"-c",config]
    env=base|{"RUST_LOG":"warn"}
    p=subprocess.Popen([*prefix,"server"],env=env,cwd=work,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    def call(*args):
        return subprocess.run([*prefix,*args],env=env,cwd=work,capture_output=True,timeout=3)
    def must(*args):
        job=call(*args)
        assert job.returncode==0,(args[:2],job.returncode)
        return job.stdout.decode()
    try:
        deadline=time.monotonic()+10
        node=None
        while time.monotonic()<deadline and p.poll() is None:
            status=call("status")
            if status.returncode==0:
                node=re.search(rb"(?m)^([0-9a-f]{16,64})\s+",status.stdout)
                if node:break
            time.sleep(.05)
        assert node,"Garage failed before it announced a loopback node."
        must("layout","assign","-z","local","-c","1G",node[1].decode())
        must("layout","apply","--version","1")
        must("bucket","create","plain-uploads-test")
        key=must("key","create","plain-upload-test")
        access=re.search(r"(?m)^Key ID:\s*(\S+)",key)
        secret=re.search(r"(?m)^Secret key:\s*(\S+)",key)
        assert access and secret,"No local key generated."
        must("bucket","allow","--read","--write","plain-uploads-test","--key","plain-upload-test")
        yield (f"http://127.0.0.1:{s3}",access[1],secret[1])
    finally:stop(p)


@contextmanager
def app(exe,cwd,env):
    cwd.mkdir(exist_ok=True)
    p=subprocess.Popen([exe],cwd=cwd,env=base|env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
    try:
        with selectors.DefaultSelector() as s:
            s.register(p.stderr,selectors.EVENT_READ)
            assert s.select(8),"App did not announce a port."
            line=p.stderr.readline()
        mark=re.search(r"http://[^: ]+:(\d+)\s*$",line)
        assert mark,"App did not announce its HTTP port."
        yield f"http://127.0.0.1:{mark[1]}"
    finally:stop(p);p.stderr.close()


def visitor():
    jar=CookieJar()
    return build_opener(ProxyHandler({}),HTTPCookieProcessor(jar)),jar


def refused(request,status,body):
    try:
        request()
        raise AssertionError("Request unexpectedly succeeded.")
    except HTTPError as e:
        with e:
            assert e.code==status and body in e.read(),e.code


def send_photo(owner,url,unavailable=False):
    with owner.open(url+"/home",timeout=5) as response:
        token=response.headers["X-Plain-CSRF"]
        assert b"multipart/form-data" in response.read()
    def post(data):
        field=('--plain-test\r\nContent-Disposition: form-data; name="_back"\r\n\r\n/home\r\n'
               '--plain-test\r\nContent-Disposition: form-data; name="f-photo"; filename="../chosen.png"\r\n'
               'Content-Type: image/png\r\n\r\n').encode()+data+b"\r\n--plain-test--\r\n"
        return owner.open(Request(url+"/tap/save",field,{"X-Plain-CSRF":token,
                         "Content-Type":"multipart/form-data; boundary=plain-test"}),timeout=12)
    refused(lambda:post(b"<html>wrong"),400,b"not one of the allowed kinds")
    refused(lambda:post(png+b"x"*1_000_000),400,b"too large")
    if unavailable:
        refused(lambda:post(png),500,b"couldn't keep the uploaded file")
        return
    with post(png) as response:
        html=response.read()
        assert b"chosen.png" in html and b"../chosen.png" not in html
        address=re.search(rb'src="(/__plain_upload/[A-Z0-9]{16}\.png)"',html)
        assert address,"Photo response did not contain its private URL."
        return address[1].decode()


def remote_keys(endpoint,access,secret,prefix):
    # A local ephemeral test key travels only through stdin and child env.
    r=subprocess.run(["curl","--disable","--noproxy","*","--silent","--fail","--max-time","8","-K","-",
                      "--aws-sigv4","aws:amz:garage:s3",endpoint+"/plain-uploads-test?list-type=2&prefix="+prefix+"/"],
                      input=f'user="{access}:{secret}"\n'.encode(),capture_output=True,timeout=10)
    assert r.returncode==0,"Authentic Garage object listing failed."
    return [k.text for k in ElementTree.fromstring(r.stdout).findall(".//{*}Key")]


with tempfile.TemporaryDirectory(prefix="plain-s3-") as directory:
    work=Path(directory); backend=work/"garage";backend.mkdir(mode=0o700)
    with garage(backend) as (endpoint,access,secret):
        ir=[]
        for label,compiler in compilers:
            binary=work/label
            built=subprocess.run([*compiler,"build",src,"-o",binary],env=base,capture_output=True,timeout=90)
            assert built.returncode==0,built.stderr.decode()
            ir.append(subprocess.check_output([*compiler,"ir",src],env=base,timeout=30))
            for s3 in (False,True):
                prefix=label.lower()+"-fixture"
                env={
                    "PLAIN_UPLOAD_BACKEND":"s3",
                    "PLAIN_UPLOAD_S3_ENDPOINT":endpoint,
                    "PLAIN_UPLOAD_S3_BUCKET":"plain-uploads-test",
                    "PLAIN_UPLOAD_S3_PREFIX":prefix,
                    "PLAIN_UPLOAD_S3_REGION":"garage",
                    "PLAIN_UPLOAD_S3_ACCESS_KEY":access,
                    "PLAIN_UPLOAD_S3_SECRET_KEY":secret,
                } if s3 else {}
                folder=work/(label+("-s3" if s3 else "-local"))
                user,jar=visitor()
                with app(binary,folder,env) as url:
                    address=send_photo(user,url)
                fresh=work/(label+"-fresh") if s3 else folder
                with app(binary,fresh,env) as url:
                    with user.open(url+address,timeout=12) as reply:
                        assert reply.headers["Content-Type"]=="image/png" and reply.read()==png
                    other,_=visitor()
                    with other.open(url+"/home",timeout=5):pass
                    refused(lambda:other.open(url+address,timeout=12),404,b"Not found")
                if s3:
                    assert not (folder/".plain-uploads").exists() and not (fresh/".plain-uploads").exists()
                    keys=remote_keys(endpoint,access,secret,prefix)
                    assert len(keys)==1 and keys[0].endswith(address.rsplit("/",1)[1])
                    assert not any(c.value in keys[0] for c in jar if c.name=="plain_id")
                    anonymous=build_opener(ProxyHandler({}))
                    refused(lambda:anonymous.open(endpoint+"/plain-uploads-test/"+keys[0],timeout=7),403,b"")
                else:
                    assert len(list((folder/".plain-uploads").glob("*/*")))==1
                print(f"{label} {'Garage' if s3 else 'local'}: restart preserves owner bytes; second visitor denied; kind/size rejected")
            bad={**env,"PLAIN_UPLOAD_S3_ENDPOINT":"http://storage.invalid"}
            p=subprocess.run([binary],cwd=folder,env=base|bad,capture_output=True,timeout=5)
            assert p.returncode and b"Invalid S3 upload configuration" in p.stderr
            denied=work/(label+"-unavailable")
            # Keep this port bound but not listening: our failure test can't
            # race a neighboring process into receiving any test traffic.
            with socket.socket() as reserved:
                reserved.bind(("127.0.0.1",0))
                unreachable={**env,"PLAIN_UPLOAD_S3_ENDPOINT":f"http://127.0.0.1:{reserved.getsockname()[1]}"}
                with app(binary,denied,unreachable) as url:
                    send_photo(visitor()[0],url,unavailable=True)
            assert not (denied/".plain-uploads").exists()
            print(f"{label}: malformed origin denied; unavailable S3 does not write local files")
        assert ir[0]==ir[1]
        ref=subprocess.run([sys.executable,str(root/"engc.py"),"run",src],
                           env=base|{"PLAIN_UPLOAD_BACKEND":"s3"},capture_output=True,timeout=6)
        assert ref.returncode and b"S3 uploads require a native app build" in ref.stderr
        print("Both native frontends emitted identical IR; no local copy for S3; Garage authenticated object proven")
