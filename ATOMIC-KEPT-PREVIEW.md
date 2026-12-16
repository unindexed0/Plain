# Experimental SQLite changes to a pair of kept tables

Default Plain 2026 semantics are unchanged. In an app, enable the SQLite
preview explicitly at compile time, or when starting the Python interpreter:

    PLAIN_EXPERIMENTAL_ATOMIC_KEPT=1 plain build tests/atomic_dispatch_preview.eng -o dispatch

Use the existing do the following as one change block inside an app action.
Each eligible block directly references exactly two initialized kept collections
declared with the same literal persistent SQLite database filename. Writes follow
their declaration order and commit on one connection. The preview does not
attach databases, enroll PostgreSQL, modify migration rules, or make separate
app instances coordinate their cached state.

The block can assign values and fields, add to collections, and use local
conditions with pure expressions. The preview rejects unproven aliases as a
substitute for the required direct kept references, separate files or one table,
calls, nested error scopes, early exits, and irreversible operations. The block
contains no independently emitted raw SQL. It does not change semantics or
write scheduling for statements outside it.

On success the two SQL tables and their in-memory persistence metadata are
published together. If opening, planning, writing or committing the database
transaction fails, the write is rolled back and the original database error
goes to the surrounding try. The existing change snapshot restores affected
values, lists and objects in place, including aliases. Tests distinguish
a real rollback from a later compensating commit by inspecting an audit table.

Run the real SQLite loopback acceptance fixture with both native CLIs and
the reference interpreter:

    python3 tests/atomic_kept_native.py /path/to/plain

The helper creates isolated databases, installs a journal rejection trigger,
checks an aliased in-memory courier value and the durable database, retries
in the same server process, and restarts to verify both successful rows.
