"""Live two-native-server cache verification: SQLite authority, scoped Redis, failure and fallback."""
from contextlib import contextmanager, closing
import json, os, re, secrets, sqlite3, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.parse import urlencode

from test_workspaces import Browser, FORM, NORTH, SOUTH, SAM, free_port

APP_PATH="/api/orders/A1"
PROOFS={key:secrets.token_urlsafe(32) for key in (NORTH,SOUTH,SAM)}
TABLE="_plain_workspace_status_v1"


@contextmanager
def child(cmd,cwd,env):
    log=Path(cwd)/(Path(cmd[0]).stem+"-"+secrets.token_hex(3)+".log")
    with log.open("wb") as f:
        p=subprocess.Popen(cmd,cwd=cwd,env={**os.environ,**env},stdout=f,stderr=f)
        try:
            yield p
        finally:
            if p.poll() is None:
                p.terminate()
                try:p.wait(5)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            if p.returncode not in (0,-15):
                print(log.read_text(),file=sys.stderr)


def until(fn):
    for _ in range(200):
        try:
            if fn():return
        except (ConnectionRefusedError,subprocess.CalledProcessError): pass
        time.sleep(.025)
    raise AssertionError("service readiness timed out")


def switch(browser, workspace, proof):
    status,_,answer=browser.select(workspace,proof)
    assert status==200,answer
    return json.loads(answer)["epoch"]


def check(browser,status,value=None):
    code,_,body=browser.get(APP_PATH)
    assert code==status,(code,body)
    if value is not None:
        assert json.loads(body)["status"]==value,body


