# WASI memory and host capabilities

`plain build FILE --target wasm` emits a WASI Preview 1 command. Use a compatible
Clang/LLD, wasi-libc and wasm32 compiler-rt builtins to build it. The runtime
tested here is Node's actual WASI host (Node 22 or newer), not a browser bundle.
No credentials or external service are needed. On Clang 19 or later, use
wasi-libc that provides the matching wasm32 `libsetjmp.a`; the LLVM 18-style
exception helper remains bundled for older Clang.

## Long-running whole-number calculations

The default (`PLAIN_WASI_MEMORY=stock`, or unset) does not collect Plain's
general heap; ordinary allocations can accumulate until process exit.
Use the native target for general garbage-collected long-lived programs.

For a closed, whole-number calculation loop, opt into reusable scratch
allocation at build time:

```sh
PLAIN_WASI_MEMORY=regions plain build tests/wasi/regions.eng --target wasm -o regions.wasm
node --no-warnings tools/run-wasm.mjs regions.wasm
node --no-warnings tests/wasi/pages.mjs regions.wasm observed-output.txt
```

The compiler admits only repeats, whole-number set/add without list allocation,
and saying whole-number results. It proves each printed calculation over whole
numbers, reads of numeric names, addition/subtraction/multiplication, literal
temporary number lists consumed by sum or length, and nonrecursive functions
whose single return meets the same rules. At least one printed result must
allocate a temporary list. Unknown operations, effects, escaping references,
or unsupported control flow fail at build time rather than silently leaking.
This selection affects only WASI builds and does not change Plain's syntax or
edition.

The runtime returns scratch allocations to the WASI allocator after calculation
and before writing the scalar result. Wasm linear memory grows in 64 KiB pages;
it does not shrink when those allocations are freed. Repeating similarly sized
calculations can reuse the pages. A larger transient working set can increase
the maximum, and there is no universal fixed page count or general GC promise.
The sample runs 20,000 advancing iterations in one instance. The test harness
samples guest pages during actual stdout writes; it neither simulates the
runtime nor repeats the program in new instances.

## Capability boundaries

Console arguments and I/O, clocks, calculations, and ordinary file operations
are subject to host support. WASI can only see files that its host explicitly
preopens. The provided Node runner preopens the current directory and the host
time-zone directory when present. Use a dedicated working directory and expose
only necessary files. An inaccessible file produces a Plain file error pointing
to the path and preopened directories. Raw block copy is not supported and
still reports an error without creating an output file.

The WASI target does not build programs that need networking, a web server,
database or Redis connections, email, subprocesses, Python or native C
libraries. Those operations get a build-time diagnostic; use a supported
native build where appropriate. Native threads are not available in this
command target. The existing sequential fallbacks are not a WASI threads
implementation.

Run the paired test on a host with the SDK:

```sh
PLAIN_TEST_BINARY="$PWD/compiler-rs/target/release/plain" \
  python3 -m unittest discover -s tests -p test_wasi_regions.py
```

If the SDK is not installed in the default Debian path, configure the compiler
driver for your SDK and set `PLAIN_TEST_WASI_LIBC` to its real
`lib/wasm32-wasi/libc.a` for test discovery.
