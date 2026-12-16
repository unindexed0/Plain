# Experimental task deadline for native Linux

Off by default. The existing Plain 2026 syntax and scheduler behavior are
unchanged. For a supported native console build, opt in to timer scheduling
and give a relative timeout in whole milliseconds, 1 through 60,000:

    PLAIN_EXPERIMENTAL_TIMER=1 PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS=100 \
      plain build tests/task_deadline_two_waits.eng -o deadline_example
    ./deadline_example

This intentionally narrow preview accepts exactly one direct background
submission of a function that takes a single captured whole number, waits
twice for literal lengths, then returns the number unchanged. The deadline
is one absolute monotonic instant fixed before attempting admission.
Time in the queue counts. The second operation uses what remains, never
restarts that timeout. The same native pool and timer limits apply. An
unavailable timer slot returns overload rather than taking an unbounded
blocking fallback; clock failure reports clock. No arbitrary blocking I/O,
unknown callees, effects, general nested jobs, other task previews, debugger,
profiling, bots, web, or eager interpretation are admitted.

If the deadline passes before dequeue, an awaiting caller removes the queued
task before reporting timeout. If it passes during a wait, the timer stops
at the deadline and no further phase runs. A job whose final wait becomes
due strictly before that deadline keeps its already-computed number, even if
the observer wakes late; exact tie is a timeout. An earlier cancellation
withdraws the queued/parked task and reports cancelled. At the deadline the
timeout wins; cancellation cannot change completed value, timeout or error.
Repeated waits and cancellation have the same terminal outcome. Cancellation
inside a reversible change remains forbidden and unresolved indirect effects
are rejected by the preview.

Two 60 ms waits and a 100 ms budget produce timeout twice. Increasing the
budget to 5,000 ms produces 42 twice. Native replay with controlled clocks
also tests a 20 ms queue delay leaving only 20 ms for the second wait.
