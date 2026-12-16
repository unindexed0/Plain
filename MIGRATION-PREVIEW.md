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


## Explicitly renaming a managed field

Stop app writers and back up the database first. Update the app declaration
to use the new field name, then run from the app's database directory:

    plain migration-preview app.eng --rename orders zone district
    plain migration-rename app.eng orders zone district

The Python CLI supports the same commands. The first is read-only; the
second applies exactly one operation. The checked app must own the
managed table and declare the destination instead of the source. Source
and destination must be simple literal identifiers, and neither can be
the managed _id or _order columns. Case-only renames, generated columns,
and occupied targets (including a different letter case) are refused.
A recorded retired name cannot be reused. The DB must already be a
regular local file, not a symlink or a URI.

SQLite 3.26 or newer performs ALTER TABLE ... RENAME COLUMN inside a
write transaction. Rows and indexes are not copied or rebuilt by Plain;
SQLite updates dependent index definitions, views and triggers or rolls
back on error. The planner checks the current schema under the same
write lock before touching it. The migration and its two journal rows
commit together; the companion __plain_schema_renames_v1 records the
source at the same version as the ordinary receipt for the destination.
Preview adds rename history only if there is some. Repeating precisely
an applied migration is read-only; a target without a matching receipt
does not count as an applied rename.

Do not restart an older app after the operation. The managed writer
refuses to add a recorded retired field back. This is not a way to
rename arbitrary user SQL tables, rewrite live runtime state, or
coordinate deployments. The Rust source-checkout commands use the
same local Python sqlite3 helper as the 05.07 preview; compiled native
app execution still has no Python dependency for the journal check.
