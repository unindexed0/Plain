# Experimental durable background queue (local Linux)

The queue is a separate local scheduler; no app database, role table, HTTP route, JSON API or OpenAPI contract changes. Set PLAIN_EXPERIMENTAL_DURABLE_QUEUE=1. Both plain and engc.py expose the same queue commands. Both use the same embedded Python 3 and SQLite implementation; the Rust CLI needs Python 3.8+ on PATH with SQLite 3.24+ and builds ordinary native Plain handlers as usual. No separate daemon, network destination, or package install is required.

    export PLAIN_EXPERIMENTAL_DURABLE_QUEUE=1
    plain build examples/durable_invoice.eng -o invoice-handler
    plain queue --state ./invoice-queue init
    plain queue --state ./invoice-queue enqueue invoice batch-1 '{"recipient":"Alfa","amount_cents":1250}'
    plain queue --state ./invoice-queue work --handler ./invoice-handler --once
    plain queue --state ./invoice-queue invoices

To run continuously, omit --once. A worker claims a ready job in a durable transaction with a lease, attempt counter, and generation. Stopping the worker leaves its claim for recovery when the lease expires. A new worker retries from the start; no process stack is saved. Fencing rejects stale acknowledgements. Failed or expired attempts are retried until the bound; applied failures then appear in "queue --state DIR list dead" with the key, attempts, and a stable reason. Lease expiry is reconciled when a worker next claims. Millisecond lease eligibility uses the host realtime clock; use a healthy local disk and clock.

The configured handler is a trusted local executable; the queue passes a small JSON request on stdin and accepts a bounded JSON invoice proposal on stdout. The example is an actual Plain program. The queue does not store raw stderr. The example also deliberately fails requests of kind invoice-awaiting-approval, so operators can exercise retries/dead letters. The handler timeout must be shorter than its lease. The handler can be invoked more than once and should only compute a proposal. Arbitrary external sends/payments/HTTP effects are not deduplicated by this queue.

Invoice insert (unique business key) and acknowledgement commit in the same isolated queue database transaction. The same key and same input returns the existing job; using the key with different input is rejected. To reproduce true execution replay, use "queue --state DIR replay-invoice batch-1", then run the worker again: the invoice number does not change. A different invoice proposal on replay is dead-lettered rather than overwriting the original receipt.

The operator boundary is local OS ownership: only this user may access a mode-0700 directory and private regular database. Symlinks and group/other permissions are rejected. Deploy only in a trusted local parent directory; a process running as the queue owner (including the trusted handler) is not sandboxed. This preview is not a public HTTP service or remote role system; it requires no application migrations or permission changes. Existing 2026 source behavior is unchanged.
