# Experimental parallel native debugger (Linux console)

Plain's debugger still runs background work inline by default. To opt in to actual bounded worker execution:

    PLAIN_EXPERIMENTAL_PARALLEL_DEBUG=1 PLAIN_WORKERS=3 plain debug tests/parallel_debug/main.eng

At the first prompt, type:

    break tests/parallel_debug/quick/work.eng:2
    continue
    tasks

The exact task IDs are assigned at scheduler admission, so use the IDs returned by tasks. One task should be waiting for its child while the second is stopped at quick/work.eng:2, not at the same-numbered line in slow/work.eng. Type where ID for either task's most recently published stack metadata. Type continue to finish and print 11 and 12. Paths are relative to the debugger's working directory or absolute; qualified breakpoints require an existing source path. Numeric breakpoints still refer to the main file. Use delete PATH:LINE to remove a qualified breakpoint.

Task states include queued, running, waiting for a result, stopped, done, failed and cancelled. Snapshots contain copied metadata for up to 24 frames, not another task's live local values. In the parallel preview, show and names inspect only the task holding the current prompt; globals are not inspected. Non-stopping tasks can continue while a different task has the console. Step and next follow the selected task; an explicit breakpoint in another task can still stop it.

This preview uses the native debugger. For Python's engc.py debug entry, put the matching native plain executable on PATH and set the same flag; otherwise Python's ordinary reference debugger is unchanged. Only Linux console programs use the preview. The bounded background pool is retained, and nested work runs inline when there is no uncommitted worker; inline work shares the current task. Other parallel collection rules and the timer/scalar/channel, nested-cancellation, task-deadline, and experimental HTTP previews cannot be combined with it. List profiling and unit coverage flags are also rejected. Shutdown still does not join ignored work. Set the flag to 0 or unset it for ordinary sequential debugging.
