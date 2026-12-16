"""06.16: genuine Dispatch tap, local HTTP consumer, SQLite and fresh durable worker."""
import argparse
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from queue import Queue
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlencode
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bench.dispatch.measure import verified_port
from plainc.app_tests import Visitor, form_values
from plainc.local_trace import current_trace, trace_span, traceparent

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
REMOTE = "00f067aa0ba902b7"
REQUEST = f"00-{TRACE}-{REMOTE}-01"
DENIED = "a" * 32
AMBIGUOUS = "b" * 32
UNSUPPORTED = "c" * 32
INVALID_HEADER = "trace-fixture-value-never-export"
BAGGAGE = "secret=trace-fixture-baggage-z88"
SECRET = "trace-fixture-local-auth-z17"
PASSWORD = "trace-fixture-local-pass-z22"
RECIPIENT = "trace-fixture-invoice-xyz123"
KEY = "private-queue-idempotency-x19"
MEDIA = "application/x-www-form-urlencoded"
DISPATCH = ROOT / "examples/apps/dispatch.eng"
INVOICE = ROOT / "examples/durable_invoice.eng"


def cmd(program, env, cwd, *, deadline=90):
    out = subprocess.run(program, env=env, cwd=cwd, text=True, capture_output=True, timeout=deadline)
    assert out.returncode == 0, out
    return out.stdout


