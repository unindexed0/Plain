"""Reference semantics of the typed, Linux IPv4 loopback socket surface."""
import errno
import select
import socket
import time


class SocketFault(Exception):
    pass


TIMEOUT = "Loopback socket timed out."
INVALID = "Socket handle is closed, invalid or of the wrong kind."


def address(port, zero=False):
    if not int(not zero) <= port <= 65535:
        raise SocketFault("Invalid loopback socket port.")
    return "127.0.0.1", port


def deadline(ms):
    if not 1 <= ms <= 10000:
        raise SocketFault("Socket timeout must be 1 to 10000 milliseconds.")
    return time.monotonic_ns() + ms * 1000000


def ready(s, event, end):
    poll = select.poll()
    poll.register(s, event)
    while True:
        remaining = end - time.monotonic_ns()
        if remaining <= 0:
            raise SocketFault(TIMEOUT)
        try:
            events = poll.poll((remaining + 999999) // 1000000)
        except InterruptedError:
            continue
        if events:
            if time.monotonic_ns() >= end:
                raise SocketFault(TIMEOUT)
            if events[0][1] & select.POLLNVAL:
                raise OSError("Invalid descriptor")
            return


def opened(kind):
    try:
        return socket.socket(socket.AF_INET, kind | socket.SOCK_NONBLOCK | socket.SOCK_CLOEXEC)
    except OSError:
        raise SocketFault("Cannot open loopback socket.") from None


class LoopSockets:
    def __init__(self):
        self.slots = {}
        self.next = 1

    def keep(self, s, kind):
        if len(self.slots) >= 64:
            s.close()
            raise SocketFault("Close a loopback socket before opening another.")
        handle = self.next
        self.next += 1
        self.slots[handle] = [s, kind, 0]
        return handle

    def lease(self, handle, wanted=None):
        value = self.slots.get(handle)
        if value is None or wanted is not None and wanted != value[1]:
            raise SocketFault(INVALID)
        return value

    def bind(self, port, kind):
        here = address(port, zero=True)
        s = opened(socket.SOCK_DGRAM if kind == "udp" else socket.SOCK_STREAM)
        try:
            if kind == "listen":
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                except OSError:
                    raise SocketFault("Cannot configure loopback socket.") from None
            s.bind(here)
            if kind == "listen":
                s.listen(16)
        except BaseException as err:
            s.close()
            if isinstance(err, OSError):
                raise SocketFault("Cannot bind loopback socket.") from None
            raise
        return self.keep(s, kind)

    def listen(self, port):
        return self.bind(port, "listen")

    def udp(self, port):
        return self.bind(port, "udp")

    def connect(self, port, ms):
        there, end = address(port), deadline(ms)
        s = opened(socket.SOCK_STREAM)
        try:
            result = s.connect_ex(there)
            if result in (errno.EINPROGRESS, errno.EINTR):
                ready(s, select.POLLOUT, end)
                result = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if result != 0:
                raise OSError()
        except BaseException as err:
            s.close()
            if isinstance(err, OSError):
                raise SocketFault("Cannot connect loopback socket.") from None
            raise
        return self.keep(s, "stream")

    def accept(self, handle, ms):
        end = deadline(ms)
        s, _, _ = self.lease(handle, "listen")
        try:
            while True:
                ready(s, select.POLLIN, end)
                try:
                    child, _ = s.accept()
                    break
                except (BlockingIOError, InterruptedError):
                    continue
            try:
                child.setblocking(False)
            except OSError:
                child.close()
                raise
        except OSError:
            raise SocketFault("Cannot accept loopback connection.") from None
        return self.keep(child, "stream")

    def port(self, handle):
        try:
            return self.lease(handle)[0].getsockname()[1]
        except OSError:
            raise SocketFault("Cannot read loopback socket port.") from None

    def peer(self, handle):
        peer = self.lease(handle, "udp")[2]
        if not peer:
            raise SocketFault("No successful UDP receive on this socket.")
        return peer

    def close(self, handle):
        s, _, _ = self.lease(handle)
        del self.slots[handle]
        s.close()
        return 1

    def write(self, handle, data, ms, to=None):
        if to and len(data) > 65507:
            raise SocketFault("Invalid loopback send buffer size.")
        end = deadline(ms)
        s, _, _ = self.lease(handle, "udp" if to else "stream")
        view = memoryview(data)
        sent = 0
        try:
            while to or sent < len(view):
                ready(s, select.POLLOUT, end)
                try:
                    n = s.sendto(view, socket.MSG_NOSIGNAL, to) if to else s.send(view[sent:], socket.MSG_NOSIGNAL)
                except (BlockingIOError, InterruptedError):
                    continue
                if (to and n != len(view)) or (not to and n == 0):
                    raise OSError()
                sent += n
                if to:
                    break
        except OSError:
            raise SocketFault("Loopback socket send failed.") from None
        return sent

    def send(self, handle, data, ms):
        return self.write(handle, data, ms)

    def datagram(self, handle, port, data, ms):
        return self.write(handle, data, ms, address(port))

    def receive(self, handle, size, ms):
        if not 0 <= size <= 1048576:
            raise SocketFault("Socket receive size must be 0 to 1048576 bytes.")
        end = deadline(ms)
        slot = self.lease(handle)
        s, kind, _ = slot
        if kind == "listen":
            raise SocketFault(INVALID)
        buf = bytearray(size)
        view = memoryview(buf)
        used = 0
        try:
            while kind == "udp" or used < size:
                ready(s, select.POLLIN, end)
                try:
                    if kind == "udp":
                        n, _, flags, remote = s.recvmsg_into([view])
                        if flags & socket.MSG_TRUNC:
                            raise SocketFault("UDP datagram exceeds the receive buffer.")
                        slot[2] = remote[1]
                        return bytes(view[:n])
                    n = s.recv_into(view[used:])
                except (BlockingIOError, InterruptedError):
                    continue
                if not n:
                    raise OSError()
                used += n
        except OSError:
            raise SocketFault("Loopback socket receive failed or ended early.") from None
        return bytes(buf)
