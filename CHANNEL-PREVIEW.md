# Experimental typed channel unit (native Linux)

Set PLAIN_EXPERIMENTAL_CHANNELS=1 and use the exact first line "channel preview." This selects a separate, deliberately closed source grammar; ordinary 2026 files use the unchanged grammar. The existing scalar-step scheduler supplies suspension without needing its separate source flag.

    PLAIN_EXPERIMENTAL_CHANNELS=1 plain check tests/channel_fifo_preview.eng
    PLAIN_EXPERIMENTAL_CHANNELS=1 plain build tests/channel_fifo_preview.eng -o fifo
    PLAIN_WORKERS=1 ./fifo

For the Python native frontend, replace plain with python3 engc.py. The example uses one FIFO with capacity one, one sender and one drain. It prints 0, 11, 22 and then "end". The payload currently accepts only a literal list of Int (numbers); Text and Bool do not coerce. A channel is opened by one immutable lexical binding, which alone can close it. The sender and receiver are separate names with separate roles. Neither worker captures a close token, and the unit has no FFI, import, reassignment, alias-move, or arbitrary-call syntax. Close drains accepted values, ends empty readers, and rejects pending/future writers. Workers release the pool when waiting on the ring.

This bounded preview is not a generic channel expression in ordinary programs. It supports check (including JSON), ir and native build; applications, profiling, debugging, other targets, interpreter execution, fmt and other commands are unsupported for this source unit. Execute the resulting binary directly; ensure the pool can admit both initial jobs (default queue behavior). No cross-module state or plain.lock edits.

An exact header and the flag are both needed. The mode stands apart from normal programs: competing clauses, alias close, and assignment/FFI or import syntax in a unit are rejected at check time. Nested-cancellation mode is not accepted for channel units; both scalar-step and nested-cancellation modes remain independently available for ordinary programs. The channel runtime uses a separate hashed native object namespace with both scheduler and channel headers/defines. Stock and scalar-only builds don't hash or stage the channel header. Guarded edits to core.c cause those source-keyed caches to rebuild once, even though their inactive code is unchanged.

Early close of a blocked reader or writer is exercised directly in the native scheduler test (tests/channel_step_native.c). The authored unit currently closes after producer completion, so it verifies FIFO and explicit end, not an authored early-close branch. Other payload types, general endpoint sharing, arbitrary channel operations in ordinary programs, and interpreter/Rust library APIs are not shipped by this narrow preview.
