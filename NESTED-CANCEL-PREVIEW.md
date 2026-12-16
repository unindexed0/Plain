# Experimental cancellation of a nested native timer

This Linux native-console preview is off by default. Plain 2026 keeps the
same syntax, pending-queue behavior, and lack of child propagation unless
the author deliberately opts in at build time. Use the existing cancellation
sentence and choose one policy for the single eligible parent in this build:

    export PLAIN_EXPERIMENTAL_SCALAR_STEPS=1
    export PLAIN_EXPERIMENTAL_TIMER=1
    export PLAIN_EXPERIMENTAL_NESTED_CANCEL=propagate
    plain build tests/nested.eng -o nested-cancel
    PLAIN_WORKERS=1 ./nested-cancel

Use parent-only instead to stop the parent without requesting cancellation
of its private timer child. Unset PLAIN_EXPERIMENTAL_NESTED_CANCEL or set it
to 0 for ordinary cancellation, even when scalar steps and timers are enabled.
Use the environment at build or native IR inspection time, not at run time.
The eager interpreter does not use this code or its cancellation policy.
The preview rejects incompatible build modes and files without exactly one
eligible directly launched parent. The child must use the existing literal
timer shape, and the parent uses the scalar continuation shape; it is not a
general interruptible job, nor does it affect unrelated jobs or arbitrary
shared child handles.

Before dequeue, cancellation withdraws queued work. After dequeue, an enrolled
parent can acknowledge a request at entry, at timer-frame handoff after the
first worker invocation unwinds, or before the resumed continuation executes.
The parent cannot publish a resumed continuation after an acknowledged stop.
Propagate withdraws the matching private timer if it has not expired and
releases the slot. Parent-only leaves the timer to complete normally. A timer
already due keeps its value; queued or running parent cancellation is still
decided separately at the applicable safe point. Neither policy interrupts a
blocking fallback. After the last available checkpoint, completion wins.
Terminal outcomes are stable across repeated cancellation and reads; stopped
parent reads report cancelled. Cancellation is not a reversible transaction
effect. A preview transaction rejects unresolved indirect cancellation effects.

Stock timer cancellation before expiry continues to free its own slot without
any of these steps. The preview does not change debugger, profiling, app, bot,
Wasm or cross-target support.
