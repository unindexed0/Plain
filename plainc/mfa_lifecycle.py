"""Private one-process lifecycle seam, not wired to Plain's public URLs.

Only a trusted account host can call after_password() with the immutable ID
obtained by its own successful password verification. Do not put a request's
account, email, phase or revision in that parameter, or expose this module as an
RPC for a public client. Only opaque, visitor-bound grants cross that seam.
"""
from dataclasses import dataclass
import hashlib
import hmac
import re
import secrets

from .mfa import Factors, Refused

_GRANT_LIMIT=1024
_LIFETIME=300
_RECOVERY=re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class _Grant:
    account: bytes
    browser: str
    phase: str
    version: int
    until: float


class AccountFactors(Factors):
    def __init__(self,path,origin,**clock):
        super().__init__(path,origin,**clock)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS mfa_identity(
            account BLOB PRIMARY KEY, mode TEXT NOT NULL, recovery BLOB,
            CHECK(length(account)=32), CHECK(mode IN ('initial','active','recovery','retired'))
          );
        """)
        self.grants={}

    def close(self):
        with self.lock:
            self.grants.clear()
            super().close()

    @staticmethod
    def _digest(secret):
        return hashlib.sha256(b"Plain MFA offline recovery v1\0"+secret.encode("ascii")).digest()

    def create(self):
        """Call at account creation under the host's account lock. Never on login."""
        account=secrets.token_bytes(32)
        with self.write():
            self.db.execute("INSERT INTO mfa_identity VALUES(?,'initial',NULL)",(account,))
        return account

    def _identify(self,account):
        if type(account) is not bytes or len(account)!=32:
            raise Refused("Unknown account identity.")
        row=self.db.execute("SELECT mode,recovery FROM mfa_identity WHERE account=?",(account,)).fetchone()
        if row is None or row[0]=="retired":
            raise Refused("Unknown account identity.")
        return row

    def _grant(self,account,browser,phase,until=None):
        if type(browser) is not str or not browser or len(browser)>256:
            raise Refused("Invalid visitor binding.")
        now=self.monotonic()
        self.grants={key:value for key,value in self.grants.items() if value.until>now}
        if len(self.grants)>=_GRANT_LIMIT:
            raise Refused("Authentication is temporarily unavailable.")
        token=secrets.token_hex(32)
        until=now+_LIFETIME if until is None else min(until,now+_LIFETIME)
        self.grants[token]=_Grant(account,browser,phase,self.state(account)[1],until)
        return token

    def _lookup(self,token,browser,*phases):
        grant=self.grants.get(token) if type(token) is str else None
        if (grant is None or grant.browser!=browser or grant.phase not in phases
                or self.monotonic()>=grant.until or self.state(grant.account)[1]!=grant.version):
            raise Refused("Invalid or expired authorization.")
        self._identify(grant.account)
        return grant

    def _rotate(self,token,browser,account,phase):
        old=self.grants.pop(token)
        self.ceremonies={key:value for key,value in self.ceremonies.items() if key[1]!=token}
        return self._grant(account,browser,phase,old.until if old.phase==phase=="full" else None)

    def after_password(self,account,browser):
        """Trusted host call, only after real password verification."""
        with self.lock:
            mode,_=self._identify(account)
            phase="enroll" if mode=="initial" else "pending"
            return self._grant(account,browser,phase)

    def full(self,token,browser):
        with self.lock:
            grant=self._lookup(token,browser,"full")
            if self._identify(grant.account)[0]!="active" or self.state(grant.account)[0]<1:
                raise Refused("Second factor required.")
            return grant.account

    def logout(self,token,browser):
        with self.lock:
            grant=self.grants.get(token) if type(token) is str else None
            if grant and grant.browser==browser:
                del self.grants[token]
                self.ceremonies={key:value for key,value in self.ceremonies.items() if key[1]!=token}

    def start_enrollment(self,token,browser,purpose,display="Plain member"):
        with self.lock:
            grant=self._lookup(token,browser,"enroll","recover","full")
            if purpose=="totp":
                return super().start_totp(grant.account,token)
            if purpose=="key":
                return super().start_key(grant.account,token,display)
            raise Refused("Unsupported enrollment.")

    def finish_enrollment(self,token,browser,purpose,payload):
        with self.lock:
            grant=self._lookup(token,browser,"enroll","recover","full")
            secret=None
            with self.write():
                if purpose=="totp":
                    super().finish_totp(grant.account,token,payload)
                elif purpose=="key":
                    super().finish_key(grant.account,token,payload)
                else:
                    raise Refused("Unsupported enrollment.")
                mode,_=self._identify(grant.account)
                if mode in ("initial","recovery"):
                    secret=secrets.token_hex(32)
                    self.db.execute("UPDATE mfa_identity SET mode='active',recovery=? WHERE account=?",
                                    (self._digest(secret),grant.account))
            return self._rotate(token,browser,grant.account,"full"),secret

    def key_challenge(self,token,browser):
        with self.lock:
            grant=self._lookup(token,browser,"pending")
            if self._identify(grant.account)[0]!="active":
                raise Refused("Recovery is required.")
            return super().challenge_key(grant.account,token)

    def complete(self,token,browser,purpose,payload):
        with self.lock:
            grant=self._lookup(token,browser,"pending")
            if self._identify(grant.account)[0]!="active":
                raise Refused("Recovery is required.")
            if purpose=="totp":
                super().verify_totp(grant.account,payload)
            elif purpose=="key":
                super().verify_key(grant.account,token,payload)
            else:
                raise Refused("Unsupported verification.")
            return self._rotate(token,browser,grant.account,"full")

    def recover(self,token,browser,secret):
        with self.lock:
            grant=self._lookup(token,browser,"pending")
            # Issue a new offline code before returning. Losing that response
            # and all factors requires operator recovery; never fall open.
            replacement=secrets.token_hex(32)
            with self.write():
                self._attempt(grant.account)
                mode,digest=self._identify(grant.account)
                if (mode not in ("active","recovery") or type(secret) is not str or
                        not _RECOVERY.fullmatch(secret) or digest is None or
                        not hmac.compare_digest(digest,self._digest(secret))):
                    raise Refused("The recovery proof did not match.")
                self.db.execute("DELETE FROM totp WHERE account=?",(grant.account,))
                self.db.execute("DELETE FROM keys WHERE account=?",(grant.account,))
                self.db.execute("UPDATE mfa_identity SET mode='recovery',recovery=? WHERE account=?",
                                (self._digest(replacement),grant.account))
                self._bump(grant.account)
            self.attempts.pop(grant.account,None)
            return self._rotate(token,browser,grant.account,"recover"),replacement

    def revoke(self,token,browser,key):
        with self.lock:
            account=self.full(token,browser)
            super().revoke_key(account,key)
            return self._rotate(token,browser,account,"full")

    def retire(self,account):
        """Trusted host call under the account lifecycle lock."""
        with self.write():
            self._identify(account)
            self.db.execute("DELETE FROM totp WHERE account=?",(account,))
            self.db.execute("DELETE FROM keys WHERE account=?",(account,))
            self.db.execute("UPDATE mfa_identity SET mode='retired',recovery=NULL WHERE account=?",(account,))
            self._bump(account)
