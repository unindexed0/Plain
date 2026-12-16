"""Real console/core/thread acceptance, using a patched native plain on Linux."""
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import time

root=Path(__file__).resolve().parents[1]
fixture=root/"tests"/"parallel_debug"
plain=Path(sys.argv[1]).resolve()
expected=(fixture/"main.expected").read_bytes()
base=os.environ|{"PATH":str(plain.parent)+":"+os.environ["PATH"],"PLAIN_WORKERS":"3",
                 "PLAIN_QUEUE_LIMIT":"0","GC_MARKERS":"1","PLAIN_NO_UPDATE_CHECK":"1"}
for key in ("PLAIN_EXPERIMENTAL_SCALAR_STEPS","PLAIN_EXPERIMENTAL_TIMER",
            "PLAIN_EXPERIMENTAL_NESTED_CANCEL","PLAIN_LIST_PROFILE_LINE",
            "PLAIN_EXPERIMENTAL_CHANNELS","PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS","PLAIN_EXPERIMENTAL_HTTP","PLAIN_UNIT_COVERAGE"):
 base.pop(key,None)
prompt=b"(plain) "

class Terminal:
 def __init__(self,command,flag,workers="3",extra=None):
  self.proc=subprocess.Popen(command,cwd=fixture,env=base|{"PLAIN_EXPERIMENTAL_PARALLEL_DEBUG":flag,"PLAIN_WORKERS":workers}|(extra or {}),
          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
  self.parts=bytearray()
  self.sel=selectors.DefaultSelector()
  self.sel.register(self.proc.stderr,selectors.EVENT_READ)
 def until(self,marker=prompt,timeout=18):
  deadline=time.monotonic()+timeout
  while marker not in self.parts:
   assert self.sel.select(max(0,deadline-time.monotonic())),self.parts
   data=os.read(self.proc.stderr.fileno(),4096)
   assert data,self.parts
   self.parts.extend(data)
  before,_,after=self.parts.partition(marker)
  self.parts=bytearray(after)
  return before.decode()
 def send(self,cmd):
  self.proc.stdin.write((cmd+"\n").encode());self.proc.stdin.flush()
 def finish(self,want=expected):
  out,err=self.proc.communicate(timeout=8)
  assert self.proc.returncode==0,(out,err,self.parts)
  assert out==want,(out,err)
  return bytes(self.parts)+err
 def close(self):
  self.sel.close()
  if self.proc.poll() is None:
   os.killpg(self.proc.pid,signal.SIGKILL)
   self.proc.wait()

def parallel(command,label):
 t=Terminal(command,"1")
 try:
  t.until()
  t.send("break work.eng:2")
  assert "existing source file" in t.until()
  t.send("break quick/work.eng:2")
  assert "Breakpoint quick/work.eng:2" in t.until()
  t.send("continue")
  stopped=t.until()
  m=re.search(r"task (\d+) stopped at .*?/quick/work\.eng:2",stopped)
  assert m,stopped
  second=int(m[1])
  deadline=time.monotonic()+1.5
  while True:
   t.send("tasks")
   listing=t.until()
   first=re.search(r"task (\d+) waiting for task (\d+) at .*?/slow/work\.eng:3",listing)
   if first:break
   assert time.monotonic()<deadline,listing
   time.sleep(.015)
  left,child=map(int,first.groups())
  assert len({0,left,child,second})==4,listing
  assert re.search(rf"task {second} stopped at .*?/quick/work\.eng:2",listing),listing
  t.send(f"where {left}")
  stack=t.until()
  assert f"task {left} waiting" in stack and 'in "find delayed of a number"' in stack,stack
  t.send(f"where {second}")
  stack2=t.until()
  assert f"task {second} stopped" in stack2 and 'in "find quick of a number"' in stack2,stack2
  t.send("continue")
  end=t.finish().decode()
  assert all(re.search(rf"task {job} done",end) for job in (0,left,child,second)),end
  print(f"{label}: stopped #{second}; #{left} waiting for #{child}; separate stack snapshots; all tasks done")
 finally:t.close()

native=[str(plain),"debug","main.eng"]
t=Terminal(native,"0",extra={"PLAIN_EXPERIMENTAL_HTTP":"1"})
try:
 t.until();t.send("continue");end=t.finish()
 assert not re.search(rb"task \d+ ",end),end
finally:t.close()
print("default sequential native debugger: 11, 12")
inline=Terminal([str(plain),"debug","inline.eng"],"1",workers="1")
try:
 inline.until();inline.send("continue");end=inline.finish(b"11\n")
 assert re.search(rb"task 1 done",end) and not re.search(rb"task 2 ",end),end
finally:inline.close()
print("one-worker preview fallback: nested child ran inline and completed")
reference=[sys.executable,str(root/"engc.py"),"debug","main.eng"]
parallel(native,"Rust native")
parallel(reference,"Python delegated native")
for frontend in (native,reference):
 for flag,value in (("PLAIN_EXPERIMENTAL_SCALAR_STEPS","1"),("PLAIN_EXPERIMENTAL_TIMER","1"),
                    ("PLAIN_EXPERIMENTAL_CHANNELS","1"),("PLAIN_EXPERIMENTAL_NESTED_CANCEL","parent-only"),
                    ("PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS","5"),("PLAIN_EXPERIMENTAL_HTTP","1"),("PLAIN_LIST_PROFILE_LINE","2"),
                    ("PLAIN_UNIT_COVERAGE","1")):
  p=subprocess.run(frontend,cwd=fixture,
      env=base|{"PLAIN_EXPERIMENTAL_PARALLEL_DEBUG":"1",flag:value},
      stdin=subprocess.DEVNULL,capture_output=True,timeout=8)
  assert p.returncode!=0 and b"does not combine with other task or instrumentation" in p.stderr,(flag,p)
print("both entry points reject every conflicting task/instrumentation preview before a console starts")
