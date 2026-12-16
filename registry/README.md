# The package registry

`index.json` lists the packages, their versions, the address of each file and its SHA-256. It is the registry
`plain` uses unless `PLAIN_REGISTRY` names another (SPEC section 7.2).

| Package | What it has |
|---|---|
| `stats` | Median, mode, spread, population and sample variance and standard deviation, and quantiles |
| `collections` | Whole-number sets, FIFO queues, LIFO stacks and binary minimum heaps |
| `geometry` | points, `the distance from p to q`; circles, rectangles and triangles (one kind `figure`) with `the area of …` and `the perimeter of …` |
| `validate` | `if x is an email`, `a phone`, `an integer`, `numeric`, `a link`, `a postcode`, `a date`, `blank` |
| `csv` | `the fields of a line` (quotes and `""` inside them), `the csv line of a list`, `the rows of a text` |
| `parts` | parts for app screens: `show a page top with …`, `a number summary of …`, `a fact list of … and …`, `a step list of …`, `a bullet list of …`, `a tally of …`, `a share of … out of … titled …` |
| `calendar` | `if day is a weekend`, `the month start of …`, `the month end of …`, `the days in the month of …`, `the age on a day of someone born on a birthday`, `the working days from … to …` |

```text
use the package "stats" version "1".
use the package "validate".

say the median of (3, 1 and 2).
if "ana@example.com" is an email, say "an email".
```

Run `plain get program.eng` once: it resolves all reachable version prefixes,
checks registry SHA-256 digests and writes the chosen graph to `plain.lock`.
A package required at `1` and `1.2` uses one compatible version; conflicting
requirements report their import chains and leave the existing installation
alone. To reproduce an existing lock in a missing cache, use `plain get --locked`
on GNU/Linux.
`plain search WORD` finds packages.

## Stats 1.1.0

The population variance and standard deviation keep their previous behavior.
Use `the sample variance of values` and `the sample standard deviation of
values` for the sample estimates. Both return decimals and report a math
error for fewer than two values. Sample variance divides by the number of
values minus one.

`the quantile of values at 0.5` returns a decimal and agrees with the
median for ordinary finite numeric data. Quantiles interpolate between
neighbors in a sorted copy at the zero-based rank `probability * (count - 1)`.
The endpoints select the minimum and maximum. An empty list or a
probability outside the closed interval from zero to one (including NaN)
reports a math error.

## Adding a package or a version

1. Put the file at `packages/<name>/<version>/<name>.eng`. Its first line is `Note: <name>: what it has.`; that is
   the description `plain search` shows. A package holds kinds and definitions, not sentences that run.
2. Put a program that uses it at `tests/<name>.eng` (with `use "../packages/<name>/<version>/<name>.eng".`) and
   what it prints at `tests/<name>.expected`.
3. Run `python3 tools/registry.py` to write `index.json`, and the tests (`StarterPackages` checks the index, runs
   every test program in the interpreter and both compilers, and goes through the registry with `get` and `run`).

A version never changes once it is published: a change is a new version folder. The addresses point at the `main`
branch of this repository on GitHub.

## Collections 1.0.0

See [working example](tests/collections.eng). Use the package
`"collections" version "1"`, or import the source file locally.
Construct empty collections with `a new whole_set with entries an empty list`;
replace the kind with `whole_queue`, `whole_stack`, or `whole_heap` as needed.
The kinds have distinct types and their entries are Plain whole numbers.
Do not manipulate the backing `entries` directly: aliases share state.

- Set: `enroll n in s` inserts once by exact integer equality.
  `forget n from s` is a no-op if absent. `the membership of n in s`
  returns yes/no, and `the cardinality of s` returns a whole number.
- Queue: `enqueue n into q`; `the dequeued value of q` removes and
  returns the oldest number.
- Stack: `pile n onto s`; `the popped value of s` removes and returns
  the latest number.
- Heap: `offer n to h`; `the minimum extracted from h` removes and
  returns the numerically smallest value. Equal values are all retained;
  no distinct identity or insertion order is attached to equal integers.

Removing a value from an empty queue, stack or heap raises a
`collection` error without mutation. Set lookup is linear; removing the
head of a queue may shift the list. Heap repair compares only ancestors
or descendants along one path.

## Static catalog

Build the catalog to a new local directory:

```sh
python3 tools/registry_catalog.py /tmp/plain-catalog
python3 -m http.server --bind 127.0.0.1 --directory /tmp/plain-catalog 8000
```

Open `http://127.0.0.1:8000/` to search names and descriptions. Without
JavaScript, all packages and versions are still listed. Pages and assets
use relative links, so the whole directory can also sit under a static
host's subdirectory. The builder itself does not contact or publish to a
server. It checks every starter source against the unchanged registry
index and copies the repository's MIT and Apache 2.0 license texts for
these repository-owned packages.

