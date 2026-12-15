"""Strict check only: prove that each field receiver is present before dereferencing it."""
from .core import (Assign, Bin, BoolLit, Cmp, Concat, Dec, Field, FuncDef, If, ListLit, Logic,
                   New, Nothing, Num, Print, Text, Var, While, Handler, Sort, english, stmt_exprs, walk_expr)
from .errors import EngError


def path(e):
    if isinstance(e, Var):
        return (e.scope, e.func, e.name)
    if isinstance(e, Field):
        base = path(e.obj)
        return base and base + (e.field,)
    return None


def check_presence(body, known=None):
    known = set(known or ())
    for s in body:
        if isinstance(s, FuncDef):
            check_presence(s.sig.body)
            continue
        nodes = [node for expr in stmt_exprs(s) for node in walk_expr(expr)]
        # Repeated tests and effectful expressions cannot rely on a preceding snapshot.
        if isinstance(s, (While, Handler, Sort)) or any(not isinstance(e, (
                Var, Field, New, Nothing, Num, Dec, Text, BoolLit, Bin, Cmp, Logic, Concat, ListLit)) for e in nodes):
            known.clear()
        for e in nodes:
            if isinstance(e, Field) and not isinstance(e.obj, New) and path(e.obj) not in known:
                raise EngError(f'"{english(e.obj)}" may be nothing. Check it before reading or writing a field.',
                               s.line, s.file)
        if isinstance(s, If):
            yes, no = known.copy(), known.copy()
            c = s.cond
            if isinstance(c, Cmp) and c.op in ("!=", "==") and isinstance(c.right, Nothing):
                key = path(c.left)
                if key:
                    (yes if c.op == "!=" else no).add(key)
            known = check_presence(s.then, yes) & check_presence(s.else_ or [], no)
        elif isinstance(s, Assign) and isinstance(s.target, Var):
            key = path(s.target)
            present = isinstance(s.expr, New) or path(s.expr) in known
            known = {p for p in known if p[:3] != key}
            if present:
                known.add(key)
        elif isinstance(s, Assign) and isinstance(s.target, Field):
            # Writing through an alias can invalidate every field path, but not variable bindings.
            known = {p for p in known if len(p) == 3}
        elif not isinstance(s, Print):
            for attr in ("body", "handler"):
                nested = getattr(s, attr, None)
                if isinstance(nested, list):
                    check_presence(nested)
            known.clear()
    return known
