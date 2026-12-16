"""Local registry operator CLI. This is not a public authentication service."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import time
from urllib.parse import urlsplit


SCHEMA = """
CREATE TABLE publisher(id TEXT PRIMARY KEY, proof TEXT NOT NULL, token TEXT UNIQUE NOT NULL,
                       admin INTEGER NOT NULL CHECK(admin IN (0,1)));
CREATE TABLE package(name TEXT PRIMARY KEY, owner TEXT REFERENCES publisher(id),
                     description TEXT NOT NULL DEFAULT '');
CREATE TABLE collaborator(package TEXT NOT NULL REFERENCES package(name),
                          publisher TEXT NOT NULL REFERENCES publisher(id), PRIMARY KEY(package,publisher));
CREATE TABLE invitation(digest TEXT PRIMARY KEY, package TEXT NOT NULL REFERENCES package(name),
                        publisher TEXT NOT NULL REFERENCES publisher(id), expires INTEGER NOT NULL,
                        state TEXT NOT NULL CHECK(state IN ('pending','accepted','revoked')));
CREATE UNIQUE INDEX one_pending ON invitation(package,publisher) WHERE state='pending';
CREATE TABLE release(package TEXT NOT NULL REFERENCES package(name), version TEXT NOT NULL,
                     publisher TEXT REFERENCES publisher(id), sha256 TEXT NOT NULL, url TEXT, body BLOB,
                     PRIMARY KEY(package,version), CHECK((url IS NULL) != (body IS NULL)));
CREATE TABLE audit(seq INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL,
                   action TEXT NOT NULL, package TEXT, subject TEXT, verdict TEXT NOT NULL);
"""
PRIVATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS private_package(package TEXT PRIMARY KEY REFERENCES package(name),
                                          organization TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS organization_reader(organization TEXT NOT NULL, member TEXT NOT NULL,
                  digest TEXT UNIQUE NOT NULL, PRIMARY KEY(organization,member));
"""
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}\Z")
VERSION = re.compile(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){0,7}\Z")


class Refused(ValueError):
    pass


def name_ok(value):
    if not value or not NAME.fullmatch(value):
        raise Refused("Invalid publisher or package name.")
    return value


def version_ok(value):
    if len(value) > 64 or not VERSION.fullmatch(value):
        raise Refused("Use a canonical dotted numeric version.")
    return value


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode("utf-8")).hexdigest()


def secret():
    return secrets.token_urlsafe(32)


