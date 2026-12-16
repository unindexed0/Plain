"""05.10 paired actual CLI/HTTP regression; uses a temporary 100k-row database."""
from contextlib import closing
from queue import Queue
from threading import Thread
from urllib.parse import urlencode
import http.client
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from plainc.db_page import statements
APP=ROOT/"examples"/"web"/"order-pages.eng"
PY=[sys.executable,str(ROOT/"engc.py")]
RS=[os.getenv("PLAIN_PAGE_RUST",str(ROOT/"target-fast"/"debug"/"plain"))]
env=dict(os.environ,PLAIN_NO_UPDATE_CHECK="1")

def cmd(prefix,*args,cwd):
    p=subprocess.run([*prefix,*args],cwd=cwd,env=env,capture_output=True,text=True,timeout=180)
    assert p.returncode==0,(p.stdout,p.stderr)
    return p.stdout

def seed(path):
    with closing(sqlite3.connect(path)) as sql,sql:
        sql.executescript("CREATE TABLE orders (_id INTEGER PRIMARY KEY, priority INTEGER NOT NULL,"
                          "status TEXT NOT NULL, reference TEXT);"
                          "CREATE INDEX seek_orders ON orders(status,priority,_id);")
        sql.executemany("INSERT INTO orders VALUES(?,?,?,?)",
                       ((i,2 if i<=99975 else 3,"Assigned" if i%5 else "Done",f"R{i}")
                        for i in range(1,100006)))
        sql.executemany("INSERT INTO orders VALUES(?,?,?,?)",
                        [(100006,sqlite3.Binary(b"blob"),"Assigned","bad blob"),
                         (100007,float("inf"),"Assigned","bad infinity")])


def indexed_budget(database):
    with closing(sqlite3.connect(database)) as sql:
        first,later=statements("orders","priority","status","ASC",True)
        n=[0]
        def step():
            n[0]+=1
            return 0
        args=("Assigned",2,99968,50)
        plans=[r[3] for r in sql.execute("EXPLAIN QUERY PLAN "+first,args)]
        assert any("seek_orders" in p and ("rowid>?" in p or "_id>?" in p) for p in plans),plans
        sql.set_progress_handler(step,1)
        tail=sql.execute(first,args).fetchall()
        later_rows=sql.execute(later,("Assigned",2,50-len(tail))).fetchall()
        assert len(tail)+len(later_rows)==29 and n[0]<5000,n
        print("PASS authored SQL split indexed seek near 100k tied rows:",n[0],"VM ops",flush=True)

def exercise(command,root,reject=None):
    ready=Queue()
    errors=[]
    with subprocess.Popen(command,cwd=root,env=dict(env,PORT="0",PLAIN_WEB_EXIT_AFTER="30",
                          PLAIN_WORKERS="1",GC_MARKERS="1",PLAIN_LOG_LEVEL="off"),
                          stderr=subprocess.PIPE,stdout=subprocess.DEVNULL,text=True) as p:
        def drain():
            for line in p.stderr:
                errors.append(line)
                if line.startswith("The site is running at http://localhost:"):
                    ready.put(int(line.strip().rsplit(":",1)[1]))
        reader=Thread(target=drain,daemon=True);reader.start()
        try:
            port=ready.get(timeout=20)
            def fetch(route="/orders",status="Assigned",after=None,want=200):
                query={"status":status}
                if after:
                    query.update(priority=after["priority"],key=after["_id"])
                with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=10)) as c:
                    c.request("GET",route+"?"+urlencode(query))
                    out=c.getresponse(); body=out.read()
                    assert out.status==want,(route,out.status,body,errors)
                    return json.loads(body) if want==200 else body
            if reject is not None:
                assert reject in fetch(want=500)
                return
            wanted=[i for i in range(1,100006) if i%5]
            ids=lambda page:[x["_id"] for x in page]
            first=fetch(); second=fetch(after=first[-1]); third=fetch(after=second[-1])
            assert ids(first+second+third)==wanted[:150]
            rev=fetch("/recent"); rev_next=fetch("/recent",after=rev[-1])
            assert ids(rev+rev_next)==wanted[::-1][:100]
            deep=fetch(after={"priority":2,"_id":99968})
            assert ids(deep)==[i for i in wanted if i>99968] and len(deep)==29
            assert fetch(after=deep[-1])==[]
            assert ids(fetch(status="Done"))==list(range(5,251,5))
            assert fetch(status="Assigned' OR 1=1 --")==[]
            assert b"number" in fetch(after={"priority":2,"_id":"bad"},want=500)
            return first,second,third,rev,rev_next,deep
        finally:
            if p.poll() is None: p.kill()
            p.wait(timeout=10);reader.join(timeout=10)
            assert not reader.is_alive()

