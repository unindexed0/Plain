# Maintenance lines and LTS rehearsals

**No official LTS branch or support dates are declared here.** Only maintainers
can designate a supported branch, approve its calendar and publish its update
catalogue. The rehearsal branch names and future dates are fictional.

## Support declarations

For each officially maintained branch, publish the version series, first
supported version, exact inclusive start/end dates in UTC, fixed default
edition, target scope, maintained update location and retirement procedure.
Do not infer maintenance from an old tag or the default branch. After the
declared end, keep archives identifiable and document replacement and migration.

| Channel | Support window | Update path |
|---|---|---|
| Latest stable | No long-term dates promised here. | Existing stable installer/update procedure for the supported platform; follows latest stable, not a pinned line. |
| Declared LTS line | Each declaration sets start/end and targets. None is declared here. | Select only verified patch releases listed in the maintainer-approved line catalogue. Verify and pin the archive/version separately. Do not use latest-stable plain update to stay on the line. |
| Opt-in edition preview | No support term or compatibility promise for the preview. | Select the documented preview edition explicitly with an appropriate toolchain. Never put this channel into an LTS catalogue. |

The frozen fixture [support plan](tests/fixtures/lts/support-plan.json) describes
rehearsal/lts-1.4, with fictional inclusive dates 2040-01-01 through 2040-12-31,
pinned local archive updates and edition 2026. Its rehearsal/preview branch
has no support dates, uses the explicit 2027 edition selector, and never
selects a maintained archive. Neither row is an actual release or deadline.

## Backport gate

1. Establish the defect and regression check on the forward line. Select
   compatible security, reliability or correctness fixes that restore an
   existing contract. Exclude new features, default-edition changes, incompatible
   schema/CLI changes, and unverified platform changes.
2. Transplant the smallest independently reviewable fix to the maintained line.
   Run its regression, frozen compatibility and relevant target tests. Preserve
   the edition, existing valid inputs, historical data and locks. Require target
   evidence before claiming a platform in the release declaration.
3. Choose the next PATCH under [VERSIONING.md](VERSIONING.md). Verify archive,
   metadata and actual compiler version. Document rollback to a known-good
   package and any data-backup requirements. The preview must not be required.
4. Maintainers approve the release, scope, support dates and publication
   separately. The rehearsal signs nothing, pushes nothing, configures no
   update source and contacts no registry.

## Offline rehearsal

The selected narrow fix makes malformed named lock entries emit the existing
missing-package diagnostic rather than crashing or accepting malformed data.
Use a private checkout after applying the backport and the normal native
toolchain. The commands below make a rehearsal archive, not an installable
bundled-toolchain distribution.

```sh
PLAIN_RELEASE_TAG=v1.4.3 cargo build --offline --locked --release --manifest-path compiler-rs/Cargo.toml
mkdir -p 'LTS rehearsal/plain-v1.4.3-x86_64-linux/bin'
cp compiler-rs/target/release/plain 'LTS rehearsal/plain-v1.4.3-x86_64-linux/bin/plain'
python3 tools/release_version.py stamp v1.4.3 x86_64-linux 'LTS rehearsal/plain-v1.4.3-x86_64-linux'
(cd 'LTS rehearsal'; tar czf plain-v1.4.3-x86_64-linux.tar.gz plain-v1.4.3-x86_64-linux; sha256sum plain-v1.4.3-x86_64-linux.tar.gz > plain-v1.4.3-x86_64-linux.tar.gz.sha256)
python3 tools/lts_rehearsal.py --tag v1.4.3 --target x86_64-linux --branch rehearsal/lts-1.4 --as-of 2040-06-01 --archive 'LTS rehearsal/plain-v1.4.3-x86_64-linux.tar.gz'
```

The checked archive member runs the original plain version, check and run
commands. A valid old lock is read without rewrite; default and explicit 2026
runs agree; 2027 remains opted in. An expired fixture date, preview channel, or
version from the wrong release series is rejected before package execution.
Use only trusted, selected local archives.
