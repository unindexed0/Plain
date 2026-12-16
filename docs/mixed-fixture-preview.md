# Linux mixed fixture preview (source checkout)

`plain test FILE --mixed-fixtures-preview '{"notes":[{"name":"First","code":"A"}],"state":"fresh"}'`
and the same option on `engc.py test` launch the finite notes+state preview.
Do not combine this option with ordinary fixtures, mocks, tracing,
snapshot updates, or `--incremental`. This option is explicit; ordinary tests and UTF-8
`--fixtures` retain their existing semantics. Ineligible explicitly opted-in
programs fail without launching, rather than silently running an ordinary
app and dropping the requested isolation.

The manifest supplies up to 24 rows with only `name` and `code`, each UTF-8
text at most 256 bytes, in list order, and a `state` UTF-8 string up to 4096
bytes. No external file/path, database image, arbitrary table schema, or
SQL is accepted. Internally the launcher builds the approved notes schema.
Only the fixed notes.db/notes managed list plus literal state.txt actions
from the finite checked source subset are allowed. Open/tap/screen app tests
are supported. No imports, helpers, dynamic paths, append, foreign calls,
extra databases, ambient network/actions, DB export, or VFS access.

Uses a trusted source checkout, Linux procfs and sealed descriptors,
Python 3.11+ (stdlib only, with SQLite serialize), Clang 19, LLD,
system C headers, Boehm GC (headers and library), OpenSSL headers/libraries,
libcurl headers/library, and the Linux libsqlite3.so.0 runtime exporting
sqlite3_deserialize. Libc/pthreads, libm and libdl are system link dependencies.
No package fetch, network login, or remote runtime is used. Rust delegates only the sealed launch and
report orchestration to the companion script: its actual Rust parser,
type checker and LLVM lowerer emit the app. Python emits via the reference
frontend. The Rust binary must be built from and kept paired with the same
trusted source checkout; its compile-time Cargo manifest directory locates
the companion, invoked with isolated Python startup (`python3 -I`). This is
not an installed/distributable preview until the companion and runtime sources
are packaged together. A Linux /proc/self/fd executable mapping and memfd
execution must be permitted by the host. Toolchain/bootstrap and private
build source are trusted; user manifests provide only typed rows/text.
Existing channel, scalar-step, task deadline, parallel debugger, HTTP, or nested cancel preview toggles conflict and
must be unset for this mode; ordinary commands are not changed by this guard.
The native build subprocesses omit the HTTP preview flag defensively.
The sealed preview build is fresh and ignores ambient PLAIN_OBJECT_CACHE;
ordinary incremental and object-cache behavior is not changed.
Before native link both use the checked effect-count and direct-call
gate. The trusted build's exact artifact bytes are sealed before execution.
Each case owns loopback port, file and temp directory/environment, and
an in-memory SQLite connection copied from the immutable seed image. The
file uses descriptor-only reads/writes; a failed in-place write is not
guaranteed atomic. No broad sandbox or general SQLite VFS is claimed.

Runs serial unless `PLAIN_LITERAL_SCREEN_WORKERS=4` is set. Started cases
in each bounded group wait briefly for all children to become ready, and
reports remain in source order. Temporary files and children are cleaned up
on success, assertion failure, and blocked enrollment.

To exercise public preview and ordinary fallback, build Rust in that
checkout, set `PLAIN_PREVIEW_RUST` to the binary, and run
`python3 tests/mixed_preview_cli_matrix.py` with the LLVM/native tools on PATH. The startup failure/descriptor regression
is python3 tests/mixed_preview_startup_cleanup.py.

To verify coexistence with ordinary incremental compilation, run
python3 tests/mixed_preview_cache_smoke.py with the same Rust binary.
