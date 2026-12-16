# Optimistic keyed selection preview

This builds on the [keyed choice preview](KEYED-COURIER-PREVIEW.md).
Build the app with `PLAIN_EXPERIMENTAL_KEYED_PICKER=1`. At runtime,
`PLAIN_EXPERIMENTAL_OPTIMISTIC_PICKER=1` opts in only keyed pickers
whose authored event slug begins with `optimistic-`. Other pickers,
forms, and the existing Dispatch example keep their current behavior.

A save immediately shows the selected value in that row and announces
`Saving...`. Only one save for that instance may be pending; other rows
keep their own drafts. The POST uses the stable key, submitted choice
and existing CSRF token. It does not replace the form, move focus,
sort rows, or erase another picker's draft. The server must still
authorize the current visitor and validate the submitted key and choice.

The same-origin handler returns JSON with Text fields `reference`,
`confirmed`, and `reason`. On success, it returns the same stable
key and the committed choice, which must be one of the rendered
options. On refusal, the row restores its confirmed choice and
shows the server's bounded plain-text explanation. A 409 may also
supply a newer authoritative choice for that same key. A draft
the visitor enters while their save waits is preserved. Malformed
or lost replies restore the known display and ask the visitor to reload
to check the server; a transport failure cannot prove a write did not
commit. No retries, background queue or cross-visit drafts are added.

To try this with Dispatch, make a composed source file in a private
test working directory, using the existing app and the authored
role-checked [overlay](examples/apps/dispatch-optimistic-overlay.eng):

```sh
python3 tools/make_optimistic_dispatch.py > dispatch-quick.eng
PLAIN_EXPERIMENTAL_KEYED_PICKER=1 plain build dispatch-quick.eng -o dispatch-quick
PLAIN_EXPERIMENTAL_OPTIMISTIC_PICKER=1 ./dispatch-quick
```

In a fresh app directory, sign up as the dispatcher and open
**Quick assignment**. For a Central delivery assign Eli Novak. A
second attempt for the already assigned order is refused; the other
row's unsubmitted choice remains as entered. Use
`python3 tests/dispatch_optimistic_browser.py --rust PATH/TO/plain`
with trusted local Chromium (set `PLAIN_TEST_CHROMIUM` if needed).
The fixture holds delivery of actual HTTP 200/409 responses and tests
authorized Dispatch SQLite state, keyboard focus, narrow/wide layouts
and adjacent drafts in the interpreter and both native builds.
