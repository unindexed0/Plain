# Plain compatibility and release gates

The default language edition is independent of the toolchain version. A program pinned to **2026**
keeps its documented meaning on a supported toolchain; an opt-in newer edition can change language
rules only after documenting the difference and showing a migration. This policy complements the
vocabulary snapshot rules in [SPEC, section 13](SPEC.md).

| Surface | Compatibility promise | Frozen gate, run on Linux CI and the Linux release package |
|---|---|---|
| Edition syntax and evaluation | No new syntax in the same edition may reinterpret a previously accepted program. Evaluation of documented APIs is stable. | Frozen snapshot/alias isolation, dynamic JSON, typed errors and module exports with their authored expected outputs. 2026 continues to allow the name true; the same example verifies the documented migration to 2027. |
| Packages and exported libraries | Published version bytes and lock checksums do not change. Old locks remain usable offline with their verified package bytes. An incompatible export change needs a new version and migration notes. | A v0.5-generated lock and exact stats 1.0.0 library snapshot. The package uses the old lock on both backends without contacting a registry or rewriting the bytes, and rejects a changed cache file. |
| CLI and machine-readable contracts | Documented command syntax, meanings, exit status, and existing JSON fields stay compatible. New optional JSON fields may be additive, but consumers must tolerate unknown keys. Human wording may improve without changing the documented result. | Legacy check exit/text and JSON error schema fixture, plus 2026 and opt-in 2027 CLI checks. Exact wording in the fixture is a regression signal, not a guarantee for every diagnostic. |
| On-disk data | A supported reader either reads a documented older state format unchanged or provides an explicit, reversible, version-aware migration. Migration tools must not silently overwrite unreadable input. Corrupt or undocumented legacy state is outside this compatibility promise; keep a backup before migration. | Memory JSON written by the old site, first read by each current backend; mutation, process restart, visitor isolation, and cross-reader reopening. Dynamic JSON input/output is separately covered by the historical example. |
| Platform and preview features | A binary/API is covered on the platforms and feature modes specifically documented. Private/experimental previews, internal IR/FFI, implementation caches, and undocumented formats have no permanent format guarantee. | Full CI provides the broader platform suite. This frozen historical gate is only claimed for the paired Linux run. A new documented data format requires its own historical fixture before being added to this table. |

The v0.5 fixtures freeze older public examples, a package lock and saved data. The tests check
fixture bytes rather than fetching old binaries, mutable package URLs or release tags. Run locally:

    cargo build --release --manifest-path compiler-rs/Cargo.toml
    PLAIN_COMPAT_REQUIRE_RUST=1 python3 -m unittest discover -s tests -p test_compatibility_matrix.py -v

The numeric release policy and tagged archive gate are documented in [VERSIONING.md](VERSIONING.md).

## Deprecate and migrate

1. Maintain both behaviors by default while adding a replacement. In the first stable release
   announcing the deprecation, document what is deprecated, its replacement, earliest removal,
   rollback and any data-backup requirements. Add an opt-in warning or existing diagnostic where
   practical. Warnings must not corrupt machine-readable stdout.
2. Allow **at least two stable releases and 90 days** from the first published notice, whichever
   is longer. If the project's stable-release history isn't clear, keep the old path. Don't use
   this window to remove syntax from a supported edition: new syntax rules need an explicitly
   selected edition. A breaking change to a documented CLI or data protocol also requires a major
   release and a tested migration. An emergency security exception requires maintainers to
   document the rationale, exact affected versions, the shortest safe upgrade path and rollback.
3. To remove or stop supporting a behavior, obtain maintainers' approval for the actual release
   and date. Update this matrix, retain the old fixtures as negative or migration tests, and test
   both the old and replacement paths before publishing. The runner doesn't itself approve a
   support cutoff, promise an LTS date, or publish a release.

**Worked migration:** the old program `set true to 7. say true.` remains valid on 2026. The opt-in
2027 edition reserves true as a yes/no literal and rejects that assignment with a reserved-name
diagnostic. While still on 2026, rename the variable and all references to flagvalue. Re-run tests
on 2026, then switch to 2027; the fixture verifies output 7. To roll back, select 2026 again.
For data that needs converting, copy the original, run any migration against the copy, verify it
with the new reader, then replace the original only after validation.
