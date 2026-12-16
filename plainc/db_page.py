"""Read a bounded SQLite keyset page without materializing a collection."""
from contextlib import closing
from pathlib import Path
import math
import sqlite3
ASCII = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")
SIZE = 50
KEY_ERROR = "A database page needs one INTEGER PRIMARY KEY named _id"

def statements(table, sort, where, direction, after):
    op = ">" if direction == "ASC" else "<"
    base = f'SELECT * FROM "{table}" WHERE "{where}" = ? AND "{sort}" IS NOT NULL AND typeof("_id") = \'integer\''
    base += (f" AND typeof(\"{sort}\") IN ('integer','real','text')"
             f" AND CASE WHEN typeof(\"{sort}\") = 'real' THEN abs(\"{sort}\") <= 1.7976931348623157e308 ELSE 1 END")
    order = f' ORDER BY "{sort}" {direction}, "_id" {direction} LIMIT ?'
    if after:
        return (base + f' AND "{sort}" = ? AND "_id" {op} ?' + order,
                base + f' AND "{sort}" {op} ?' + order)
    return base + order, ""

def read(db, table, first, later, values):
    if later and type(values[1]) is float and not math.isfinite(values[1]):
        raise sqlite3.OperationalError("A page cursor must be finite")
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("BEGIN")
        keys=conn.execute("SELECT name,type FROM pragma_table_info(?, 'main') WHERE pk>0",(table,)).fetchall()
        if len(keys)!=1 or tuple(x.translate(ASCII) for x in keys[0])!=("_id","integer"):
            raise sqlite3.OperationalError(KEY_ERROR)
        rows=[]
        def branch(sql, params):
            cur=conn.execute(sql, [*params, SIZE-len(rows)])
            labels=[c[0] for c in cur.description]
            for row in cur:
                rows.append(dict(zip(labels,[None if isinstance(x,bytes) else x for x in row])))
        branch(first, values)
        if later and len(rows)<SIZE:
            branch(later,values[:2])
        return rows
