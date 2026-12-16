"""Local 1 -> 3 -> 1 rehearsal: real native Dispatch, real disposable PostgreSQL."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, redirect_stdout
from http.client import HTTPConnection, HTTPException
import json
import math
import re
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Condition, Event, Thread
from time import monotonic, perf_counter_ns, sleep
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from postgresql_native import ENV, control, postgres, postgres_server
from postgresql_multi_instance import LOCK, signup
from bench.dispatch.measure import verified_port
from plainc.app_tests import Visitor, form_values, site_address
from tools.loopback_pool import HOST, Pool, probe_port, serving

OPERATOR = "rollout-dispatcher@example.test"
OBSERVER = "rollout-observer@example.test"
COURIER = "Eli Novak"
CONFIRM = "Courier assigned"
ORDERS = 512
DRAIN_REF = "SCL-DRAIN"


class Unconfirmed(ValueError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class WriteFailure(Unconfirmed):
    def __init__(self, step, cause, post_status=None, backend=None):
        super().__init__("Assignment not positively acknowledged.")
        self.step = step
        self.cause = cause
        self.post_status = post_status
        self.backend = backend


def error_label(exc):
    if isinstance(exc, WriteFailure):
        return error_label(exc.cause)
    status = getattr(exc, "status", None)
    if status is None and isinstance(exc, ValueError):
        # Visitor reports HTTP failure as text. Use the number only, not the
        # path or the response content.
        match = re.match(r"The app answered HTTP ([0-9]{3}) at ", str(exc))
        status = int(match[1]) if match else None
    return f"HTTP_{status}" if status and status >= 400 else type(exc).__name__


def copy_visitor(source):
    v = Visitor(source.port)
    v.cookie, v.token = source.cookie, source.token
    return v


def build(frontend, source, binary, cwd):
    control([*frontend, "build", source, "-o", binary], cwd, ENV)


@contextmanager
def native(binary, directory, name):
    directory.mkdir()
    env = dict(ENV, PORT="0", PLAIN_WEB_EXIT_AFTER="25000", PLAIN_WEB_THREADS="4",
               PLAIN_LOG_LEVEL="off", PGAPPNAME="plain-rollout-" + name)
    with subprocess.Popen([binary], cwd=directory, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) as child:
        announcements, watcher = site_address(child)
        try:
            yield child, verified_port(child, announcements.get(timeout=10))
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            watcher.join(timeout=2)


def stop_cleanly(child):
    if child.poll() is not None:
        raise RuntimeError("Replica died before its graceful drain.")
    child.terminate()
    if child.wait(timeout=10) != 0:
        raise RuntimeError("Replica did not exit cleanly after its drain.")


def seed(source, database):
    app = (ROOT / "examples/apps/dispatch.eng").read_text(encoding="utf-8")
    assert app.count('"dispatch.db"') == app.count('"dispatch-sessions.json"') == 1
    app = app.replace('"dispatch.db"', f'"{database}"').replace('"dispatch-sessions.json"', f'"{database}"')
    refs = [f"SCL-{i:04}" for i in range(ORDERS)] + [DRAIN_REF]
    with source.open("w", encoding="utf-8") as f:
        f.write(app)
        for ref in refs:
            f.write(f'\nadd a new delivery with reference "{ref}", customer "Scale fixture", zone "Central", '
                    'time window "09:00", parcels 1, courier "Unassigned" and status "Unassigned" to the deliveries.\n')
    return refs[:-1]


def ledger(db):
    raw = postgres.query(db, 'SELECT _plain_row AS item FROM deliveries ORDER BY _order', [])
    items = [row["item"] for row in json.loads(raw)]
    result = {item["reference"]: item for item in items}
    assert len(result) == len(items), "Duplicate physical delivery reference."
    return result


def prepare(visitor, ref):
    visitor.open("/delivery/" + ref)
    if 'formaction="/tap/assign-courier"' not in visitor.page or ref not in visitor.page:
        raise Unconfirmed("No assignment form for the expected reference.")
    return {**form_values(visitor.page), "_back": "/delivery/" + ref, "f-central": COURIER}


def post(visitor, fields, ref, denied=False):
    connection = HTTPConnection(HOST, visitor.port, timeout=9)
    status, node, step = None, None, "post_transport"
    try:
        connection.request("POST", "/tap/assign-courier", urlencode(fields),
                           {"Cookie": visitor.cookie, "X-Plain-CSRF": visitor.token,
                            "Content-Type": "application/x-www-form-urlencoded"})
        with connection.getresponse() as response:
            status = response.status
            node = response.getheader("X-Plain-Lab-Backend")
            step = "post_body"
            where = response.getheader("Location")
            visitor.cookie = response.getheader("Set-Cookie", visitor.cookie).split(";", 1)[0]
            visitor.token = response.getheader("X-Plain-CSRF", visitor.token)
            page = response.read().decode("utf-8", errors="replace")
    except (OSError, ValueError, HTTPException) as exc:
        raise WriteFailure(step, exc, status, node) from exc
    finally:
        connection.close()
    if status == 303:
        if not isinstance(where, str) or not where.startswith("/") or where.startswith("//"):
            raise WriteFailure("confirmation_target", Unconfirmed("Unexpected redirect target."), status, node)
        try:
            visitor.open(where)
        except (OSError, ValueError, HTTPException) as exc:
            raise WriteFailure("confirmation_get", exc, status, node) from exc
        page = visitor.page
    if denied:
        return status in (200, 303, 403) and CONFIRM not in page
    if (status not in (200, 303) or CONFIRM not in page or ref not in page or COURIER not in page or not node
            or (status == 303 and visitor.path != "/delivery/" + ref)):
        raise WriteFailure("post_response" if status >= 400 else "confirmation_body",
                           Unconfirmed("Missing positive assignment acknowledgement.", status), status, node)
    return node


class Load:
    def __init__(self, operator, observer, refs, pressure):
        self.operator = copy_visitor(operator)
        self.readers = [copy_visitor(observer) for _ in range(3)]
        self.refs = iter(refs)
        # Each HTTP request, including health checks, shares the native site's
        # per-IP token bucket. Keep the supported steady lab below its refill.
        self.read_pause = 0.025 if pressure else 0.20
        self.write_pause = 0.075 if pressure else 0.38
        self.quit = Event()
        self.changed = Condition()
        self.writer_on = True
        self.writer_busy = False
        self.phase = "transition"
        self.samples = []
        self.confirmed = {}
        self.failed_writes = {}
        self.extra = []
        self.workers = [Thread(target=self.reader, args=(v,)) for v in self.readers] + [Thread(target=self.writer)]

    def __enter__(self):
        for t in self.workers:
            t.start()
        return self

    def __exit__(self, *_):
        self.quit.set()
        with self.changed:
            self.changed.notify_all()
        for t in self.workers:
            t.join(timeout=20)
        if any(t.is_alive() for t in self.workers):
            raise RuntimeError("Load clients did not finish.")

    def report_operation(self, phase, kind, start, error, ref=None, node=None, detail=None):
        with self.changed:
            if ref and not error:
                assert node and ref not in self.confirmed
                self.confirmed[ref] = node
            if ref and error:
                self.failed_writes[ref] = {"phase": phase, "error": error, **(detail or {})}
            self.samples.append((phase, kind, perf_counter_ns() - start, error))

    def reader(self, visitor):
        while not self.quit.is_set():
            with self.changed:
                phase = self.phase
            start, error = perf_counter_ns(), None
            try:
                visitor.open("/account")
                if visitor.path != "/account" or OBSERVER not in visitor.page:
                    raise Unconfirmed("Read lost its existing observer session.")
            except (OSError, ValueError, HTTPException) as exc:
                error = error_label(exc)
            self.report_operation(phase, "read", start, error)
            self.quit.wait(self.read_pause)

    def writer(self):
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.writer_on or self.quit.is_set())
                if self.quit.is_set():
                    return
                phase = self.phase
                ref = next(self.refs, None)
                if ref is None:
                    self.extra.append("Seeded records exhausted before load ended.")
                    return
                self.writer_busy = True
            start, error, node, detail = perf_counter_ns(), "UnfinishedAttempt", None, None
            try:
                fields = prepare(self.operator, ref)
                node = post(self.operator, fields, ref)
                error = None
            except (OSError, ValueError, HTTPException) as exc:
                error = error_label(exc)
                if isinstance(exc, WriteFailure):
                    detail = {"step": exc.step, "post_status": exc.post_status, "backend": exc.backend}
                else:
                    detail = {"step": "prepare", "post_status": None, "backend": None}
            finally:
                self.report_operation(phase, "write", start, error, ref, node, detail)
                with self.changed:
                    self.writer_busy = False
                    self.changed.notify_all()
            self.quit.wait(self.write_pause)

    def pause_writer(self):
        with self.changed:
            self.writer_on = False
            if not self.changed.wait_for(lambda: not self.writer_busy, 12):
                raise TimeoutError("The ordinary writer did not leave its current operation.")

    def resume_writer(self):
        with self.changed:
            self.writer_on = True
            self.changed.notify_all()

    def measure(self, phase, seconds, pool):
        before = pool.inspect()
        with self.changed:
            self.phase = phase
            start = monotonic()
        sleep(seconds)
        with self.changed:
            self.phase = "transition"
            elapsed = monotonic() - start
        after = pool.inspect()
        return elapsed, {name: row["admitted"] - before.get(name, {}).get("admitted", 0)
                         for name, row in after.items()}


def summarize(samples, seconds):
    durations = sorted(t for _, _, t, _ in samples)
    errors = {}
    for _, _, _, error in samples:
        if error:
            errors[error] = errors.get(error, 0) + 1
    success = len(samples) - sum(errors.values())
    return {"operations": len(samples), "successful": success, "errors": len(samples) - success,
            "error_types": errors, "successful_per_second": round(success / seconds, 2),
            "latency_ms": {f"p{q}": round(durations[math.ceil(len(durations) * q / 100) - 1] / 1e6, 3)
                           for q in (50, 95, 99)} if durations else None}


def await_pg_waiter(db, name):
    until = monotonic() + 2
    while monotonic() < until:
        result = json.loads(postgres.query(db, """SELECT count(*) AS n FROM pg_stat_activity
            WHERE datname=current_database() AND application_name=$1 AND wait_event='advisory'""",
            [(25, "plain-rollout-" + name)]))
        if result[0]["n"]:
            return
        sleep(0.02)
    raise TimeoutError("Drained replica's upstream request was never observed waiting in PostgreSQL.")


def rollout(work, frontends, base, seconds, pressure):
    pg = base + "scaling"
    bad_db = base + "unhealthy_probe"
    postgres.query(base + "postgres", "CREATE DATABASE scaling", [])
    postgres.query(base + "postgres", "CREATE DATABASE unhealthy_probe", [])
    src = work / "dispatch.eng"
    refs = seed(src, pg)
    probe_src = work / "unhealthy.eng"
    probe_src.write_text(f'run the query "select 1" on "{bad_db}".\nwhen someone opens "/", reply "probe".\n',
                         encoding="utf-8")
    native_bins = [work / "dispatch-python", work / "dispatch-rust"]
    for cli, binary in zip(frontends, native_bins):
        build(cli, src, binary, work)
    bad_binary = work / "health-control-bin"
    build(frontends[0], probe_src, bad_binary, work)

    pool, apps, stages = Pool(), {}, {}
    with ExitStack() as stack, serving(pool) as origin:
        def add(name, binary):
            child, port = stack.enter_context(native(binary, work / name, name))
            apps[name] = child
            pool.add(name, port)

        bad_child, bad_port = stack.enter_context(native(bad_binary, work / "health-control", "health-control"))
        assert probe_port(bad_port) == 200
        pool.add("unhealthy", bad_port)
        pool.wait(lambda state: state["unhealthy"]["ready"])
        assert pool.inspect()["unhealthy"]["admitted"] == 0
        postgres.query(base + "postgres", "DROP DATABASE unhealthy_probe WITH (FORCE)", [])
        assert bad_child.poll() is None and probe_port(bad_port) == 503
        pool.wait(lambda state: not state["unhealthy"]["ready"] and state["unhealthy"]["last_health_status"] == 503)
        add("alpha", native_bins[0])
        pool.wait(lambda state: state["alpha"]["ready"] and state["unhealthy"]["last_health_status"] == 503)

        operator, observer = Visitor(origin), Visitor(origin)
        signup(operator, OPERATOR)
        signup(observer, OBSERVER)
        before = ledger(pg)
        assert len(before) == len(refs) + 1 + 8
        fields = prepare(operator, DRAIN_REF)
        observer.open("/delivery/" + DRAIN_REF)
        assert 'formaction="/tap/assign-courier"' not in observer.page
        assert post(observer, fields, DRAIN_REF, denied=True) and ledger(pg) == before

        with Load(operator, observer, refs, pressure) as traffic:
            stages["one"] = traffic.measure("one", seconds, pool)
            add("bravo", native_bins[1])
            add("charlie", native_bins[0])
            pool.wait(lambda state: all(state[n]["ready"] for n in ("alpha", "bravo", "charlie")))
            stages["three"] = traffic.measure("three", seconds, pool)

            # Pause only the ordinary writer; three readers run through the whole rollout.
            # Pin the real DB lock so a separately acknowledged assignment is in flight
            # when its selected node starts draining.
            traffic.pause_writer()
            singled = copy_visitor(operator)
            form = prepare(singled, DRAIN_REF)
            start = perf_counter_ns()
            with ThreadPoolExecutor(max_workers=1) as future_pool:
                with postgres.connection(pg) as pin:
                    postgres.execute(pin, "BEGIN")
                    postgres.execute(pin, LOCK)
                    pending = future_pool.submit(post, singled, form, DRAIN_REF)
                    pool.wait(lambda state: sum(n["sent_writes"] for n in state.values()) == 1, timeout=3)
                    selected = next(name for name, n in pool.inspect().items() if n["sent_writes"])
                    await_pg_waiter(pg, selected)
                    assert not pending.done()
                    # Preserve a different node so the pinned write has to finish on a retired one.
                    survivor = next(name for name in ("bravo", "charlie") if name != selected)
                    removed = [name for name in ("alpha", "bravo", "charlie") if name != survivor]
                    caps = pool.drain(removed)
                    held = pool.inspect()[selected]["sent_writes"]
                    assert held == 1 and not pending.done()
                    postgres.execute(pin, "COMMIT")
                replied_by = pending.result(timeout=12)
            assert replied_by == selected
            traffic.report_operation("transition", "write", start, None, DRAIN_REF, replied_by)
            pool.wait(lambda state: not any(state[n]["active"] for n in removed))
            for name in removed:
                stop_cleanly(apps[name])
            traffic.resume_writer()
            stages["one_after"] = traffic.measure("one_after", seconds, pool)
            assert all(pool.inspect()[n]["admitted"] == caps[n] for n in removed)

        final = ledger(pg)
        want = {k: dict(v, courier=COURIER, status="Assigned") if k in traffic.confirmed else v
                for k, v in before.items()}
        unexpected = sorted(k for k in final.keys() | want.keys() if final.get(k) != want.get(k))
        lost = [k for k in unexpected if k in traffic.confirmed]
        unacknowledged = [k for k in unexpected if k not in traffic.confirmed]
        control_health = pool.inspect()["unhealthy"]
        assert control_health["admitted"] == 0 and control_health["last_health_status"] == 503
        pool.drain([survivor])
        pool.wait(lambda state: state[survivor]["active"] == 0)
        stop_cleanly(apps[survivor])

    stage_report = {}
    for title, (elapsed, admissions) in stages.items():
        samples = [s for s in traffic.samples if s[0] == title]
        stage_report[title] = {"seconds": round(elapsed, 3), "proxy_admissions": admissions,
                               "overall": summarize(samples, elapsed),
                               "read": summarize([s for s in samples if s[1] == "read"], elapsed),
                               "write": summarize([s for s in samples if s[1] == "write"], elapsed)}
    counts = [sum(n > 0 for n in report["proxy_admissions"].values()) for report in stage_report.values()]
    transition = [s for s in traffic.samples if s[0] == "transition"]
    errors = sum(bool(s[3]) for s in traffic.samples)
    return {"stages": stage_report, "transition_operations": len(transition),
            "transition_errors": sum(bool(s[3]) for s in transition), "total_errors": errors,
            "harness_errors": traffic.extra,
            "load_profile": "pressure" if pressure else "paced",
            "client_pause_seconds": {"reader": traffic.read_pause, "writer": traffic.write_pause},
            "reconciliation": {"initial_records": len(before), "acknowledged": len(traffic.confirmed),
                               "final_records": len(final), "lost_or_wrong_acknowledged": lost,
                               "unacknowledged_changes": [
                                   {"reference": key, **traffic.failed_writes.get(key, {"step": "no_attempt"})}
                                   for key in unacknowledged],
                               "unexpected": unexpected},
            "drain": {"active_control_write": held, "acked_by_removed": replied_by,
                      "survivor": survivor, "clean_removals": removed, "new_requests_after_cut": 0},
            "unhealthy_control": dict(control_health, previously_ready=True), "native_frontends": ["Python", "Rust"] if frontends[0] != frontends[1] else ["Python"],
            "cookie_continuity": "readers kept the same authenticated observer cookie during every phase",
            "ok": not (unexpected or errors or traffic.extra) and counts == [1, 3, 1]
                  and all(x["overall"]["operations"] >= 12 and x["write"]["successful"] for x in stage_report.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=lambda s: Path(s).resolve(strict=True), required=True)
    parser.add_argument("--pg-share", type=lambda s: Path(s).resolve(strict=True))
    parser.add_argument("--rust", type=lambda s: Path(s).resolve(strict=True))
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--pressure", action="store_true",
                        help="increase offered load to reproduce the stock per-source rate limit; errors fail the run")
    options = parser.parse_args()
    if not sys.platform.startswith("linux") or not 2 <= options.seconds <= 10:
        parser.error("Use Linux and a duration from 2 to 10 seconds per steady phase.")
    py = [sys.executable, "-B", ROOT / "engc.py"]
    with TemporaryDirectory(prefix="plain-scale-lab-") as directory:
        work = Path(directory)
        with redirect_stdout(sys.stderr), postgres_server(options, work) as root:
            report = rollout(work, [py, [options.rust] if options.rust else py], root, options.seconds, options.pressure)
    print(json.dumps(report, indent=2))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
