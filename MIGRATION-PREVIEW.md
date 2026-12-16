# Managed SQLite column migrations

Managed collections declared with "the app keeps ... in the database ..."
still add missing columns when the managed-row writer first needs them. The
writer now records each successful addition in the database's reserved
__plain_schema_migrations_v1 table. Versions start at 1 and increase across
managed tables in that database. The ALTER, receipt and row update commit in
the same SQLite transaction. A rejected write rolls all of them back; a
restart or repeat write does not add another receipt for an existing column.
This affects the managed-row writer only, not arbitrary SQL or process-local
app state. Older columns that already exist are not retroactively logged.
Ephemeral sealed mixed-test fixture databases retain their fixed-schema
behavior and are not upgraded by this mechanism.

Run either command from the directory in which you ordinarily run the app:

    python3 engc.py migration-preview app.eng
    plain migration-preview app.eng

The command compiles the declarations without launching the app and prints
a JSON array, in declaration order. Each entry has database and table,
create_table, applied version/column pairs, and add in declared column order.
This is a read-only preview, not a reserved version or an apply command.
Missing files stay missing. Existing databases are opened using SQLite's
read-only mode; databases requiring recovery may need to be reopened normally
first. Planned columns are recorded only when the managed writer actually
adds them. A normal restart by itself does not force a schema write.

Example source: tests/fixtures/migration_notes.eng. An old notes table with
only name plus the managed _id/_order fields previews tier and code. After a
successful Add action, applied is [[1,"tier"],[2,"code"]] and add is empty.
Existing values and row order stay intact.

The journal is application-owned metadata. An incompatible object occupying
its reserved name, unexpected attached trigger/index, or noncontiguous version
history fails closed. It is not cryptographic authentication or a schema
rollback/rename mechanism. Deleting receipts manually is not supported.
The Rust source-checkout preview uses Python 3 with its standard sqlite3
module to read the plan produced by the Rust checker. Native app execution
does not need Python for migration journaling. No language/LLVM ABI changes.
