"""Local durable background queue, independent of the application's database."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import selectors
import signal
import sqlite3
import subprocess
import stat
import sys
import time

# Rust embeds the same implementation and prepends these helpers.
if "trace_span" not in globals():
    if __package__:
        from .local_trace import current_trace, trace_enabled, traceparent, trace_span
    else:
        from local_trace import current_trace, trace_enabled, traceparent, trace_span

DB_NAME = "jobs.sqlite3"
FORMAT = 1
APP_ID = 1347504689  # PQJ1
FEATURE = "PLAIN_EXPERIMENTAL_DURABLE_QUEUE"
MAX_REPLY = 8192
MAX_MS = 60_000


class QueueError(Exception):
    pass


class LeaseLost(QueueError):
    pass


def epoch_ms():
    return time.time_ns() // 1_000_000


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def unique_json(text):
    def strict_dict(pairs):
        out = {}
        for key, val in pairs:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = val
        return out
    return json.loads(text, object_pairs_hook=strict_dict)


def payload(text):
    try:
        value = unique_json(text)
        if (type(value) is not dict or set(value) != {"recipient", "amount_cents"}
                or type(value["amount_cents"]) is not int
                or not 1 <= value["amount_cents"] <= 10**12
                or type(value["recipient"]) is not str
                or not 1 <= len(value["recipient"]) <= 200
                or not value["recipient"].strip()):
            raise ValueError("invoice payload")
        value["recipient"].encode("utf-8")
        return canonical(value)
    except (ValueError, RecursionError) as e:
        raise QueueError("Invoice payload needs recipient text and a positive integer amount_cents.") from e


def proposal(handler, job, timeout_ms):
    """Run a trusted, bounded authored proposal; never capture raw stderr."""
    body = json.loads(job["payload"])
    request = canonical({"recipient":body["recipient"],"amount":body["amount_cents"],"category":job["kind"]})
    end=time.monotonic()+timeout_ms/1000
    context = current_trace()
    env = dict(os.environ, PLAIN_TRACEPARENT=context) if context else None
    with subprocess.Popen([handler],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,start_new_session=True,env=env) as cmd:
        failed=True
        try:
            cmd.stdin.write((request+"\n").encode())
            cmd.stdin.close()
            data=bytearray()
            with selectors.DefaultSelector() as select:
                select.register(cmd.stdout,selectors.EVENT_READ)
                while True:
                    if not select.select(max(0,end-time.monotonic())):
                        return None,"handler timed out"
                    chunk=os.read(cmd.stdout.fileno(),4096)
                    if not chunk: break
                    data.extend(chunk)
                    if len(data)>MAX_REPLY:
                        return None,"handler output exceeded the limit"
            code=cmd.wait(timeout=max(0,end-time.monotonic()))
            failed=False
            if code != 0:
                return None,"handler did not produce an invoice"
        except subprocess.TimeoutExpired:
            return None,"handler timed out"
        except BrokenPipeError:
            return None,"handler did not produce an invoice"
        finally:
            if failed:
                try: os.killpg(cmd.pid, signal.SIGKILL)
                except ProcessLookupError: pass
                cmd.wait()
    try:
        out=unique_json(bytes(data))
        if (type(out) is not dict or set(out)!={"recipient","amount","total"}
            or type(out["amount"]) is not int or out["amount"]!=body["amount_cents"]
            or out["recipient"]!=body["recipient"] or type(out["total"]) is not int
            or not out["amount"]<=out["total"]<=10**13):
            raise ValueError("invalid invoice")
        return canonical(out),None
    except (ValueError,RecursionError):
        return None,"handler returned an invalid invoice"


def private(path, want, mode):
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise QueueError("Queue is not initialized.") from None
    if not want(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise QueueError(f"Access denied: queue {mode} must be private, owned by this user, and not a symlink.")


SCHEMA = (
    """CREATE TABLE jobs (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, idem TEXT NOT NULL, payload TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('ready','leased','done','dead')),
        attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL,
        generation INTEGER NOT NULL DEFAULT 0, available INTEGER NOT NULL,
        lease_until INTEGER, last_error TEXT,
        CHECK ((state = 'leased') = (lease_until IS NOT NULL)),
        UNIQUE(idem)
    )""",
    "CREATE INDEX runnable ON jobs(state, available, id)",
    "CREATE INDEX expired ON jobs(state, lease_until)",
    """CREATE TABLE invoices (
        id INTEGER PRIMARY KEY, idem TEXT NOT NULL UNIQUE, payload TEXT NOT NULL
    )""",
)


class Queue:
    def __init__(self, directory, initialize=False):
        if not sys.platform.startswith("linux"):
            raise QueueError("The durable queue preview requires Linux.")
        directory = Path(directory).absolute()
        if initialize:
            try:
                directory.mkdir(mode=0o700)
            except FileExistsError:
                pass
        private(directory, stat.S_ISDIR, "directory")
        file = directory / DB_NAME
        if initialize:
            try:
                fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        private(file, stat.S_ISREG, "database")
        self.db = sqlite3.connect(file.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA synchronous=FULL")
            with self.tx():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                app_id = self.db.execute("PRAGMA application_id").fetchone()[0]
                if initialize and version == 0 and app_id == 0:
                    if self.db.execute("SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone():
                        raise QueueError("Refusing to initialize over an unrelated database.")
                    for sql in SCHEMA:
                        self.db.execute(sql)
                    self.db.execute(f"PRAGMA application_id={APP_ID}")
                    self.db.execute(f"PRAGMA user_version={FORMAT}")
                elif version != FORMAT or app_id != APP_ID:
                    raise QueueError("Queue database has an unsupported format.")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def enqueue(self, kind, key, body, attempts, now, context=""):
        with self.tx():
            created = self.db.execute("""INSERT INTO jobs(kind,idem,payload,state,max_attempts,available)
                VALUES (?,?,?,'ready',?,?) ON CONFLICT(idem) DO NOTHING""",
                (kind,key,body,attempts,now))
            row = self.db.execute("SELECT id,kind,payload,max_attempts,state FROM jobs WHERE idem=?",
                                  (key,)).fetchone()
            if row["kind"] != kind or row["payload"] != body or row["max_attempts"] != attempts:
                raise QueueError("This idempotency key already has different input or retry limits.")
            if created.rowcount and traceparent(context):
                self.db.execute("CREATE TABLE IF NOT EXISTS plain_queue_trace (job_id INTEGER PRIMARY KEY, parent TEXT NOT NULL)")
                self.db.execute("INSERT INTO plain_queue_trace VALUES (?, ?)", (row["id"], context))
            return {"id":row["id"],"state":row["state"]}

    def trace_parent(self, job_id):
        if not trace_enabled() or not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plain_queue_trace'").fetchone():
            return ""
        row = self.db.execute("SELECT parent FROM plain_queue_trace WHERE job_id=?", (job_id,)).fetchone()
        return traceparent(row[0]) if row else ""

    def claim(self, lease_ms, now=None):
        with self.tx():
            now=epoch_ms() if now is None else now
            self.db.execute("""UPDATE jobs SET state=CASE WHEN attempts>=max_attempts THEN 'dead' ELSE 'ready' END,
                lease_until=NULL, available=?, last_error='worker lease expired'
                WHERE state='leased' AND lease_until<=?""", (now,now))
            row=self.db.execute("""SELECT id FROM jobs WHERE state='ready' AND available<=?
                ORDER BY available,id LIMIT 1""", (now,)).fetchone()
            if not row:
                return None
            self.db.execute("""UPDATE jobs SET state='leased',attempts=attempts+1,
                generation=generation+1,lease_until=? WHERE id=?""", (now+lease_ms,row["id"]))
            return dict(self.db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())

    def finish(self, claim, receipt, reason, retry_ms, now=None):
        with self.tx():
            now=epoch_ms() if now is None else now
            row=self.db.execute("""SELECT * FROM jobs WHERE id=? AND generation=?
                AND state='leased' AND lease_until>?""",
                (claim["id"],claim["generation"],now)).fetchone()
            if not row:
                raise LeaseLost("Worker lease is no longer current; no operation was committed.")
            if receipt is not None:
                self.db.execute("INSERT INTO invoices(idem,payload) VALUES(?,?) ON CONFLICT(idem) DO NOTHING",
                                (row["idem"],receipt))
                invoice=self.db.execute("SELECT id,payload FROM invoices WHERE idem=?", (row["idem"],)).fetchone()
                if invoice["payload"] == receipt:
                    self.db.execute("UPDATE jobs SET state='done',lease_until=NULL,last_error=NULL WHERE id=?", (row["id"],))
                    return {"id":row["id"],"state":"done","invoice":invoice["id"]}
                reason="existing invoice differs from the new receipt"
                state="dead"
            else:
                state="dead" if row["attempts"] >= row["max_attempts"] else "ready"
            self.db.execute("""UPDATE jobs SET state=?,available=?,lease_until=NULL,last_error=?
                WHERE id=?""",(state,now+retry_ms,reason,row["id"]))
            return {"id":row["id"],"state":state,"attempts":row["attempts"]}

    def replay_invoice(self, key, now):
        with self.tx():
            row=self.db.execute("SELECT id FROM jobs WHERE kind='invoice' AND idem=? AND state='done'", (key,)).fetchone()
            if not row:
                raise QueueError("Only a completed invoice job can be replayed.")
            self.db.execute("""UPDATE jobs SET state='ready',attempts=0,available=?
                WHERE id=?""", (now,row["id"]))
            return {"id":row["id"],"state":"ready"}

    def show(self, state):
        return [dict(r) for r in self.db.execute("""SELECT id,kind,idem,state,attempts,max_attempts,last_error
            FROM jobs WHERE state=? ORDER BY id""", (state,))]

    def invoices(self):
        return [{"id":r["id"],"key":r["idem"],"invoice":json.loads(r["payload"])}
                for r in self.db.execute("SELECT * FROM invoices ORDER BY id")]


def key_arg(s):
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", s):
        raise argparse.ArgumentTypeError("key must be 1-96 ASCII letters, digits or ._:-")
    return s


def bounded(low, high):
    def convert(raw):
        try:
            if not re.fullmatch(r"[0-9]{1,7}", raw) or not low <= (value:=int(raw)) <= high:
                raise ValueError
            return value
        except ValueError:
            raise argparse.ArgumentTypeError(f"expected a whole number from {low} to {high}") from None
    return convert


def main(argv=None):
    parser=argparse.ArgumentParser(prog="plain queue")
    parser.add_argument("--state", required=True, help="private queue directory")
    sub=parser.add_subparsers(dest="cmd",required=True)
    sub.add_parser("init")
    add=sub.add_parser("enqueue")
    add.add_argument("kind",choices=("invoice","invoice-awaiting-approval"))
    add.add_argument("key",type=key_arg)
    add.add_argument("payload")
    add.add_argument("--attempts",type=bounded(1,100),default=3)
    work=sub.add_parser("work")
    work.add_argument("--once",action="store_true")
    work.add_argument("--handler",required=True,help="trusted native Plain invoice program")
    work.add_argument("--handler-timeout-ms",type=bounded(10,MAX_MS),default=5000)
    work.add_argument("--lease-ms",type=bounded(100,MAX_MS),default=10_000)
    work.add_argument("--retry-ms",type=bounded(0,MAX_MS),default=1000)
    work.add_argument("--poll-ms",type=bounded(10,MAX_MS),default=250)
    show=sub.add_parser("list")
    show.add_argument("status",choices=("ready","leased","done","dead"))
    replay=sub.add_parser("replay-invoice")
    replay.add_argument("key",type=key_arg)
    sub.add_parser("invoices")
    a=parser.parse_args(argv)
    try:
        if os.environ.get(FEATURE) != "1":
            raise QueueError(f"Set {FEATURE}=1 to enable the local durable queue preview.")
        if a.cmd=="work":
            if a.handler_timeout_ms>=a.lease_ms:
                raise QueueError("Handler timeout must be shorter than its worker lease.")
            handler=Path(a.handler).resolve(strict=True)
            if not handler.is_file() or not os.access(handler,os.X_OK):
                raise QueueError("Handler must be a trusted executable file.")

        with Queue(a.state,initialize=a.cmd=="init") as q:
            if a.cmd=="work":
                while True:
                    claim=q.claim(a.lease_ms)
                    if claim:
                        with trace_span("queue.run", q.trace_parent(claim["id"])) as span:
                            receipt,reason=proposal(handler,claim,a.handler_timeout_ms)
                            span["error"] = receipt is None
                            try:
                                with trace_span("queue.db.commit"):
                                    result=q.finish(claim,receipt,reason,a.retry_ms)
                            except LeaseLost:
                                span["error"] = True
                                result={"id":claim["id"],"state":"lease-lost"}
                        print(canonical(result),flush=True)
                    elif a.once:
                        print(canonical({"id":None}))
                    if a.once: break
                    if not claim: time.sleep(a.poll_ms/1000)
                return 0
            if a.cmd=="init": out={"initialized":True}
            elif a.cmd=="enqueue":
                with trace_span("queue.enqueue", os.environ.get("PLAIN_TRACEPARENT", "")):
                    out=q.enqueue(a.kind,a.key,payload(a.payload),a.attempts,epoch_ms(),current_trace())
            elif a.cmd=="list": out=q.show(a.status)
            elif a.cmd=="replay-invoice": out=q.replay_invoice(a.key,epoch_ms())
            else: out=q.invoices()
            print(canonical(out))
            return 0
    except (QueueError,sqlite3.Error,OSError) as e:
        print(str(e),file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__=="__main__":
    raise SystemExit(main())
