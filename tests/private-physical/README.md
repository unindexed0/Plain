# Private Linux physical CPU probe

Run `SDK=/path/to/sysroot bash tests/private-physical/run.sh` from this checkout.
This uses the Python LLVM generator and real native code, with a different
test-only sampling backend. This harness does not exercise CLI selection; see PHYSICAL-CPU-PREVIEW.md for it. There is no release integration or
public default behavior change.

The private generator bit is off by default. With CPU statement hooks already
enabled, it emits a relocated internal function table and marks generated
functions noinline/optnone with unwind tables and sibling calls disabled.
The report uses compiler IDs (including specializations), not addresses.
IDs are reproducible for the same input/build, not promises across edits.
These are physical frames from this deliberately deoptimized build, not logical
frames that could be recovered from an optimized user executable.

The profiler estimates main-thread CPU only, assigning each interval to the
most recently sampled physical stack. Self charges the innermost registered
frame; inclusive charges each registered identity at most once per stack.
Unknown frames are not named. Limits: 16 raw frames, 128 stack buckets and
1,024 registered functions. Overflow and wholly unattributed intervals are
reported separately. Explicit `wait` calls close the interval before the runtime
call and restart it afterward, excluding all wait-call CPU (tested with a
clock-controlled CPU-heavy substitute). Other blocked operations are not
explicitly bracketed. Probe and sampler perturbation prevent comparing its
timings directly with production profiling.

For Rust parity, put a working Cargo on PATH with dependencies already cached
and run the same command with `RUST_PROBE=1`. The Rust unit test can set
the flag; the runner compares physical-mode declarations, function attributes,
registrations and wait hooks across emitters and runs both ELFs with the same
C sampler. Full-module textual equality is not required for unrelated emitter
formatting or lowering.

A future integration must select this alternative backend instead of
`runtime/cpu_profile.c` (both define the CPU hook symbols), link unwinder and
Boehm/native runtime on Linux, keep registration anchored in the executable,
and reject unsupported targets before LLVM emission. A shipping workflow must
define its own mode, overhead expectations and unsupported-operation boundaries.
Do not route the existing profile command through this probe by default.
