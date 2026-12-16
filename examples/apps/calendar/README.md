# Local calendar component

This app enhances the existing opt-in keyed picker using genuine jQuery UI
Datepicker 1.13.2 and jQuery 3.6.1. The application controls the available dates,
current selection, visitor state and event authorization. The built-in
select and Save choice button remain available if the enhancement is absent.

Build the local bundle from installed distribution files whose bytes match
the SHA-256s listed in `prepare_assets.py`:

```sh
python examples/apps/calendar/prepare_assets.py /usr/share/javascript examples/apps/calendar/public
cd examples/apps/calendar
PLAIN_EXPERIMENTAL_KEYED_PICKER=1 plain run calendar.eng
```

No remote script or dependency is loaded. The bundle is generated, not
checked in, and includes the dependency notice. Delete the generated
`public/components/` folder to remove the bundle.

## A small local adapter contract

`the app uses the component script "calendar.js".` declares one reviewed
JavaScript bundle at `/components/calendar.js`, from the app's own served
folder. Its name is a lowercase ASCII letter followed by up to 47 lowercase
letters, digits or hyphens, plus `.js`. No path, URL, inline handler or dynamic
filename is accepted. The normal same-origin CSP remains in effect. The
local script is trusted app code, not a sandbox for untrusted scripts.

A bundle can call `PlainKeyedComponents.register(eventSlug, factory)` once
per keyed event. There is one factory invocation per visible matching picker.
The factory receives a host element, immutable `{key, label, value, options}`
properties read from the authored picker, and a `choose(value)` callback.
Render properties as text, not HTML. The callback accepts only a current
option from a connected, non-busy instance and returns whether the existing
Save handler was invoked. It does not say whether the server accepted the
value. The shared picker sends just the instance key and checked value to
its existing same-origin event route with the existing CSRF token.
The authored handler still verifies key, value, and permission.

The factory returns `{update(props), dispose()}`. A successful save updates
the current instance with fresh committed properties; a screen replacement
mounts a new instance with the server's current properties. Before a
screen is replaced or the browser leaves, Plain invalidates callbacks and
calls dispose once. Dispose should remove vendor widget state, listeners and
timers, including anything outside the host. The calendar adapter calls
Datepicker's own destroy method. If a page is restored from browser cache,
its current pickers mount again.

For the two-viewport Chromium test in the interpreter and both compiled
backends, build the Rust compiler and run this from the project root:

```sh
python examples/apps/calendar/verify_calendar.py --chromium /path/to/chromium
```
