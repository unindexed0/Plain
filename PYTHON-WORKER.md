# Reusing a local Python worker (08.12)

The default Python foreign function uses a fresh process per call, as before. On Linux an
operator can choose **PLAIN_PYTHON_MODE=reuse** for a trusted Plain program, in both the reference
interpreter and binaries from either compiler. PLAIN_PYTHON still selects the local Python
executable. The new launch path passes an executable and fixed bootstrap as arguments directly
to the OS; it does not use a shell. Existing declarations and return-type checks are unchanged.
The standard archive functions keep their separate isolated process even in reuse mode.

A worker belongs to one reference interpreter instance or one native Plain program process.
Imports and Python module globals are reused within that worker; each request supplies new
JSON values and receives a value (not a live Python object). Separate Plain processes do not share
a worker. Calls through a worker serialize and neither the declaration nor the worker creates a
sandbox. Enable this only for mutually trusted functions and inputs within the same trust domain.
Use the fresh default for programs that rely on per-call state reset, and do not enable reuse
to mix tenant-specific state, Python modules or credentials. Standard output from authored
functions is directed to standard error, not returned as data.

A reusable worker is replaced after 1,024 requests. Worker death, a malformed reply or a
five-second request deadline gives the calling Plain statement a catchable Python error and
discards the worker. The next call starts anew; the failed call is never replayed. Ordinary
Python exceptions also remain catchable but do not discard the worker. Side effects performed
before a Python failure or deadline are not rolled back. The timeout applies to wire exchange,
not time waiting behind a previous call, and terminating this worker is not a guarantee about
child processes it may have deliberately created.

## Explicit typed batches

Declare a function with typed list arguments and/or result, and call it once with the batch:

```plain
set batch work to the Python function "worker_example.squares_plus" taking a list of numbers and giving back a list of numbers.
say batch work applied to (1, 2 and 3).
```

The authored Python function defines the batch computation and order; Plain does not
rewrite arbitrary loops or comprehensions into batches. Both modes support this declaration.
Reuse accepts at most 256 elements per top-level list argument or result, and at most 1 MiB
per encoded request or response. Batches use the normal recursive Plain type checking on return.
A batch with an invalid return type fails as one call, not a partially accepted list.

Run the examples and measurement harness from the repository root (Linux):

```sh
cargo build --release --manifest-path compiler-rs/Cargo.toml
python tools/make_python_worker.py --check
python examples/python_worker/verify_modes.py compiler-rs/target/release/plain
```

The verifier counts real interpreter starts through a local executable logger, measures
end-to-end elapsed time without including compilation, and checks the same 96 expected outputs
from scalar and explicitly grouped typed-batch calls in each execution mode. It separately
tests exception handling, wrong return types, bounded calls, state rollover, worker exit and
timeout. Example modules are resolved via PYTHONPATH, like existing bridge code.
