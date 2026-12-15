# Speed

Five programs, each written three times: in Plain (`.eng`), in C (`.c`) and in Python (`.py`). The
algorithm is the same in all three.

| Benchmark | What it works hard |
|---|---|
| `primes` | the sieve of Eratosthenes up to 5,000,000: a list of numbers, loops |
| `nbody` | 5,000,000 steps of the n-body problem (from the Computer Language Benchmarks Game): decimal numbers, fields of things |
| `fib` | Fibonacci numbers by recursion, `fib(40)`: function calls |
| `words` | 5,000,000 words from a vocabulary of 10,000 counted in a table: tables and text |
| `text` | one text of a million numbers, `add n as text to built`: building a string |

Running:

```bash
bench/run.sh        # the best of 3 runs; bench/run.sh 5 for the best of five
```

The script builds C with `clang -O2` and Plain with `engc.py build`, and prints the best time of
each. Python runs once.

## Results

A cloud container, clang 18, Python 3.13, `bench/run.sh 5`:

| Benchmark | C | Plain | Python | Plain / C |
|---|---|---|---|---|
| primes | 0.03 s | 0.12 s | 1.82 s | 4.0 |
| nbody | 0.29 s | 0.29 s | 21.15 s | 1.0 |
| fib | 0.28 s | 0.28 s | 11.28 s | 1.0 |
| words | 0.11 s | 0.19 s | 1.41 s | 1.7 |
| text | 0.05 s | 0.09 s | 0.10 s | 1.8 |

Times on this machine vary by 20–50 % from run to run, so the table shows the best of five.

`primes` is 4 times slower than C, so the goal of "no worse than 2×" is not met here. The C program
keeps the sieve in an array of bytes (5 MB), while a list of numbers in Plain takes 8 bytes per item
(40 MB). With an array of `long` in C, C takes 0.069 s and the gap becomes 2.1×. Half of Plain's time
goes into filling a list of 5 million zeros.

In `words` and `text` Plain makes a new text for each `n as text`, while C writes the number into a
buffer on the stack.

## What was done for speed

- `item N of list` and `set item N of list to ...` compile straight to machine code: a bounds check
  and a load, without a function call. The branch with the error is marked as rare.
- Top-level names that no function and no rule touch live in registers, not in global memory.
- `add X to t`, where `t` is a name holding text, appends in place, like a StringBuilder in Java. As
  soon as the value of `t` is copied anywhere else (another name, a list, a function call), the buffer
  is marked shared, and the next append makes a copy. So copies never change.
- The program and the runtime are built together with LTO (`-flto`, `ld.lld`) and `-O3`: runtime
  functions are inlined into the program.
- A loop `for every n from A to B` with ends that are worked out always counts up, and its direction
  is known when compiling.

## Compiling large programs

How long the compilers take to check programs of 3,000 to 34,000 lines is in
[compile/README.md](compile/README.md): `plain check` reads 34,000 lines in 1.6 seconds.

## Cooperative CPU probe (separate from the speed suite)

On Linux, run `plain profile bench/cpu-profile.eng` or `python3 engc.py profile bench/cpu-profile.eng`.
The checksum of five million iterations should be `207808717`. Line 4 is the hot statement.
Compare this file with a copy that omits the last line. The extra 300 ms of wall-clock sleep
should barely affect reported CPU. The profiler covers the main thread, not native stacks.

In a Linux x86-64 run with Clang 19.1.7 and release-equivalent flags, the median CPU cost of
seven alternating runs of the prebuilt checksum binaries was 31.984 ms without probes and
37.136 ms with probes (about 16% overhead). With the wait added, profiled process CPU was
37.514 ms. The internal clock reported 35.126 and 35.858 ms respectively, excluding startup
and reporting. Re-measure on the target system rather than assuming this overhead is universal.
