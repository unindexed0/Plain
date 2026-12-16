# How fast the compilers are on large programs

`make_big.py N` writes a program of N parts. Each part (34 lines) has a kind of its own, two functions, a command,
lists, a table, loops, conditions and list comprehensions, so the program grows the way a real one does: more
kinds, functions and names, not only more lines.

```bash
python3 bench/compile/make_big.py 300 > big.eng      # 10,201 lines
time plain check big.eng
time python3 engc.py check big.eng
```

`check` parses, resolves every name and infers every type, which is what `run`, `build` and the editor wait for.

## Results

A cloud container, one core; `plain` built with `cargo build --release`.

| Lines | `plain check` before | `plain check` now | `engc.py check` before | `engc.py check` now |
|---|---|---|---|---|
| 3,401 | 0.61 s | 0.14 s | 2.3 s | 1.1 s |
| 10,201 | 3.1 s | 0.46 s | 20.6 s | 2.9 s |
| 34,001 | 39.9 s | 1.6 s | — | 12.3 s |

The time used to grow with the square of the program; now it grows about in step with it.

## What made it slow, and what was changed

- Every word was compared with every name of several words and every field of every kind. Now they are found
  by their first word.
- Every word was compared with every command and function. They are now indexed by their first word (and by the
  word after the first value, for functions written after a value).
- Each function body copied the list of all global names it may see. It now keeps how many there were.
- To find generic functions, each function is checked on its own; each of those checks made the types of every
  kind and every function, and copied the tables of kinds and functions. Now it makes only what the function
  uses and shares the tables.
- Solved type constraints were taken out of the middle of a list one by one (`plainc` still does, which is cheap
  in Python); `plain` marks them and removes them all at the end of a round.

None of this changes what a program means or any message: the tests check that both compilers still give the
same Core IR, LLVM IR, explanations and errors for every example.

## Reproducible Linux benchmark

Use a local release build of Plain, Python 3.9+, clang and Boehm GC development
headers. The benchmark itself makes no requests. It never executes the generated
application. Choose a new output filename in a trusted local directory on a
filesystem supporting hard links. Each finished scenario publishes a complete
JSON snapshot. An interrupted update leaves the previous snapshot readable.

```bash
cargo build --release --locked --manifest-path compiler-rs/Cargo.toml
python3 bench/compile/measure.py --output smoke.json
# Opt in to the same workload as the manual Large compiler benchmark workflow:
python3 bench/compile/measure.py --parts 3000 --seed 2026 --timeout 600 --output compile-results.json
```

For a downloaded single-project report, run
`python3 bench/compile/check_report.py large-default compile-results.json`
from the workflow revision, substituting the selected workload. This checks
the local measurement and generator hashes, regenerated inputs and scenario
records. It checks the compiler digest's format, not its value or the origin
of the timings. Do not infer a compiler revision from local Git HEAD: the
binary may be stale or selected with `--plain`. For attribution, retain the
trusted run URL, attempt and full checkout SHA with the artifact, verify the
measurement and validation steps succeeded (failed runs upload too), and
compare the report's compiler digest with the actual binary from that build
when available. A commit string in JSON alone proves none of this.

Use `--plain FILE` to select a different local binary. The original corpus is
deterministic: 34 lines per part plus one final line. Two parts are the default;
3,000 produce 102,001 lines and 6,000 produce 204,001. The seed selects a
single part by SHA-256 of its decimal spelling modulo the part count. Only
that part's score changes from times 3 to times 4 in the last scenario.

1. Check the source in a separate temporary directory for cached objects.
2. Build with a fresh runtime-object cache and no existing executable.
3. Rebuild the same file, retaining runtime objects and output.
4. Overwrite one source line and rebuild with that same cache.

Cold refers to the runtime-object cache only. No OS page caches are cleared.
Neither repeated build implies incremental compilation. The report records
wall seconds, Linux wait4 peak RSS in KiB for the largest individual process
(including waited-for descendants, **not** combined process-tree memory),
exit status, timeout, project bytes, lines and input digest per scenario.
Compiler binary and generator digests, tool versions, architecture and CPU
affinity count apply to all scenarios. Paths and compiler output are omitted.
A failure stops the run and preserves the completed rows and failed row. A failed process
launch records its numeric OS error, a launcher status (127 for not found, 126
otherwise) and no RSS sample; it is not a timeout.
Timeout applies per compiler invocation; large native builds can take many
minutes and substantial RAM. Compare results only on similar machines.

