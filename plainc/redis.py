"""Scoped RESP2 client. One monotonic budget per operation, including AUTH."""
import socket
import sys
import time

MAX_BULK = 1 << 20

class RedisError(Exception):
    pass

def command(name, args):
    if not sys.platform.startswith("linux"):
        raise RedisError("Redis is supported on Linux only.")
    endpoint, key = args[:2]
    put = name == "redis_set"
    ttl, timeout = (args[3], args[4]) if put else (0, args[2])
    password = args[-1]
    if not 1 <= timeout <= 60000 or (put and not 1 <= ttl <= 2147483647):
        raise RedisError("Invalid Redis TTL or timeout.")
    parts = [key, password] + ([args[2]] if put else [])
    if any("\0" in x or len(x.encode()) > MAX_BULK for x in parts):
        raise RedisError("Invalid Redis text.")
    if endpoint.startswith("/") and len(endpoint.encode()) < 108 and "\0" not in endpoint:
        family, address = socket.AF_UNIX, endpoint
    elif endpoint.startswith("127.0.0.1:"):
        port = endpoint[10:]
        if not port or len(port) > 5 or not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise RedisError("Invalid Redis endpoint.")
        family, address = socket.AF_INET, ("127.0.0.1", int(port))
    else:
        raise RedisError("Invalid Redis endpoint.")
    deadline = time.monotonic() + timeout / 1000
    try:
        with socket.socket(family) as conn:
            def limit():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                conn.settimeout(remaining)
            def send(items):
                raw = [x.encode() for x in items]
                frame = b"*%d\r\n" % len(raw) + b"".join(b"$%d\r\n%b\r\n" % (len(x), x) for x in raw)
                limit()
                conn.sendall(frame)
            def read(n):
                buf = bytearray()
                while len(buf) < n:
                    limit()
                    chunk = conn.recv(n-len(buf))
                    if not chunk:
                        raise RedisError("Invalid Redis reply.")
                    buf.extend(chunk)
                return bytes(buf)
            def line():
                buf = bytearray()
                while len(buf) < 128:
                    buf.extend(read(1))
                    if buf.endswith(b"\r\n"):
                        if buf[:1] == b"-":
                            raise RedisError("Redis rejected the request.")
                        return bytes(buf[:-2])
                if buf[:1] == b"-":
                    raise RedisError("Redis rejected the request.")
                raise RedisError("Invalid Redis reply.")
            limit()
            conn.connect(address)
            if password:
                send(("AUTH", password))
                if line() != b"+OK":
                    raise RedisError("Invalid Redis reply.")
            if put:
                send(("SET", key, args[2], "PX", str(ttl)))
                if line() == b"+OK":
                    return 0
            elif name == "redis_delete":
                send(("DEL", key))
                if line() in (b":0", b":1"):
                    return 0
            else:
                send(("GET", key))
                head = line()
                if head == b"$-1":
                    return None
                count = head[1:]
                if head.startswith(b"$") and count.isdigit() and len(count) <= 7 and int(count) <= MAX_BULK:
                    result = read(int(count))
                    if read(2) == b"\r\n" and b"\0" not in result:
                        try:
                            return result.decode("utf-8")
                        except UnicodeError:
                            pass
            raise RedisError("Invalid Redis reply.")
    except TimeoutError:
        raise RedisError("Redis request timed out.") from None
    except OSError:
        raise RedisError("Redis is unavailable.") from None
