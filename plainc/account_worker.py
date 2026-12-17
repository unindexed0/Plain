"""Fixed-operation authority on the inherited, private server socket."""
import hashlib
import hmac
import json
import re
import secrets
import socket
import sqlite3
from contextlib import closing

from .account_factors import AccountFactors, Refused

LIMIT = 65536
HASH = re.compile(r"pbkdf2-sha256\$([1-9][0-9]{0,6})\$([0-9a-f]{32})\$([0-9a-f]{64})")
TOKEN = re.compile(r"[0-9a-f]{64}")
CODE = re.compile(r"[0-9]{6}")


def derive(password, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


def hash_password(password):
    salt = secrets.token_bytes(16)
    return f"pbkdf2-sha256$600000${salt.hex()}${derive(password, salt, 600000).hex()}"


def verifier():
    dummy = hash_password(secrets.token_hex(32))

    def verify(password, stored):
        match = HASH.fullmatch(stored or dummy)
        if not match or int(match[1]) > 10000000:
            return False
        return hmac.compare_digest(derive(password, bytes.fromhex(match[2]), int(match[1])),
                                   bytes.fromhex(match[3]))

    return verify


def text(maximum, minimum=1):
    return lambda value: type(value) is str and minimum <= len(value) <= maximum and "\x00" not in value


def pattern(rx):
    return lambda value: type(value) is str and rx.fullmatch(value) is not None


token = pattern(TOKEN)
password = text(200)
assertion = lambda value: type(value) is dict


def operations(host):
    def register(login, secret, role):
        if len(login) > 254:
            raise Refused()
        try:
            return host.create_account(login, hash_password(secret), role).hex()
        except sqlite3.IntegrityError:
            raise Refused() from None

    return {
        "register": ((pattern(re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")), text(200, 8), text(128)),
                     register),
        "create": ((text(254), text(200, 8), text(128)),
                   lambda login, secret, role: host.create_account(login, hash_password(secret), role).hex()),
        "retire": ((token,), lambda identity: host.retire_account(bytes.fromhex(identity))),
        "sign-in": ((text(254), password, token), host.password_sign_in),
        "current": ((token, token), host.current_account),
        "sign-out": ((token, token), host.logout),
        "begin-first": ((token, token), host.begin_first_factor),
        "start-totp": ((token, token), lambda grant, binding: host.start_enrollment(grant, binding, "totp")),
        "finish-totp": ((token, token, pattern(CODE)),
                        lambda grant, binding, code: host.finish_enrollment(grant, binding, "totp", code)),
        "verify-totp": ((token, token, pattern(CODE)),
                        lambda grant, binding, code: host.complete(grant, binding, "totp", code)),
        "start-key": ((token, token, text(128)),
                      lambda grant, binding, display: host.start_enrollment(grant, binding, "key", display)),
        "finish-key": ((token, token, assertion),
                       lambda grant, binding, reply: host.finish_enrollment(grant, binding, "key", reply)),
        "challenge-key": ((token, token), host.key_challenge),
        "list-keys": ((token, token),
                      lambda grant, binding: [key.credential_id.hex() for key in
                                              host._credentials(host.full(grant, binding))]),
        "verify-key": ((token, token, assertion),
                       lambda grant, binding, reply: host.complete(grant, binding, "key", reply)),
        "revoke-key": ((token, token, pattern(re.compile(r"(?:[0-9a-f]{2}){1,1024}"))),
                       lambda grant, binding, credential: host.revoke(grant, binding, bytes.fromhex(credential))),
        "recover": ((token, token, token), host.recover),
    }


def receive(stream):
    raw = stream.readline(LIMIT + 1)
    if not raw:
        return None
    if len(raw) > LIMIT or not raw.endswith(b"\n"):
        raise OSError("Invalid frame.")
    value = json.loads(raw.decode("utf-8"))
    if type(value) is not list or not value or type(value[0]) is not str:
        raise ValueError("Invalid request.")
    return value


def send(stream, status, value=None):
    raw = json.dumps([status, value], ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n"
    if len(raw) > LIMIT:
        raise OSError("Response too large.")
    stream.write(raw)
    stream.flush()


def serve(stream):
    init = receive(stream)
    if init is None or len(init) != 3 or init[0] != "initialize" or not text(4096)(init[1]) or not text(512)(init[2]):
        return
    with closing(AccountFactors(init[1], init[2], verifier())) as host:
        dispatch = operations(host)
        send(stream, "ready")
        while True:
            try:
                request = receive(stream)
                if request is None:
                    break
                operation, *args = request
                if operation not in dispatch:
                    send(stream, "invalid")
                    continue
                validators, call = dispatch[operation]
                if len(args) != len(validators) or not all(v(a) for v, a in zip(validators, args)):
                    send(stream, "invalid")
                    continue
                send(stream, "ok", call(*args))
            except Refused:
                send(stream, "denied")
            except (ValueError, RecursionError):
                send(stream, "invalid")
            except sqlite3.Error:
                send(stream, "unavailable")
                return


def main():
    try:
        with socket.socket(fileno=0) as channel:
            if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
                return 2
            channel.getpeername()
            with channel.makefile("rwb") as stream:
                serve(stream)
    except Exception:
        # A missing provider or malformed stream must not disclose data or grant access.
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
