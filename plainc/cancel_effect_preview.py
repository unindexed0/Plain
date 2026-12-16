"""Narrow, optional proof of absence of cancellation inside one change."""
from enum import IntEnum
from . import core as C
from .errors import EngError


class Effect(IntEnum):
    # PURE means cancellation-free in this pass, not side-effect-free.
    PURE = 0
    UNKNOWN = 1
    CANCEL = 2


def key(v):
    return (v.scope, v.func, v.name) if isinstance(v, C.Var) else None


def prefix_bindings(prog):
    """Admit only an unconditional root prefix and nonescaping one-write globals."""
    candidates = {}
    declarations = {}
    for s in prog:
        if not isinstance(s, C.Assign) or not isinstance(s.target, C.Var) or s.target.scope != "global":
            break
        expr = s.expr
        if isinstance(expr, C.Lambda) and all(isinstance(outer, C.Var) for _, outer in expr.captures):
            candidates[key(s.target)] = expr
            declarations[key(s.target)] = s
        elif isinstance(expr, C.Num):
            continue
        elif (isinstance(expr, C.Background) and not expr.work.captures
              and isinstance(expr.work.body, C.Num)):
            continue
        else:
            break

    unsafe = set()

    def visit(expr):
        k = key(expr)
        if k in candidates:
            unsafe.add(k)
        if isinstance(expr, C.Apply) and key(expr.fn) in candidates:
            # A direct callee is a read but does not escape or change identity.
            for arg in expr.args:
                visit(arg)
        else:
            for child in C.children(expr):
                visit(child)

    for s in C.walk_stmts(prog):
        for expr in C.stmt_exprs(s):
            if key(expr) in declarations and declarations[key(expr)] is s and expr is s.target:
                continue
            visit(expr)
    return {k: v for k, v in candidates.items() if k not in unsafe}


class Analysis:
    def __init__(self, bindings):
        self.bindings = bindings

    def expr(self, e, active):
        if isinstance(e, C.Builtin) and e.name == "cancel_pending":
            return Effect.CANCEL
        if isinstance(e, C.Call):
            f = e.func
            return max(self.signature(f, active), self.expressions(e.args, active))
        if isinstance(e, C.Apply):
            fn = e.fn if isinstance(e.fn, C.Lambda) else self.bindings.get(key(e.fn))
            # A local/captured alias, argument, return value, foreign function, or
            # mutable slot has no recognized provenance. No intra-call substitution.
            resolved = self.expr(fn.body, active) if fn is not None else Effect.UNKNOWN
            return max(resolved, self.expr(e.fn, active), self.expressions(e.args, active))
        if isinstance(e, C.Lambda):
            # Constructing a lambda evaluates captures, not the body.
            return self.expressions([outer for _, outer in e.captures], active)
        if isinstance(e, C.Background):
            return max(self.expr(e.work, active), self.expr(e.work.body, active))
        if isinstance(e, C.Parallel):
            return Effect.UNKNOWN
        return self.expressions(C.children(e), active)

    def expressions(self, exprs, active):
        return max((self.expr(e, active) for e in exprs), default=Effect.PURE)

    def signature(self, f, active):
        if id(f) in active:
            return Effect.UNKNOWN
        active = active | {id(f)}
        variants = (self.signature(v, active) for v, _ in f.dispatch[1]) if f.dispatch else ()
        return max(self.statements(f.body, active), max(variants, default=Effect.PURE))

    def statements(self, body, active):
        return max((self.expressions(C.stmt_exprs(s), active) for s in C.walk_stmts(body)),
                   default=Effect.PURE)


def check(prog, file):
    bindings = prefix_bindings(prog)
    root = {id(s) for s in prog}
    for s in C.walk_stmts(prog):
        if not isinstance(s, C.Try) or not C.is_as_one(s):
            continue
        effect = Analysis(bindings if id(s) in root else {}).statements(s.body, set())
        if effect == Effect.CANCEL:
            raise EngError("Cancellation cannot be undone in one change.", s.line, s.file or file)
        if effect == Effect.UNKNOWN:
            raise EngError("Cancellation effects could not be proven for this one change (preview).",
                           s.line, s.file or file)
