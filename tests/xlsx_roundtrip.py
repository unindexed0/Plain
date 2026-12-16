"""Public Plain CLI/native and independent LibreOffice XLSX conversion, all local fixtures."""
import json
import os
from pathlib import Path
import shutil
import signal
import time
import subprocess
import sys
import tempfile
from zipfile import ZipFile, BadZipFile

ROOT=Path(__file__).resolve().parents[1]
STDLIB=ROOT/"stdlib"
EXAMPLE=ROOT/"examples/xlsx"
PY=[sys.executable,ROOT/"engc.py"]
RS=[Path(sys.argv[1]).resolve()] if len(sys.argv)==2 else None
EDITOR=os.getenv("PLAIN_TEST_SOFFICE")

def run(args,cwd,env):
    p=subprocess.run(args,cwd=cwd,env=env,text=True,capture_output=True,timeout=45)
    assert not p.returncode,(args,p.returncode,p.stderr)
    return p.stdout

def shape(model):
    assert [s["name"] for s in model]==["Orders","Notes"]
    a=model[0]["cells"]; b=model[1]["cells"]
    assert a=={"A1":{"kind":"text","value":"0012"},"B1":{"kind":"number","value":12},
               "C1":{"kind":"date","value":"2027-01-23"},"E1":{"kind":"number","value":0},
               "F1":{"kind":"formula","value":"=B1+1"},"G1":{"kind":"text","value":"=B1+1"}}
    assert "D1" not in a
    assert b=={"A2":{"kind":"text","value":"Summary"},"C3":{"kind":"number","value":-2.25}}

def editor_export(root, env, original, converted):
    profile=(root/"lo-profile").as_uri()
    edited=converted/"report.xlsx"
    cmd=[EDITOR,f"-env:UserInstallation={profile}","--headless","--norestore","--nolockcheck",
         "--convert-to","xlsx:Calc MS Excel 2007 XML","--outdir",converted,original]
    with (root/"calc.log").open("w+b") as output:
        editor=subprocess.Popen(cmd,cwd=root,env=env,stdout=output,stderr=output,start_new_session=True)
        try:
            deadline=time.monotonic()+35
            while time.monotonic()<deadline:
                if editor.poll() not in (None,0):
                    raise RuntimeError(f"LibreOffice exited {editor.returncode}")
                if edited.exists():
                    try:
                        with ZipFile(edited) as z:
                            if z.testzip() is None and b"LibreOffice" in z.read("docProps/app.xml"):
                                break
                    except (BadZipFile,OSError,KeyError):
                        pass
                time.sleep(.2)
            else:
                output.seek(0)
                raise RuntimeError(f"Independent editor did not finish a valid workbook: {output.read()!r}")
            # Some headless builds stay resident after a complete export.
            try:
                assert editor.wait(timeout=2)==0
            except subprocess.TimeoutExpired:
                print("LibreOffice produced a verified ZIP and stayed resident; reaping isolated profile",flush=True)
            return edited
        finally:
            if editor.poll() is None:
                os.killpg(editor.pid,signal.SIGTERM)
                try: editor.wait(3)
                except subprocess.TimeoutExpired:
                    os.killpg(editor.pid,signal.SIGKILL)
                    editor.wait()

def exercise(tag, write, read, folder,env):
    root=folder/tag
    root.mkdir()
    source=EXAMPLE/"book.json"
    shutil.copyfile(source,root/"book.json")
    stdout=run(write,root,env)
    assert stdout.splitlines()[0]=="Wrote report.xlsx"
    shape(json.loads(stdout.splitlines()[1]))
    orig=root/"report.xlsx"
    with ZipFile(orig) as z:
        assert all(name in z.namelist() for name in ("[Content_Types].xml","xl/worksheets/sheet1.xml","xl/worksheets/sheet2.xml"))
        xml=z.read("xl/worksheets/sheet1.xml")
        assert b"<f>B1+1</f>" in xml and b'r="D1"' not in xml and b'r="E1"><v>0</v>' in xml
    if EDITOR:
        converted=root/"calc"
        converted.mkdir()
        edited=editor_export(root,env,orig,converted)
        assert edited.read_bytes()!=orig.read_bytes()
        shape(json.loads(run(read,converted,env)))
        from openpyxl import load_workbook
        calc=load_workbook(edited,read_only=True,data_only=True)
        try:
            assert calc["Orders"]["F1"].value==13,"independent editor did not recalculate arithmetic"
        finally:
            calc.close()
    invalid=root/"invalid"
    invalid.mkdir()
    with ZipFile(invalid/"report.xlsx","w") as fake:
        fake.writestr("xl/workbook.xml",'<!DOCTYPE example><example>text</example>')
    rejected=subprocess.run(read,cwd=invalid,env=env,text=True,capture_output=True,timeout=20)
    assert rejected.returncode!=0 and "Unsafe workbook XML" in rejected.stderr,rejected.stderr
    print(tag, "all 8 typed cells and sheet order; LibreOffice recalculated and re-import passed" if EDITOR else
          "all 8 typed cells and sheet order; editor was not run",flush=True)

with tempfile.TemporaryDirectory(prefix="plain-xlsx-") as temporary:
    folder=Path(temporary)
    env={**os.environ,"PYTHONPATH":str(STDLIB),"PLAIN_NO_UPDATE_CHECK":"1",
         "TMPDIR":temporary,"XDG_CACHE_HOME":str(folder/"cache"),"HOME":temporary,
         "SAL_USE_VCLPLUGIN":"svp","SAL_DISABLE_CUPS":"1"}
    exercise("reference",[*PY,"run",EXAMPLE/"book.eng"],[*PY,"run",EXAMPLE/"read.eng"],folder,env)
    if RS:
        for verb in ("check","core","ir","explain","fmt"):
            assert run([*PY,verb,EXAMPLE/"book.eng"],folder,env)==run([*RS,verb,EXAMPLE/"book.eng"],folder,env)
            print(verb,"byte-identical",flush=True)
        for key,cli in (("python-native",PY),("rust-native",RS)):
            writer=folder/(key+"-writer")
            reader=folder/(key+"-reader")
            run([*cli,"build",EXAMPLE/"book.eng","-o",writer],folder,env)
            run([*cli,"build",EXAMPLE/"read.eng","-o",reader],folder,env)
            exercise(key,[writer],[reader],folder,env)
        assert not (folder/"plain.lock").exists() and not (EXAMPLE/"plain.lock").exists()
    sys.path.insert(0,str(STDLIB))
    from plain_excel import write, read
    destination=folder/"atomic.xlsx"
    source=(EXAMPLE/"book.json").read_text()
    write(str(destination),source)
    exact=destination.read_bytes()
    for bad in (source.replace('"=B1+1"','"=WEBSERVICE(1)"',1),
                source.replace('"A1"','"XFD1048576"',1),source.replace('"kind":"text"','"kind":"blank"',1)):
        try: write(str(destination),bad)
        except ValueError: pass
        else: raise AssertionError("invalid input unexpectedly passed")
        assert destination.read_bytes()==exact
    unsupported=folder/"malformed.xlsx"
    with ZipFile(unsupported,"w") as fake:
        fake.writestr("xl/workbook.xml",'<!DOCTYPE example><example>text</example>')
    try: read(str(unsupported))
    except ValueError as e: assert "Unsafe workbook XML" in str(e)
    else: raise AssertionError("unsafe workbook unexpectedly parsed")
    print("unsafe formula/coordinate, explicit blank, DTD and atomic-write controls passed",flush=True)
