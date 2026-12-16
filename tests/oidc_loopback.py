#!/usr/bin/env python3
"""Run exact 06.05 cases against native Plain executables and a test OpenID provider."""
import base64
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from authlib.jose import JsonWebKey, jwt
import requests


EMAIL = "preview@example.test"
SUB = "fixture-user"
EXPECTED = (Path(__file__).resolve().parents[1] / "examples/web/oidc-account.http-expected.txt").read_text().strip()
CLIENT = "plain-fixture"
START = "/__plain_oidc/start"


class IdP(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Endpoints)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.key = JsonWebKey.generate_key("RSA", 2048, is_private=True, options={"kid": "test"})
        self.secret = secrets.token_urlsafe(32)
        self.grants = {}
        self.userinfo_grants = {}
        self.userinfo_calls = 0
        self.finished = 0
        self.mode = None


class Endpoints(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code=HTTPStatus.OK, data=None, to=None):
        self.send_response(code)
        if to:
            self.send_header("Location", to)
        if data is not None:
            raw = json.dumps(data).encode("utf-8")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if data is not None:
            self.wfile.write(raw)

    def do_GET(self):
        s = self.server
        p = urlsplit(self.path)
        if p.path == "/.well-known/openid-configuration":
            self.reply(data={"issuer": s.origin, "authorization_endpoint": s.origin+"/authorize",
                "token_endpoint": s.origin+"/token", "jwks_uri": s.origin+"/jwks", "userinfo_endpoint": s.origin+"/userinfo",
                "response_types_supported": ["code"], "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"], "grant_types_supported": ["authorization_code"],
                "scopes_supported": ["openid", "email"], "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                "code_challenge_methods_supported": ["S256"]})
        elif p.path == "/jwks":
            self.reply(data={"keys": [s.key.as_dict(is_private=False)]})
        elif p.path == "/userinfo":
            auth = self.headers.get("Authorization", "")
            mode = s.userinfo_grants.pop(auth, None)
            if not mode:
                self.reply(401, data={"error": "invalid_token"})
            else:
                s.userinfo_calls += 1
                self.reply(data={"sub": SUB, "email": EMAIL, "email_verified": mode != "unverified-userinfo"})
        elif p.path == "/authorize":
            q = parse_qs(p.query)
            if (q.get("client_id") != [CLIENT] or q.get("redirect_uri") != [s.redirect]
                    or q.get("response_type") != ["code"] or q.get("scope") != ["openid email"]
                    or q.get("code_challenge_method") != ["S256"]
                    or any(len(q.get(field, [])) != 1 for field in ("state", "nonce", "code_challenge"))):
                self.reply(400)
                return
            state, nonce, challenge = [q[field][0] for field in ("state", "nonce", "code_challenge")]
            if s.mode == "cancel":
                query = {"error": "access_denied", "state": state}
            else:
                code = secrets.token_urlsafe(32)
                s.grants[code] = (challenge, nonce, s.mode)
                query = {"code": code, "state": state}
            self.reply(303, to=s.redirect + "?" + urlencode(query))
        else:
            self.reply(404)

    def do_POST(self):
        s = self.server
        auth = "Basic " + base64.b64encode(f"{CLIENT}:{s.secret}".encode()).decode()
        if self.path != "/token" or self.headers.get("Authorization") != auth:
            self.reply(401, data={"error": "invalid_client"})
            return
        q = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        code = q.get("code", [""])[0]
        grant = s.grants.pop(code, None)
        got = base64.urlsafe_b64encode(hashlib.sha256(q.get("code_verifier", [""])[0].encode()).digest()).decode().rstrip("=")
        if (grant is None or got != grant[0] or q.get("redirect_uri") != [s.redirect]
                or q.get("grant_type") != ["authorization_code"]):
            self.reply(400, data={"error": "invalid_grant"})
            return
        _, nonce, mode = grant
        s.finished += 1
        now = int(time.time())
        claims = {"iss": s.origin, "sub": SUB if mode != "wrong-subject" else "unmapped",
                  "aud": CLIENT, "exp": now+120, "iat": now, "nonce": nonce if mode != "bad-nonce" else "other",
                  "email": EMAIL, "email_verified": mode != "unverified", "role": "admin"}
        token = jwt.encode({"alg": "RS256", "kid": "test"}, claims, s.key).decode()
        access = secrets.token_urlsafe(32)
        s.userinfo_grants["Bearer " + access] = mode
        self.reply(data={"access_token": access, "token_type": "Bearer",
                         "expires_in": 120, "id_token": token})


def browser():
    s = requests.Session()
    s.trust_env = False
    return s


def get(s, url):
    return s.get(url, timeout=8, allow_redirects=False)


def guest(s, base):
    r = get(s, base + "/private")
    assert r.status_code == 303 and r.headers["Location"] == "/sign-in", r.status_code


def run(exe, provider):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    provider.redirect = base + "/__plain_oidc/callback"
    env = {**os.environ, "PORT": str(port), "PLAIN_WEB_EXIT_AFTER": "80",
           "PLAIN_OIDC_ISSUER": provider.origin, "PLAIN_OIDC_REDIRECT_URI": provider.redirect,
           "PLAIN_OIDC_CLIENT_ID": CLIENT, "PLAIN_OIDC_CLIENT_SECRET": provider.secret,
           "PLAIN_OIDC_SUBJECT": SUB, "PLAIN_OIDC_EMAIL": EMAIL, "PLAIN_OIDC_ROLE": "member"}
    with tempfile.TemporaryDirectory(prefix="plain-oidc-") as cwd:
        process = subprocess.Popen([exe], cwd=cwd, env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        try:
            assert f"http://localhost:{port}" in process.stderr.readline()
            # The same email is already a stock password admin. A verified
            # OIDC subject must use its explicit local member binding instead.
            with browser() as password_admin:
                signup = get(password_admin, base + "/sign-up")
                p = password_admin.post(base + "/tap/create-account", timeout=8, allow_redirects=False,
                    data={"f-newemail": EMAIL, "f-newpassword": secrets.token_urlsafe(24),
                          "_csrf": signup.headers["X-Plain-CSRF"], "_back": "/sign-up"})
                assert p.status_code == 303 and get(password_admin, base + "/admin").status_code == 200, p.status_code
            for mode in ("verified", "cancel", "unverified", "bad-nonce", "wrong-subject", "unverified-userinfo"):
                provider.mode = mode
                with browser() as s, browser() as other:
                    guest(s, base)
                    original = s.cookies.get("plain_id")
                    start = get(s, base + START)
                    assert start.status_code == 303, (mode, "start", start.status_code)
                    assert start.headers.get("Referrer-Policy") == "no-referrer"
                    redirect = get(other, start.headers["Location"])
                    assert redirect.status_code == 303, (mode, "provider", redirect.status_code)
                    cb = redirect.headers["Location"]
                    n = provider.finished
                    u = provider.userinfo_calls
                    assert get(other, cb).status_code == 403
                    assert provider.finished == n
                    answer = get(s, cb)
                    assert answer.headers.get("Referrer-Policy") == "no-referrer"
                    assert provider.finished == n + (mode != "cancel")
                    assert provider.userinfo_calls == u + (mode in ("verified", "unverified-userinfo"))
                    if mode == "verified":
                        assert answer.status_code == 303 and answer.headers["Location"] == "/", answer.status_code
                        assert s.cookies.get("plain_id") != original
                        protected = get(s, base + "/private")
                        assert EXPECTED in protected.text, (protected.status_code, protected.headers.get("Location"), protected.text[:140])
                        assert get(s, base + "/admin").status_code == 403
                        if os.getenv("PLAIN_TEST_OIDC_WS_DENIED") == "1":
                            token = protected.headers["X-Plain-CSRF"]
                            room = s.get(base + "/ws/updates", timeout=8, allow_redirects=False, headers={
                                "Origin": base, "Connection": "Upgrade", "Upgrade": "websocket",
                                "Sec-WebSocket-Version": "13",
                                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                                "Sec-WebSocket-Protocol": f"plain.live, plain.csrf.{token}",
                            })
                            assert room.status_code == 403 and room.json() == {"error": "Forbidden"}, room.status_code
                        before_signout = s.cookies.get("plain_id")
                        signed_in = get(s, base + "/sign-in")
                        out = s.post(base + "/tap/sign-out", timeout=8, allow_redirects=False,
                            data={"_csrf": signed_in.headers["X-Plain-CSRF"], "_back": "/sign-in"})
                        assert out.status_code == 303
                        assert s.cookies.get("plain_id") != before_signout
                        guest(s, base)
                        with browser() as reused:
                            reused.cookies.set("plain_id", before_signout)
                            guest(reused, base)
                        with browser() as old:
                            old.cookies.set("plain_id", original)
                            guest(old, base)
                            assert get(old, cb).status_code == 403
                    else:
                        assert answer.status_code == 403, answer.status_code
                        assert s.cookies.get("plain_id") == original
                        guest(s, base)
                        assert get(s, cb).status_code == 403
                    assert provider.finished == n + (mode != "cancel")
                    guest(other, base)
                    print(f"{Path(exe).name}: {mode} passed", flush=True)
        finally:
            process.terminate()
            assert process.wait(timeout=10) == 0
            logs = process.stderr.read()
            assert provider.secret not in logs


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: oidc_loopback.py NATIVE_PLAIN_APP [...]")
    with IdP() as provider:
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        try:
            for executable in sys.argv[1:]:
                run(os.path.abspath(executable), provider)
        finally:
            provider.shutdown()
            thread.join()
