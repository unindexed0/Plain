# Typed IPv4 loopback socket preview

Set `PLAIN_EXPERIMENTAL_SOCKETS=1` for a Linux console program. This enables
the contextual `socket` expressions below in both compilers and the
reference interpreter. All network addresses are fixed to `127.0.0.1`;
this preview has no DNS, remote bindings, remote destinations, raw
sockets, broadcast or multicast. Ports, handles, counts and timeouts
are whole numbers. Handles are opaque process-local tokens, not
descriptor numbers or authority to read another process's sockets.

| Expression | Result |
| --- | --- |
| `socket listen port` | New TCP listener handle. |
| `socket connect port, milliseconds` | New connected TCP handle. |
| `socket accept listener, milliseconds` | New connected TCP handle; the listener remains open. |
| `socket udp port` | New bound UDP handle. |
| `socket port handle` | Local port. Binding a listener or UDP socket to 0 chooses an available port. |
| `socket peer handle` | UDP source port of the most recent successful receive on this handle. |
| `socket send handle, bytes, milliseconds` | Send every byte on connected TCP; returns count. |
| `socket datagram handle, port, bytes, milliseconds` | Send one UDP datagram up to 65,507 bytes; returns count. |
| `socket receive handle, count, milliseconds` | Byte buffer: exactly count bytes on TCP, or one UDP datagram of at most count bytes. |
| `socket close handle` | Close explicitly, return 1. A stale handle never refers to a later socket. |

The byte argument is a standalone Plain byte buffer, not a string.
Receives accept a count from 0 through 1,048,576. Receiving zero bytes
on TCP returns immediately; on UDP it waits for a zero-byte datagram.
An undersized UDP receive rejects the datagram rather than returning
truncated data. A TCP receive that reaches EOF too early is an error.
A failed TCP send/read may have consumed or sent a prefix, so close
and reconnect instead of blindly retrying the whole message.

Ports must be 1-65,535 except for ephemeral local binds. A blocking
operation uses a single monotonic deadline of 1-10,000 milliseconds;
partial I/O and interruptions do not restart it. Timeout is a
catchable `socket` error. The same error kind reports invalid arguments,
closed or wrong-kind handles, rejected datagrams, and local I/O failures.
Use at most 64 simultaneously open handles per process. Close every
handle once. Use one owner per handle; explicit close removes the
handle immediately, but a previously started native operation may
retain its descriptor lease until its bounded deadline. Cross-thread
protocol coordination and half close are not part of this preview.

The [server](examples/web/loopback-socket-server.eng) prints its TCP
and UDP ports, then echoes a three-byte buffer including a zero byte
on each protocol. Run the [client](examples/web/loopback-socket-client.eng)
with those two ports as arguments. No service beyond the host is used.
Run `python3 tests/socket_loopback_native.py PATH/TO/plain` for real
authored client/server acceptance in all three backends, timeouts,
UDP size rejection, stale handle and port reuse, and descriptor counts.
