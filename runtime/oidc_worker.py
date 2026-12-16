"""Internal native OIDC transport. The app retains state and owns the local session."""
import os
import re
import sys
from urllib.parse import urlsplit

test_packages = os.environ.get("PLAIN_OIDC_TEST_PACKAGES")
if test_packages:
    # A private extraction is used only by the loopback acceptance test.
    configured = [urlsplit(os.environ.get("PLAIN_OIDC_" + k, "")) for k in ("ISSUER", "REDIRECT_URI")]
    if not os.path.isabs(test_packages) or any(p.scheme != "http" or p.hostname != "127.0.0.1" or not p.port for p in configured):
        sys.exit(1)
    sys.path.insert(0, test_packages)

from authlib.integrations.requests_client import OAuth2Session
from authlib.jose import JsonWebToken
from authlib.oidc.core import CodeIDToken
import requests


CALLBACK = "/__plain_oidc/callback"


def setting(name):
    value = os.environ["PLAIN_OIDC_" + name]
    if not value or len(value) > 2048 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError("invalid setting")
    return value


def origin(url):
    if not url or any(ord(c) < 33 or ord(c) > 126 for c in url) or "\\" in url:
        raise ValueError("invalid URL")
    p = urlsplit(url)
    if p.username is not None or p.password is not None or p.fragment or not p.hostname:
        raise ValueError("invalid URL")
    if p.scheme != "https" and (p.scheme != "http" or p.hostname != "127.0.0.1" or p.port is None):
        raise ValueError("HTTPS required (except explicit loopback test ports)")
    return p.scheme, p.hostname, p.port or 443


def body(resp):
    with resp:
        if resp.status_code != 200:
            raise ValueError("provider returned non-200")
        content = bytearray()
        for chunk in resp.iter_content(8192):
            if len(content) + len(chunk) > 131072:
                raise ValueError("provider reply is too large")
            content.extend(chunk)
    import json
    value = json.loads(content)
    if not isinstance(value, dict):
        raise ValueError("provider returned a non-object")
    return value


class Provider(OAuth2Session):
    def request(self, method, url, **kwargs):
        kwargs.update(timeout=(2, 2), allow_redirects=False, stream=True)
        # Authlib expects a requests response for the token exchange. Preload
        # only a bounded body, without treating redirects as success.
        response = super().request(method, url, **kwargs)
        if method == "POST":
            obj = body(response)
            import json
            response._content = json.dumps(obj, separators=(",", ":")).encode()
            response._content_consumed = True
        return response


def run():
    issuer, callback = setting("ISSUER"), setting("REDIRECT_URI")
    client, secret = setting("CLIENT_ID"), setting("CLIENT_SECRET")
    subject, email = setting("SUBJECT"), setting("EMAIL")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", email):
        raise ValueError("invalid local email")
    base, cb = origin(issuer), origin(callback)
    if urlsplit(issuer).query or urlsplit(callback).query or urlsplit(callback).path != CALLBACK:
        raise ValueError("invalid endpoint")
    # Never honor an ambient override for a non-test network destination.
    os.environ.pop("AUTHLIB_INSECURE_TRANSPORT", None)
    if base[0] == "http" or cb[0] == "http":
        if base[:2] != ("http", "127.0.0.1") or cb[:2] != base[:2]:
            raise ValueError("mixed test and production transport")
        os.environ["AUTHLIB_INSECURE_TRANSPORT"] = "1"
    args = sys.stdin.buffer.read(4097).decode("ascii").split("\n")
    if len(args) != 6 or args[-1] or not all(re.fullmatch(r"[A-Za-z0-9_-]{64}", a) for a in args[1:4]):
        raise ValueError("invalid bridge request")
    action, state, nonce, verifier, code, _ = args
    with Provider(client, secret, scope="openid email", redirect_uri=callback,
                  code_challenge_method="S256", token_endpoint_auth_method="client_secret_basic") as session:
        session.trust_env = False
        meta = body(requests.Session.request(session, "GET", issuer.rstrip("/") +
                    "/.well-known/openid-configuration", timeout=(2, 2), allow_redirects=False, stream=True))
        if meta["issuer"] != issuer:
            raise ValueError("issuer mismatch")
        auth, token, jwks, userinfo = (meta[k] for k in ("authorization_endpoint", "token_endpoint", "jwks_uri", "userinfo_endpoint"))
        if any(origin(url) != base or urlsplit(url).query for url in (auth, token, jwks, userinfo)):
            raise ValueError("provider endpoints must stay on the issuer origin")
        if "S256" not in meta["code_challenge_methods_supported"] or "RS256" not in meta["id_token_signing_alg_values_supported"]:
            raise ValueError("required protections not advertised")
        if action == "start" and not code:
            url, _ = session.create_authorization_url(auth, state=state, nonce=nonce, code_verifier=verifier)
            return url
        if action != "finish" or not re.fullmatch(r"[!-~]{1,2048}", code):
            raise ValueError("invalid authorization code")
        grant = session.fetch_token(token, code=code, code_verifier=verifier)
        keys = body(requests.Session.request(session, "GET", jwks, timeout=(2, 2), allow_redirects=False, stream=True))
        claims = JsonWebToken(["RS256"]).decode(
            grant["id_token"], keys, claims_cls=CodeIDToken,
            claims_options={"iss": {"essential": True, "value": issuer},
                            "sub": {"essential": True, "value": subject},
                            "email": {"essential": True, "value": email}},
            claims_params={"nonce": nonce, "client_id": client, "access_token": grant["access_token"]})
        claims.validate(leeway=15)
        if claims["email_verified"] is not True or client not in (
                [claims["aud"]] if isinstance(claims["aud"], str) else claims["aud"]):
            raise ValueError("authorization denied")
        # The OAuth access token is limited to this delegated UserInfo lookup.
        # Do not send it to discovery/JWKS or follow a provider redirect.
        user = body(session.get(userinfo))
        if user.get("sub") != subject or user.get("email") != email or user.get("email_verified") is not True:
            raise ValueError("UserInfo did not confirm the bound identity")
        return email


try:
    reply = run()
    if not reply.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in reply) or len(reply) > 4095:
        raise ValueError("invalid bridge result")
    sys.stdout.write(reply + "\n")
except Exception:
    # Never emit a token, provider response, trace, or credential into the app log.
    sys.exit(1)
