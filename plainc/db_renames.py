"""Explicit, transactional SQLite managed-column renames."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from .db_migrations import ASCII, CONFLICT, TABLE, journal, quoted

RENAMES="__plain_schema_renames_v1"
DDL=f'CREATE TABLE "{RENAMES}" (version INTEGER PRIMARY KEY, from_name TEXT NOT NULL COLLATE NOCASE)'


def fold(name):
    return name.translate(ASCII)


def history(connection, receipts):
    objects=connection.execute(
        "SELECT type,sql FROM main.sqlite_master WHERE name=? COLLATE NOCASE "
        "OR (tbl_name=? COLLATE NOCASE AND sql IS NOT NULL)",(RENAMES,RENAMES)).fetchall()
    if not objects:
        return {}
    if objects!=[("table",DDL)]:
        raise sqlite3.OperationalError(CONFLICT)
    version_map={version:(table,column) for version,table,column in receipts}
    out={}
    seen=set()
    for version,old in connection.execute(f'SELECT version,from_name FROM "{RENAMES}" ORDER BY version'):
        match=version_map.get(version)
        if (not match or not isinstance(old,str) or not old or fold(old)==fold(match[1])
                or (fold(match[0]),fold(old)) in seen):
            raise sqlite3.OperationalError(CONFLICT)
        seen.add((fold(match[0]),fold(old)))
        out[version]=old
    return out


def retired(receipts, renames, table):
    return {fold(renames[v]) for v,t,_ in receipts if fold(t)==fold(table) and v in renames}


def rename(specs, table, old, new, *, apply=False):
    if sqlite3.sqlite_version_info < (3,26,0):
        raise ValueError("Column renames require SQLite 3.26 or newer.")
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}",name) for name in (table,old,new)):
        raise ValueError("A rename needs simple table and column identifiers.")
    if fold(old)==fold(new) or {fold(old),fold(new)} & {"_id","_order"}:
        raise ValueError("Cannot rename metadata or use a case-only rename.")
    chosen=[(file,name,fields) for file,name,fields in specs if fold(name)==fold(table)]
    if len(chosen)!=1:
        raise ValueError("Expected one checked managed table with that name.")
    file, table, declared=chosen[0]
    active={fold(field) for field in declared}
    if fold(new) not in active or fold(old) in active:
        raise ValueError("The checked app must declare the new field instead of the old field.")
    path=Path(file)
    if (not file or file==":memory:" or fold(file).startswith("file:")
            or path.is_symlink() or not path.is_file()):
        raise ValueError("A rename needs an existing regular database, not a symlink.")
    uri=path.resolve(strict=True).as_uri()+("?mode=rw" if apply else "?mode=ro")
    with closing(sqlite3.connect(uri,uri=True,isolation_level=None)) as con:
        if apply:
            con.execute("PRAGMA foreign_keys=ON")
            con.execute("PRAGMA legacy_alter_table=OFF")
        con.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        receipts=journal(con)
        renames=history(con,receipts)
        retired_names=retired(receipts,renames,table)
        table_info=con.execute("SELECT type,sql FROM main.sqlite_master WHERE name=? COLLATE NOCASE",
                               (table,)).fetchone()
        if not table_info or table_info[0]!="table" or not (table_info[1] or "").upper().startswith("CREATE TABLE "):
            raise ValueError("Expected a managed SQLite table.")
        cols=con.execute(f"PRAGMA main.table_xinfo({quoted(table)})").fetchall()
        names={fold(c[1]):c for c in cols}
        if not ("_id" in names and names["_id"][5]==1 and fold(names["_id"][2])=="integer"
                and "_order" in names and sum(c[5]>0 for c in cols)==1):
            raise ValueError("The table does not have managed storage metadata.")
        prior=[v for v,t,dst in receipts if fold(t)==fold(table) and fold(dst)==fold(new)
               and fold(renames.get(v,""))==fold(old)]
        if fold(new) in names:
            if fold(old) not in names and len(prior)==1:
                return dict(database=file,table=table,source=old,target=new,version=prior[0],status="applied")
            raise ValueError("Target column is already occupied.")
        if fold(old) not in names or names[fold(old)][6]!=0:
            raise ValueError("Source is not a normal stored column.")
        if fold(old) in retired_names or any(fold(t)==fold(table) and fold(dst)==fold(new)
                                              for _,t,dst in receipts):
            raise ValueError("A retired or previously recorded field name cannot be reused.")
        version=len(receipts)+1
        plan=dict(database=file,table=table,source=old,target=new,version=version,
                  status="applied" if apply else "pending")
        if not apply:
            return plan
        journal(con,create=True)
        if not renames:
            # A correctly formed but empty companion is harmless.
            exists=con.execute("SELECT 1 FROM main.sqlite_master WHERE name=? COLLATE NOCASE",(RENAMES,)).fetchone()
            if not exists:
                con.execute(DDL)
        con.execute(f"ALTER TABLE {quoted(table)} RENAME COLUMN {quoted(old)} TO {quoted(new)}")
        con.execute(f'INSERT INTO "{TABLE}" (version,table_name,column_name) VALUES(?,?,?)',(version,table,new))
        con.execute(f'INSERT INTO "{RENAMES}" (version,from_name) VALUES(?,?)',(version,old))
        con.execute("COMMIT")
        return plan
