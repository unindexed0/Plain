# Plain specification conformance samples

This standalone, hand-authored corpus asks implementations the same questions about
Plain editions 2026 and 2027. `suite.json` names a stable case ID, the section number of
the rule in SPEC.md, the complete small `.eng` input, the requested operation, any stdin, and each edition's
expected observation. It imports neither frontend, does not generate expectations
from compiler output, and is a selected conformance sample, not a claim of full coverage.
The runner, manifest, and `cases/` directory can be copied without either compiler.

## Run the same suite against both Plain implementations

Prepare the normal native build prerequisites (Clang/LLD and Boehm GC for Rust's
`plain run`) and build the Rust CLI. Below, replace `/path/to/Plain` with the absolute
checkout path; a third-party compiler need not support any Plain CLI flags.

```sh
cargo build --release --manifest-path compiler-rs/Cargo.toml
python3 conformance/run.py --adapter '["python3","/path/to/Plain/conformance/adapters/plain_cli.py","python3","/path/to/Plain/engc.py"]'
python3 conformance/run.py --adapter '["python3","/path/to/Plain/conformance/adapters/plain_cli.py","/path/to/Plain/compiler-rs/target/release/plain"]'
```

Use `--case edition.bool-keyword --edition 2027` to select one case. On a mismatch the
runner prints its edition, numbered rule, expected and observed results, and the
complete authored minimal source plus stdin (when present). Exit 0 means the selected
cases match, 1 means at least one mismatch with no adapter errors, and 2 means the
suite could not complete (including bad adapter output, crash, or timeout).
A green single-case run is not a green full corpus.

To check the report itself, the independent `lexical_control.py` accepts only the
bare-word printing experiment. It correctly preserves the word's case for 2026 but
intentionally omits the 2027 boolean reservation:

```sh
python3 conformance/run.py --adapter '["python3","/path/to/Plain/conformance/adapters/lexical_control.py"]' --case edition.bool-keyword
```

The control should exit 1 and report rule 13 with `say TRUE.` only for 2027. It is
not a compiler or evidence that either real implementation passes.

## Adapter protocol 1

Supply a trusted executable and optional arguments as a JSON argv array. There is no
shell interpolation. Paths to scripts/binaries must be absolute or discoverable on
`PATH`, as the runner starts each case in a new temporary directory. An adapter is
local user-chosen code, not sandboxed by this harness; never point it at untrusted
executables. The corpus contains only local console programs. An adapter handles
the execution/build of its own tool, and should not require network access.

Each invocation receives one UTF-8 JSON object on stdin, then EOF:

```json
{"protocol":1,"edition":"2027","operation":"run","source":"say TRUE.\n","stdin":""}
```

For `run`, compile/execute and report observed stdout (including whitespace and
final LF; do not trim it). For `check`, compile/type-check without execution;
if accepted, report success with empty stdout. For a rejected source report the
matching category and authored line number, not a localized message. For a runtime
failure report preserved stdout as well. Emit exactly one JSON observation on stdout
and exit 0, even when the program itself is rejected:

```json
{"status":"ok","stdout":"true\n"}
{"status":"rejected","diagnostic":{"code":"reserved-name","line":1}}
{"status":"runtime-error","stdout":"","diagnostic":{"code":"division-by-zero","line":1}}
```

The three examples above are alternatives, not a stream of three replies. Lines are
one-based. Current rejection categories: `ambiguous-expression` (the two possible
arithmetic readings), `unclosed-parenthesis`, `non-boolean-condition`, and
`reserved-name`. The runtime category `division-by-zero` must not be emitted for a
compiler, adapter, or tool crash. Other valid observations may use an explicit
implementation-specific diagnostic category; they then mismatch the sample rather
than being silently graded as the expected error. For unsupported operations,
protocol problems, or tool failures, emit a short reason to stderr and exit nonzero.
Adapt actual observations; the runner does not send expected results, rule labels or
case IDs. The default deadline is 20 seconds for each adapter invocation.

Maintainers must agree on any new or revised expected meaning, especially for frozen
editions. Add examples derived from the specification and keep diagnostic category
mapping in adapters. A third-party adapter requiring local setup, external audit,
publication, or CI deployment is the maintainer's separate responsibility.
