"""Real browser passkeys against the native generated app and the fixed worker."""
from pathlib import Path
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile

from fido2.utils import websafe_decode
from playwright.sync_api import sync_playwright
from pyotp import TOTP


for binary in sys.argv[2:]:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        database = folder / "accounts.db"
        provider = Path(os.environ["PLAIN_MFA_PROVIDER"]).resolve()
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        origin = f"http://localhost:{port}"
        env = dict(os.environ, PORT=str(port), PLAIN_WEB_EXIT_AFTER="99", PLAIN_WEB_THREADS="2",
                   PLAIN_MFA_DATABASE=str(database), PLAIN_MFA_ORIGIN=origin,
                   PLAIN_MFA_SIGNUP_ROLE="member", PLAIN_MFA_PROVIDER=str(provider))

        with subprocess.Popen([binary], stderr=subprocess.PIPE, text=True, env=env) as server, sync_playwright() as pw:
            try:
                assert "The site is running at" in server.stderr.readline()
                browser = pw.chromium.launch(executable_path=os.environ["PLAIN_TEST_CHROMIUM"],
                                             args=["--no-sandbox", "--disable-dev-shm-usage",
                                                   "--disable-background-networking",
                                                   "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost"])
                context = browser.new_context()
                page = context.new_page()
                cdp = context.new_cdp_session(page)
                cdp.send("WebAuthn.enable")
                cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
                    "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
                    "hasUserVerification": True, "isUserVerified": True,
                    "automaticPresenceSimulation": True}})

                def password():
                    page.goto(origin + "/sign-in")
                    page.evaluate("""async () => {
                        const csrf = document.querySelector('input[name=_csrf]').value;
                        const data = new URLSearchParams({login:'member@example.test',
                            password:'test password', _csrf:csrf});
                        const r = await fetch('/tap/sign-in',{method:'POST',body:data});
                        if (r.status !== 200) throw Error(r.status);
                    }""")
                    page.goto(origin + "/account-factor")

                def action(op, value=""):
                    return page.evaluate("""async ([operation,value]) => {
                        const input = document.querySelector('input[name=_csrf]');
                        const body = new URLSearchParams({operation,value,_csrf:input.value});
                        const r=await fetch('/account-factor/action',{method:'POST',body});
                        if(!r.ok) return [r.status,null];
                        const reply=await r.json();
                        if(reply.csrf) input.value=reply.csrf;
                        return [r.status,reply];
                    }""", [op, value])

                def protected(wanted):
                    assert context.request.get(origin + "/member", max_redirects=0).status == wanted

                page.goto(origin + "/sign-up")
                page.evaluate("""async () => {
                    const csrf = document.querySelector('input[name=_csrf]').value;
                    const data = new URLSearchParams({newemail:'member@example.test',
                        newpassword:'test password', _csrf:csrf});
                    const r = await fetch('/tap/create-account',{method:'POST',body:data});
                    if (r.status !== 200) throw Error(r.status);
                }""")
                protected(200)
                page.goto(origin + "/account-factor")
                assert action("begin-first")[0] == 200
                status, started = action("start-totp")
                assert status == 200
                status, finished = action("finish-totp", TOTP(started[1]).now())
                assert status == 200 and len(finished["recovery"]) == 64
                protected(200)
                status, options = action("start-key")
                assert status == 200
                registered = page.evaluate("""async options => (await navigator.credentials.create({
                    publicKey:PublicKeyCredential.parseCreationOptionsFromJSON(options.publicKey)
                })).toJSON()""", options[1])
                assert action("finish-key", json.dumps(registered))[0] == 200
                protected(200)
                password()
                protected(303)
                status, options = action("challenge-key")
                assert status == 200
                def assertion(options):
                    return page.evaluate("""async options => (await navigator.credentials.get({
                        publicKey:PublicKeyCredential.parseRequestOptionsFromJSON(options.publicKey)
                    })).toJSON()""", options[1])
                assert action("verify-key", json.dumps(assertion(options)))[0] == 200
                protected(200)
                status, keys = action("list-keys")
                assert status == 200 and keys[1] == [websafe_decode(registered["rawId"]).hex()]
                page.get_by_role("button", name="Manage passkeys").click()
                page.get_by_role("button", name="Revoke passkey 1").click()
                page.get_by_text("Done.", exact=True).wait_for()
                password()
                assert action("challenge-key")[0] == 403
                protected(303)
                status, recovered = action("recover", finished["recovery"])
                assert status == 200 and len(recovered["recovery"]) == 64
                protected(303)
                status, started = action("start-totp")
                assert status == 200
                assert action("finish-totp", TOTP(started[1]).now())[0] == 200
                protected(200)
                browser.close()
            finally:
                server.terminate()
                assert server.wait(timeout=8) == 0
        with sqlite3.connect(database) as state:
            stored = state.execute("SELECT identity,login,role FROM plain_mfa_account").fetchall()
            assert len(stored) == 1
            identity, login, role = stored[0]
            assert len(identity) == 32 and login == "member@example.test" and role == "member"
            assert state.execute("SELECT mode FROM mfa_identity WHERE account=?", (identity,)).fetchone() == ("active",)
        print("native browser: signup, assigned role, TOTP, passkey register/assert/revoke, recovery and re-enrollment passed")
