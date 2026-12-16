# OpenID Connect sign-in preview

An app with `the app has accounts` can opt into server-side OpenID Connect
sign-in on native Linux (glibc 2.34+, system Python 3.11+, Requests, and
Authlib; tested with Debian's Authlib 1.6.0 security-updated package).
No Plain sentence, password route, or ordinary 2026 build changes. Compile
the example with either compiler:

```sh
PLAIN_EXPERIMENTAL_OIDC=1 plain build examples/web/oidc-account.eng -o oidc-app
# or use: PLAIN_EXPERIMENTAL_OIDC=1 python3 engc.py build examples/web/oidc-account.eng -o oidc-app
```

Register the exact callback path `/__plain_oidc/callback`. Configure these
runtime settings in your deployment environment, not in source or command
line arguments:

| Setting | Purpose |
| --- | --- |
| `PLAIN_OIDC_ISSUER` | Exact discovery issuer identifier. |
| `PLAIN_OIDC_REDIRECT_URI` | Absolute registered callback URI, never inferred from a request header. |
| `PLAIN_OIDC_CLIENT_ID`, `PLAIN_OIDC_CLIENT_SECRET` | Confidential client supporting HTTP Basic authentication at the token endpoint. Use a deployment secret for the secret. |
| `PLAIN_OIDC_SUBJECT`, `PLAIN_OIDC_EMAIL` | Exact preapproved provider subject identifier and verified email. |
| `PLAIN_OIDC_ROLE` | Explicit role in your app for that identity. For the example use `member`, not `admin`. |

Run the binary with the settings above, then open `/__plain_oidc/start` in the
same browser as the app. A successful flow returns to the app home page.
In the example, `/private` then shows the verified email and `/admin` still
denies access. Cancellation and unverified claims return HTTP 403 without
creating an authenticated session. A provider/token endpoint error never
falls back to password authentication. The ordinary sign-out action ends
an OIDC session as well.

The preview requires HTTPS in production, including HTTPS at the Plain
server. The built-in loopback fixture may use exact `127.0.0.1` HTTP ports
with Plain's loopback-only test server. Discovery, authorize, token, JWKS,
and UserInfo are confined to the configured issuer origin. This version
supports authorization code + S256 PKCE, RS256 ID tokens, and an OAuth access
token used only for the delegated UserInfo lookup. It checks ID-token and
UserInfo identity before applying the configured local role. It does not
follow token or metadata redirects, provision or join a password account,
accept roles from the provider, expose provider tokens to Plain code, or
persist them.

This intentionally narrow native preview supports one configured identity
per app process, in-memory one-hour sessions and no `remember everything`.
It is not a multi-provider account-linking or refresh-token API. Native
`ir` and `build` accept the preview, without cross-compilation or
`--incremental`; the Python interpreter and other commands do not. The
helper starts an isolated Python process for each authorization step and
has a bounded input, output, and wait time. Treat the preview and its
runtime settings as server-side deployment configuration.

The project fixture is a localhost OpenID provider with discovery, a signed
ID token and published public keys, a one-use code and PKCE verification,
and a protected UserInfo endpoint. With Authlib installed for system Python:

```sh
/usr/bin/python3 tests/oidc_loopback.py ./oidc-app
```

It checks a protected page and local session rotation, a distinct visitor,
stock password-admin coexistence, role denial, sign-out, cancellation,
unverified claims (including UserInfo), wrong credential identity and nonce,
and callback replay.

The preview cannot be combined with email-owned records: a provider subject
and a local account are not interchangeable owners.
