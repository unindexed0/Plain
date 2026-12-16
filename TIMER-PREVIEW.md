# Experimental background timers (native Linux)

A worker can park a delayed integer result and pick up another job instead
of sleeping. This is off by default. Use a compiler and runtime containing
the preview. Set the flag **when compiling**, not when running the binary.

From the repository root, with the native Plain CLI on PATH:

```sh
src=bench/timers/preview.eng
PLAIN_EXPERIMENTAL_TIMER=1 plain ir "$src" | grep 'call ptr @pl_job_start_timer'
PLAIN_EXPERIMENTAL_TIMER=1 plain build "$src" -o timer_preview
PLAIN_WORKERS=1 PLAIN_QUEUE_LIMIT=0 GC_MARKERS=1 stdbuf -oL ./timer_preview
```

The example queues 1,000 half-second waits and then a quick calculation.
It prints 1001 first because it joins that calculation first, then 1 through
1000 in submission order. Watch **when** 1001 appears: with timers it can
print before the waits finish, even with one worker. Output order alone
doesn't prove parking. To compare without waiting through 1,000 blocking
jobs, unset the flag and repeat just the IR check: expect no matching call.

## Which calls qualify?

Use a direct background call with one captured Int variable as the sole
argument. The ordinary, non-dispatched function must take and return an
Int and contain exactly two statements: wait for a literal whole number
of milliseconds or seconds (1–60,000 ms inclusive), then return the
parameter unchanged. A literal argument instead of the captured variable,
a computed delay, a second wait or returning the parameter plus one does
not qualify. Other jobs keep their usual behavior. This does not make
HTTP or arbitrary functions nonblocking.

Use a normal native Linux console build. Debug builds, the interactive
debugger, instrumented coverage or profiling builds, apps, bots and
cross-target builds do not use the preview. The Python reference
compiler generates the same native preview with
`PLAIN_EXPERIMENTAL_TIMER=1 python3 engc.py build "$src" -o timer_preview`.
Its interpreter still uses the normal wait.

## Two separate limits

* Every pool submission still needs queue space. A positive
  `PLAIN_QUEUE_LIMIT` bounds jobs waiting for a worker, not parked timers.
  Zero removes that queue bound for this demonstration. A full queue
  raises `overload`; the example does not catch it.
* The pool has 1,024 timer slots. A worker that finds them full executes
  the ordinary blocking job instead. Nested submissions from a background
  job run inline. Without monotonic clock support, parking is unavailable.

A successfully parked timer can be removed with `cancel pending job.`
before its wait has elapsed. This releases its timer slot and all waits
on that handle report `cancelled`. Repeating cancellation is harmless.
The preview does not interrupt jobs executing a blocking wait.

For a capacity check, change only `repeat 1000 times` to `repeat 1025 times`
in a copy and rebuild with the flag. In one Linux run using the settings
above, the first line moved from 1001 at about 6 ms to 1026 at about
505 ms: the extra wait occupied the worker. Both runs finished in about
0.51 s. Timing depends on scheduling, not a promised deadline. With the
original example and `PLAIN_QUEUE_LIMIT=1`, the same machine reported
“The background queue is full.” Queue saturation depends on scheduling too.

## Check compiler parity

With Clang and the Boehm GC development files installed, run
`python3 tests/timer_native.py /path/to/plain` from the repository root.
This checks both frontends, the default path, a background join, and a
foreground join while the only worker is occupied. The 1,000-task case
checks all returned values on one and four workers.

See the [scalar steps preview](SCALAR-STEPS-PREVIEW.md) for the separate opt-in that can park a supported nested timer child.
