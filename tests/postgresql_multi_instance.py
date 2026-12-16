"""06.13 two native Dispatch instances, one disposable PostgreSQL server."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier
import time

from postgresql_native import ROOT, control, dispatch, ENV, postgres, postgres_server
from plainc.app_tests import Visitor, form_values

D1 = "dispatch-one@example.test"
D2 = "dispatch-two@example.test"
TARGET = "DLV-1048"
LOCK = "SELECT pg_advisory_xact_lock(66229, 613)"
VALID = "Courier assigned"
CONFLICT = "This delivery must be unassigned"


def signup(visitor, email):
    visitor.open("/sign-up")
    visitor.open("/tap/create-account",
                 {"f-newemail": email, "f-newpassword": "local-only-test-password", "_back": "/sign-up"})


def courier_form(visitor, selected):
    visitor.open("/delivery/" + TARGET)
    assert 'formaction="/tap/assign-courier"' in visitor.page
    fields = form_values(visitor.page)
    return {**fields, "_back": "/delivery/" + TARGET, "f-central": selected}


def rows(db):
    return json.loads(postgres.query(db,
        """SELECT _plain_row->>'reference' AS ref, _plain_row->>'courier' AS courier,
                  _plain_row->>'status' AS status FROM deliveries ORDER BY _order""", []))


def promote_fixture_account(db, email):
    """Fixture administration only; production still authenticates and checks the stored role."""
    with postgres.connection(db) as con:
        postgres.execute(con, "BEGIN")
        postgres.execute(con, LOCK)
        answer = postgres.execute(con, """UPDATE plain_shared_app_v1 SET image=jsonb_set(image,'{globals,accounts}',
            (SELECT jsonb_agg(CASE WHEN v->>'email' = $1
                                THEN jsonb_set(v,'{role}',to_jsonb('dispatcher'::text))
                                ELSE v END ORDER BY i)
              FROM jsonb_array_elements(image->'globals'->'accounts') WITH ORDINALITY AS t(v,i))),
            revision=revision+1 WHERE singleton
            RETURNING EXISTS (SELECT 1 FROM jsonb_array_elements(image->'globals'->'accounts') a
                              WHERE a->>'email'=$1 AND a->>'role'='dispatcher') AS promoted""", ((25, email),))
        assert answer[0][0][2] == "t"
        postgres.execute(con, "COMMIT")


def await_both_waiting(db):
    limit = time.monotonic() + 5
    while time.monotonic() < limit:
        found = json.loads(postgres.query(db, """SELECT count(*) AS waiting FROM pg_stat_activity
            WHERE datname=current_database() AND wait_event_type='Lock' AND wait_event='advisory'""", []))
        if found[0]["waiting"] >= 2:
            return
        time.sleep(0.025)
    raise AssertionError("Both real server transactions never waited on the shared app lock")


def exercise(work, clis, db):
    stock = (ROOT / "examples/apps/dispatch.eng").read_text(encoding="utf-8")
    assert stock.count('"dispatch.db"') == stock.count('"dispatch-sessions.json"') == 1
    src = work / "dispatch.eng"
    src.write_text(stock.replace('"dispatch.db"', f'"{db}"').replace('"dispatch-sessions.json"', f'"{db}"'),
                   encoding="utf-8")
    binaries = []
    for i, cli in enumerate(clis):
        exe = work / f"dispatch-{i}"
        control([*cli, "build", src, "-o", exe], work, ENV)
        binaries.append(exe)
    if clis[0] != clis[1]:
        for verb, flags in (("check", ["--json"]), ("core", []), ("ir", []),
                            ("explain", []), ("fmt", ["--check"])):
            out = [control([*cli, verb, src, *flags], work, ENV) for cli in clis]
            assert out[0] == out[1], verb
    invalid = work / "raw.eng"
    invalid.write_text(src.read_text(encoding="utf-8") + f'\nrun the query "select 1" on "{db}".\n',
                       encoding="utf-8")
    issues = []
    for cli in clis:
        denied = subprocess.run([*cli, "ir", str(invalid)], cwd=work, env=ENV,
                                text=True, capture_output=True, timeout=10)
        assert denied.returncode != 0 and "does not support raw SQL" in denied.stdout + denied.stderr, denied
        issues.append((denied.returncode, denied.stdout, denied.stderr))
    assert issues[0] == issues[1], issues
    reference = subprocess.run([*clis[0], "run", str(src)], cwd=work, env=ENV,
                               text=True, capture_output=True, timeout=10)
    assert reference.returncode != 0 and "supported by native Linux builds only" in reference.stdout + reference.stderr
    assert not (work / "plain.lock").exists()
    with ExitStack() as stack:
        bins = []
        for i, binary in enumerate(binaries):
            directory = work / f"instance-{i}"
            directory.mkdir()
            bins.append(stack.enter_context(dispatch(directory, [binary])).port)
        a, b = bins
        assert a != b
        one, two = Visitor(a), Visitor(b)
        signup(one, D1)
        signup(two, D2)
        before = rows(db)
        # Reuse the signed-in A cookie on B, no password or sticky routing.
        crossed = Visitor(b)
        crossed.cookie, crossed.token = one.cookie, one.token
        crossed.open("/account")
        if not (D1 in crossed.page and "Sign out" in crossed.page):
            q = postgres.query(db, """SELECT revision, jsonb_array_length(image->'globals'->'accounts') AS accounts,
                (SELECT count(*) FROM jsonb_each(image->'users') WHERE value->>'email' = $1) AS session
                FROM plain_shared_app_v1""", [(25, D1)])
            raise AssertionError((crossed.path, bool(one.cookie), D1 in one.page, q,
                                  "Sign out" in crossed.page, "There is already" in one.page))
        # A fixed 19-digit visit ID exercises the full native cookie range:
        # the ordinary Plain whole-number parser intentionally accepts only 18 digits.
        with postgres.connection(db) as con:
            postgres.execute(con, "BEGIN")
            postgres.execute(con, LOCK)
            postgres.execute(con, """UPDATE plain_shared_app_v1 SET image=jsonb_set(image,'{users,4000000000000000000}',
                (SELECT value FROM jsonb_each(image->'users') WHERE value->>'email'=$1 LIMIT 1)),
                revision=revision+1 WHERE singleton""", ((25, D1),))
            postgres.execute(con, "COMMIT")
        large_cookie = Visitor(b)
        large_cookie.cookie = "plain_id=4000000000000000000"
        large_cookie.open("/account")
        assert D1 in large_cookie.page, "19-digit native visit ID lost on restore"
        original_fields = courier_form(one, "Eli Novak")
        original_token = one.token
        crossed.token = original_token

        # An authenticated observer's direct forged request cannot assign.
        two.open("/delivery/" + TARGET)
        assert 'formaction="/tap/assign-courier"' not in two.page
        two.open("/tap/assign-courier", original_fields)
        assert rows(db) == before
        promote_fixture_account(db, D2)
        opponent = Visitor(a)
        opponent.cookie, opponent.token = two.cookie, two.token
        opponent_fields = courier_form(opponent, "Amara Ellis")
        one_fields = courier_form(one, "Eli Novak")
        crossed.token = one.token

        # A subscriber on both servers proves at least one receives the peer's
        # state change, whichever process wins.
        with ExitStack() as listeners:
            events = []
            for port in (a, b):
                event_conn = listeners.enter_context(closing(HTTPConnection("127.0.0.1", port, timeout=8)))
                event_conn.request("GET", "/events", headers={"Cookie": crossed.cookie})
                stream = listeners.enter_context(event_conn.getresponse())
                assert stream.status == 200 and "text/event-stream" in stream.getheader("Content-Type")
                events.append((stream, int(next(line for line in stream if line.startswith(b"data:"))[5:])))
            start = Barrier(3)

            def assign(visitor, fields):
                start.wait(timeout=3)
                visitor.open("/tap/assign-courier", fields)
                return visitor.page

            with ThreadPoolExecutor(max_workers=2) as pool:
                with postgres.connection(db) as pinned:
                    postgres.execute(pinned, "BEGIN")
                    postgres.execute(pinned, LOCK)
                    e = pool.submit(assign, crossed, one_fields)
                    f = pool.submit(assign, opponent, opponent_fields)
                    start.wait(timeout=3)
                    await_both_waiting(db)
                    postgres.execute(pinned, "COMMIT")
                pages = [e.result(timeout=10), f.result(timeout=10)]
            for stream, old in events:
                updates = (int(line[5:]) for line in stream if line.startswith(b"data:"))
                assert next(epoch for epoch in updates if epoch > old) > old
        winners = [i for i, page in enumerate(pages) if VALID in page]
        losers = [i for i, page in enumerate(pages) if CONFLICT in page]
        assert len(winners) == len(losers) == 1 and winners != losers, (winners, losers)
        selected = ("Eli Novak", "Amara Ellis")[winners[0]]
        want = [dict(row, courier=selected, status="Assigned") if row["ref"] == TARGET else row for row in before]
        assert rows(db) == want
        # Both instances eventually render the exact database winner.
        for port in (a, b):
            visitor = Visitor(port)
            visitor.cookie = one.cookie
            visitor.open("/delivery/" + TARGET)
            assert selected in visitor.page and "Assigned" in visitor.page
        # A PostgreSQL failure must roll back both the kept row and the shared
        # in-memory image. The party signing out cannot resurrect on the peer.
        postgres.query(db, """CREATE FUNCTION fail_test_assignment() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'intentional test rejection'; END $$""", [])
        postgres.query(db, """CREATE TRIGGER fail_test_assignment BEFORE UPDATE ON deliveries
            FOR EACH ROW WHEN ((OLD._plain_row->>'reference')='DLV-1047'
                AND (OLD._plain_row->>'courier') IS DISTINCT FROM (NEW._plain_row->>'courier'))
            EXECUTE FUNCTION fail_test_assignment()""", [])
        one.open("/delivery/DLV-1047")
        assert 'formaction="/tap/assign-courier"' in one.page
        try:
            one.open("/tap/assign-courier", {**form_values(one.page), "_back": "/delivery/DLV-1047",
                                          "f-north": "Jules Reyes"})
        except ValueError as e:
            assert "HTTP 500" in str(e), e
        else:
            raise AssertionError("The forced PostgreSQL rejection did not fail")
        assert rows(db) == want
        crossed.open("/delivery/DLV-1047")
        assert "Unassigned" in crossed.page
        old_cookie = one.cookie
        one.open("/account")
        one.open("/tap/sign-out", {"_back": "/account"})
        stale = Visitor(b)
        stale.cookie = old_cookie
        stale.open("/account")
        assert D1 not in stale.page and "Sign in" in stale.page
    assert not any(work.rglob("*.db")) and not any(work.rglob("*sessions.json"))
    print("two native processes: cookie and CSRF transferred; observer denied; "
          "one assignment/one explicit conflict; SSE on both; forced rollback and shared sign-out")


def stock_negative(original, work, db):
    """Show both original deficiencies without changing a stock runtime."""
    work.mkdir()
    source = work / "dispatch.eng"
    source.write_text((original / "examples/apps/dispatch.eng").read_text(encoding="utf-8")
                      .replace('"dispatch.db"', f'"{db}"'), encoding="utf-8")
    binary = work / "dispatch"
    control([sys.executable, "-B", original / "engc.py", "build", source, "-o", binary], work, ENV)
    with ExitStack() as stack:
        visitors = []
        for i in range(2):
            directory = work / f"instance-{i}"
            directory.mkdir()
            visitors.append(stack.enter_context(dispatch(directory, [binary])))
        a, b = visitors
        signup(a, D1)
        copied = Visitor(b.port)
        copied.cookie = a.cookie
        copied.open("/account")
        assert copied.path == "/sign-in" and D1 not in copied.page
        signup(b, D2)
        fields = [courier_form(a, "Eli Novak"), courier_form(b, "Amara Ellis")]

        def assign(args):
            visitor, form = args
            visitor.open("/tap/assign-courier", form)
            return VALID in visitor.page

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(assign, zip(visitors, fields))) == [True, True]
        assert sum(r["ref"] == TARGET and r["status"] == "Assigned" for r in rows(db)) == 1
    print("Exact stock: session lost on switch, and both stale assignments report success.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin", type=Path, required=True)
    p.add_argument("--pg-share", type=Path)
    p.add_argument("--rust", type=Path)
    p.add_argument("--stock-root", type=Path, help="optional pristine base for the stock negative controls")
    args = p.parse_args()
    args.pg_bin = args.pg_bin.resolve(strict=True)
    if args.pg_share:
        args.pg_share = args.pg_share.resolve(strict=True)
    py = [sys.executable, "-B", str(ROOT / "engc.py")]
    with TemporaryDirectory(prefix="plain-shared-app-") as scratch:
        work = Path(scratch)
        with postgres_server(args, work) as base:
            postgres.query(base + "postgres", "CREATE DATABASE dispatch_shared", [])
            exercise(work, [py, [str(args.rust.resolve())] if args.rust else py], base + "dispatch_shared")
            if args.stock_root:
                postgres.query(base + "postgres", "CREATE DATABASE dispatch_stock", [])
                stock_negative(args.stock_root.resolve(strict=True), work / "stock", base + "dispatch_stock")


if __name__ == "__main__":
    main()