def controls(command,base):
    with tempfile.TemporaryDirectory(dir=base) as d:
        root=Path(d); db=root/"orders.db"
        exercise(command,root,b"unable to open database")
        assert not db.exists()
        with closing(sqlite3.connect(db)) as sql,sql:
            sql.execute("CREATE TABLE orders (_id INTEGER, priority INTEGER, status TEXT)")
            sql.executemany("INSERT INTO orders VALUES (?,?,?)",[(1,0,"Assigned"),(1,0,"Assigned")])
        before=db.read_bytes()
        exercise(command,root,b"INTEGER PRIMARY KEY named _id")
        assert db.read_bytes()==before

def stock_controls(compiler,root):
    path=root/"scope.eng"
    page='run the page "orders" on "orders.db" by "priority" ascending with "status", "Assigned" and remember the rows as rows.'
    def reject(source,reason,extra=None):
        path.write_text(source)
        p=subprocess.run([*compiler,"check",str(path)],cwd=root,env=dict(env,**(extra or {})),
                         capture_output=True,text=True,timeout=30)
        assert p.returncode!=0 and reason in p.stderr and not p.stdout,p
    reject(page.replace("orders.db","postgresql://localhost/synthetic"),"database pathname")
    reject('remember everything in "postgresql://localhost/synthetic".\n'+APP.read_text(),
           "outside scoped storage")
    workspace=(ROOT/"examples"/"workspaces"/"dispatch.eng").read_text()
    reject(workspace+'\nwhen someone opens "/pages"\n  '+page+'\n  reply rows.\nthat\'s all.\n',
           "outside scoped storage")
    atomic=(ROOT/"tests"/"atomic_dispatch_preview.eng").read_text().replace(
       'add a new journal with entry "bad" to the journals.',
       'add a new journal with entry "bad" to the journals.\n      '+page,1)
    reject(atomic,"in-memory mutations without calls",{"PLAIN_EXPERIMENTAL_ATOMIC_KEPT":"1"})
    path.write_text('run the query "SELECT 1" on "postgresql://localhost/synthetic" and remember the rows as rows.\nsay rows.\n')
    ir=cmd(compiler,"ir",str(path),cwd=root)
    assert "call ptr @pl_db_query_at(" in ir and "call ptr @pl_db_page(" not in ir
    cache=root/"closed-cache"
    cache.mkdir(mode=0o700,exist_ok=True)
    fallback=subprocess.run([*compiler,"check",str(APP),"--incremental"],cwd=root,
                            env=dict(env,PLAIN_OBJECT_CACHE=str(cache)),capture_output=True,text=True,timeout=30)
    assert fallback.returncode==0 and "incremental check: stock fallback" in fallback.stderr,fallback
    print("PASS scope/atomic rejection, stock PostgreSQL lowering and cache fallback",flush=True)

with tempfile.TemporaryDirectory() as d:
    root=Path(d); db=root/"orders.db"; seed(db)
    original=db.read_bytes()
    indexed_budget(db)
    baseline=exercise([*PY,"run",str(APP)],root)
    assert db.read_bytes()==original
    controls([*PY,"run",str(APP)],root)
    print("PASS reference HTTP app + missing/invalid database rejection",flush=True)
    for mode in ("core","explain"):
        assert cmd(PY,mode,str(APP),cwd=root)==cmd(RS,mode,str(APP),cwd=root)
    for name, compiler in ("python",PY),("rust",RS):
        stock_controls(compiler,root)
        cmd(compiler,"check",str(APP),cwd=root)
        ir=cmd(compiler,"ir",str(APP),cwd=root)
        assert ir.count("call ptr @pl_db_page(")==4
        assert "call ptr @pl_db_rows(" not in ir and "call ptr @pl_db_query(" not in ir and "call ptr @pl_db_query_at(" not in ir
        binary=root/(name+"-app")
        cmd(compiler,"build",str(APP),"-o",str(binary),cwd=root)
        assert exercise([binary],root)==baseline and db.read_bytes()==original
        assert exercise([binary],root)==baseline and db.read_bytes()==original
        controls([str(binary)],root)
        formatted=root/(name+".eng"); formatted.write_bytes(APP.read_bytes())
        cmd(compiler,"fmt",str(formatted),cwd=root)
        cmd(compiler,"check",str(formatted),cwd=root)
        print(f"PASS {name} native HTTP app + restart, bounded index, fmt/check and schema guards",flush=True)
    assert (root/"python.eng").read_bytes()==(root/"rust.eng").read_bytes()
    assert not (root/"plain.lock").exists()