def open_existing(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def bootstrap(path, operator, proof):
    # No overwrite and no permissive mode even on a permissive umask.
    name_ok(operator)
    if not proof.strip():
        raise Refused("Publisher verification evidence is required.")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with sqlite3.connect(path) as db:
            db.executescript(SCHEMA + PRIVATE_SCHEMA)
            token = secret()
            db.execute("INSERT INTO publisher VALUES (?,?,?,1)", (operator, proof, digest(token)))
            audit(db, operator, "bootstrap", None, operator, "allowed")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return token


def audit(db, actor, action, package, subject, verdict):
    db.execute("INSERT INTO audit(at,actor,action,package,subject,verdict) VALUES(?,?,?,?,?,?)",
               (int(time.time()), actor, action, package, subject, verdict))


def authenticate(db, token):
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise Refused("Invalid publisher credential.")
    row = db.execute("SELECT id, admin FROM publisher WHERE token=?", (digest(token),)).fetchone()
    if not row:
        raise Refused("Invalid publisher credential.")
    return row


def admin_only(admin):
    if not admin:
        raise Refused("Only the local registry operator may do that.")


def package_owner(db, package):
    row = db.execute("SELECT owner FROM package WHERE name=?", (name_ok(package),)).fetchone()
    if not row or row[0] is None:
        raise Refused("The package has no assigned owner.")
    return row[0]


def operate(db, actor, admin, args):
    op = args.action
    if op == "verify":
        admin_only(admin)
        name_ok(args.publisher)
        if not args.proof.strip():
            raise Refused("Publisher verification evidence is required.")
        if db.execute("SELECT 1 FROM publisher WHERE id=?", (args.publisher,)).fetchone():
            raise Refused("Publisher already verified.")
        token = secret()
        db.execute("INSERT INTO publisher VALUES (?,?,?,0)", (args.publisher, args.proof, digest(token)))
        return token
    if op == "import-legacy":
        admin_only(admin)
        index = json.loads(args.index.read_text(encoding="utf-8"))["packages"]
        # Check the whole import before mutating state; legacy names are reserved, not self-claimable.
        for package, details in index.items():
            name_ok(package)
            if db.execute("SELECT 1 FROM package WHERE name=?", (package,)).fetchone():
                raise Refused("A package in the import already exists.")
            for version, entry in details["versions"].items():
                version_ok(version)
                addr = urlsplit(entry["url"])
                if addr.scheme not in ("http", "https") or not addr.netloc or not addr.path.endswith(".eng"):
                    raise Refused("Invalid legacy release URL.")
                if not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
                    raise Refused("Invalid legacy release checksum.")
        for package, details in index.items():
            db.execute("INSERT INTO package VALUES(?,NULL,?)", (package, details.get("description", "")))
            db.executemany("INSERT INTO release(package,version,publisher,sha256,url,body) VALUES(?,?,NULL,?,?,NULL)",
                           ((package, v, e["sha256"], e["url"]) for v, e in details["versions"].items()))
            audit(db, actor, "reserve-legacy", package, None, "allowed")
        return len(index)
    if op == "assign-legacy":
        admin_only(admin)
        name_ok(args.name)
        name_ok(args.publisher)
        if not db.execute("SELECT 1 FROM publisher WHERE id=?", (args.publisher,)).fetchone():
            raise Refused("The designated publisher is not verified.")
        if db.execute("UPDATE package SET owner=? WHERE name=? AND owner IS NULL",
                      (args.publisher, args.name)).rowcount != 1:
            raise Refused("Only an unassigned legacy package may be assigned.")
        return None
    if op in ("grant-reader", "revoke-reader"):
        admin_only(admin)
        org, member = name_ok(args.organization), name_ok(args.member)
        if op == "revoke-reader":
            if not db.execute("DELETE FROM organization_reader WHERE organization=? AND member=?",
                              (org, member)).rowcount:
                raise Refused("No such organization reader.")
            return None
        if db.execute("SELECT 1 FROM organization_reader WHERE organization=? AND member=?", (org, member)).fetchone():
            raise Refused("The member already has read access.")
        token = secret()
        db.execute("INSERT INTO organization_reader VALUES(?,?,?)", (org, member, digest(token)))
        return token
    if op == "claim":
        name_ok(args.name)
        if db.execute("SELECT 1 FROM package WHERE name=?", (args.name,)).fetchone():
            raise Refused("That package name is reserved or already owned.")
        if args.organization:
            admin_only(admin)
            name_ok(args.organization)
            name_ok(args.publisher)
            if not db.execute("SELECT 1 FROM publisher WHERE id=?", (args.publisher,)).fetchone():
                raise Refused("The designated publisher is not verified.")
            db.execute("INSERT INTO package(name,owner) VALUES(?,?)", (args.name, args.publisher))
            db.execute("INSERT INTO private_package VALUES(?,?)", (args.name, args.organization))
            return None
        if args.publisher:
            raise Refused("A designated publisher requires a private organization.")
        db.execute("INSERT INTO package(name,owner) VALUES(?,?)", (args.name, actor))
        return None
    if op == "audit":
        admin_only(admin)
        return list(db.execute("SELECT * FROM audit ORDER BY seq"))
    owner = package_owner(db, args.name)
    if op in ("invite", "revoke"):
        if actor != owner:
            raise Refused("Only the package owner can manage invitations or collaborators.")
        name_ok(args.publisher)
        if args.publisher == owner or not db.execute("SELECT 1 FROM publisher WHERE id=?", (args.publisher,)).fetchone():
            raise Refused("Choose a different verified publisher.")
        if op == "revoke":
            active = db.execute("DELETE FROM collaborator WHERE package=? AND publisher=?", (args.name, args.publisher))
            pending = db.execute("UPDATE invitation SET state='revoked' WHERE package=? AND publisher=? AND state='pending'",
                                 (args.name, args.publisher))
            if not (active.rowcount or pending.rowcount):
                raise Refused("The publisher has no collaborator role or pending invitation.")
            return None
        if db.execute("SELECT 1 FROM collaborator WHERE package=? AND publisher=?", (args.name, args.publisher)).fetchone():
            raise Refused("The publisher already collaborates.")
        db.execute("UPDATE invitation SET state='revoked' WHERE package=? AND publisher=? AND state='pending'",
                   (args.name, args.publisher))
        token = secret()
        db.execute("INSERT INTO invitation VALUES(?,?,?,?,'pending')",
                   (digest(token), args.name, args.publisher, int(time.time()) + 86400))
        return token
    if op == "accept":
        token = os.environ.get("PLAIN_INVITATION_TOKEN", "")
        row = db.execute("SELECT publisher,state,expires FROM invitation WHERE digest=? AND package=?",
                         (digest(token), args.name)).fetchone()
        if not row or row[0] != actor or row[1] != "pending" or row[2] <= int(time.time()):
            raise Refused("Invitation is invalid or no longer pending.")
        db.execute("UPDATE invitation SET state='accepted' WHERE digest=?", (digest(token),))
        db.execute("INSERT INTO collaborator VALUES(?,?)", (args.name, actor))
        return None
    if op == "publish":
        return publish_release(db, actor, owner, args.name, args.version, args.file.read_bytes)
    raise AssertionError(op)


def publish_release(db, actor, owner, name, version, body):
    if actor != owner and not db.execute("SELECT 1 FROM collaborator WHERE package=? AND publisher=?",
                                         (name, actor)).fetchone():
        raise Refused("Publishing requires ownership or an accepted collaborator invitation.")
    version_ok(version)
    if db.execute("SELECT 1 FROM release WHERE package=? AND version=?", (name, version)).fetchone():
        raise Refused("That version is already immutable.")
    if callable(body):
        body = body()
    if not body or len(body) > 1024 * 1024 or not body.decode("utf-8").strip():
        raise Refused("Supply a nonempty UTF-8 Plain file no larger than 1 MiB.")
    check = digest(body)
    db.execute("INSERT INTO release VALUES(?,?,?,?,NULL,?)", (name, version, actor, check, body))
    return check


def serve(path, port, allow_publish=False):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Lock
    checker = Lock()

    class LocalRegistry(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_PUT(self):
            if not allow_publish:
                return self.send_error(405)
            self.connection.settimeout(5)
            route = re.fullmatch(r"/packages/([A-Za-z0-9_-]+)/([0-9.]+)/([A-Za-z0-9_-]+)\.eng", self.path)
            if not route or route[1] != route[3]:
                return self.send_error(404)
            auth = self.headers.get_all("Authorization", [])
            if len(auth) != 1 or not auth[0].startswith("Bearer "):
                return self.send_error(401)
            token = auth[0][7:]
            sizes = self.headers.get_all("Content-Length", [])
            if self.headers.get_all("Transfer-Encoding") or len(sizes) != 1 or not re.fullmatch(r"[0-9]{1,9}", sizes[0]):
                return self.send_error(400)
            size = int(sizes[0])
            if not 1 <= size <= 1024 * 1024:
                return self.send_error(413)
            try:
                with closing(open_existing(path)) as db:
                    authenticate(db, token)
            except Refused:
                return self.send_error(401)
            try:
                data = self.rfile.read(size)
            except TimeoutError:
                return self.send_error(408)
            if len(data) != size or token.encode() in data or token in route[1]:
                return self.send_error(400)
            import engc
            from plainc.errors import EngError
            from plainc.publish_local import identifiers, validate
            name, version = route[1], route[2]
            try:
                identifiers(name, version)
                with checker:
                    validate(data, f"{name}.eng", engc.compile_source)
            except (EngError, RecursionError):
                return self.send_error(422)
            try:
                with closing(open_existing(path)) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    actor, _ = authenticate(db, token)
                    try:
                        check = publish_release(db, actor, package_owner(db, name), name, version, data)
                    except Refused as err:
                        audit(db, actor, "publish", name, None, "refused")
                        status = 409 if str(err) == "That version is already immutable." else 403
                    else:
                        audit(db, actor, "publish", name, None, "allowed")
                        status = 201
            except (Refused, sqlite3.Error):
                return self.send_error(503)
            if status != 201:
                return self.send_error(status)
            result = json.dumps({"sha256": check}).encode("ascii")
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            self.send_header("Vary", "Authorization")
            super().end_headers()

        def do_GET(self):
            etag = None
            # Treat invalid or unrecognized read credentials as anonymous.
            headers = self.headers.get_all("Authorization", [])
            match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{43})", headers[0]) if len(headers) == 1 else None
            reader = digest(match[1]) if match else ""
            with closing(open_existing(path)) as db:
                db.execute("BEGIN")  # One read snapshot across names and versions.
                visible = """SELECT p.name,p.description FROM package p LEFT JOIN private_package pp
                                  ON pp.package=p.name WHERE pp.organization IS NULL OR EXISTS (
                                  SELECT 1 FROM organization_reader r WHERE r.organization=pp.organization
                                  AND r.digest=?)"""
                if self.path == "/index.json":
                    packages = {name: {"description": description, "versions": {}}
                                for name, description in db.execute(visible + " ORDER BY p.name", (reader,))}
                    for name, version, sha, url in db.execute("SELECT package,version,sha256,url FROM release ORDER BY package,version"):
                        if name not in packages:
                            continue
                        url = url or f"http://127.0.0.1:{self.server.server_port}/packages/{name}/{version}/{name}.eng"
                        packages[name]["versions"][version] = {"url": url, "sha256": sha}
                    data = json.dumps({"packages": packages}, indent=2).encode()
                    media = "application/json"
                else:
                    m = re.fullmatch(r"/packages/([a-zA-Z0-9_-]+)/([0-9.]+)/([a-zA-Z0-9_-]+)\.eng", self.path)
                    if not m or m[1] != m[3]:
                        self.send_error(404)
                        return
                    result = db.execute("SELECT body,sha256 FROM release WHERE package=? AND version=? AND body IS NOT NULL "
                                        "AND package IN (SELECT name FROM (" + visible + "))",
                                        (m[1], m[2], reader)).fetchone()
                    if not result:
                        self.send_error(404)
                        return
                    data, etag = result
                    media = "text/plain; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            if etag is not None:
                self.send_header("ETag", f'"{etag}"')
            self.end_headers()
            self.wfile.write(data)

    with open_existing(path) as db:
        db.execute("SELECT 1 FROM package LIMIT 1")
        db.executescript(PRIVATE_SCHEMA)
    if allow_publish:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with ThreadingHTTPServer(("127.0.0.1", port), LocalRegistry) as http:
        print(f"http://127.0.0.1:{http.server_port}/index.json", flush=True)
        http.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="private SQLite registry")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("bootstrap", "verify"):
        cmd = commands.add_parser(action)
        cmd.add_argument("publisher")
        cmd.add_argument("--proof", required=True, help="operator's verification evidence reference")
    cmd = commands.add_parser("import-legacy")
    cmd.add_argument("index", type=Path)
    for action in ("claim", "assign-legacy", "invite", "accept", "revoke", "publish"):
        cmd = commands.add_parser(action)
        cmd.add_argument("name")
        if action in ("assign-legacy", "invite", "revoke"):
            cmd.add_argument("publisher")
        if action == "claim":
            cmd.add_argument("--organization")
            cmd.add_argument("--publisher")
        if action == "publish":
            cmd.add_argument("version")
            cmd.add_argument("file", type=Path)
    for action in ("grant-reader", "revoke-reader"):
        cmd = commands.add_parser(action)
        cmd.add_argument("organization")
        cmd.add_argument("member")
    commands.add_parser("audit")
    cmd = commands.add_parser("serve")
    cmd.add_argument("--port", type=int, default=0)
    cmd.add_argument("--allow-publish", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "bootstrap":
            print(bootstrap(args.db, args.publisher, args.proof))
            return 0
        if args.action == "serve":
            serve(args.db, args.port, args.allow_publish)
            return 0
        with open_existing(args.db) as db:
            db.execute("BEGIN IMMEDIATE")  # Ownership check, immutable insert and audit share one transaction.
            for ddl in PRIVATE_SCHEMA.split(";"):
                if ddl.strip():
                    db.execute(ddl)
            actor, admin = authenticate(db, os.environ.get("PLAIN_REGISTRY_TOKEN", ""))
            try:
                value = operate(db, actor, admin, args)
            except Refused as err:
                audit(db, actor, args.action, getattr(args, "name", getattr(args, "organization", None)),
                      getattr(args, "publisher", getattr(args, "member", None)), "refused")
                print(err, file=sys.stderr)
                return 2
            audit(db, actor, args.action, getattr(args, "name", getattr(args, "organization", None)),
                      getattr(args, "publisher", getattr(args, "member", None)), "allowed")
        if value is not None:
            print(json.dumps(value) if isinstance(value, list) else value)
        return 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as err:
        print(err, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
