"""A failed kept-table write does not poison the next write in the same process."""
from contextlib import closing
import json
import os
from pathlib import Path
import selectors
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plainc import llvm  # noqa: E402

PROBE = r'''
#include <assert.h>
#include <setjmp.h>
#include <stdio.h>
#include <string.h>
#include "plain_rt.h"

extern void pl_init(int, char **);
extern void *pl_try_push(void);
extern char *pl_error_kind(void), *pl_error_text(void);
extern char *pl_db_rows(const char *, const char *);
extern int64_t pl_db_keep(const char *, const char *, const char *);

int main(int argc, char **argv) {
    assert(argc == 3);
    pl_init(argc, argv);
    const char *file = argv[1];
    const char *update = "[{\"name\": \"original\", \"tier\": \"gold\"}, {\"name\": \"tail\"}]";
    char *loaded = pl_db_rows(file, "shards");
    assert(strstr(loaded, "original") && strstr(loaded, "tail"));
    assert(!pl_db_keep(file, "shards", loaded));
    if (!strcmp(argv[2], "retry")) {
        if (!setjmp(*(jmp_buf *)pl_try_push())) {
            pl_db_keep(file, "shards", update);
            return 2;
        }
        assert(!strcmp(pl_error_kind(), "database"));
        assert(!strcmp(pl_error_text(), "The database said: test write rejected."));
        puts("rolled back");
        fflush(stdout);
        assert(getchar() == 'r');
    }
    assert(!pl_db_keep(file, "shards", update));
    assert(!pl_db_keep(file, "shards", update));
    puts("saved");
}
'''


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux native build tools")
class KeptSQLiteRetry(unittest.TestCase):
    def test_query_rejects_wrong_binding_count_and_failed_binds_before_stepping(self):
        fixture = Path(__file__).with_name("sqlite_query_bindings.c")
        runtime = ROOT / "runtime"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "bindings"
            subprocess.run(
                [os.environ.get("CC", "clang"), "-std=gnu11", "-O2", "-ffunction-sections",
                 "-fdata-sections", "-Wl,--gc-sections", "-I", runtime, fixture,
                 *(runtime / name for name in ("core.c", "json.c", "list.c", "crypto.c")),
                 "-lgc", "-ldl", "-lm", "-pthread", "-o", executable],
                check=True, timeout=30,
            )
            env = dict(os.environ)
            env.pop("PLAIN_TRACEPARENT", None)
            env.pop("PLAIN_TRACE_FILE", None)
            subprocess.run([executable], env=env, check=True, timeout=5)
            trace = root / "query.jsonl"
            trace.touch(mode=0o600)
            parent = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
            subprocess.run([executable], env=dict(env, PLAIN_TRACE_FILE=str(trace), PLAIN_TRACEPARENT=parent),
                           check=True, timeout=5)
            spans = [json.loads(line)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
                     for line in trace.read_bytes().splitlines()]
            self.assertEqual([span["status"]["code"] for span in spans], [2, 2, 2, 2, 0, 0, 0, 2])
            self.assertTrue(all(span["name"] == "db.query" and span["parentSpanId"] == "2" * 16
                                for span in spans))

    def test_kept_write_reads_live_schema_under_transaction(self):
        fixture = Path(__file__).with_name("sqlite_kept_live_schema.c")
        runtime = ROOT / "runtime"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "live-schema"
            subprocess.run(
                [os.environ.get("CC", "clang"), "-std=gnu11", "-O2", "-ffunction-sections",
                 "-fdata-sections", "-Wl,--gc-sections", "-I", runtime, fixture,
                 *(runtime / name for name in ("core.c", "json.c", "list.c", "crypto.c")),
                 "-lgc", "-ldl", "-lm", "-pthread", "-o", executable],
                check=True, timeout=30,
            )
            result = subprocess.run([executable, root / "case.db"], capture_output=True, timeout=10)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            self.assertEqual(result.stdout, b"schema refresh, rollback, retry, and unchanged rerun passed\n")

    def test_failed_column_addition_can_be_retried_without_restarting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, executable, database = (root / name for name in ("probe.c", "probe", "ops.db"))
            source.write_text(PROBE, encoding="utf-8")
            subprocess.run(["clang", "-O2", *llvm.LTO, "-I", ROOT / "runtime", source,
                            *llvm.runtime_objects(False, db=True), "-lgc", "-lm", "-ldl",
                            "-o", executable], check=True, timeout=60)
            with closing(sqlite3.connect(database)) as db:
                db.executescript("""
                    CREATE TABLE shards (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL, name TEXT);
                    INSERT INTO shards VALUES (41, 1, 'original'), (47, 2, 'tail');
                    CREATE TRIGGER stop_update BEFORE UPDATE ON shards
                    BEGIN
                        SELECT RAISE(ABORT, 'test write rejected');
                    END;
                """)
            original = database.read_bytes()
            with subprocess.Popen([executable, database, "retry"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
                try:
                    with selectors.DefaultSelector() as ready:
                        ready.register(child.stdout, selectors.EVENT_READ)
                        self.assertTrue(ready.select(8), "no rollback acknowledgement")
                        self.assertEqual(child.stdout.readline(), b"rolled back\n")
                    self.assertEqual(database.read_bytes(), original)
                    with closing(sqlite3.connect(database)) as db:
                        db.execute("DROP TRIGGER stop_update")
                        db.commit()
                    out, err = child.communicate(input=b"r", timeout=8)
                    self.assertEqual((child.returncode, out, err), (0, b"saved\n", b""))
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.communicate(timeout=8)
            expected = self.snapshot(database)
            self.assertEqual(expected[1], ((41, 1.0, "original", "gold"), (47, 2.0, "tail", None)))
            again = subprocess.run([executable, database, "reopen"], capture_output=True, timeout=8)
            self.assertEqual((again.returncode, again.stdout, again.stderr), (0, b"saved\n", b""))
            self.assertEqual(self.snapshot(database), expected)

    @staticmethod
    def snapshot(database):
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            return (db.execute("PRAGMA schema_version").fetchone()[0],
                    tuple(db.execute("SELECT _id, _order, name, tier FROM shards ORDER BY _order")))
