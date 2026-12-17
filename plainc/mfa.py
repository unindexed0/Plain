"""Private 06.07 provider candidate. A trusted host owns login/session policy.

Account IDs, ceremonies and enrolment authorization are server-side inputs,
never identity or privilege claims from a client. Stock accounts do not yet
enable this provider. TOTP and WebAuthn cryptography come from maintained libs.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import urlsplit

import pyotp
from fido2.features import webauthn_json_mapping
webauthn_json_mapping.enabled = True
from fido2.server import Fido2Server
from fido2.webauthn import (AttestedCredentialData, AuthenticationResponse,
                            PublicKeyCredentialRpEntity, PublicKeyCredentialUserEntity,
                            RegistrationResponse, UserVerificationRequirement)


class Refused(ValueError):
    pass


class Factors:
    def __init__(self, path, origin, *, wall=time.time, monotonic=time.monotonic):
        url = urlsplit(origin)
        if (not url.hostname or url.username is not None or url.password is not None
                or url.path or url.query or url.fragment
                or (url.scheme != "https" and (url.scheme, url.hostname) != ("http", "localhost"))):
            raise ValueError("Expected one HTTPS origin or HTTP localhost for testing.")
        self.fido = Fido2Server(PublicKeyCredentialRpEntity(name="Plain",id=url.hostname),
                               verify_origin=lambda candidate: candidate == origin)
        path = Path(path)
        if path.parent.is_symlink() or path.parent.stat().st_uid!=os.getuid() or path.parent.stat().st_mode & 0o077:
            raise ValueError("Use an owner-only factor store directory.")
        fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,0o600)
        try:
            info=os.fstat(fd)
            import stat
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid!=os.getuid() or info.st_nlink!=1:
                raise ValueError("Use an owner-only regular factor store.")
        finally:
            os.close(fd)
        self.db=sqlite3.connect(path,check_same_thread=False,isolation_level=None)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS totp(account BLOB PRIMARY KEY, secret TEXT NOT NULL, step INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS keys(id BLOB PRIMARY KEY, account BLOB NOT NULL,
                                       credential BLOB NOT NULL, counter INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS revision(account BLOB PRIMARY KEY, version INTEGER NOT NULL);
        """)
        self.wall=wall
        self.monotonic=monotonic
        self.lock=threading.RLock()
        self.ceremonies={}
        self.attempts={}

    def close(self):
        with self.lock:
            self.ceremonies.clear()
            self.attempts.clear()
            self.db.close()

    @contextmanager
    def write(self):
        with self.lock:
            nested=self.db.in_transaction
            if nested:
                self.db.execute("SAVEPOINT factor_operation")
            else:
                self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("RELEASE factor_operation" if nested else "COMMIT")
            except BaseException:
                if nested:
                    self.db.execute("ROLLBACK TO factor_operation")
                    self.db.execute("RELEASE factor_operation")
                elif self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    def state(self, account):
        with self.lock:
            count=self.db.execute("SELECT (SELECT count(*) FROM totp WHERE account=?) + "
                                  "(SELECT count(*) FROM keys WHERE account=?)",(account,account)).fetchone()[0]
            version=self.db.execute("SELECT version FROM revision WHERE account=?",(account,)).fetchone()
            return count,version[0] if version else 0

    def _bump(self,account):
        self.db.execute("INSERT INTO revision VALUES(?,1) ON CONFLICT(account) "
                        "DO UPDATE SET version=version+1",(account,))

    def _keep(self, account, session, purpose, payload):
        now=self.monotonic()
        expiry={key:v for key,v in self.ceremonies.items() if v[0]>now}
        key=(account,session,purpose)
        if key not in expiry and len(expiry)>=1024:
            raise Refused("Authentication is temporarily unavailable.")
        expiry[key]=(now+120,payload)
        self.ceremonies=expiry

    def _take(self, account, session, purpose):
        saved=self.ceremonies.pop((account,session,purpose),None)
        if saved is None or saved[0]<=self.monotonic():
            raise Refused("This verification has expired.")
        return saved[1]

    def _attempt(self,account):
        now=self.monotonic()
        self.attempts={k:v for k,v in self.attempts.items() if v[0]>now}
        if account not in self.attempts and len(self.attempts)>=1024:
            raise Refused("Authentication is temporarily unavailable.")
        until,n=self.attempts.get(account,(now+300,0))
        if n>=5:
            raise Refused("Authentication is temporarily unavailable.")
        self.attempts[account]=(until,n+1)

    def _credentials(self,account):
        return [AttestedCredentialData(x[0]) for x in self.db.execute(
            "SELECT credential FROM keys WHERE account=?",(account,))]

    def start_totp(self, account, session):
        with self.lock:
            if self.db.execute("SELECT 1 FROM totp WHERE account=?",(account,)).fetchone():
                raise Refused("TOTP is already enrolled.")
            secret=pyotp.random_base32()
            self._keep(account,session,"totp-enroll",secret)
            return secret

    def _step(self, secret, code):
        if type(code) is not str or not re.fullmatch(r"[0-9]{6}",code):
            raise Refused("The verification did not match.")
        now=int(self.wall())//30
        totp=pyotp.TOTP(secret)
        accepted=[step for step in (now-1,now,now+1) if step>=0 and totp.verify(code,for_time=step*30)]
        if not accepted:
            raise Refused("The verification did not match.")
        return max(accepted)

    def finish_totp(self, account, session, code):
        with self.write():
            secret=self._take(account,session,"totp-enroll")
            step=self._step(secret,code)
            try:
                self.db.execute("INSERT INTO totp VALUES(?,?,?)",(account,secret,step))
            except sqlite3.IntegrityError:
                raise Refused("TOTP is already enrolled.") from None
            self._bump(account)

    def verify_totp(self, account, code):
        with self.write():
            self._attempt(account)
            row=self.db.execute("SELECT secret,step FROM totp WHERE account=?",(account,)).fetchone()
            if not row:
                raise Refused("The verification did not match.")
            step=self._step(row[0],code)
            if step<=row[1]:
                raise Refused("The verification did not match.")
            self.db.execute("UPDATE totp SET step=? WHERE account=?",(step,account))
            self.attempts.pop(account,None)

    def start_key(self, account, session, display):
        with self.lock:
            credentials=self._credentials(account)
            if len(credentials)>=10:
                raise Refused("Too many keys are enrolled.")
            user=PublicKeyCredentialUserEntity(id=account,name=display,display_name=display)
            options,state=self.fido.register_begin(user,credentials,user_verification=UserVerificationRequirement.REQUIRED)
            self._keep(account,session,"key-enroll",state)
            return dict(options)

    def finish_key(self, account, session, reply):
        with self.write():
            state=self._take(account,session,"key-enroll")
            if len(self._credentials(account))>=10:
                raise Refused("Too many keys are enrolled.")
            try:
                data=self.fido.register_complete(state,RegistrationResponse.from_dict(reply))
                credential=data.credential_data
                if credential is None:
                    raise ValueError("missing credential")
                self.db.execute("INSERT INTO keys VALUES(?,?,?,?)",
                                (credential.credential_id,account,bytes(credential),data.counter))
            except (KeyError,TypeError,ValueError,sqlite3.IntegrityError):
                raise Refused("The verification did not match.") from None
            self._bump(account)

    def challenge_key(self, account, session):
        with self.lock:
            credentials=self._credentials(account)
            if not credentials:
                raise Refused("The verification did not match.")
            options,state=self.fido.authenticate_begin(credentials,user_verification=UserVerificationRequirement.REQUIRED)
            self._keep(account,session,"key-login",state)
            return dict(options)

    def verify_key(self, account, session, reply):
        with self.write():
            self._attempt(account)
            state=self._take(account,session,"key-login")
            try:
                response=AuthenticationResponse.from_dict(reply)
                credential=self.fido.authenticate_complete(state,self._credentials(account),response)
                handle=response.response.user_handle
                if handle is not None and handle != account:
                    raise ValueError("wrong user handle")
                old,=self.db.execute("SELECT counter FROM keys WHERE id=? AND account=?",
                                     (credential.credential_id,account)).fetchone()
                new=response.response.authenticator_data.counter
                if (old or new) and new<=old:
                    raise ValueError("counter did not increase")
                self.db.execute("UPDATE keys SET counter=? WHERE id=? AND account=?",
                                (max(old,new),credential.credential_id,account))
            except (KeyError,TypeError,ValueError):
                raise Refused("The verification did not match.") from None
            self.attempts.pop(account,None)

    def revoke_key(self, account, credential):
        with self.write():
            if self.state(account)[0]<2:
                raise Refused("Enroll a backup factor before revoking the last one.")
            result=self.db.execute("DELETE FROM keys WHERE id=? AND account=?",(credential,account))
            if result.rowcount!=1:
                raise Refused("No matching key.")
            self._bump(account)
