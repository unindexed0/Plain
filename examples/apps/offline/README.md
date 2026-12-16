# Offline notes: explicit opt-in local integration

This Plain example pairs a scoped static service-worker shell with one authenticated, checked JSON endpoint.
Other Plain applications, tabs and forms are not queued or cached. Run from this directory:

    plain run notes.eng

Use the loopback address printed by Plain. Create disposable local accounts (addresses under example.invalid,
not real people). Open **Open permitted offline notes** and wait until the shell loads online and its service
worker controls the page before going offline. Only notes entered in this shell are permitted to persist locally.
A secure origin is required for service workers and Web Crypto; a loopback address is sufficient.

## What is stored and when

- Cache Storage contains only the public shell HTML, its JS, and its stylesheet. The worker never caches auth
  pages, CSRF tokens, account responses, API requests, or any other application route.
- One tab's session storage holds one scoped snapshot and pending operations. The scope stored in the browser
  is a SHA-256 fingerprint of the last verified account; the raw authenticated scope and CSRF token are fetched
  before writes and not saved to the browser store. This is **not** encrypted storage and does not protect
  against someone inspecting the same browser profile. Opt in only for non-sensitive text. A same-tab reload
  keeps the queue; browser close/clear-storage durability is not promised.
- Sign-in, sign-out and account-creation in the normal app browser runtime broadcast an invalidation to any
  armed shell tabs. Navigating from the shell to the account page also forgets its local data. A different
  authenticated scope on revalidation invalidates old snapshots and queued writes, and each server write checks
  the expected account against the current authenticated account. An offline tab cannot learn credentials were
  changed outside the application until it receives invalidation or reconnects. Do not use this demo for
  sensitive records or an account switch flow that bypasses the normal browser runtime.
- The application keeps its notes and operation receipts in offline-memory.json. Reuse of the same operation
  ID, scope and payload returns an acknowledgement without applying another create/edit. A different payload
  under the same operation ID is refused. A write with a stale revision returns HTTP 409. The queue pauses
  while the user compares the two texts. **Keep server version** discards that pending edit. **Use my edit**
  creates a new request explicitly based on the displayed server revision; a later competing write can
  still produce another conflict. No automatic overwrite or merge is attempted.
- This reference integration supports text notes only (240 characters, 32 notes, 32 queued operations, and
  256 retained server receipts per account). When a limit is reached it does not silently discard an older
  acknowledged receipt or pending edit. It is not an encrypted vault, general database sync, multi-node
  replay guarantee, or an automatic offline mode for arbitrary Plain actions.

## Browser acceptance

Run the following from the repository root with Playwright available. The native app is compiled with Rust
Plain; the reference argument runs the same .eng source through the interpreter. The test uses a temporary
app directory and genuine browser network emulation and reload, and sets up two synthetic local accounts.
A committed response is deliberately dropped before retry, then both conflict choices and account switching
are checked, including the final persisted row and operation receipt count.

    python tools/check_offline_notes.py --chrome /path/to/chromium --reference
    plain build examples/apps/offline/notes.eng -o /tmp/offline-notes
    python tools/check_offline_notes.py --chrome /path/to/chromium --native /tmp/offline-notes
