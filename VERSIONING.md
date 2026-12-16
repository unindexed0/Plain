# Plain version policy

Use [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html) for stable
compiler, CLI and tools releases. A release ships coordinated compiler and tool
behavior under one version. A named library package has its own version history:
use the same rules relative to that package's documented exports. Never replace the
bytes, checksum or delivery metadata at an already published stable version.

| Change | 1.0 and later | Before 1.0 |
|---|---|---|
| Fix restoring documented behavior, compatible documentation or packaging correction | PATCH | PATCH |
| New backward-compatible feature or public deprecation notice | MINOR | MINOR |
| Incompatible documented behavior, removal, or incompatible public format/API change | MAJOR | MINOR, with explicit breaking notice and migration |

Use the strongest change in a release. Reset lower components whenever a higher
component advances. For example: 1.4.2 plus a fix is 1.4.3, plus a compatible feature
is 1.5.0, and with a documented incompatible change is 2.0.0. A pre-1.0 break from
0.9.5 is 0.10.0, not 0.9.6. Declare that a pre-1.0 surface is ready for stable
support before choosing 1.0.0; it is a separate maintainer decision, not an automatic
consequence of a feature or break. Examples can be reproduced with
`python3 tools/release_version.py bump 1.4.2 fix` (or `feature`, `break`, `promote`).

The documented public surfaces and migration rules are in [COMPATIBILITY.md](COMPATIBILITY.md):
documented edition semantics, compiler/tool CLI and exit codes, published protocol
contracts, exports and lock compatibility, supported persisted formats and declared
target features. Private implementation interfaces, diagnostics' optional human
wording, internal IR/cache/FFI formats and explicitly opted-in previews do not acquire
a stable promise solely by appearing in a stable compiler release. Promoting a
preview into a backward-compatible documented feature is a MINOR. This policy does
not choose support windows or define a release-candidate process. See [maintenance
policy and the offline rehearsal](LTS.md).

The compiler release number is **not the vocabulary edition**. A stable release can
keep default edition 2026 while offering an explicitly opted-in edition preview.
An incompatible language interpretation requires an edition selection and migration;
a version bump alone does not reinterpret a program pinned to a supported edition.
A breaking change to default public behavior also follows the release-major policy
and the compatibility/deprecation rules, not just an edition-label change.

## Tagged distribution check

Stable distribution tags are exactly `vMAJOR.MINOR.PATCH`; development builds
aren't tagged by this gate. Package resolvers still accept documented legacy version
selectors; this policy is for new stable releases, not a lock-format migration.
Before archive packing, CI records the tag, its numeric version, the default edition,
the target and the SHA-256 of the packaged executable in `release.json`. Then CI
checks the exact exported tar/sidecar on the target OS and architecture, compares the
embedded metadata and executable digest, and runs **that archive's** `plain --version`.
Apple silicon validation runs on an ARM runner after the existing cross-build.
Publication depends on all these gates. Archive SHA-256 is an integrity check from
the same workflow, not a signature or independent authenticity claim.

Example with a *trusted* packaged Linux x64 bundle:

```sh
python3 tools/release_version.py stamp v1.4.3 x86_64-linux plain-v1.4.3-x86_64-linux
tar czf plain-v1.4.3-x86_64-linux.tar.gz plain-v1.4.3-x86_64-linux
sha256sum plain-v1.4.3-x86_64-linux.tar.gz > plain-v1.4.3-x86_64-linux.tar.gz.sha256
python3 tools/release_version.py verify v1.4.3 x86_64-linux plain-v1.4.3-x86_64-linux.tar.gz
```

The gate executes one exact packaged binary. Do not feed unknown archives to it.
It verifies consistency; the maintainers still decide whether the classified
change and proposed version are correct. It never creates or pushes a tag.
