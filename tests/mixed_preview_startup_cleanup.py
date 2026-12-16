"""Remove the DB enrollment from one REAL sealed launch and verify teardown."""
from contextlib import redirect_stdout
import errno
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import engc

full=(ROOT/"tests"/"fixtures"/"mixed-preview-notes.eng").read_text()
source=full[:full.index('test "Mismatch"')]
manifest='{"notes":[{"name":"First","code":"A"}],"state":"initial file seed"}'
seen=[]
popen=subprocess.Popen

def launch(args,*pos,**kwargs):
    if os.fspath(args[0]).startswith("/proc/self/fd/"):
        env=dict(kwargs["env"])
        dbfd=int(env.pop("PLAIN_PRIVATE_NOTES_FD"))
        all_fds.append(dbfd)
        kwargs["env"]=env
        kwargs["pass_fds"]=tuple(fd for fd in kwargs["pass_fds"]
                                 if fd != dbfd)
        p=popen(args,*pos,**kwargs)
        seen.append((p,tuple(kwargs["pass_fds"]),Path(kwargs["cwd"])))
        return p
    return popen(args,*pos,**kwargs)

all_fds=[]
with tempfile.TemporaryDirectory() as d:
    t=Path(d); app=t/"app.eng"; app.write_text(source)
    with patch.object(subprocess,"Popen",launch), redirect_stdout(io.StringIO()) as out:
        assert engc.main(["test",str(app),"--mixed-fixtures-preview",manifest])==1
    assert "FAIL First" in out.getvalue() and "preview app did not start" in out.getvalue()
assert len(seen)==1
child,fds,cwd=seen[0]
assert child.returncode is not None and child.stderr.closed and not cwd.exists()
for fd in (*fds,*all_fds):
    try: os.fstat(fd)
    except OSError as e: assert e.errno==errno.EBADF
    else: raise AssertionError("descriptor leaked after failed enrollment")
print("PASS: real sealed startup rejection reaped and closed all three descriptors")
