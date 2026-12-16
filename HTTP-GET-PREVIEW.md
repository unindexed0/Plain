# Experimental background HTTP (native Linux)

This opt-in preview leaves existing Plain programs unchanged. Enable it
at compile time, not when running an existing executable:

    PLAIN_EXPERIMENTAL_HTTP=1 plain ir example.eng
    PLAIN_EXPERIMENTAL_HTTP=1 plain build example.eng -o local-http
    PLAIN_WORKERS=1 ./local-http

It applies to a native, uninstrumented Linux console build and a
background call with an exact string-literal initial HTTP URL on
127.0.0.1, port 1-65535, and an ASCII alphanumeric/slash/dash/underscore
path. The function takes that URL, performs an ordinary GET into a local,
and returns that same local:

    to find the page at an address
      fetch the address into page.
      give back page.
    that's all.
    set download to the page at "http://127.0.0.1:8123/page", in the background.
    say the result of download.

Use two such jobs and two local endpoints to see the quick response
before the slow response is released, even with one worker. The existing
network settings still apply to redirects and proxies; initial literal
loopback does not promise a connection remains on loopback if stock
redirect/proxy configuration takes it elsewhere.

The preview has two active slots. Unavailable asynchronous-resolution
libcurl, unavailable registered owner, positive PLAIN_QUEUE_LIMIT, or
full preview slots use the ordinary stock background path. All
ineligible source is stock: foreground operations, nonliteral address,
initial HTTPS or remote URLs, POST, explicit header/retry/timeout forms,
apps, bots, interpreter, debug/coverage/profiling, and cross-target builds.
Scalar steps can coexist for their own supported shape; enabling either
experimental nested cancellation policy keeps every HTTP operation in
that build on its stock path. Typed channel source units ignore the HTTP
flag and use their separate channel runtime; ordinary programs also
ignore the channel flag unless they use the channel-unit header. A build
request combining the task-deadline setting with the HTTP preview is
rejected; build with either mode separately. The deadline governs its own
timer tasks and never attaches a budget to a fetch. Parallel native
debugging also rejects an enabled HTTP flag; ordinary debugging
ignores the flag and stays on its standard path.

The owner releases native resources before normal terminal publication.
Direct cancellation of a preview job does not cancel unrelated jobs.
If the native multi API fails, admitted work is never retried via stock:
the owner stops admitting, detaches and releases what it can, and
publishes terminal results. For an irrecoverable detach, it cannot
safely free a possibly attached native handle. The permanently retired
owner quarantines at most one multi and two easy handles with static
callback targets until process exit; Plain body references are dropped.
Any subsequent HTTP work uses the stock path for the rest of that
process. There is no hidden restart or repeated quarantine cycle.

To exercise both public native compiler entry points in a source checkout:

    python3 tests/http_preview_native.py compiler-rs/target/release/plain

The test holds the slow response, verifies the fast result and closed
connection before releasing it, and checks the sequential and HTTP 503 controls.
