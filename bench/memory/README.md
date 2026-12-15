# List growth at a checkpoint (Linux native only)

Build a single-threaded command-line program with a source line in the main
file. The native executable reports once to stderr, **before** the first
execution of that statement on the main thread. Pick a distinct statement,
not a blank line, header or comment. A line never reached produces no report.
The variable is a build option, not a run option. Rebuild without it to remove
the instrumentation. No paths, machine details, list contents or addresses
are recorded, only source basenames (spaces, controls and % are escaped).

```sh
PLAIN_LIST_PROFILE_LINE=11 python3 engc.py build bench/memory/growth.eng -o growth-py
PLAIN_LIST_PROFILE_LINE=11 compiler-rs/target/release/plain build bench/memory/growth.eng -o growth-rs
./growth-py
./growth-rs
```

This counts only backing-array growth from explicit list additions on the
main thread. It excludes headers, elements' own allocations, literals,
comprehensions, internal helpers, other threads and all other allocation
types. Sites with identical basename and line share a counter. In the fixture,
the temporary additions on line 3 request 1,044,480 bytes over 64 calls. The
saved additions on line 7 request 65,472 bytes cumulatively; the final 32,768
byte array is needed after the snapshot. The distinction is between all
requested backing storage and the sampled allocations surviving a forced
collection, **not** an exact measure of language-level reachability.

- requested_bytes counts the entire new capacity at each growth, not the delta.
- sampled_surviving_bytes counts tracked arrays not cleared by Boehm after a
  forced collection. Atomic, unscanned weak slots do not root the arrays.
  Conservative stack/register values can keep discarded arrays alive. Never
  infer a leak from a nonzero survivor count alone.
- Up to 256 sites and 8,192 growth events are tracked, first come first served.
  overflow_bytes covers sites beyond that bound; unsampled_bytes at a tracked
  site includes exhausted slots and failed weak registrations. No extrapolation.
- peak_rss_kib is the process high-water RSS through the snapshot, including
  unrelated code, heap slack and profiler overhead, not summed allocations or
  peak live list bytes. A negative number denotes unavailable RSS.
- Profiling adds a call per explicit append, site lookup and weak registration
  on growth, about 200 KiB of fixed metadata plus collector bookkeeping on
  first use, and one forced collection. Do not benchmark throughput with it on.

Run `python3 -m unittest discover -s tests -p test_list_profile.py` with the
release compiler built. Set PLAIN_PROFILE_TEST_BINARY for a nonstandard path.
No interpreter, WebAssembly, Windows, debug or cross-target support is implied.
