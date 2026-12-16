# Local development reload

Run the development supervisor from the repository root:

```sh
python3 tools/dev_reload.py examples/dev_reload/board.eng
```

Open the printed `http://127.0.0.1:<port>` address, then create a fictional
account using the Sign up screen. Add a note. Edit the quoted heading in
`examples/dev_reload/headline.eng`. The open Notes screen reloads itself
at the same URL, with the same signed-in visitor and the same notes.
Try a parse error in the import: the previous server stays live and prints
a rejection. Correct the source and the new version replaces it.

Choose `--mode interpreter`, `--mode python-native`, or
`--mode rust-native --rust /path/to/plain`. The compiled variants need
the usual local native toolchain. The supervisor watches changes to
`.eng` files in the app directory and its local subdirectories. Use
ordinary relative `.eng` imports confined to that directory, a literal
local `remember everything` JSON filename, and ordinary app-held SQLite
collections. Name a small authentication-free, read-only GET endpoint
returning 200 (`/ready` by default). It is checked in the candidate
before traffic is switched.

The public address is a **development-only loopback proxy**, not a
production server. The active origin does not change between builds.
It serves old requests during the candidate build, and forwards neither
a failed build nor a candidate that fails readiness. Each candidate works
in a private file snapshot; the supervisor copies persisted JSON and
backs up SQLite from the active generation. If a live request changes
that state during readiness, it discards the stale candidate and retries
with fresh state before switching. A small same-origin script polls the
development generation separately from ordinary app-data SSE and reloads
the browser only after a successful switch.

Only use trusted local code. This is not a sandbox, a state migration
mechanism, or a deployment feature. Use simple local HTTP screens/forms
and keep the persisted field types/schema unchanged between generations.
Do not use scheduled writes, shared databases, HTTPS, external identity,
WebSockets, or externally written database files here. The development
working state (including fictional accounts) lives in a temporary
directory for this supervisor session. Any existing state next to the
source is copied for startup and not edited in place. Stopping the
supervisor discards the temporary state. Unsaved browser input is not
persisted by a reload.

Run the three-path regression after building the Rust compiler:

```sh
python3 tools/check_dev_reload.py --chromium /path/to/chromium
```
