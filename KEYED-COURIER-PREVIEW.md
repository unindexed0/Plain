# Keyed choice preview for reusable screen parts

With `PLAIN_EXPERIMENTAL_KEYED_PICKER=1`, an existing authored reusable
screen part can show a keyed interactive choice:

```plain
to show a ticket picker for a ticket
  show a keyedpicker the reference of ticket, the priority of ticket, "Priority for", "prioritize", "Normal", "Urgent", "Later".
that's all.
```

The first four properties are Text: a unique immutable instance key
within the event's domain, committed choice, label, and event slug. Follow
with 2-16 distinct Text choices. A property with another type is a compile
error. Options and labels are HTML-escaped, and neither the list nor the
event is specific to couriers. An order picker can use event `assign` and
courier names instead.

Each visible instance owns its own DOM draft and save status. Saving
uses the key and current value of just that instance, and preserves
focus; live refresh cannot wipe another dirty instance. An unsaved
draft does not survive navigation or reload. The authored app owns the
committed value, including its lifetime and persistence.

The event slug is a lowercase ASCII letter followed by up to 47 lowercase
letters, digits or hyphens. A valid slug posts to same-origin
`/__plain_picker/<event>`, sending fields `key` and `value` and using
the ordinary app CSRF token. The authored POST rule must verify allowed
values and the visitor's authority over that specific key before updating
a record, and return a success or error HTTP status. A key is never an
authorization credential. The picker accepts no arbitrary endpoint, HTML handler, or script-valued
property. An app can separately declare a [trusted local adapter bundle](examples/apps/calendar/README.md). The local examples authorize writes only to their
explicit sample rows; they do not model private order access rules.

This is a typed selection/event contract with local draft state, not a
general custom widget toolkit, state persistence system or event bus. It
requires the standard browser script and does not submit without it.

See `examples/web/keyed-couriers.eng` and
`examples/web/keyed-priorities.eng`. Build each using the preview flag
in both CLIs. With Playwright and real Chromium, use
`python3 tests/keyed_picker_browser.py [--priority] PY_NATIVE RUST_NATIVE`.
Select the executable with `PLAIN_TEST_CHROMIUM` when necessary.