def main():
    py, rust, server, cli = [str(Path(v).resolve()) for v in sys.argv[1:]]
    # Debian's redis-server is a symlink to its multicall binary; preserve argv basename.
    server = os.path.abspath(sys.argv[3])
    password=secrets.token_hex(24)
    with tempfile.TemporaryDirectory() as directory:
        db=Path(directory)/"statuses.sqlite3"
        rport,a,b,c=(free_port() for _ in range(4))
        env={**PROOFS,"PLAIN_WORKSPACE_DATABASE":str(db),"PLAIN_WORKSPACE_NAMESPACE":"cache-test",
             "PLAIN_WORKSPACE_REDIS":f"127.0.0.1:{rport}","PLAIN_WORKSPACE_REDIS_PASSWORD":password,
             "PLAIN_NO_UPDATE_CHECK":"1","TMPDIR":directory}
        def redis(*args):
            p=subprocess.run([cli,"-p",str(rport),"--raw",*args],
                env={**os.environ,"REDISCLI_AUTH":password},check=True,capture_output=True,text=True,timeout=3)
            return p.stdout.removesuffix("\n")
        def scope_status(value):
            with closing(sqlite3.connect(db)) as s:
                return s.execute(f"SELECT scope,revision FROM {TABLE} WHERE value=?",(value,)).fetchone()
        def cache_key(value):
            scope,revision=scope_status(value)
            return f"plain:workspace:v1:{scope}:{revision}"
        with child([server,"--bind","127.0.0.1","--protected-mode","yes","--port",str(rport),
                    "--save","","--appendonly","no","--requirepass",password],directory,{}) as redis_p:
            until(lambda:redis("PING")=="PONG")
            with child([py],directory,{**env,"PORT":str(a)}),child([rust],directory,{**env,"PORT":str(b)}):
                for port in (a,b):
                    until(lambda:Browser(port).get("/health")[0]==200)
                    api = json.loads(Browser(port).get("/openapi.json")[2])["paths"]
                    for route, operation in (("/api/orders","get"),("/api/orders/{id}","get"),
                                             ("/api/orders/{id}","patch"),("/workspace/events/{epoch}","get")):
                        assert "503" in api[route][operation]["responses"]
                writer, reader, watcher, sam, outsider = [Browser(port) for port in (a,b,b,b,b)]
                for member in (writer,reader,watcher):
                    member.signup("alex@example.com") if member is not watcher else member.signin("alex@example.com")
                sam.signup("sam@example.com")
                outsider.signup("outsider@example.com")
                wa=switch(writer,"north",PROOFS[NORTH])
                rb=switch(reader,"north",PROOFS[NORTH])
                sb=switch(watcher,"south",PROOFS[SOUTH])
                sm=switch(sam,"south",PROOFS[SAM])
                check(writer,200,"north-ready")
                old=cache_key("north-ready")
                assert redis("GET",old)=="north-ready"
                info=lambda:int(redis("INFO","stats").split("keyspace_hits:")[1].splitlines()[0])
                hits=info()
                check(reader,200,"north-ready")
                assert info()>hits,"peer did not consume a real Redis hit"
                with closing(sqlite3.connect(db)) as lock:
                    lock.execute("BEGIN EXCLUSIVE")
                    before=info()
                    check(reader,503)
                    assert info()==before,"cache used without authoritative revision"
                    lock.rollback()
                check(watcher,200,"south-ready")
                southern=cache_key("south-ready")
                assert old!=southern and redis("GET",southern)=="south-ready"
                before=info()
                check(outsider,403)
                check(sam,404)
                assert sam.patch_epoch(APP_PATH,{"status":"denied"},sm)[0]==404
                assert watcher.patch_epoch(APP_PATH,{"status":"denied"},sb)[0]==403
                assert info()==before,"denied requests read the cache"
                assert redis("SET",old,"corrupted")=="OK"
                check(reader,200,"north-ready")
                assert redis("GET",old)=="north-ready"
                for mode in ("ABORT","IGNORE"):
                    with sqlite3.connect(db) as s:
                        action="RAISE(ABORT,'fixture constraint')" if mode=="ABORT" else "RAISE(IGNORE)"
                        s.execute(f"CREATE TRIGGER deny_update BEFORE UPDATE ON {TABLE} BEGIN SELECT {action}; END")
                    failed=writer.patch_epoch(APP_PATH,{"status":"not-committed"},wa)
                    assert failed[0]==503,failed
                    assert scope_status("not-committed") is None
                    assert redis("GET",old)=="north-ready"
                    check(reader,200,"north-ready")
                    with sqlite3.connect(db) as s:s.execute("DROP TRIGGER deny_update")
                event_id=lambda client,epoch: re.search(r"^id: ([0-9a-f]+)$",client.events(epoch)[2],re.M)[1]
                north_event=event_id(reader,rb)
                south_event=event_id(watcher,sb)
                assert writer.patch_epoch(APP_PATH,{"status":"committed-A"},wa)[0]==200
                assert redis("EXISTS",old)=="0","old generation wasn't deleted after commit"
                assert redis("SET",old,"late-old-refill","PX","30000")=="OK"
                check(reader,200,"committed-A")
                assert redis("GET",cache_key("committed-A"))=="committed-A"
                assert "event: workspace" in reader.events(rb,north_event)[2]
                assert "data:" not in watcher.events(sb,south_event)[2]
                check(watcher,200,"south-ready")
                assert redis("GET",southern)=="south-ready"
                assert reader.patch_epoch(APP_PATH,{"status":"committed-B"},rb)[0]==200
                check(writer,200,"committed-B")
                status,_,html=writer.get("/owned/orders/A1")
                assert status==200 and "committed-B" in html
                token=re.search(r'name="_csrf" value="([^"]+)"',html)[1]
                assert writer.request("POST","/owned/orders/A1",urlencode({"_csrf":token,"value":"form-new"}),FORM)[0]==303
                check(reader,200,"form-new")

                with child([py],directory,{**env,"PLAIN_WORKSPACE_REDIS":"","PORT":str(c)}):
                    until(lambda:Browser(c).get("/health")[0]==200)
                    cold=Browser(c); cold.signup("alex@example.com");switch(cold,"north",PROOFS[NORTH])
                    denied=Browser(c);denied.signup("sam@example.com");switch(denied,"south",PROOFS[SAM])
                    before=info()
                    check(cold,200,"form-new")
                    check(denied,404)
                    assert info()==before,"explicit disabled peer touched Redis"
                redis_p.terminate(); redis_p.wait(5)
                check(reader,200,"form-new")
                check(sam,404)
                check(outsider,403)
                assert writer.patch_epoch(APP_PATH,{"status":"without-redis"},wa)[0]==200
                check(reader,200,"without-redis")
                check(watcher,200,"south-ready")
    print("two deployed peers: real Redis hit and DB authority; tenant/owner isolation; ABORT and IGNORE retained cache;"
          " committed changes and late-refill safety; Redis-down and explicit-disabled durable fallback")


if __name__=="__main__":
    main()
