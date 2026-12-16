"""Run in a scratch directory with the path to a patched native Rust plain."""
import json, os, subprocess, sys, tempfile
from pathlib import Path
tree=Path(__file__).resolve().parents[1]
sandbox=tempfile.TemporaryDirectory(prefix="plain-channel-test-")
root=Path(sandbox.name)
src=tree/"tests"/"channel_fifo_preview.eng"
baseline=src.read_text(); expect=src.with_suffix(".expected").read_bytes()
frontends={"python":[sys.executable,str(tree/"engc.py")],"rust":[str(Path(sys.argv[1]).resolve())]}
env={**os.environ,"PLAIN_EXPERIMENTAL_CHANNELS":"1","PLAIN_WORKERS":"1","GC_MARKERS":"1","PLAIN_QUEUE_LIMIT":"0"}
off={**env,"PLAIN_EXPERIMENTAL_CHANNELS":"0"}
def invoke(prefix,*args,flags=env):
 return subprocess.run([*prefix,*map(str,args)],env=flags,capture_output=True,timeout=40)
def check(prefix,path,flags=env):
 p=invoke(prefix,"check",path,"--json",flags=flags)
 return p.returncode,json.loads(p.stdout)
ordinary=root/"ordinary.eng";ordinary.write_text("say 42.\n")
bad_cases=[
 ("text",baseline.replace("[0, 11, 22]",'["text"]'),5,"Expected Int channel payload, got Text."),
 ("bool",baseline.replace("[0, 11, 22]","[yes]"),5,"Expected Int channel payload, got Bool."),
 ("close_sender",baseline.replace("close channel inbox.","close channel tx."),8,"Only the original channel binding may close it."),
 ("close_receiver",baseline.replace("close channel inbox.","close channel rx."),8,"Only the original channel binding may close it."),
 ("ambiguous",baseline.replace("take sender tx from inbox.","take sender tx from inbox from rx."),3,"Declare the sender from the original channel binding."),
 ("duplicate",baseline.replace("take sender tx from inbox.","take sender inbox from inbox."),3,"Channel unit binding is already declared."),
 ("role",baseline.replace("producer from tx","producer from rx"),5,"Start a sender with a literal list through its sender binding."),
 ("alias",baseline.replace("close channel inbox.","set escaped to inbox."),8,"Only the original channel binding may close it."),
 ("capacity",baseline.replace("capacity 1.","capacity 0."),2,"Channel capacity must be from 1 to 1048576."),
]
irs=[]
for key,prefix in frontends.items():
 rc,val=check(prefix,src);assert rc==0 and val["ok"]
 rc,val=check(prefix,src,off);assert rc!=0 and not val["ok"]
 rc,val=check(prefix,src,{**env,"PLAIN_EXPERIMENTAL_NESTED_CANCEL":"parent-only"})
 assert rc!=0 and val["message"]=="Channel units do not use the nested cancellation preview."
 a=invoke(prefix,"ir",ordinary,flags=off);b=invoke(prefix,"ir",ordinary)
 assert a.returncode==b.returncode==0 and a.stdout==b.stdout
 p=invoke(prefix,"ir",src);assert p.returncode==0
 ambient=invoke(prefix,"ir",src,flags={**env,"PLAIN_EXPERIMENTAL_HTTP":"1"})
 assert ambient.returncode==0 and ambient.stdout==p.stdout
 assert b"pl_job_start_http_probe" not in ambient.stdout
 irs.append(p.stdout)
 assert b"pl_channel_new(i32 0, i64 1, ptr %close)" in p.stdout
 for name,bad,line,message in bad_cases:
  path=root/(name+".eng");path.write_text(bad)
  rc,val=check(prefix,path)
  assert rc!=0 and val=={"ok":False,"file":path.name,"line":line,"message":message,"ambiguous":False},(key,rc,val)
  if name in ("text","bool"):
   out=root/(key+"-rejected")
   p=invoke(prefix,"build",path,"-o",out)
   assert p.returncode and not out.exists() and message.encode() in p.stderr
 out=root/(key+"-channel")
 p=invoke(prefix,"build",src,"-o",out,flags={**env,"PLAIN_EXPERIMENTAL_HTTP":"1"});assert p.returncode==0,p.stderr
 p=subprocess.run([out],env=env,timeout=5,capture_output=True)
 assert p.returncode==0 and p.stdout==expect,(p.stdout,p.stderr)
 print(f"{key}: real CLI check/ir/build, 9 typed/ownership/syntax negatives, capacity 1 FIFO and EOF, stock ordinary IR unchanged")
assert irs[0]==irs[1]
print("Python and Rust emitted byte-identical channel LLVM IR")
