# Partial live updates (07.13)

Use a stable authored name for a read-only component:

```plain
in live fragment "order-status"
  show a stat "Current order" with the dispatch phase.
that's all.
```

Put these blocks on a screen or in an authored part. The contents may be ordinary display text,
headings, stats or badges. Keep tables, inputs, buttons, links, layout blocks and custom calls
outside. Use each name once per rendered screen; a name is 1-24 lowercase ASCII letters, digits
or hyphens and starts with a letter. Boundaries and IDs belong to the authored screen, not its
visitor-supplied data. An unchanged search box, text selection in that box, and scroll position
stay where they were when a neighboring fragment changes.

The existing SSE stream still signals shared changes. A browser with a fragment manifest
negotiates it on the normal screen GET. The server renders that same screen under its usual
authorization rules, compares the rendered surrounding screen and fragment digests, and returns
only changed contents under their stable IDs. It stores no extra snapshots and does not publish
personalized markup on SSE. This saves response bytes, not server rendering work. Manifests
are cache validators, not credentials. No independent fragment URL or new auth policy is added.

At most eight fragments, each up to 16 KiB UTF-8, and a rendered screen of at most 1 MiB may
use negotiation. Invalid manifests, changed arrangement or outside content, and unsupported
fragment shapes fall back to full HTML. The browser keeps the ordinary full refresh deferred
while editing, focusing an input or reading an open dialog. For cases like a changed heading,
the old screen stays editable until focus moves away. Apps without opted-in fragments keep
their ordinary SSE behavior. Without JavaScript or SSE the next ordinary navigation renders
the entire page as before.

Run the two-browser demo with `plain run examples/apps/live-fragments.eng`. Filter the order table
in one browser, select part of the search text, and scroll down while it is still focused.
In another browser, tap **Advance order**. Only the status should change in the first browser.
Tap **Rename board** to exercise the fallback; the new heading appears when search loses focus.

Verification:

```sh
cargo build --release --manifest-path compiler-rs/Cargo.toml
python tools/make_app_files.py --check
python -m unittest discover -s tests -p test_live_fragments.py
python tests/live_fragments_browser.py python engc.py run examples/apps/live-fragments.eng
```

The last test needs Playwright Chromium (optionally set CHROMIUM to the browser executable).
Build the same app with either compiler and pass its executable in place of the interpreter
command to test that native server.
