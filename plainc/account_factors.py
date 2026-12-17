"""Trusted account operations on the same SQLite connection as factor lifecycle."""
from .mfa_lifecycle import AccountFactors as Lifecycle, Refused


class AccountFactors(Lifecycle):
    def __init__(self, path, origin, verify_password, **clock):
        super().__init__(path, origin, **clock)
        self.verify_password = verify_password
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS plain_mfa_account (
                identity BLOB NOT NULL PRIMARY KEY CHECK(length(identity)=32),
                login TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL
            )
        """)

    def create_account(self, login, password_hash, role):
        """The native account template supplies canonical login and a password hash."""
        with self.write():
            identity = self.create()
            self.db.execute("INSERT INTO plain_mfa_account VALUES(?,?,?,?)",
                            (identity, login, password_hash, role))
        return identity

    def retire_account(self, identity):
        with self.write():
            if self.db.execute("DELETE FROM plain_mfa_account WHERE identity=?",
                               (identity,)).rowcount != 1:
                raise Refused("Unknown account identity.")
            self.retire(identity)

    def _account(self, identity):
        row = self.db.execute(
            "SELECT login,role FROM plain_mfa_account WHERE identity=?",
            (identity,)).fetchone()
        if row is None:
            raise Refused("Unknown account identity.")
        return row

    def password_sign_in(self, login, password, browser):
        """Return authority only after checking the live identity and factor policy."""
        with self.lock:
            row = self.db.execute(
                "SELECT identity,password_hash FROM plain_mfa_account WHERE login=?",
                (login,)).fetchone()
            if not self.verify_password(password, row[1] if row else None) or row is None:
                raise Refused("Sign-in was not completed.")
            identity = row[0]
            mode, _ = self._identify(identity)
            if mode == "initial" and self.state(identity)[0] == 0:
                return self._grant(identity, browser, "password")
            return self.after_password(identity, browser)

    def begin_first_factor(self, token, browser):
        with self.lock:
            grant = self._lookup(token, browser, "password")
            self._account(grant.account)
            if self._identify(grant.account)[0] != "initial" or self.state(grant.account)[0]:
                raise Refused("Second factor required.")
            return self._rotate(token, browser, grant.account, "enroll")

    def current_account(self, token, browser):
        with self.lock:
            grant = self._lookup(token, browser, "password", "full")
            if grant.phase == "full":
                return self._account(self.full(token, browser))
            if self._identify(grant.account)[0] != "initial" or self.state(grant.account)[0]:
                raise Refused("Second factor required.")
            return self._account(grant.account)
