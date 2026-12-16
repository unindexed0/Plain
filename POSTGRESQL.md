# PostgreSQL queries and app collections

A database argument beginning with `postgresql://` or `postgres://` selects
PostgreSQL. Ordinary filenames, including `dispatch.db`, still select SQLite.
The native executable and reference interpreter load the system libpq when
they first use PostgreSQL; SQLite builds and runs do not need libpq or its
headers. The Linux package is called `libpq5` on Debian.

```plain
run the query "select $1 as note, $2 as delivery" on "postgresql:///dispatch" with "O'Reilly" and 7 and remember the rows as rows.
say rows.
```

With an existing database and local libpq connection settings, this prints
`[{"note": "O'Reilly", "delivery": 7}]`. Use PostgreSQL's numbered placeholders
(`$1`, `$2`, ...) with the usual Plain `with` clause. Parameters are bound by
libpq, not substituted into SQL. Each query is one SQL statement. Text,
integers, decimals, yes/no and money are bound as the corresponding
PostgreSQL types; use PostgreSQL casts for other column types. Rows are JSON,
including decoded boolean and JSON/JSONB values. Binary and non-finite numeric
results become JSON null. Other result types use PostgreSQL's text rendering.
Connection and query failures are of kind `database`.

An app can opt in with the existing declaration:

```plain
the app keeps deliveries in the database "postgresql:///dispatch".
```

PostgreSQL keeps the list in one table named after the collection, with one
JSONB object per list position (`_plain_row`, ordered by `_order`). Opening the
app again loads that ordered list; storing writes only changed positions in
one statement, deletes positions no longer in the list, and preserves an empty
list. This layout differs intentionally from SQLite's relational field
columns and does not require a schema migration for a new field. Use SQL
JSON operators to inspect the collection, for example:

```sql
SELECT _plain_row->>'reference', _plain_row->>'courier'
FROM deliveries ORDER BY _order;
```

The role must have permission to create and read/write the collection table
in its configured schema. Use libpq's normal local configuration or password
file; do not put passwords in source. A connection is opened for each call.
This does not introduce connection pooling, cross-list transactions, relational
migration support for PostgreSQL, or by itself protection against concurrent
whole-list writes. The separate [shared app memory preview](SHARED-POSTGRESQL-APP.md)
can serialize an opt-in app's PostgreSQL writes. Existing SQLite behavior is unchanged.

## Local verification

Run `python3 tests/postgresql_native.py --pg-bin /path/to/postgresql/bin
--pg-share /path/to/postgresql/share --rust /path/to/plain` with Clang,
Boehm GC, libpq, and PostgreSQL available. Omit `--pg-share` if `initdb` can
locate its own distribution files. The test starts a fresh, disposable
loopback-only database server, uses the actual Dispatch app, exercises its
courier assignment and checks the persisted database row and rendered page
after restarting the executable. No pre-existing database is read.

## Backup and restore verification

Use the PostgreSQL client tools compatible with your server. Configure
credentials through libpq, not through command-line passwords. Use a dedicated
empty target database with a different connection string from the source.

```sh
pg_dump --format=custom --file=app.dump "$SOURCE_DB"
pg_restore --exit-on-error --single-transaction --no-owner --no-privileges \
    --dbname="$EMPTY_RESTORE_DB" app.dump
```

The dump is a consistent committed snapshot of one database, not a cluster
backup. This recipe does not copy grants or original ownership; configure and
verify those separately for the restore role. In the separate database compare
expected row counts and representative joins, foreign-key constraints, and any
application-maintained schema history. Run an app configured for the restored
database and confirm its kept lists before considering a switch. On any error,
discard the failed restore database and leave the source connection unchanged.
This recipe does not automate a production cutover.

`tests/postgresql_backup_native.py` exercises both the successful restore and
rejection of a damaged archive on a disposable loopback database, with an
uncommitted source insert excluded from the archive.
