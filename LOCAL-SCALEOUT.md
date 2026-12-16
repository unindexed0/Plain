# Local Dispatch scaling rehearsal

Use this Linux loopback lab to test placement and draining before designing a
real deployment. It uses the [shared PostgreSQL app preview](SHARED-POSTGRESQL-APP.md),
native binaries and one fresh disposable PostgreSQL cluster. The lab never
uses an existing database and does not change the normal Plain build or deploy
commands.

Build the Rust compiler, install local Clang/LLD, libpq and PostgreSQL, and
run as an unprivileged user from the checkout:

    cargo build --release --locked --manifest-path compiler-rs/Cargo.toml
    python3 bench/dispatch/scale.py --pg-bin /path/to/pgsql/bin \
      --pg-share /path/to/pgsql/share \
      --rust compiler-rs/target/release/plain --seconds 5 > rollout.json

Use the path to the actual Rust executable when using a separate Cargo
target directory. The installed PostgreSQL tools must support forced drop of
the isolated test database (PostgreSQL 13 or later). Omit the share option if
initdb finds its files itself. Without --rust both builds use the Python
compiler; the JSON identifies which compilers were used.

The reusable loopback pool admits a backend only after a fresh positive
native /health probe. It does not retry any upstream request: a failed
response can still mean the database committed. To take out a node, mark
it draining before sending SIGTERM, let admitted requests answer, then
stop the child. In the rehearsal a real form POST is transmitted and
observed waiting for PostgreSQL on a node while that node is marked
draining. Its original response is allowed to finish and no new requests
go to the removed nodes. A separate native control becomes unhealthy
and remains running but receives no forwarded requests. Three readers
stay active during additions and retirement; one writes distinct
deliveries while each steady phase is measured.

The JSON compares success rate, observed p50/p95/p99 and errors for one,
three, then one replica. It counts logical reads (account GET) and
assignments (detail GET, POST and the redirect GET needed to confirm it),
not HTTP messages. Phases use the operation's start time. Transitions are
reported separately but their writes are reconciled too. The lab compares
the complete final ledger against the original rows plus exactly the
positively acknowledged assignments, and fails on missing or extra
changes or failed session checks. Observed quantiles include unsuccessful attempts;
fast rejections under pressure are not a latency improvement.

At the supported default pace, three readers wait 200 ms after each read
and the writer waits 380 ms after each assignment. A healthy replica also
gets a probe roughly every 150 ms. This keeps the steady one-replica
request budget just below the native application's existing loopback
source limit (burst 120, refill 30 HTTP requests/s). This is a tested
offered-load envelope, not a capacity ceiling. There is no rate-limit
bypass. Use --pressure for a separate bounded overload run; it records
HTTP errors and unsignaled database changes and exits nonzero when the
same acceptance invariants do not hold.

This is a short reproducible synthetic workload, not a production proxy
or a guarantee of increased throughput. Shared PostgreSQL requests are
serialized, so the database can still limit capacity. The loopback
helper serves bounded HTTP requests only; it does not proxy browser
event streams, metrics, TLS, public traffic or external redirects. Probe
results have a short freshness limit; abrupt failure between probes can
still fail a request. Use a production load balancer with health checks,
draining and proxy controls for a public deployment.
