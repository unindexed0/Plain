# Local callable compatibility report

Compare two standalone versions of a local module with the same known
caller files. Build the release Rust compiler and run:

```sh
python3 tools/package_compat.py \
  registry/compat-fixtures/old.eng registry/compat-fixtures/breaking.eng \
  registry/compat-fixtures/phrase.eng registry/compat-fixtures/reserve.eng \
  --rust compiler-rs/target/release/plain
```

The comparator stages each version separately as `package.eng`, then
checks the unchanged caller files in both CLIs under edition 2026.
Use `use "package.eng".` in those fixtures or, for an explicit module,
`use "package.eng" only score as points.` No registry lookup or other
imports are allowed. Results include input hashes, both public callable
surfaces, added and removed signatures, and the compiler's actual
diagnostic or interpretation of each example.

The supported surface is legacy shared commands and ordinary functions,
plus explicit exported prefix functions and client aliases. Private
helpers and parameter spelling do not count as public API. This is not
a comparison of kinds, global data, app parts, adjectives or dispatch
families, and does not model locked-package command templates. Inferred
types are compared at the supplied typed calls, not predicted for every
possible client.

The tool compares paired Python/Rust check, Core and explain results.
It then compares the caller's resolved Core, target signatures and inferred
call types rather than comparing the library source or raw generated
symbol IDs. A missing callable, a caller that stops checking (including
ambiguity), or a changed reading/type marks the comparison incompatible.
An unambiguous addition whose known callers still read the same passes.
This is an evidence-based caller check, not a proof of behavioral
equivalence.

With `--observe`, also run each **trusted** example in both CLIs, comparing
observable stdout, stderr, and exit status with empty stdin. Rust needs its normal native
toolchain for this option. It is not a sandbox. By default the tool never
runs module or client code. It writes the JSON report to stdout and exits
with status 0 for compatible within scope, 1 for a found incompatibility,
or 2 for invalid input, an invalid baseline caller, or compiler disagreement.

Use `added.eng` instead of `breaking.eng` to see the accepted additive
change. With the breaking version the same phrase changes from
`(rate of 3) squared` to a call to `rate of <value> squared`; the removed
`reserve` command is shown separately.
