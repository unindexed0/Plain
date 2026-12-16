# Experimental scalar steps (native Linux)

This native build preview is **off by default** and does not change Plain 2026 syntax. Set `PLAIN_EXPERIMENTAL_SCALAR_STEPS=1` when building or inspecting native IR. Set `PLAIN_EXPERIMENTAL_TIMER=1` as well to park the supported literal timer child. Unset either flag or set it to 0 to leave that feature off.

```sh
src=tests/scalar_nested_timer.eng
PLAIN_EXPERIMENTAL_SCALAR_STEPS=1 PLAIN_EXPERIMENTAL_TIMER=1 plain ir "$src"
PLAIN_EXPERIMENTAL_SCALAR_STEPS=1 PLAIN_EXPERIMENTAL_TIMER=1 plain build "$src" -o steps
PLAIN_WORKERS=1 ./steps
```

The output is `13` then `24`. The preview lets the ready job finish while its sibling waits for the timer; output order by itself does not demonstrate that. The Python frontend supports the same variables for `python3 engc.py ir` and `python3 engc.py build`; its interpreter still runs the ordinary program. See `tests/scalar_pool_criterion.eng` for 1,000 timed jobs on one worker plus a nested timed wait.

Only a direct background call with one captured Int qualifies. The ordinary, undispatched parent must take and return Int and have exactly two statements: assign a private child background call using that same Int, then return the child's result plus that Int. The direct child must take and return Int, and either return the argument plus a literal Int or wait a literal whole number of milliseconds from 1 to 60,000 and return the argument unchanged. Computed waits, another statement, indirect calls, extra captures, and other result types stay on the normal path. A normal call to the same parent still runs normally.

See [nested timer cancellation](NESTED-CANCEL-PREVIEW.md) for an independent policy opt-in. Without it, already-started continuations keep scalar steps' ordinary cancellation behavior.

The preview is limited to native Linux console builds without debugging, profiling, or coverage. It does not make arbitrary blocking operations nonblocking. Jobs queued for their first execution still obey the submission bound. Resuming already-admitted work does not consume a new external admission; cancellation does not reclassify a started continuation as pending work. The timed child uses the same limited capacity as the [timer preview](TIMER-PREVIEW.md); it falls back to ordinary blocking work if it cannot acquire a slot. This is not general cancellation, structured concurrency, or a public shutdown/join API.
