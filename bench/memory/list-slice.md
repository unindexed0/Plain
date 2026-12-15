# List slice allocation benchmark

The benchmark links the real `runtime/list.c` against instrumented Boehm
allocation wrappers. It takes 4,096 slices of 4,096 numbers from one fixed input,
retains one slice, and consumes a value from each slice. This is a runtime
microbenchmark, not end-to-end Plain compiler or application throughput.

Compare this source with two runtime directories, one from baseline
`15c79d0` and one with the slice change, using the same compiler and libgc:

```sh
build_slice() {
  clang -std=c11 -O2 -Wall -Wextra -Werror -ffunction-sections -fdata-sections \
    -Wl,--gc-sections -I"$1" bench/memory/gc-list-slice.c "$1/list.c" -lgc -o "$2"
}
build_slice /path/to/baseline/runtime /tmp/slice-base
build_slice runtime /tmp/slice-new
for n in $(seq 1 9); do
  for mode in natural checkpoint; do
    /tmp/slice-base "$mode"
    /tmp/slice-new "$mode"
  done
done
```

Example medians, Linux x86-64, Debian Clang 19.1.7, nine runs per variant
and mode. Both arms returned checksum 8,454,143, with no malformed or dropped
pause samples.

| Mode | Metric | Baseline | One allocation per slice |
| --- | --- | ---: | ---: |
| Both | Bytes requested | 268,304,384 | 134,348,800 |
| Natural | Wall time (ms) | 56.27 | 26.25 |
| Natural | Pause p95 (µs) | 36.40 | 46.49 |
| Natural | Peak process RSS (KiB) | 1,432 | 1,304 |
| Checkpoint | Workload wall time (ms) | 62.15 | 26.70 |
| Checkpoint | Natural pause p95 (µs) | 43.10 | 40.54 |
| Checkpoint | Peak process RSS (KiB) | 1,432 | 1,304 |

Natural mode includes no explicit collection. Checkpoint mode reports one
separate forced pause after the workload timer. The callback measures the
collector's POST_STOP_WORLD to PRE_START_WORLD interval and writes only bounded
static samples; the wider stop/resume envelope is also reported. The
heap-minus-free measurement is not precise live memory. The isolated change
halves requested bytes for these large slices and improves measured wall time,
but natural p95 did not improve in this run. Other slice sizes, subsequent
appends, RSS accounting inherited from the launching process, machine load and
collector heuristics can change the results.

For output and aliasing checks, run `examples/list_slice_copy/main.eng` in
the interpreter and build it natively, then compare both outputs with its
`main.expected`. It covers clamping, an empty range, numeric and scanned text
lists, and appending to the copy without changing the source.