@contextmanager
def gateway(queue, directory, env):
    requests = []
    class Accept(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            context = traceparent(self.headers.get("traceparent"))
            assert self.path == "/invoice?private=trace-fixture-local-query"
            assert self.headers.get("Authorization") == SECRET
            assert "baggage" not in self.headers and "tracestate" not in self.headers
            length = int(self.headers["Content-Length"])
            assert 0 < length < 200
            body = self.rfile.read(length).decode("utf-8")
            assert json.loads(body) == {"recipient": RECIPIENT, "amount_cents": 1250}
            with trace_span("http.server", context):
                output = cmd([*queue, "enqueue", "invoice", KEY, body],
                             dict(env, PLAIN_TRACEPARENT=current_trace()), directory, deadline=5)
                requests.append((context, json.loads(output)))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    with patch.dict(os.environ, {"PLAIN_TRACE_FILE": env["PLAIN_TRACE_FILE"]}), \
            ThreadingHTTPServer(("127.0.0.1", 0), Accept) as server:
        t = Thread(target=server.serve_forever)
        t.start()
        assert server.server_address[0] == "127.0.0.1"
        try:
            yield server.server_address[1], requests
        finally:
            server.shutdown()
            t.join(timeout=3)


@contextmanager
def serve(program, env, cwd):
    ready = Queue()
    output = []
    with subprocess.Popen(program, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as child:
        def collect():
            for line in child.stdout:
                output.append(line.rstrip())
                if line.startswith("The site is running at "):
                    ready.put(line.strip())
            ready.put("")
        reader = Thread(target=collect, daemon=True)
        reader.start()
        try:
            notice = ready.get(timeout=10)
            assert notice, output
            yield verified_port(child, notice), output
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)
            reader.join(timeout=3)


def signup(v, role):
    v.open("/sign-up")
    v.open("/tap/create-account", {"f-newemail": role + "@example.test",
                                  "f-newpassword": PASSWORD, "_back": "/sign-up"})


def action(v, context, fields):
    conn = HTTPConnection("127.0.0.1", v.port, timeout=8)
    try:
        conn.request("POST", "/tap/assign-courier", urlencode(fields),
                     {"Cookie": v.cookie, "X-Plain-CSRF": v.token, "Content-Type": MEDIA,
                      "Traceparent": context, "Baggage": BAGGAGE, "Tracestate": "local=ignored"})
        with conn.getresponse() as result:
            result.read()
            return result.status
    finally:
        conn.close()


def duplicate_header(port):
    conn = HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.putrequest("GET", "/board")
        for _ in range(2):
            conn.putheader("traceparent", f"00-{AMBIGUOUS}-{REMOTE}-01")
        conn.endheaders()
        with conn.getresponse() as res:
            assert res.status in (200, 303, 403)
            res.read()
    finally:
        conn.close()


def ledger(cwd):
    with closing(sqlite3.connect((cwd / "dispatch.db").as_uri() + "?mode=ro", uri=True)) as con:
        return con.execute("SELECT reference, courier, status FROM deliveries ORDER BY reference").fetchall()


def verify_trace(tracefile, app_log, accepted):
    capture = tracefile.read_text(encoding="utf-8")
    all_spans = [span for line in capture.splitlines()
                 for rs in json.loads(line)["resourceSpans"]
                 for ss in rs["scopeSpans"] for span in ss["spans"]]
    assert all(s["traceId"] not in (AMBIGUOUS, UNSUPPORTED, "0" * 32) for s in all_spans)
    spans = [s for s in all_spans if s["traceId"] == TRACE]
    by_parent = {}
    for span in spans:
        assert int(span["endTimeUnixNano"]) > int(span["startTimeUnixNano"]) > 0
        assert span["events"][0]["name"] == "plain.operation.complete"
        assert span["status"]["code"] == 0, span
        by_parent.setdefault(span["parentSpanId"], []).append(span)
    def child(parent, op):
        found = [s for s in by_parent.get(parent, []) if s["name"] == op]
        assert len(found) == 1, (op, found, spans)
        return found[0]["spanId"]
    dispatcher = child(REMOTE, "http.server")
    upstream = child(dispatcher, "http.client")
    assert accepted.startswith(f"00-{TRACE}-{upstream}-"), accepted
    child(dispatcher, "db.keep")
    receiver = child(upstream, "http.server")
    enqueue = child(receiver, "queue.enqueue")
    worker = child(enqueue, "queue.run")
    child(worker, "db.query")
    child(worker, "queue.db.commit")
    assert any(s["traceId"] == DENIED and s["name"] == "http.server" for s in all_spans)
    assert not any(s["traceId"] == DENIED and s["name"] in ("http.client", "queue.enqueue") for s in all_spans)
    records = [json.loads(line) for line in app_log if line.startswith("{")]
    correlated = [x for x in records if x.get("trace_id") == TRACE]
    assert len(correlated) == 1 and correlated[0]["span_id"] == dispatcher, correlated
    for sensitive in (SECRET, PASSWORD, RECIPIENT, KEY, INVALID_HEADER, BAGGAGE, "trace-fixture-local-query",
                      "dispatcher@example.test", "Eli Novak", "Fable Pharmacy", "/tap/assign-courier",
                      "recipient", "amount_cents", "authorization", "select ", "sqlite", "worker.db",
                      "trace_fixture_worker_query"):
        assert sensitive.lower() not in (capture + json.dumps(correlated)).lower(), sensitive
    return sorted(spans, key=lambda s: int(s["startTimeUnixNano"]))


def exercise(label, app_cli, queue_cli, where, reference=False):
    where.mkdir()
    traces = where / "traces.jsonl"
    traces.touch(mode=0o600)
    base = {k:v for k,v in os.environ.items() if not k.startswith(("PLAIN_EXPERIMENTAL_", "PLAIN_OIDC_", "PLAIN_SOCIAL_"))}
    env = {**base, "PLAIN_TRACE_FILE": str(traces), "PLAIN_NO_UPDATE_CHECK": "1",
           "PLAIN_EXPERIMENTAL_DURABLE_QUEUE": "1", "PORT": "0", "PLAIN_WEB_EXIT_AFTER": "80",
           "PLAIN_LOG_FORMAT": "json", "PLAIN_LOG_LEVEL": "info", "TRACE_TEST_HEADER": SECRET}
    env.pop("PLAIN_TRACEPARENT", None)
    queue = [*queue_cli, "queue", "--state", where / "queue"]
    cmd([*queue, "init"], env, where)
    invoice = where / "worker"
    invoice_source = where / "invoice.eng"
    invoice_source.write_text('run the query "select 1 as trace_fixture_worker_query" on "worker.db".\n'
                              + INVOICE.read_text(encoding="utf-8"), encoding="utf-8")
    cmd([*queue_cli, "build", invoice_source, "-o", invoice], env, where)
    with gateway(queue, where, env) as (port, requests):
        source = where / "dispatch.eng"
        hook = '    show a popup "Courier assigned".'
        addition = ('    send "{\\"recipient\\":\\"' + RECIPIENT + '\\",\\"amount_cents\\":1250}" '
                    f'to "http://127.0.0.1:{port}/invoice?private=trace-fixture-local-query" '
                    'and remember the reply as tracereply, '
                    'with the header "Authorization" set to the setting "TRACE_TEST_HEADER".\n')
        original = DISPATCH.read_text(encoding="utf-8")
        assert original.count(hook) == 1
        source.write_text(original.replace(hook, addition + hook), encoding="utf-8")
        binary = where / "dispatch"
        if reference:
            program = [*app_cli, "run", source]
        else:
            cmd([*app_cli, "build", source, "-o", binary], env, where)
            program = [binary]
        with serve(program, env, where) as (web, logs):
            duplicate_header(web)
            for bad in (f"ff-{UNSUPPORTED}-{REMOTE}-01", f"00-{'0'*32}-{REMOTE}-01", INVALID_HEADER):
                with closing(HTTPConnection("127.0.0.1", web, timeout=8)) as probe:
                    probe.request("GET", "/board", headers={"Traceparent": bad})
                    with probe.getresponse() as result:
                        assert result.status in (200, 303, 403)
                        result.read()
            operator, observer = Visitor(web), Visitor(web)
            signup(operator, "dispatcher")
            signup(observer, "observer")
            operator.open("/delivery/DLV-1048")
            assert 'formaction="/tap/assign-courier"' in operator.page
            fields = form_values(operator.page)
            fields.update({"_back": "/delivery/DLV-1048", "f-central": "Eli Novak", "f-never-log": PASSWORD})
            observer.open("/delivery/DLV-1048")
            assert 'formaction="/tap/assign-courier"' not in observer.page
            before = ledger(where)
            assert action(observer, f"00-{DENIED}-{REMOTE}-01", fields) in (200, 303, 403)
            assert not requests and ledger(where) == before
            assert action(operator, REQUEST, fields) in (200, 303)
            want = [("DLV-1048", "Eli Novak", "Assigned") if r[0] == "DLV-1048" else r for r in before]
            assert ledger(where) == want
        assert len(requests) == 1
        # Starts independently with the same native/reference program. The sink is
        # deliberately unsafe; the program still works and must not append to it.
        historical = traces.read_bytes()
        link = where / "unsafe-trace"
        link.symlink_to(traces)
        with serve(program, dict(env, PLAIN_TRACE_FILE=str(link)), where) as (web, fallback_logs):
            duplicate_header(web)
        assert traces.read_bytes() == historical
        assert any('"event":"request"' in line and '"path":"/board"' in line
                   and '"trace_id"' not in line for line in fallback_logs), fallback_logs
    # Fresh worker after both web services have stopped; only the persisted queue can supply the parent.
    context, accepted = requests[0]
    done = json.loads(cmd([*queue, "work", "--once", "--handler", invoice], env, where, deadline=8))
    assert done["state"] == "done" and done["id"] == accepted["id"]
    invoices = json.loads(cmd([*queue, "invoices"], env, where))
    assert len(invoices) == 1 and invoices[0]["invoice"]["recipient"] == RECIPIENT
    spans = verify_trace(traces, logs, context)
    elapsed = ", ".join(f"{s['name']}={(int(s['endTimeUnixNano'])-int(s['startTimeUnixNano']))/1e6:.3f}ms" for s in spans)
    print(f"{label}: {len(spans)} timed spans; Dispatch role denial, SQLite update, HTTP propagation, "
          "fresh durable worker and redacted app log correlation", flush=True)
    print("  " + elapsed, flush=True)


def coexist(cli, folder):
    folder.mkdir()
    src, exe, sink = folder / "caller.eng", folder / "caller", folder / "trace.jsonl"
    src.write_text('say "before".\nrun the query "SELECT 1" on "local.db".\n')
    env = {k:v for k,v in os.environ.items() if k not in ("PLAIN_SLOW_QUERY_MS", "PLAIN_TRACE_FILE", "PLAIN_TRACEPARENT")}
    cmd([*cli, "build", src, "-o", exe], env, folder)
    for slow, otlp in ((True, True), (True, False), (False, True)):
        options = dict(env)
        sink.unlink(missing_ok=True)
        sink.touch(mode=0o600)
        if slow:
            options["PLAIN_SLOW_QUERY_MS"] = "0"
        if otlp:
            options.update(PLAIN_TRACE_FILE=str(sink), PLAIN_TRACEPARENT=REQUEST)
        result = subprocess.run([exe], cwd=folder, env=options, capture_output=True, timeout=5)
        assert result.returncode == 0 and result.stdout == b"before\n", result
        assert (b" file=caller.eng line=2 outcome=ok" in result.stderr) == slow, result.stderr
        assert ("db.query" in sink.read_text()) == otlp
    print("Slow-query caller line and local OTLP operate together and independently.", flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust", type=Path)
    parser.add_argument("--reference-only", action="store_true")
    args = parser.parse_args()
    py = [sys.executable, "-B", str(ROOT / "engc.py")]
    with TemporaryDirectory(prefix="plain-distributed-trace-") as folder:
        where = Path(folder)
        exercise("Python interpreter", py, py, where / "reference", reference=True)
        if not args.reference_only:
            assert args.rust is not None
            rust = [str(args.rust.resolve(strict=True))]
            exercise("Python native build", py, py, where / "python")
            exercise("Rust native build", rust, rust, where / "rust")
            coexist(py, where / "python-coexist")
            coexist(rust, where / "rust-coexist")


if __name__ == "__main__":
    main()
