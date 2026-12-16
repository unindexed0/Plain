"""Source-checkout Linux preview for one finite managed-table/text fixture pair."""
import concurrent.futures
from contextlib import ExitStack, closing, contextmanager
import fcntl
import http.client
import hashlib
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from plainc import app_tests as apps
from plainc.errors import EngError
from plainc.fixtures import seeded, seeded_file_descriptor
from plainc.mixed_effect_graph import attest, preflight
from plainc.syntax import split_sentences

DIRECT = set("""pl_app_piece pl_cat_begin pl_cat_end pl_cat_text pl_from_json
pl_init pl_list_add pl_list_len pl_list_of pl_obj_get pl_obj_new pl_obj_set
pl_out_reply pl_out_text pl_redirect pl_register_kinds pl_rules_lock
pl_test_notes_keep pl_test_notes_rows pl_test_state_read pl_test_state_write
pl_text_cmp pl_to_json pl_user_slot pl_web_csrf pl_web_is pl_web_name
pl_web_serve pl_web_start pl_web_status""".split())


@dataclass(frozen=True)
class VerifiedArtifact:
    image: bytes
    binary_sha256: str
    ir_sha256: str
    effects: tuple

    @contextmanager
    def sealed(self):
        if hashlib.sha256(self.image).hexdigest() != self.binary_sha256:
            raise ValueError("preview artifact differs from verified build")
        with immutable(self.image, executable=True) as fd:
            yield fd


