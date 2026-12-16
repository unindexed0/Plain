"""Actual stock incremental and mixed regressions share the same compiler build."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

root=Path(__file__).resolve().parents[1]
compilers=[[sys.executable,str(root/"engc.py")],
           [os.getenv("PLAIN_PREVIEW_RUST",str(root/"target-fast/debug/plain"))]]
for compiler in compilers:
    with tempfile.TemporaryDirectory() as d:
        d=Path(d); cache=d/"cache"; cache.mkdir(mode=0o700)
        source=d/"app.eng"; binary=d/"app"
        env=dict(os.environ,PLAIN_OBJECT_CACHE=str(cache),PLAIN_NO_UPDATE_CHECK="1")
        def edit(value):
            source.write_text(f"to find points, give back {value}.\nto find total, give back points.\nsay total.\n")
        def invoke(*args):
            p=subprocess.run([*compiler,*args],cwd=d,env=env,capture_output=True,text=True,timeout=180)
            assert p.returncode==0,(p.stdout,p.stderr)
            return p
        def build(expected):
            result=invoke("build","app.eng","--incremental","-o","app")
            assert subprocess.check_output([binary],cwd=d,env=env,text=True,timeout=10)==str(expected)+"\n"
            m=re.search(r"incremental objects: built (\d+), reused (\d+)",result.stderr)
            assert m,result.stderr
            return tuple(map(int,m.groups()))
        edit(7)
        check=invoke("check","app.eng","--incremental")
        assert "incremental check: checked" in check.stderr,check.stderr
        cold=build(7); warm=build(7)
        assert cold[0]>0 and warm==(0,sum(cold)),(cold,warm)
        edit(9)
        edited=build(9)
        assert 0<edited[0]<cold[0] and edited[1]>0,(cold,edited)
        print("PASS paired cache public smoke:",compiler,cold,warm,edited,flush=True)
