# Back up and restore a Plain SQLite database

SQLite is the supported database driver for Plain's kept tables and raw SQL.
These source-checkout commands use Python 3.11+ with its standard SQLite
module. They work on database files from either compiler or the reference
interpreter, without running or compiling the app. No app setting is needed.

From the Plain checkout (using absolute paths for the database locations):

```sh
python3 tools/sqlite_backup.py backup /app/notes.db /backups/notes-2026-12-16.sqlite
python3 tools/sqlite_backup.py verify /backups/notes-2026-12-16.sqlite
python3 tools/sqlite_backup.py restore /backups/notes-2026-12-16.sqlite /verify/notes.db
```

Use directories that already exist and that you control. The backup is one
consistent SQLite read snapshot, including committed data in an active WAL
and excluding uncommitted changes. Do not copy a running database file with
`cp` or copy WAL sidecars into the backup location. A rollback-journal writer
or database requiring recovery can make the read fail; do not remove sidecars
to work around it. Let the normal app/SQLite process finish recovery and retry.
WAL mode may create or access source shared-memory sidecars; the tool does
not update source database data or switch its journal mode.

Both backup and restore stage the new file beside its intended destination,
check all database pages with `PRAGMA integrity_check`, check foreign-key
relations with `PRAGMA foreign_key_check`, and validate the Plain managed
migration table if present. The JSON report includes SQLite `user_version`,
the latest Plain managed version and every managed migration receipt. These
are different counters and may legitimately differ. SQLite's internal
`schema_version` cookie is not a Plain migration version and may change during
a copy. A new file is published only after validation; existing paths
(including symlinks) and destination SQLite sidecars are refused. Choose a
separate restore path. This tool does not overwrite or replace an existing
database for cutover. Restore and verify expect a standalone rollback-mode
file made by this procedure, not an arbitrary SQLite database and its sidecars.

Compare your recorded expected versions and migration receipts against the
report, and run both workflows below against the **separate** restored copy:

1. With the app's usual database filename in the restored directory, use
   `plain migration-preview /path/to/app.eng` or
   `python3 engc.py migration-preview /path/to/app.eng`. Compare applied
   versions and any pending additions to the expected schema.
2. Restart a test instance from that directory. Read representative saved
   records and a joined relationship (for example, an order and its customer).
   Keep the live app and source database untouched while checking the restored
   instance; use local test ports and do not start apps with production side
   effects against the restored copy.

This is for trusted local files in private directories, with no other process
creating or replacing names in the destination directory. It requires an
ordinary filesystem that supports hard links in the destination directory;
unsupported filesystems fail without publishing an output. It is a snapshot
of one database, not a cross-database/app-state snapshot or live cutover. The
artifact is sensitive application data: preserve its restricted permissions,
protect it at rest, and retain an independent digest if you need to detect
substitution or changes that are still valid SQLite. Integrity checks are not
authentication and do not make an arbitrary supplied database safe to run.