Every version page pins its import to that version. The authored body
comes from `catalog-examples/<package>.eng`, or from the optional
`catalog-examples/<package>-<version>.eng` override. The displayed and
downloadable examples contain identical source. Run `plain get example.eng`
and `plain check example.eng` from the downloaded example's directory.

For offline loopback installation tests, start the local server on a known
port and generate a separate new output with
`--loopback-origin http://127.0.0.1:<port>`. The generated `index.json`
then points to the bundled sources on that server. Set `PLAIN_REGISTRY`
to that server's `/index.json` before calling `plain get`. Do not deploy
the loopback index. The default build keeps the official index intact.
Run `python3 tools/check_registry_catalog.py --chromium /path/to/chromium`
with the built Rust compiler for the offline browser and install checks.

## Local ownership registry

`tools/registry_owners.py` is a loopback registry with a private SQLite state file, for testing publisher
ownership and the publish permission lifecycle. Its write commands run as a trusted local process. Do not
share the database or expose this CLI as a remote shell or web write API. It does not verify GitHub or email
accounts by itself: the operator checks an identity outside this tool and records an evidence reference
when issuing a local publisher credential.

1. Initialize a new private file: `python3 tools/registry_owners.py --db ./test.sqlite bootstrap operator --proof "local fixture"`.
2. Set `PLAIN_REGISTRY_TOKEN` for the operator from the returned credential. Run
   `python3 tools/registry_owners.py --db ./test.sqlite verify alice --proof "verified fixture Alice"`,
   and repeat for Bob. Each receives a unique local credential; do not place credentials in arguments or logs.
