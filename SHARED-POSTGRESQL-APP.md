# Shared PostgreSQL app memory (native Linux preview)

Use the same literal PostgreSQL URI for an app's kept lists and its memory:

    the app keeps deliveries in the database "postgresql:///dispatch_shared".
    remember everything in "postgresql:///dispatch_shared".

For Dispatch, replace the delivery database and session filename with that URI.
Build a native Linux executable and run equivalent builds against the same
dedicated database. Use a trusted PostgreSQL role and normal libpq settings;
do not put passwords in source. Serve the instances behind the same public
cookie scope. A filename in the memory sentence still uses ordinary local
memory, even if the app keeps rows in PostgreSQL.

The preview keeps a private typed memory image, signed-form key and live
version in PostgreSQL. A request authorizes using the current shared memory.
One PostgreSQL transaction owns the comparison, managed kept-list changes and
revision-checked memory save. A success response is sent only after that commit.
In Dispatch the first request to find the delivery unassigned assigns its
courier, and the second sees that the delivery must be unassigned instead of
overwriting it. A failed write is not published. Signed-in visitors move
between instances, including with a form issued by the other instance.
A completed sign-out invalidates the old visit on all instances. Live pages
observe a committed database version without sticky routing.

Use one app per dedicated database and equivalent builds. Do not change the
layout while the instances run or write app state/kept tables out of band.
Keep the database private: its state contains sessions, account data and
CSRF key material. The memory image is limited to 8 MiB; requests are
intentionally serialized, so this is not general scale-out. Use an upstream
shared rate limiter when exposing multiple instances; existing per-process
throttles do not provide shared rate limits. Raw SQL in the app, paired SQLite
writes, uploads and schedules are outside this preview. File, network and
subprocess effects are not rolled back. The Python interpreter cannot run
this mode; both compilers support building it natively.

Test with local Clang and a real PostgreSQL installation:

    python3 tests/postgresql_multi_instance.py --pg-bin /path/to/pgsql/bin \
      --pg-share /path/to/pgsql/share --rust /path/to/plain

The test creates a fresh loopback-only server and two real native executables.
It does not reach an existing database.
