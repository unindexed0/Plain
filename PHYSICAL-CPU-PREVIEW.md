# Experimental Linux physical CPU profile (Python and Rust CLI)

Run `plain profile --physical FILE [ARGS...]` (or `python3 engc.py profile --physical FILE [ARGS...]`) in a native Linux
Clang/Boehm environment. The selector precedes the filename; a trailing
`--physical` is still an application argument to the existing profile route.
Web and bot programs, cross targets, and combination with list profiling are
not supported. The probe deoptimizes generated application functions to
preserve their physical frames. Do not compare these CPU estimates as
production benchmark numbers. The existing optimized statement profile
remains `profile FILE`.

The separate `cpu-physical` runtime object cache key includes its compile flags
and backend file. Normal builds and the old CPU profile exclude the new file
from their cache fingerprint. The backend is linked instead of
`runtime/cpu_profile.c`, not in addition to it. This preview uses the platform's
Clang default unwinder linkage and deliberately disables LTO at the application
and runtime boundary. Program stdout and exit status are still passed through;
the report is on stderr.

The bounded estimate is main-thread only. Wait exclusion brackets explicit
`wait` calls, not arbitrary blocking operations. Up to twelve hot statements are shown with their source file, line and Plain function.
Both native frontends use the same C backend and output format; timing estimates
need not match.

Test Python with `SDK=/path/to/sysroot bash tests/private-physical/cli-check.sh`.
With a configured native toolchain, compare both frontends using
`python3 tests/private-physical/paired-cli.py path/to/rust/plain`.

Run `python3 tests/private-physical/deep-check.py path/to/rust/plain` for native
recursive stack truncation, inclusive identity de-duplication, and error/exit
passthrough. In capped samples only observed physical frames receive inclusive
time; omitted frames are not inferred. The clock-failure proof uses an injected
clock error; a native run keeps its program exit status and reports the probe
as unavailable.
