# Dispatch: local two-client check

From the repository root on Linux, run:

    python3 bench/dispatch/measure.py

Requires Python, the native Clang build dependencies, SQLite and Linux procfs access
to the child process. There are no target, size or concurrency options. This is a
small correctness and timing exercise, not a capacity measurement.

The script builds the included synthetic Dispatch fixture in a fresh temporary
directory. It models a delivery board and zone-checked courier assignment without
accounts, real customer data or remote services. The child binds an ephemeral
IPv4 loopback port, with two rule threads and a 48-request lifetime cap. The script
verifies the listener against the child's own socket descriptors before the first
request. The built-in test visitor uses IPv4 loopback and only local redirect paths.
The child has a 30-second watchdog including build time. Cleanup terminates and
reaps the child and removes the temporary database.

After two warm-up board reads, two clients start together. One reads the board
12 times. The other assigns two distinct waiting deliveries to eligible couriers.
An assignment includes opening its delivery screen, posting its form and checking
the confirmation after any redirect. There are eight seeded orders, including two
already assigned. Setup, warm-up and database verification are outside the timer.

The JSON report gives attempts, errors, error fraction and successful operations
per second of the shared measured interval. Latencies are wall-clock milliseconds
for each operation, including failures, by nearest rank. With two writes and
12 reads, p95 and p99 are sample maxima. Do not infer production tail latency.

The read-only SQLite check requires the initial assigned count plus confirmed
writes to equal the final count, and compares each order's reference, courier and
status. A clean run reports 14 attempts, no errors, 4 assigned and no unexpected
orders. Any operation error or mismatch exits nonzero. For example, a missing
second assignment reports 4 expected, 3 observed and D02 as unexpected.
Run the offline verifier tests with:

    python3 -m unittest discover -s tests -p test_dispatch_load.py
