"""Native 06.12 acceptance with actual process kill, restart and Plain handler."""
from pathlib import Path
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

root=Path(__file__).resolve().parents[1]
rust=Path(sys.argv[1]).resolve(strict=True)
fixture=root/"examples/durable_invoice.eng"
want={"recipient":"Alfa","amount":1250,"total":1275}
env=os.environ|{"PLAIN_EXPERIMENTAL_DURABLE_QUEUE":"1","PLAIN_NO_UPDATE_CHECK":"1"}
off={**env,"PLAIN_EXPERIMENTAL_DURABLE_QUEUE":"0"}
payload='{"recipient":"Alfa","amount_cents":1250}'
for label, cmd in (("Python",[sys.executable,str(root/"engc.py")]),("Rust",[str(rust)])):
    with tempfile.TemporaryDirectory(prefix="plain-durable-") as work:
        work=Path(work)
        state=work/"operator"
        binary=work/"invoice"
        src=work/"slow_invoice.eng"
        # Deliberately leave the real worker in its committed, observable lease.
        src.write_text("wait 500 milliseconds.\n"+fixture.read_text())
        subprocess.run([*cmd,"build",str(src),"-o",str(binary)],env=env,check=True,timeout=90,capture_output=True)
        proposed=subprocess.run([binary],input=b'{"recipient":"Alfa","amount":1250,"category":"invoice"}\n',
                                env=env,check=True,timeout=2,capture_output=True)
        assert json.loads(proposed.stdout)==want
        prefix=[*cmd,"queue","--state",str(state)]

        def queue(*args, fail=None, settings=env):
            p=subprocess.run([*prefix,*map(str,args)],env=settings,capture_output=True,timeout=8)
            if fail:
                assert p.returncode and fail.encode() in p.stderr and not p.stdout,p
                return
            assert p.returncode==0,p
            return json.loads(p.stdout)

        queue("init",fail="Set PLAIN_EXPERIMENTAL_DURABLE_QUEUE=1",settings=off)
        assert not state.exists()
        assert queue("init")=={"initialized":True}
        state.chmod(0o755)
        queue("list","dead",fail="Access denied")
        state.chmod(0o700)
        state.rename(work/"owned-directory")
        state.symlink_to(work/"owned-directory",target_is_directory=True)
        queue("list","dead",fail="Access denied")
        state.unlink()
        (work/"owned-directory").rename(state)
        job=queue("enqueue","invoice","billing-1",payload)["id"]
        assert queue("enqueue","invoice","billing-1",payload)["id"]==job
        queue("enqueue","invoice","billing-1",payload.replace("1250","1251"),fail="different input")
        opts=("work","--once","--lease-ms","1000","--handler-timeout-ms","800",
              "--retry-ms","0","--handler",binary)
        killed=subprocess.Popen([*prefix,*map(str,opts)],env=env,stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,start_new_session=True)
        detected=False
        try:
            limit=time.monotonic()+2
            while time.monotonic()<limit:
                seen=queue("list","leased")
                if len(seen)==1 and seen[0]["id"]==job and seen[0]["attempts"]==1:
                    detected=True;break
                if killed.poll() is not None: break
                time.sleep(.015)
            assert detected and killed.poll() is None,"worker never exposed a committed in-flight lease"
            os.killpg(killed.pid,signal.SIGKILL)
        finally:
            if killed.poll() is None:
                os.killpg(killed.pid,signal.SIGKILL)
            killed.communicate(timeout=3)
        assert queue("invoices")==[]
        limit=time.monotonic()+3
        while True:
            handled=queue(*opts)
            if handled["id"] is not None:break
            assert time.monotonic()<limit,"expired worker lease was not recovered"
            time.sleep(.035)
        assert handled["state"]=="done" and handled["id"]==job,handled
        done=queue("list","done")
        assert len(done)==1 and done[0]["attempts"]==2
        first=queue("invoices")
        assert len(first)==1 and first[0]["invoice"]==want and first[0]["id"]==handled["invoice"]
        assert queue("replay-invoice","billing-1")=={"id":job,"state":"ready"}
        assert queue(*opts)["invoice"]==first[0]["id"]
        assert queue("invoices")==first
        failed=queue("enqueue","invoice-awaiting-approval","billing-2",payload,"--attempts","2")["id"]
        assert queue(*opts)=={"id":failed,"state":"ready","attempts":1}
        assert queue(*opts)=={"id":failed,"state":"dead","attempts":2}
        dead=queue("list","dead")
        assert [(row["id"],row["attempts"],row["last_error"]) for row in dead]==[
            (failed,2,"handler did not produce an invoice")]
        assert queue("invoices")==first
        print(label+": committed lease survived killed worker, restart retried, authored replay kept one invoice, dead letter visible, access denied by OS mode/symlink")
