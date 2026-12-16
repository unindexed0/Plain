"""Lower only explicit, structurally proven same-file kept pairs."""
import os
from . import core as C
from .errors import EngError


def lower(handlers, stored):
    if os.environ.get("PLAIN_EXPERIMENTAL_ATOMIC_KEPT") != "1":
        return
    stmt_types=(C.Assign,C.AddTo,C.If)
    expr_types=(C.Var,C.Text,C.Num,C.Dec,C.BoolLit,C.Truth,C.New,C.Field,C.Index,
                C.Lookup,C.ListLit,C.Concat,C.Bin,C.Cmp,C.Logic,C.Nothing)
    for handler in handlers:
        if not isinstance(handler,C.Handler):
            continue
        for group in list(C.walk_stmts(handler.body)):
            if not isinstance(group,C.Try) or not C.is_as_one(group):
                continue
            stmts=list(C.walk_stmts(group.body))
            nodes=[x for s in stmts for e in C.stmt_exprs(s) for x in C.walk_expr(e)]
            used={x.name for x in nodes if isinstance(x,C.Var) and x.scope=="global" and x.name in stored}
            selected=[(name,row) for name,row in stored.items() if name in used]
            if len(selected)!=2 or selected[0][1][1]!=selected[1][1][1] or selected[0][1][1] in ("",":memory:"):
                raise EngError("One SQLite change needs exactly two kept tables in the same persistent database.",
                               group.line,group.file)
            if any(not isinstance(s,stmt_types) for s in stmts) or any(not isinstance(x,expr_types) for x in nodes):
                raise EngError("A kept SQLite change preview accepts only in-memory mutations without calls or early exit.",
                               group.line,group.file)
            args=[C.Text(selected[0][1][1])]
            for table,(var,*_) in selected:
                args += [C.Text(table.replace(" ","_")),C.Builtin("to_json",[var])]
            flush=C.Eval(C.Builtin("db_keep_pair",args))
            flush.line,flush.file=group.line,group.file
            group.body.append(flush)