3. As Alice, `claim algebra`, then `invite algebra bob` (pass the command after the script's `--db` option).
   Send the generated local invitation out of band. As Bob, set his own publisher credential and the invitation
   as `PLAIN_INVITATION_TOKEN`, then run `accept algebra`. The invitation is scoped to that package and Bob,
   expires after 24 hours and cannot be accepted twice. A pending invitation is not a publish role.
4. As Bob, `publish algebra 1.1.0 ./algebra.eng` stores an immutable version and checksum. As Alice,
   `revoke algebra bob` removes his role or cancels a pending invitation. Further publishes by Bob are rejected;
   prior releases and checksums remain readable. The operator can inspect the audit with `audit`.
5. Run `serve --port 0` under the same database argument. The printed loopback index URL can be used as
   `PLAIN_REGISTRY` for either compiler's existing `plain get`. HTTP serves only reads; all writes use the CLI.

For existing packages the operator first runs `import-legacy ./registry/index.json`. This reserves every imported
name and preserves its versions, URLs and checksums. Owners do not claim these names; the operator uses
`assign-legacy NAME PUBLISHER` once for each already verified publisher, following independent ownership evidence.
The operator cannot replace an existing assignment using this command. The ordinary static registry and
`plain publish` entry generator are unchanged.

Concurrent publications of the same version use that same ownership registry.
The write transaction covers the permission check and the one immutable insert;
only one writer can commit a given name and version. The loopback download
reports the stored SHA-256 as its ETag. An identical retry is refused just
like a different upload for that version; the previous bytes remain readable.

### Organization-private packages (local registry)

Use the same ownership registry. The local operator first verifies the intended publisher as above.
With the operator's publisher credential in `PLAIN_REGISTRY_TOKEN`, run
`claim suite --organization alpine --publisher alice`, then
`grant-reader alpine member` (both through `tools/registry_owners.py --db REGISTRY_DB`).
The claim must be new: converting previously public releases to private would not make old copies private.
The grant prints a fresh **read-only** bearer once; capture it in a private environment without shell tracing
or logging, and pass it to the approved member out of band. The server stores only its digest.
Publish as Alice with her separate publisher credential, for example `publish suite 1.0.0 ./suite.eng`.
Publishers and accepted collaborators retain their publish rights, but need a separate reader grant to
discover and download private packages. An organization grant covers current and future private packages
of that organization, not packages in other organizations.

For the member, configure the two URLs to the exact address printed by `serve`, and inject the reader
credential privately as `PLAIN_REGISTRY_READ_TOKEN`:

```sh
export PLAIN_REGISTRY='http://127.0.0.1:8765/index.json'
export PLAIN_REGISTRY_READ_SCOPE="$PLAIN_REGISTRY"
plain search suite
plain get main.eng
plain check main.eng
```

`main.eng` can say `use the package "suite" version "1.0".` and call an exported function as usual.
Another user sees no search result and gets the ordinary missing-package error. The server returns 404
for a direct private download without the matching organization grant. The operator can use
`revoke-reader alpine member` (same DB) to prevent future discovery and downloads.

The credential is sent only to the configured exact index and its canonical named release URLs:
no direct-address imports, alternate registry addresses, proxies or redirects on authenticated requests.
The supported scope syntax is a literal DNS/IPv4 HTTPS origin or HTTP loopback (`127.0.0.1` or
`localhost`), optional explicit port, and the root `/index.json` path. The included server listens
only on IPv4 loopback; it is not a production identity provider, remote publisher or TLS terminator.
`plain get --locked` does not send reader credentials; use ordinary `plain get` for private downloads.
The ordinary lock contains URL, version and digest, not the credential. The lock can reveal package
names, and the cache contains installed source; protect both and don't commit private artifacts.
Revocation cannot revoke existing copies. Keep tokens out of URLs, shell tracing, source and logs.

### Self-service publication to the local owner registry

After the operator has verified a disposable publisher and assigned a package
name, start the existing registry with HTTP publication explicitly enabled:

```sh
python3 tools/registry_owners.py --db /path/to/private.sqlite serve --port 8090 --allow-publish
plain publish library.eng --name algebra --version 1.0.0 \
  --upload-local http://127.0.0.1:8090/index.json
```

Set the existing local test fixture's `PLAIN_REGISTRY_TOKEN` in the publisher
process environment only. Never put credentials in source, a command line or a
lock. Use canonical numeric versions and self-contained UTF-8 Plain kinds or
definitions (no imports or executable top-level sentences), up to 1 MiB.
The client checks and uploads the same bytes, the service checks the source,
and ownership and the immutable insert share one transaction. A repeat upload
does not replace the existing version. Both check and transfer are local:
literal IPv4 loopback only, no proxy or redirect. If a transfer is interrupted,
inspect the public index to see whether it committed before retrying.

From a fresh project without publisher credentials, point `PLAIN_REGISTRY` at
the printed index, use `plain search algebra`, then add
`use the package "algebra" version "1.0.0".` and run `plain get program.eng`.
It checks SHA-256 and writes `plain.lock` as usual. The existing
`plain publish FILE --name N --version V --url URL` still only prints index JSON;
setting `PLAIN_REGISTRY` alone never enables publication. The owner service
remains read-only over HTTP unless started with `--allow-publish`.

## Comparing versions

Use the [local callable compatibility report](PACKAGE-COMPAT.md) to compare
two standalone module versions and check known caller files in both CLIs.
It works offline and leaves the registry and lockfiles unchanged.

## Versioned API documentation

An entry file may use the normal `use export` and `use private` visibility for prefix functions
and ordinary commands when it is loaded by **named, locked** package import. A raw URL does not opt in to this
mode, and aliases/selective imports still apply only to local modules. Definitions not explicitly
exported stay out of the API, including when the caller imports by name. This does not add
exports for postfix functions, kinds, global data or package template aliases.

Use the same command with either compiler:

```sh
plain docs scorebook 1.0.0 > scorebook-1.0.0.json
```

`docs` requires an exact three-part version. Like `plain get`, it resolves the configured
registry and checks the downloaded bytes against the registry digest, using a fresh temporary
folder rather than changing the caller's lockfile. The result has the package name, exact
version, URL and SHA-256, validated lock object and a sorted list of public definitions, each
with its invocation, ordered parameters, result type (or no value for commands), comments and complete example programs.
Signatures that need a call to determine their types are marked accordingly.

Put contiguous comment lines above each definition. Each `Example:` comment contains one
complete caller sentence, without an import:

```plain
use export score.
# Add a point.
# Example: say score of 41.
to find score of a number, give back the number plus 1.
```

The command prepends the exact version's named import to every example and checks it against
the resolved lock, without running it. Invalid examples prevent emitting documentation.
Review public comments before distribution. To reproduce an example, copy one code string
from `examples` to a new `.eng` file, use the emitted lock alongside it as `plain.lock` and
run `plain get --locked example.eng` on GNU/Linux, or use ordinary `plain get` and compare the
resolved lock. Then run `plain check` or `plain build`. There is no publication step in `docs`.

The local fixture in `examples/package_docs` has two versions and changes the meaning of
`score of 41`. The verification test serves both from an isolated loopback registry:
```sh
PLAIN_BIN="$PWD/compiler-rs/target/release/plain" PLAIN_DOCS_NATIVE=1 \
  python -m unittest discover -s tests -p test_package_docs.py
```

## Checking a lock against advisories

Run `plain audit FILE --advisories LOCAL.json` with a trusted local advisory snapshot
(see SPEC 7.2.1). Audit is offline and read-only. See
[the mock snapshot](../tests/fixtures/dependency_audit/advisories.json) and run
`python3 tests/dependency_audit_cli.py /path/to/plain` from the repository root for a local
registry rehearsal: the affected transitive package fails, an explicit `get` installs the
fixed version, and the same snapshot then has no match. The mock IDs do not describe real issues.
