"""Opt-in durable workspace status and versioned Redis read-through cache."""
from contextlib import closing
import hashlib
import hmac
import os
import re
import secrets
import sqlite3

from .redis import RedisError, command

DOMAIN = b"plain-workspace-cache-v1"
BUSY = 150
TTL = 30_000
TIMEOUT = 25
TABLE = "_plain_workspace_status_v1"
CREATE = f"""CREATE TABLE IF NOT EXISTS {TABLE} (
 scope TEXT PRIMARY KEY, revision TEXT NOT NULL, digest TEXT NOT NULL, value TEXT NOT NULL) WITHOUT ROWID"""


class DurableError(Exception):
    pass


def signature(value):
    return hmac.digest(DOMAIN, value.encode(), hashlib.sha256).hex()


def settings():
    path = os.getenv("PLAIN_WORKSPACE_DATABASE", "")
    if not path:
        return None
    salt = os.getenv("PLAIN_WORKSPACE_NAMESPACE", "")
    return path, salt, os.getenv("PLAIN_WORKSPACE_REDIS",""), os.getenv("PLAIN_WORKSPACE_REDIS_PASSWORD",""), {}


def redis(endpoint, password, op, key, value=None):
    if endpoint:
        args = (endpoint,key,value,TTL,TIMEOUT,password) if op=="set" else (endpoint,key,TIMEOUT,password)
        try:
            return command("redis_"+op,args)
        except RedisError:
            pass
    return None


def access(config, api, space, owner, key, initial, value=None):
    path, salt, endpoint, password, reads = config
    if not os.path.isabs(path) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", salt):
        raise DurableError
    scope = (api,space,owner,key)
    if value is None and scope in reads:
        return reads[scope]
    result = _access(path,salt,endpoint,password,api,space,owner,key,initial,value)
    if value is None:
        reads[scope] = result
    return result


def _access(path,salt,endpoint,password,api,space,owner,key,initial,value):
    scope = signature("\n".join((salt,api,space,owner,key)))
    prefix = "plain:workspace:v1:" + scope + ":"
    old = None
    try:
        with closing(sqlite3.connect(path,timeout=BUSY/1000,isolation_level=None)) as db:
            def metadata():
                return db.execute(f"SELECT revision,digest FROM {TABLE} WHERE scope=?",(scope,)).fetchone()
            try:
                found = metadata()
            except sqlite3.OperationalError as err:
                if "no such table" not in str(err):
                    raise
                found = None
            if value is not None or found is None:
                db.execute("BEGIN IMMEDIATE")
                db.execute(CREATE)
                found = metadata()
                if found is None:
                    db.execute(f"INSERT INTO {TABLE} VALUES(?,?,?,?)",
                               (scope,secrets.token_hex(16),signature(initial),initial))
                    found = metadata()
                if value is not None:
                    revision = secrets.token_hex(16)
                    db.execute(f"UPDATE {TABLE} SET revision=?,digest=?,value=? WHERE scope=?",
                               (revision,signature(value),value,scope))
                    confirmed=db.execute(f"SELECT revision,digest,value FROM {TABLE} WHERE scope=?",(scope,)).fetchone()
                    if confirmed != (revision,signature(value),value) or not re.fullmatch(r"[0-9a-f]{32}",found[0]):
                        raise DurableError
                    old = found[0]
                db.execute("COMMIT")
            if value is not None:
                redis(endpoint,password,"delete",prefix+old)
                return value
            # Redis may race a later commit. The immutable revision names this read's snapshot.
            for _ in range(3):
                revision, digest = found
                if not re.fullmatch(r"[0-9a-f]{32}", revision) or not re.fullmatch(r"[0-9a-f]{64}",digest):
                    break
                got = redis(endpoint,password,"get",prefix+revision)
                if got is not None and signature(got)==digest:
                    return got
                row = db.execute(f"SELECT value FROM {TABLE} WHERE scope=? AND revision=?",(scope,revision)).fetchone()
                if row is not None:
                    status = row[0]
                    if signature(status)!=digest:
                        break
                    redis(endpoint,password,"set",prefix+revision,status)
                    return status
                found = metadata()
                if found is None:
                    break
    except sqlite3.Error:
        raise DurableError from None
    raise DurableError
