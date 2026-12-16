"""05.08 real CLI migration, SQLite index/data, and actual app restart."""
from contextlib import closing
from pathlib import Path
from queue import Queue
from threading import Thread
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from plainc import db_migrations, db_renames
from plainc.app_tests import Visitor, form_values

APP=ROOT/"tests"/"fixtures"/"rename_district.eng"
PY=[sys.executable,str(ROOT/"engc.py")]
RS=[os.getenv("PLAIN_RENAME_RUST",str(ROOT/"target-fast"/"debug"/"plain"))]
ENV=dict(os.environ,PLAIN_NO_UPDATE_CHECK="1")


def call(cli,args,cwd,expected=None):
    p=subprocess.run([*cli,*args],cwd=cwd,env=ENV,capture_output=True,text=True,timeout=180)
    if expected is not None:
        assert p.returncode!=0 and expected in p.stderr,(p.stdout,p.stderr)
        return None
    assert p.returncode==0,(p.stdout,p.stderr)
    return p.stdout


def query(db,sql):
    with closing(sqlite3.connect(db)) as con,con:
        return con.execute(sql).fetchall()


def seed(file,conflict=False):
    with closing(sqlite3.connect(file,isolation_level=None)) as con:
        con.execute('CREATE TABLE orders (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL, name TEXT)')
        con.execute("BEGIN IMMEDIATE")
        db_migrations.apply_columns(con,"orders",["zone"])
        con.execute("INSERT INTO orders VALUES(19,1,'Existing','North')")
        con.execute("CREATE UNIQUE INDEX zone_name ON orders(zone,name) WHERE zone IS NOT NULL")
        con.execute("CREATE VIEW displayed AS SELECT zone,name FROM orders")
        if conflict:
            con.execute('ALTER TABLE orders ADD COLUMN "DiStRiCt" TEXT')
        con.execute("COMMIT")


def user_view(command,root,click=False,fail=False):
    env=dict(ENV,PORT="0",PLAIN_WEB_EXIT_AFTER="40",PLAIN_WORKERS="1",GC_MARKERS="1",PLAIN_LOG_LEVEL="off")
    with subprocess.Popen(command,cwd=root,env=env,stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE,text=True) as p:
        ready=Queue(); logs=[]
        def drain():
            for line in p.stderr:
                logs.append(line)
                if line.startswith("The site is running at http://localhost:"):
                    ready.put(int(line.strip().rsplit(":",1)[1]))
        reader=Thread(target=drain,daemon=True)
        reader.start()
        try:
            visitor=Visitor(ready.get(timeout=20))
            visitor.open("/")
            assert "Existing" in visitor.page
            if not fail:
                assert "North" in visitor.page
            if click:
                fields=form_values(visitor.page); fields["_back"]=visitor.path
                try:
                    visitor.open("/tap/add",fields)
                except (OSError,ValueError,http.client.HTTPException):
                    assert fail,logs
                else:
                    assert not fail and "East" in visitor.page,logs
        finally:
            if p.poll() is None: p.kill()
            p.wait(timeout=10)
            reader.join(timeout=10)
            assert not reader.is_alive()
            if fail:
                assert "Cannot re-add a renamed column" in "".join(logs),logs


def receipts(file):
    return query(file,f'SELECT * FROM "{db_migrations.TABLE}" ORDER BY version')


with tempfile.TemporaryDirectory() as folder:
    root=Path(folder)
    oldapp=root/"old.eng"
    oldapp.write_text(APP.read_text().replace("district","zone"))
    built=[]
    for compiler,name in ((PY,"python"),(RS,"rust")):
        new=root/(name+"-new"); old=root/(name+"-old")
        call(compiler,["build",str(APP),"-o",str(new)],root)
        call(compiler,["build",str(oldapp),"-o",str(old)],root)
        built.extend([([new],[old])])
    rename_args=["orders","zone","district"]
    preview=["migration-preview",str(APP),"--rename",*rename_args]
    apply=["migration-rename",str(APP),*rename_args]
    for cli,name in ((PY,"python"),(RS,"rust")):
        work=root/name; work.mkdir(); db=work/"orders.db"; seed(db)
        initial=db.read_bytes()
        expected=dict(database="orders.db",table="orders",source="zone",target="district",
                      version=2,status="pending")
        first=[call(tool,preview,work) for tool in (PY,RS)]
        assert first[0]==first[1] and json.loads(first[0])==expected and db.read_bytes()==initial
        assert json.loads(call(cli,apply,work))==dict(expected,status="applied")
        assert query(db,"SELECT _id,_order,name,district FROM orders")==[(19,1,"Existing","North")]
        assert query(db,"SELECT district,name FROM orders INDEXED BY zone_name WHERE district IS NOT NULL")==[("North","Existing")]
        assert query(db,"SELECT * FROM displayed")==[("North","Existing")]
        assert [x[2] for x in query(db,"PRAGMA index_info(zone_name)")]==["district","name"]
        assert any(r[1]=="zone_name" and r[2]==1 and r[4]==1 for r in query(db,"PRAGMA index_list(orders)"))
        assert query(db,"PRAGMA integrity_check")==[("ok",)]
        assert receipts(db)==[(1,"orders","zone"),(2,"orders","district")]
        assert query(db,f'SELECT * FROM "{db_renames.RENAMES}"')==[(2,"zone")]
        current=db.read_bytes()
        for tool in (PY,RS):
            assert json.loads(call(tool,apply,work))==dict(expected,status="applied")
            after=json.loads(call(tool,["migration-preview",str(APP)],work))[0]
            assert after["renames"]==[[2,"zone","district"]] and after["add"]==["category"]
        assert db.read_bytes()==current
        user_view([*PY,"run",str(APP)],work)
        for new,old in built:
            user_view(new,work)
            user_view(old,work,click=True,fail=True)
            assert db.read_bytes()==current
        user_view([*PY,"run",str(oldapp)],work,click=True,fail=True)
        assert db.read_bytes()==current
        user_view(built[0 if name=="python" else 1][0],work,click=True)
        assert receipts(db)==[(1,"orders","zone"),(2,"orders","district"),(3,"orders","category")]
        assert query(db,"SELECT _id,name,district FROM orders ORDER BY _id")==[(19,"Existing","North"),(20,"New","East")]
        print(f"PASS {name} apply, retained values/index/view, native restart and later additive migration",flush=True)
    bad=root/"conflict"; bad.mkdir(); db=bad/"orders.db"; seed(db,conflict=True)
    initial=db.read_bytes()
    for cli in (PY,RS):
        call(cli,preview,bad,"Target column is already occupied")
        call(cli,apply,bad,"Target column is already occupied")
        assert db.read_bytes()==initial and not list(bad.glob("*-journal"))
    print("PASS paired case-insensitive target conflict, original database byte-identical",flush=True)
