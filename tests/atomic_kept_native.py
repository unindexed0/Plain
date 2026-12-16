import os, re, socket, sqlite3, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plainc.app_tests import Visitor
SQL = """
CREATE TABLE deliveries(_id INTEGER PRIMARY KEY, _order REAL NOT NULL, courier TEXT);
INSERT INTO deliveries VALUES(1,1,'Unassigned');
CREATE TABLE journals(_id INTEGER PRIMARY KEY, _order REAL NOT NULL, entry TEXT);
CREATE TABLE audit(courier TEXT);
CREATE TRIGGER audit_delivery AFTER UPDATE ON deliveries BEGIN
  INSERT INTO audit VALUES(new.courier);
END;
CREATE TRIGGER reject_journal BEFORE INSERT ON journals WHEN new.entry='bad' BEGIN
  SELECT CASE WHEN (SELECT courier FROM deliveries WHERE _id=1) != 'Rejected Courier'
    THEN RAISE(FAIL,'assignment was not staged before the rejected journal') END;
  SELECT RAISE(FAIL,'journal rejected');
END;
CREATE TRIGGER require_assignment BEFORE INSERT ON journals WHEN new.entry='good'
 AND (SELECT courier FROM deliveries WHERE _id=1) != 'Successful Courier' BEGIN
  SELECT RAISE(FAIL,'assignment and journal were not written in order');
END;
"""
def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]

def rows(path):
    with sqlite3.connect(path) as db:
        return [db.execute(s).fetchall() for s in (
            "SELECT courier FROM deliveries", "SELECT entry FROM journals", "SELECT courier FROM audit")]

def test(command, cwd, env):
    addr=port()
    with (cwd/"app.log").open("wb") as log:
        proc=subprocess.Popen(command,cwd=cwd,env=dict(env,PORT=str(addr)),stdout=log,stderr=log)
        try:
            v=Visitor(addr)
            for _ in range(100):
                if proc.poll() is not None: raise AssertionError((proc.returncode,(cwd/"app.log").read_text()))
                try: v.open("/home"); break
                except ConnectionRefusedError:time.sleep(.02)
            else: raise AssertionError((cwd/"app.log").read_text())
            yield v
        finally:
            proc.terminate()
            proc.wait(timeout=5)

from contextlib import contextmanager
test=contextmanager(test)
def tap(v,name):
    assert f'formaction="/tap/{name}"' in v.page
    v.open(f"/tap/{name}",{"_back":"/home"})

def run(cli, label, interpreted=False, legacy=False):
    with tempfile.TemporaryDirectory() as d:
        work=Path(d)
        dbpath=work/"dispatch.db"
        with sqlite3.connect(dbpath) as db: db.executescript(SQL)
        env=dict(os.environ,PLAIN_EXPERIMENTAL_ATOMIC_KEPT="0" if legacy else "1",PLAIN_NO_UPDATE_CHECK="1")
        src=ROOT/"tests/atomic_dispatch_preview.eng"
        if interpreted:
            command=[*cli,"run",str(src)]
        else:
            ir=subprocess.check_output([*cli,"ir",src],cwd=work,env=env)
            assert ir.count(b"call void @pl_db_keep_pair(")==(0 if legacy else 2)
            exe=work/"app"
            subprocess.run([*cli,"build",src,"-o",exe],cwd=work,env=env,timeout=120,check=True)
            command=[exe]

        with test(command,work,env) as v:
            assert "Unassigned" in v.page
            if not legacy: tap(v,"reject")
            if not legacy: assert "database: Unassigned" in v.page and "journal rejected" in v.page and "Rejected Courier" not in v.page, (v.page.partition("<main>")[2].partition("</main>")[0],rows(dbpath))
            # Audit catches an early partial COMMIT even if a later flush compensates the visible row.
            assert rows(dbpath)==[[("Unassigned",)],[],[]],rows(dbpath)
        with test(command,work,env) as v:
            assert "Unassigned" in v.page and "Rejected Courier" not in v.page
            if not legacy: tap(v,"reject")
            if not legacy: assert "database: Unassigned" in v.page and "journal rejected" in v.page
            assert rows(dbpath)==[[("Unassigned",)],[],[]],rows(dbpath)
            tap(v,"assign")
            assert "Successful Courier" in v.page and ">good<" in v.page,(v.page.partition("<main>")[2].partition("</main>")[0],rows(dbpath))
            assert rows(dbpath)==[[("Successful Courier",)],[("good",)],[("Successful Courier",)]],rows(dbpath)
        with test(command,work,env) as v:
            assert "Successful Courier" in v.page and ">good<" in v.page
            assert rows(dbpath)==[[("Successful Courier",)],[("good",)],[("Successful Courier",)]]
        print(label,":", "stock success survives restart" if legacy else "trigger failure rewinds alias and never commits; same-process retry and restart passed",flush=True)

def negative(cli):
    source=(ROOT/"tests/atomic_dispatch_preview.eng").read_text()
    cases=[
      (source.replace('journals in the database "dispatch.db"','journals in the database "other.db"'),
       "same persistent database"),
      (source.replace('add a new journal with entry "bad" to the journals.',
                       'add a new journal with entry "bad" to the journals.\n      say "outside transaction".'),
       "in-memory mutations without calls or early exit"),
    ]
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/"negative.eng"
        for bad,expected in cases:
            p.write_text(bad)
            env=dict(os.environ,PLAIN_EXPERIMENTAL_ATOMIC_KEPT="1",PLAIN_NO_UPDATE_CHECK="1")
            r=subprocess.run([*cli,"ir",str(p)],env=env,text=True,capture_output=True,timeout=10)
            assert r.returncode==1 and not r.stdout and expected in r.stderr,(cli,r)
    print(cli[-1],": cross-database and irreversible-effect admission rejected",flush=True)

python=[sys.executable,str(ROOT/"engc.py")]
negative(python)
run(python,"Python interpreter",True)
run(python,"Python native")
run(python,"Python native legacy",legacy=True)
if len(sys.argv)>1:
    rust=[str(Path(sys.argv[1]).resolve())]
    negative(rust)
    run(rust,"Rust native")
    run(rust,"Rust native legacy",legacy=True)
