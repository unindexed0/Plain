# Preview and apply an edition migration

Plain 2026 lets programs name a binding `true` or `false`. Plain 2027 uses those
bare words for yes/no literals instead. By default, the tool still runs 2026.
To review an existing local project before changing editions, run:

```sh
plain migrate-edition path/to/main.eng --from 2026 --to 2027
```

The command prints a unified diff and makes no changes to the source project.
For example, a simple main-program binding and its direct read:

```plain
# Preserve this comment about true.
set true to 7.
say true.
```

becomes:

```plain
# Preserve this comment about true.
set plaintruthflag to 7.
say plaintruthflag.
```

Apply the verified plan to a **new directory** after reviewing the diff:

```sh
plain migrate-edition path/to/main.eng --from 2026 --to 2027 --write ./reviewed-2027
plain --edition 2027 check ./reviewed-2027/main.eng
plain --edition 2027 run ./reviewed-2027/main.eng
```

The explicit write copies just the entry's reachable local `.eng` files and
preserves their relative paths, permissions, comments, literal text, indentation
and line endings. Originals are not rewritten. No hidden edition marker, cache,
package lock, sibling asset or unrelated project file is copied. The supported
edition must still be selected at check, run or build. Repeating the same export
to its unchanged output or previewing the resulting source tree makes no
changes. An existing output with different source is refused.

The current rule accepts exactly one supported assignment (`set true to ...` or
`set false to ...`) per affected name and direct output reads (`say true` or
`say false`; optional `the` is allowed). It does not guess around expressions,
other roles, competing bindings, replacement-name collisions, installed
packages, absolute/parent imports or symlinks. For example, in
`set true to 7. say true plus 1.`, the expression's use of `true` is not an
approved rewrite. The command reports the location and leaves the entire
project untouched. Rename such cases deliberately while still using 2026,
then check them under both editions. Quoted text and comments aren't candidates.

The compiler checks both staged source trees and requires byte-identical LLVM
output apart from the exact renamed main-local storage identifiers. This is a
conservative gate, not a proof that arbitrary project migrations are safe.
It does not run the project, change vocabulary, update lockfiles, rewrite
published package versions or migrate data. Test program output and other
observable effects before adopting a new edition.

The Python CLI exposes the same command as `python3 engc.py migrate-edition ...`.
The Rust CLI uses the shared source-preserving planner and calls its own Rust
compiler for the old/new LLVM comparison. It needs Python 3 and the matching
checkout; standalone binaries can set `PLAIN_MIGRATE_DRIVER` to the checkout's
`engc.py` and optionally set `PLAIN_PYTHON`. There are no downloads.

The paired local fixture exercises imported declarations, same-line statements,
UTF-8, CRLF, exact before/after output, repeated exports and refusal:
```sh
PLAIN_BIN="$PWD/compiler-rs/target/release/plain" \
  python3 -m unittest discover -s tests -p test_edition_migration.py -v
```
