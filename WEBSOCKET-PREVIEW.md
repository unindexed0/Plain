# Native loopback WebSocket rooms

In a Plain app, add this top-level declaration to opt in:

    The app opens a WebSocket room at "/ws/updates".

It generates a GET upgrade at a fixed path under /ws/, with no changes to
ordinary HTTP rules, the JSON API, or /events SSE. Without the declaration
there is no room. This is a one-site, native cleartext loopback preview:
build using either native CLI and use localhost or 127.0.0.1. The eager
reference interpreter does not implement the transport. WSS, non-loopback
upgrade, reverse proxy Origin rewriting, binary payload, continuation
frames, compression, typed messages, arbitrary Plain callbacks and
cross-process fan-out are not part of this mode.

For the complete browser example, build examples/apps/websocket-room.eng
and run it from examples/apps, its static files directory parent. Open
/room.html in two browser sessions. Each independently opens the home page
with a same-origin fetch, reads the X-Plain-CSRF response header, and
opens the WebSocket with subprotocols plain.live and plain.csrf.<token>.
The server negotiates only plain.live. Messages render with textContent,
not markup. Both directions are text frames on the same socket, not
HTTP taps or page reloads. The existing Mark tap still publishes SSE.

The server verifies the established visitor cookie, HMAC token, Origin
matching the local Host, and WebSocket v13 framing. Account apps require a
signed-in account; append for "operator" to require an existing declared
role. Roles are refreshed before admitting a protected connection.
Sign-in/sign-out cookie rotation revokes sockets of the old visitor.
A rule/scheduled job that may change shared data conservatively revokes
protected sockets before the write, so reconnects recheck roles. This
may close a protected room on unrelated shared writes; already transmitted
frames are not revoked. Independent public sessions may exchange only
explicit messages in the same room, never their stored visitor values.
Unauthorized handshake returns 403; bad framing is denied or closed.

Runtime limits: 16 upgraded sockets per process, eight queued frames per
peer, 1,024 bytes of UTF-8 per text frame, and at most 64 incoming frames
per one-second burst. An overloaded slow peer is disconnected independently
(1013 where writable); a full room server denies further connections with
503. Ping/pong and close are supported. Idle/partial-frame and send
deadlines limit stalled connections. Socket threads own their descriptors;
normal close, abrupt disconnect, and shutdown remove subscriptions and
release ownership independently of the rule pool. No unbounded retry or
queue, nor any claimed TLS support beyond the original HTTP/SSE paths.

Do not compose a room with owned or workspace record routes; the compiler
rejects that combination. A configured OpenID Connect runtime rejects room
upgrades rather than preserving authority past the OpenID session lifetime.
These restrictions do not alter the existing non-WebSocket paths.