The manual workflow is separate from ordinary push and pull-request tests. The default
`large-default` selects 3,000 parts and 600 seconds per scenario. To check a smaller
Debug workload in the same workflow, select `bounded-debug` (1,000 parts and
90 seconds per scenario). This is a separate measurement, not a substitute for
the default workload; the artifact name records which one ran.
For local harness checks without building a compiler, run
`python3 -m unittest discover -s tests -p test_compile_bench.py`.

To compare the new profiles or measure the application object cache, use
`--profile debug` or `--profile release`, optionally with `--application-cache`.
Each application-cache run starts with its own empty private directory, reused
across its three builds. The harness uses system Clang and ignores ambient `PLAIN_HOME`,
`PLAIN_LIST_PROFILE_LINE` and `PLAIN_OBJECT_CACHE` settings. The report keeps these settings separate; do not compare Debug and
Release as equivalent workloads.

### Separate multi-entry local workload

For a bounded native workload with 100,000+ total source lines but not one
huge optimizer input, use the multi-entry harness. Its default takes ten
disjoint 300-part ranges from the same generator, each with its own entry
and executable (102,010 lines total). It checks all entries, builds all
entries using a fresh shared runtime-object cache, then changes one known
score line in exactly one entry and rebuilds only that entry. No executable
is run and the application-object cache is disabled.

```bash
python3 bench/compile/measure_apps.py --profile debug --apps 10 --parts-per-app 300 \
  --invocation-timeout 15 --overall-timeout 90 --output apps-debug.json
```

The JSON includes ordered per-entry hashes, original and edited aggregate
manifest hashes, selected line, compiler provenance, per-entry measurements
and aggregate wall time/max single-process RSS. Compiler provenance includes
the Plain executable hash, its release token and default edition if reported,
and the Clang version found on PATH. The per-invocation deadline
is capped by the remaining overall budget (at most 120 seconds); a failure
or timeout leaves a partial report. Always compare the same workload and
profile. This Debug workload is not the released-default or monolithic
3,000-part benchmark, and rebuilding the changed entry is not incremental
compilation inside that entry.

The separate **Weekly independent-app compiler benchmark** workflow
uses 20 entries with 300 parts each (204,020 total lines) on Ubuntu 24.04,
Wednesday at 06:17 UTC. It records an independent Debug result with a
105-second overall benchmark budget, including structured partial results.
The report includes host/runner image identifiers where available, entry
bytes and lines, per-entry and aggregate elapsed time, and max wait4 RSS.
The separate **Large compiler benchmark** selects `large-200k-debug`
weekly on Thursday at 06:41 UTC: one 204,001-line project, using the Debug
native profile to bound optimizer work. It measures checking, clean build,
warm build, and build after one deterministic edit. Reproduce the scheduled
input and profile locally with a new output path:

```bash
python3 bench/compile/measure.py --parts 6000 --profile debug --seed 2026 --timeout 600 --output results-debug.json
python3 bench/compile/check_report.py large-200k-debug results-debug.json
```

The optimized default-profile 102,001- and 204,001-line workloads remain
separate manual choices. On one local Linux run, the 102,001-line
default check passed, but its optimized clean build hit the 600-second
scenario timeout before warm/edited builds. This local observation is not a
hosted result or a timing comparison with Debug. Failed runs still preserve
available JSON and the log; expect the completion footer only upon validation.
The workflow definition alone does not establish hosted measurements.

The multi-app report records SHA-256 digests of the part generator and
the partition/edit harness under `generator`. These complement the input
manifest hashes without storing local source paths.

Both reports include a top-level `measurement_sha256` for the shared
`measure.py` file, even on a failed scenario. Compare it alongside the
input hashes: the timeout or RSS implementation can change independently
of the generated program. Older reports without this field have unknown
measurement code provenance.

## Local weekly and dispatch smoke test

On Linux with Bash and PyYAML, run `python3 bench/compile/smoke_workflow.py` from a trusted
checkout. It executes the workflow's measurement and verification shell snippets in temporary
directories with real generated inputs but a stub compiler. It checks the weekly selector, all dispatch choices,
an unknown choice, simulated setup failure, a partial failure report and the artifact configuration. It does not run
setup, compile programs, contact GitHub or verify hosted uploads. Discard these synthetic timings.