def parse(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate manifest key")
            result[key] = value
        return result

    if len(text.encode()) > 32768:
        raise ValueError("mixed fixture manifest too large")
    value = json.loads(text, object_pairs_hook=unique)
    if type(value) is not dict or set(value) != {"notes", "state"}:
        raise ValueError("Expected mixed fixture object with only notes and state.")
    notes, state = value["notes"], value["state"]
    if type(state) is not str or "\0" in state or len(state.encode()) > 4096:
        raise ValueError("state must be UTF-8 text up to 4096 bytes")
    if type(notes) is not list or len(notes) > 24:
        raise ValueError("notes must be an array of at most 24 rows")
    for row in notes:
        if type(row) is not dict or set(row) != {"name", "code"} or not all(
            type(v) is str and "\0" not in v and len(v.encode()) <= 256 for v in row.values()
        ):
            raise ValueError("each note requires only UTF-8 name and code, up to 256 bytes each")
    return notes, state


def database(notes):
    with closing(sqlite3.connect(":memory:")) as db, db:
        db.execute('CREATE TABLE notes (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL, name TEXT, code TEXT)')
        db.executemany('INSERT INTO notes("_order",name,code) VALUES(?,?,?)',
                       ((i, row["name"], row["code"]) for i, row in enumerate(notes, 1)))
        return db.serialize()


@contextmanager
def immutable(data, executable=False):
    fd = os.memfd_create("plain-preview", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        if executable:
            os.fchmod(fd, 0o500)
        tail = memoryview(data)
        while tail:
            n = os.write(fd, tail)
            if n <= 0:
                raise OSError("artifact write did not progress")
            tail = tail[n:]
        fcntl.fcntl(fd, 1033, 15)  # Linux F_ADD_SEALS; seal/seal-write/grow/shrink.
        if executable:
            yield fd
        else:
            ro = os.open(f"/proc/self/fd/{fd}", os.O_RDONLY | os.O_CLOEXEC)
            try:
                yield ro
            finally:
                os.close(ro)
    finally:
        os.close(fd)


def compile_app(source, compiler, working):
    import engc
    from plainc.llvm import Gen

    # Preserve toolchain configuration, but never enable an ambient HTTP
    # lowering in the sealed build. The CLI conflict check rejects it first.
    build_env = dict(os.environ)
    build_env.pop("PLAIN_EXPERIMENTAL_HTTP", None)
    build_env.pop("PLAIN_OBJECT_CACHE", None)
    preflight(source)
    p = engc.compile_source(source, "preview.eng")
    effects = attest(p)
    if compiler:
        ir = subprocess.run([compiler, "--internal-mixed-fixture-ir"], input=source,
                            text=True, capture_output=True, check=True, timeout=30, env=build_env).stdout
    else:
        ir = Gen(p.prog, p.funcs, p.types, p.file, _test_notes=True).module()
        ir += "\ndeclare ptr @pl_test_notes_rows()\ndeclare i64 @pl_test_notes_keep(ptr)\n"
        ir += "declare ptr @pl_test_state_read()\ndeclare void @pl_test_state_write(ptr)\n"
    calls = []
    for line in ir.splitlines():
        if re.search(r"\bcall\s", line):
            match = re.search(r"@([a-zA-Z_0-9.]+)\(", line)
            if match is None or match[1] not in DIRECT:
                raise ValueError("unapproved emitted runtime call")
            calls.append(match[1])
    for sym, role in {"pl_test_notes_rows":"db_rows","pl_test_notes_keep":"db_keep",
                      "pl_test_state_read":"file_text","pl_test_state_write":"file_write"}.items():
        if calls.count(sym) != effects[role]:
            raise ValueError("compiled effect differs from checked preview")
    working = Path(working)
    ll, obj, app = (working / name for name in ("preview.ll", "preview.o", "preview"))
    ll.write_text(ir)
    clang = shutil.which("clang-19")
    if not clang:
        raise ValueError("mixed fixture preview requires Clang 19")
    runtime = ROOT / "runtime"
    subprocess.run([clang,"-Wno-override-module","-c",str(ll),"-o",str(obj)],
                   check=True,capture_output=True,text=True,timeout=60,env=build_env)
    names="web core map list time files telegram json text crypto db jsonpath pattern net python mixed_fixture_file".split()
    subprocess.run([clang,"-I"+str(runtime),"-DPL_INTERNAL_MIXED_FIXTURES","-O1",
                    "-ffunction-sections","-fdata-sections","-fuse-ld=lld","-no-pie",str(obj),
                    *(str(runtime/(n+".c")) for n in names),"-Wl,--gc-sections",
                    "-pthread","-lgc","-lm","-lssl","-lcrypto","-l:libsqlite3.so.0",
                    "-lcurl","-ldl","-o",str(app)], check=True,capture_output=True,text=True,timeout=120,env=build_env)
    # Capture the exact bytes from the private trusted build before any launch;
    # never reopen the generated path as an executable after sealing.
    binary = app.read_bytes()
    if not binary or len(binary) > 32*1024*1024:
        raise ValueError("invalid preview artifact")
    return VerifiedArtifact(binary, hashlib.sha256(binary).hexdigest(),
                            hashlib.sha256(ir.encode()).hexdigest(), tuple(sorted(effects.items())))


def run(path, manifest, compiler=None):
    if not sys.platform.startswith("linux") or not hasattr(os, "memfd_create"):
        raise EngError("Mixed fixture preview requires Linux descriptor sealing.",0,path)
    if sys.version_info < (3,11) or not hasattr(sqlite3.Connection,"serialize"):
        raise EngError("Mixed fixture preview requires Python 3.11+ with SQLite serialization.",0,path)
    flags=("PLAIN_EXPERIMENTAL_CHANNELS","PLAIN_EXPERIMENTAL_NESTED_CANCEL",
           "PLAIN_EXPERIMENTAL_SCALAR_STEPS","PLAIN_PRIVATE_CHANNEL_STEPS",
           "PLAIN_PRIVATE_SCALAR_STEPS","PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS","PLAIN_EXPERIMENTAL_PARALLEL_DEBUG","PLAIN_EXPERIMENTAL_HTTP")
    conflict=next((flag for flag in flags if flag in os.environ),None)
    if conflict:
        raise EngError(f"Unset {conflict} before running mixed fixture preview.",0,path)
    try:
        notes, state = parse(manifest)
        with open(path, encoding="utf-8") as f:
            source = f.read(65537)
        if len(source.encode()) > 65536:
            raise ValueError("preview source too large")
        code, cases = apps.split_tests(split_sentences(source,path))
        boundary = re.search(r"(?m)^[ \t]*test [\"']",source)
        if not boundary or not cases or len(cases) > 64:
            raise ValueError("preview requires 1 to 64 literal app test cases")
        last_app_line=source.count("\n",0,boundary.start())+1
        if any((s.line or 0)>=last_app_line for s in code):
            raise ValueError("preview requires all app sentences before the tests")
        if any(s.kind not in ("open","tap","screen") or getattr(s,"fields",None)
               for c in cases for s in c.steps):
            raise ValueError("preview only admits literal open, tap and screen steps")
        image = database(notes)
        with tempfile.TemporaryDirectory(prefix="plain-preview-build-") as stage, ExitStack() as owner:
            artifact = compile_app(source[:boundary.start()],compiler,stage)
            binary = owner.enter_context(artifact.sealed())
            db = owner.enter_context(immutable(image))
            width = 4 if os.environ.get("PLAIN_LITERAL_SCREEN_WORKERS") == "4" else 1

            def execute(item, admission):
                i, case = item
                try:
                    with seeded("plain-preview-case-",[("state.txt",state)],path,case.line) as cwd:
                        with seeded_file_descriptor(cwd,"state.txt",path,case.line) as filefd:
                            scratch=Path(cwd)/"tmp"
                            scratch.mkdir()
                            env=dict(PORT="0", PLAIN_WEB_EXIT_AFTER="10000", PLAIN_WORKERS="1",
                                     GC_MARKERS="1", PLAIN_LOG_LEVEL="off",
                                     PLAIN_PRIVATE_NOTES_FD=str(db), PLAIN_PRIVATE_STATE_FD=str(filefd),
                                     TMPDIR=str(scratch), TEMP=str(scratch), TMP=str(scratch))
                            with subprocess.Popen([f"/proc/self/fd/{binary}"], cwd=cwd, env=env,
                                                  pass_fds=(binary,db,filefd),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                                  stderr=subprocess.PIPE,text=True) as p:
                                ready, reader=apps.site_address(p)
                                try:
                                    line=ready.get(timeout=15)
                                    match=re.fullmatch(r"The site is running at http://localhost:([0-9]+)",line)
                                    if not match:
                                        raise ValueError("preview app did not start")
                                    if admission is not None:
                                        try:
                                            admission.wait(timeout=20)
                                        except threading.BrokenBarrierError:
                                            pass  # a sibling failed startup; run safe enrolled cases
                                    visitor=apps.Visitor(int(match[1]))
                                    visitor.open("/")
                                    return apps.perform(visitor,case,i,None)
                                finally:
                                    if p.poll() is None:
                                        p.kill()
                                    p.wait(timeout=10)
                                    reader.join(timeout=10)
                except (OSError, ValueError, queue.Empty, EngError, http.client.HTTPException) as exc:
                    if admission is not None:
                        admission.abort()
                    return f"line {case.line}: {exc}"

            results=[]
            with concurrent.futures.ThreadPoolExecutor(width) as pool:
                indexed=list(enumerate(cases))
                for start in range(0,len(indexed),width):
                    group=indexed[start:start+width]
                    admission=threading.Barrier(len(group)) if len(group)>1 else None
                    jobs=[pool.submit(execute,item,admission) for item in group]
                    results.extend(job.result() for job in jobs)
        failed=0
        for case, problem in zip(cases,results):
            print(f"{'FAIL' if problem else 'PASS'} {case.name}")
            if problem:
                print(f"  {problem}")
                failed+=1
        print(f"{len(cases)} tests, {len(cases)-failed} passed, {failed} failed.")
        return int(bool(failed))
    except (OSError,ValueError,RecursionError,subprocess.SubprocessError) as exc:
        detail=getattr(exc,"stderr",None) or str(exc)
        raise EngError("Mixed fixture preview: "+detail.strip(),0,path) from None


if __name__ == "__main__":
    try:
        sys.exit(run(*sys.argv[1:]))
    except EngError as exc:
        sys.stderr.write(str(exc)+"\n")
        sys.exit(1)
