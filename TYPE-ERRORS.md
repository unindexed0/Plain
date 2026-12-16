# Independent type errors (10.07)

Run `plain check FILE --all-type-errors` for the additional diagnostics.
Add `--json` for the compatibility first-error fields and, if several problems
are found, the `errors` array; an exact authored sentence `range` is available
for recovered type errors. The range is zero-based UTF-16, with an exclusive end
that excludes the sentence delimiter. The LSP uses the same analysis automatically.
Ordinary command-line check without this flag, build, and run keep their old behavior.

This conservative pass starts only after the regular type checker finds an error.
It applies to small, straight-line top-level files of assignments to named globals
and display expressions built from literals, named globals and ordinary operators.
Sentences that touch the same names are analyzed as one connected component. A
component contributes at most one problem, so a bad assignment does not trigger a
list of derivative conflicts later in the same component. Each probe gets a newly
parsed tree and a fresh inference state, including fresh type variables and deferred
constraints. No partially failed state or inferred type from a probe is reused for
compilation. Additional results are offered only if one checked component reproduces
the original primary error at the same location.

If imports, functions, calls, control flow or unsupported constructs prevent an
independence proof, the regular diagnostic is retained. The pass has limits of
64 KiB of source, 128 authored sentences, and eight component checks; this isn't
a claim to list all errors in arbitrary programs. Ordinary syntax errors use
the existing parser diagnostics. Do not combine recovery with incremental checking.

## Reproduction

In both compiler CLIs:

```sh
plain check examples/type-errors/two.eng
plain check examples/type-errors/two.eng --all-type-errors --json
plain check examples/type-errors/fixed.eng --all-type-errors
```

The first command shows only the stock error. The second includes separately
located stock and ready errors on the same physical line after an emoji. Repair
`set stock to "none"` as `set stock to 123456`: only the ready error remains,
with its same range. The fixed example passes and prints the supplied expected output.

For an editor check, start with a clean VS Code profile and only the Plain extension
or attach a separate client to `plain lsp` over stdio. Open a scratch copy of
`examples/type-errors/two.eng`. The two underlines should start at UTF-16 columns
10 and 31 on zero-based line 2. Repair the first sentence, then the second.
The automated test drives real `didOpen` and `didChange` messages in both public
LSP processes without relying on any saved profile.

```sh
cargo build --release --manifest-path compiler-rs/Cargo.toml
PLAIN_BIN="$PWD/compiler-rs/target/release/plain" \
  python -m unittest discover -s tests -p test_type_errors.py
```
