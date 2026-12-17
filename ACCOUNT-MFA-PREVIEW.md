# Native account factors preview

This opt-in preview requires Linux with glibc 2.34 or later, the ordinary native
compiler toolchain, and a trusted Python installation with the dependencies in
`tools/account-provider-requirements.txt`. The stock account template and
default build behavior do not change. The account authority uses a new
owner-only SQLite database; do not point this preview at a stock account
database. SQLite account management is separate from application memory.

Install the worker in a new operator-owned directory under a private directory.
Pass `--dependency-dir` only for a separate trusted system package directory.
The installer reports the absolute interpreter and worker paths:

```sh
umask 077
mkdir account-state
python tools/install-account-provider.py account-state/provider
PLAIN_PRIVATE_MFA_REFRESH=1 python engc.py build examples/web/account-mfa.eng -o account-site
```

Use the same build environment with `plain build` for the Rust compiler. Run the
binary with the reported `PLAIN_MFA_PYTHON` and `PLAIN_MFA_PROVIDER`,
`PLAIN_MFA_DATABASE` set to an absolute path in the private state directory, and
`PLAIN_MFA_ORIGIN` set to its exact HTTPS origin. For local verification only,
use `PLAIN_WEB_EXIT_AFTER=100`, `PORT=8080`, and
`PLAIN_MFA_ORIGIN=http://localhost:8080`. Use the native TLS listener for
non-loopback access. Never write passwords or recovery codes into environment
variables, command arguments, or server logs.

Set `PLAIN_MFA_SIGNUP_ROLE` to a deliberately low-privilege role declared by the
app, such as `member` in the example. If unset, self-service signup is denied.
New accounts never receive a privileged first-account role automatically in
this preview. Existing roles are read from the SQLite authority and checked by
generated account guards.

Visit `/sign-up` to create an account and `/account-factor` to manage factors.
Use a verification app or a compatible passkey. Save the recovery code offline.
Recovery requires a correct password and the current one-use code; recovery
allows only enrollment until a new factor is registered. Keep a backup factor
before removing a passkey. If all authenticators and the recovery code are lost,
there is no password-only recovery.

This is a single-server preview. It is not a stock-account migration, and does
not combine with OIDC, shared PostgreSQL memory, uploads, live events, or
WebSocket rooms. Protect the state directory and its backups: the verification
app seed is stored in the authority database.
