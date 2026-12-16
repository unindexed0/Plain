# Worked RFC: Boolean literals

**Illustrative, not submitted.** There is no public issue, vote, or maintainer
decision recorded here. The proposal, review prompts and decision below show how
the process could be written. The compiler behavior is real: it describes the
2026 default and the 2027 opt-in preview in this checkout.

## Draft: motivation and proposal

Giving a flag a fixed yes/no value is clearer than writing an artificial
comparison. The [2026 comparison](boolean-literals/condition.eng) is valid:
`set enabled to 1 is 1.` Here the programmer wants exactly yes, without the
comparison. This RFC would not add truthiness, numeric coercion, or new
implicit conversions.

In an explicitly selected 2027 preview, use bare `true` and `false` as the two
yes/no literals, with normal keyword capitalization. String values `"true"`
and `"false"` remain text. A text value such as `"false"` does not become a
condition. Longer names such as `trueish` are unaffected. See the
[preview example](boolean-literals/preview.eng).

## Review: alternatives and compatibility

- Keep only comparisons. This preserves the vocabulary, and the comparison
  remains valid, but leaves no direct spelling for the intended literal.
- Introduce a multiword form, such as `the logical true`, as a possible additive
  alternative. It is less concise; it cannot be called backward compatible
  without checking the existing parser's readings of the same phrase.
- Reserve the bare words in the default edition. This would break a real
  [2026 program](boolean-literals/names.eng), where both spellings are names and
  print 5 and 6. It violates the edition promise.
- Reserve the bare words in a separate explicit preview. This gives the short
  literals without invalidating the default. In preview mode the two bare
  names in the old program are no longer available; rename them before
  opting in, for example to `final count` and `pending count` as in the
  [renamed program](boolean-literals/renamed.eng).

Illustrative review questions: Does the quoted text preserve its type? Does
uppercase follow the same keyword rule? Do earlier programs continue to work
with no option? Can someone reproduce a rejection in both compilers? The tests
below answer these questions; they are not evidence that a public review occurred.

## Illustrative decision

**Example disposition: accept only as an explicit edition preview, not as a
change to the 2026 default.** This solves the readability problem without
reserving names retroactively. Keep the comparison form usable, keep quoted
words as text, and do not promote 2027 to the default as part of this decision.
A real proposal would link the issue, review and maintainer's recorded
decision here. That step has not occurred for this worked example.

## Observed implementation and verification

- The [2026 vocabulary](../../editions/2026.json) and
  [2027 vocabulary](../../editions/2027.json) differ in the reservation of
  `true` and `false`; [SPEC section 13](../../SPEC.md#13-the-vocabulary)
  documents selection and compatibility.
- The [Python parser](../../plainc/parser.py) and [Rust parser](../../compiler-rs/src/parser.rs)
  construct boolean literals for the preview keyword tokens. This patch does
  not change either implementation or either vocabulary.
- [Edition tests](../../tests/test_boolean_edition.py) link the guarantees:

| Guarantee | Evidence |
| --- | --- |
| Default and explicit 2026 preserve valid names | `test_names_and_text` and [names.expected](boolean-literals/names.expected); the same names are rejected in 2027, and the documented renamed program still prints 5 and 6. |
| A direct literal, capitalization, and distinct quoted text | `test_literals` runs the preview, inspects typed Core nodes, and compares check, explain and LLVM IR. See [preview.expected](boolean-literals/preview.expected). |
| No coercion, and no accidental reservation of a longer name | `test_names_and_text`: quoted false is rejected as a condition and `trueish` remains an ordinary name in 2027. |
| No implicit edition switch | `test_bad_selector` checks an unknown edition, an unsupported command, and wrong flag placement. |
| Existing spelling remains available | `test_documented_examples` runs the comparison in both editions; see [condition.expected](boolean-literals/condition.expected). |

Reproduce with both actual CLIs. The executable check prevents the optional
Rust comparison from being accidentally skipped:

```sh
cargo build --release --manifest-path compiler-rs/Cargo.toml
test -x compiler-rs/target/release/plain
PLAIN_TEST_BINARY="$PWD/compiler-rs/target/release/plain" \
  python3 -m unittest discover -s tests -p test_boolean_edition.py
```

The fixture has no package dependencies, and the preview does not require a
package lock or change the default. Publishing an RFC, approving an edition,
and enabling an edition by default all remain separate maintainer decisions.
