# Local distributed tracing

Tracing is off unless `PLAIN_TRACE_FILE` names an existing private regular file on Linux.
The file must be owned by the process user and must not be a symlink or a hard link. For example:

```sh
trace_file=$(mktemp)
PLAIN_TRACE_FILE="$trace_file" ./dispatch
```

The file contains newline-delimited [OpenTelemetry JSON export payloads](https://opentelemetry.io/docs/specs/otel/protocol/file-exporter/).
No telemetry network connection is opened. Export is best effort; an inaccessible file, lock contention or an
export write error does not turn a request into an application error. Use a private local filesystem and rotate
captures between application runs. The server emits fixed operation names, timing, status and trace IDs, not
SQL text, values, paths, headers, cookies, job payloads, secrets or error text. When request logging is enabled,
the corresponding request record has `trace_id` and `span_id` instead of a request method/path; arbitrary
app-authored logs are not copied into the capture or sanitized by this feature.

- Incoming HTTP uses a single valid [W3C version 00 traceparent](https://www.w3.org/TR/trace-context-1/).
  Missing, duplicate, malformed and unsupported values start a fresh trace. Baggage and tracestate are not
  recorded or forwarded. Early protocol rejections and streaming lifetimes are not part of this preview.
- Within the request, SQLite query, kept-list load/save and ordinary background work can produce child spans.
  An explicit paired SQLite write is timed as one operation, including commit or rollback.
  Synchronous outbound HTTP is timed. Plain adds context only on its existing no-redirect custom-header
  HTTP path to literal IPv4 loopback (`http://127.0.0.1`), without a proxy or overriding an authored
  traceparent. This avoids forwarding context through redirects or external services in the preview.
- For an authorized local integration service invoking `plain queue ... enqueue`, pass the validated current
  W3C traceparent to that invocation as `PLAIN_TRACEPARENT`. An opted-in queue stores only the trace parent
  alongside its own metadata, not the HTTP request. A new worker after a restart links its execution and
  result commit to that enqueue span. The native handler process inherits the worker context for its own
  traced database and HTTP operations. Queue tracing is independent of the application database and does not
  change its API. Without tracing, existing queue behavior and schema stay unchanged.

This is a local preview, not an arbitrary OTLP service exporter, a sampler, or propagation for the
experimental native HTTP reactor or specialized suspended job modes. The authored Dispatch integration
test uses a local invoice consumer, real authenticated assignment, SQLite, and a new queue worker.

The preview does not add instrumentation to the Redis/shared-memory coordinator, OIDC transport,
or uploaded-object storage. Account and workspace protections remain unchanged. PostgreSQL and
mixed deployment compositions are not covered by this acceptance test.

Slow-query logging is independent: `PLAIN_SLOW_QUERY_MS` emits a thresholded,
source-located stderr record, while `PLAIN_TRACE_FILE` emits a correlated
operation span when a trace is active. They can be enabled separately or
together. The trace span does not import the slow log's source metadata.
