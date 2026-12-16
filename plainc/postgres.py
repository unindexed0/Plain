"""Optional libpq backend for PostgreSQL URIs. No driver dependency for SQLite."""
from contextlib import contextmanager
import ctypes as c
from ctypes.util import find_library
from functools import lru_cache
import json
import re


class Error(Exception):
    pass


MISSING = ("This program reaches PostgreSQL, which needs libpq, and this computer doesn't have it. "
           "Install it (on Ubuntu or Debian: sudo apt install libpq5).")
UNAVAILABLE = "Could not connect to PostgreSQL"
JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z", re.ASCII)


def selected(db):
    return db.startswith(("postgresql://", "postgres://"))


@lru_cache(maxsize=1)
def library():
    string, ptr, integer, oid = c.c_char_p, c.c_void_p, c.c_int, c.c_uint
    strings = c.POINTER(string)
    try:
        l = c.CDLL(find_library("pq") or "libpq.so.5")
        for name, result, args in (
            ("connectdbParams", ptr, (strings, strings, integer)),
            ("status", integer, (ptr,)), ("finish", None, (ptr,)),
            ("execParams", ptr, (ptr, string, integer, c.POINTER(oid), strings, ptr, ptr, integer)),
            ("resultStatus", integer, (ptr,)), ("resultErrorField", string, (ptr, integer)),
            ("clear", None, (ptr,)), ("ntuples", integer, (ptr,)), ("nfields", integer, (ptr,)),
            ("fname", string, (ptr, integer)), ("ftype", oid, (ptr, integer)),
            ("getvalue", string, (ptr, integer, integer)),
            ("getisnull", integer, (ptr, integer, integer)),
            ("setNoticeProcessor", ptr, (ptr, ptr, ptr)),
        ):
            fn = getattr(l, "PQ" + name)
            fn.restype, fn.argtypes = result, args
    except (OSError, AttributeError):
        raise Error(MISSING) from None
    return l


_NOTICE = c.CFUNCTYPE(None, c.c_void_p, c.c_char_p)(lambda _, message: None)


@contextmanager
def connection(db):
    l = library()
    params = (c.c_char_p * 4)(b"dbname", b"connect_timeout", b"client_encoding", None)
    if "\0" in db:
        raise Error(UNAVAILABLE)
    values = (c.c_char_p * 4)(db.encode(), b"5", b"UTF8", None)
    conn = l.PQconnectdbParams(params, values, 1)
    try:
        if not conn or l.PQstatus(conn) != 0:
            raise Error(UNAVAILABLE)
        l.PQsetNoticeProcessor(conn, c.cast(_NOTICE, c.c_void_p), None)
        yield l, conn
    finally:
        if conn:
            l.PQfinish(conn)


def quote(text):
    return json.dumps(text, ensure_ascii=False)


def encode(value, oid):
    if value is None or oid == 17:  # bytea: as with SQLite BLOB query outputs
        return "null"
    if oid == 16:
        return "true" if value == "t" else "false"
    if oid in (20, 21, 23, 26, 700, 701, 1700):
        return value if JSON_NUMBER.fullmatch(value) else "null"
    if oid in (114, 3802):
        return value
    return quote(value)


def execute(conn, sql, params=()):
    l, db = conn
    if "\0" in sql or any("\0" in value for _, value in params):
        raise Error("PostgreSQL text cannot contain NUL")
    n = len(params)
    if n > 65535:
        raise Error("PostgreSQL accepts at most 65535 query parameters")
    types = (c.c_uint * n)(*(oid for oid, _ in params))
    values = (c.c_char_p * n)(*(value.encode() for _, value in params))
    result = l.PQexecParams(db, sql.encode(), n, types, values, None, None, 0)
    if not result:
        raise Error("PostgreSQL could not execute the statement")
    try:
        if l.PQresultStatus(result) not in (1, 2):  # COMMAND_OK and TUPLES_OK
            primary = l.PQresultErrorField(result, ord("M"))
            raise Error(primary.decode(errors="replace") if primary else "PostgreSQL could not execute the statement")
        fields = l.PQnfields(result)
        keys = [l.PQfname(result, c).decode() for c in range(fields)]
        oids = [l.PQftype(result, c) for c in range(fields)]
        return [
            [(key, oid, None if l.PQgetisnull(result, row, c) else l.PQgetvalue(result, row, c).decode())
             for c, (key, oid) in enumerate(zip(keys, oids))]
            for row in range(l.PQntuples(result))
        ]
    finally:
        l.PQclear(result)


def query(db, sql, params):
    with connection(db) as conn:
        rows = execute(conn, sql, params)
    return "[" + ", ".join("{" + ", ".join(quote(k) + ": " + encode(v, oid) for k, oid, v in row)
                            + "}" for row in rows) + "]"


def param(value, kind, digits=0):
    if kind == "Text":
        return 25, value
    if kind == "Bool":
        return 16, "true" if value else "false"
    if kind == "Float":
        return 701, format(value, ".17g")
    if kind.startswith("Money:"):
        q, r = divmod(abs(value), 10 ** digits)
        return 1700, ("-" if value < 0 else "") + str(q) + (f".{r:0{digits}d}" if digits else "")
    return 20, str(value)


def identifier(table):
    if not 1 <= len(table.encode()) <= 63 or "\0" in table:
        raise Error("A PostgreSQL collection name must be 1 to 63 UTF-8 bytes")
    return '"' + table.replace('"', '""') + '"'


def rows(db, table):
    target = identifier(table)
    with connection(db) as conn:
        if execute(conn, "SELECT to_regclass($1)", [(25, target)])[0][0][2] is None:
            return ""
        selected = execute(conn, f'SELECT "_plain_row" FROM {target} ORDER BY "_order"')
        if any(row[0][1] != 3802 or row[0][2] is None for row in selected):
            raise Error("Invalid PostgreSQL collection row")
        return "[" + ", ".join(row[0][2] for row in selected) + "]"


def keep(db, table, text):
    target = identifier(table)
    with connection(db) as conn:
        execute(conn, f'CREATE TABLE IF NOT EXISTS {target} '
                      '("_order" bigint PRIMARY KEY, "_plain_row" jsonb NOT NULL)')
        execute(conn, f'WITH incoming AS (SELECT value, ordinality FROM jsonb_array_elements($1::jsonb) WITH ORDINALITY), '
                      f'remove AS (DELETE FROM {target} WHERE "_order" > (SELECT count(*) FROM incoming)) '
                      f'INSERT INTO {target} AS current ("_order", "_plain_row") '
                      'SELECT ordinality, value FROM incoming ON CONFLICT ("_order") DO UPDATE '
                      'SET "_plain_row" = EXCLUDED."_plain_row" WHERE current."_plain_row" IS DISTINCT FROM EXCLUDED."_plain_row"',
                [(25, text)])
    return 0


def healthy(db):
    try:
        with connection(db) as conn:
            execute(conn, "SELECT 1")
        return True
    except Error:
        return False
