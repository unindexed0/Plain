import os
import subprocess

def run(tool, *args, ok=True, env=None):
    r = subprocess.run([*tool, *map(str,args)], capture_output=True, text=True, timeout=90,
                       env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1") | (env or {}))
    assert (r.returncode == 0) == ok, (tool, args, r.returncode, r.stderr)
    return r
