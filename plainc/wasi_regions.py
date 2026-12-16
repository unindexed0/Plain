"""Proof of the bounded WASI scratch-region subset, over checked Core IR."""

import os

from .core import AddTo, Assign, Bin, Builtin, Call, FuncDef, ListLit, Num, Print, Repeat, Return, Var
from .errors import EngError
from .types import INT


def enabled(prog, types, file):
    option = os.environ.get("PLAIN_WASI_MEMORY", "stock")
    if option == "stock":
        return False
    if option != "regions":
        raise EngError("Set PLAIN_WASI_MEMORY to stock or regions.", 0, file)

    def scalar(x, stack=()):
        # Return (safe, allocates). Only inspected operations can execute between
        # region begin/end; neither references nor effects can escape.
        if types.of(x) != INT:
            return False, False
        if type(x) is Num or type(x) is Var and x.scope in ("global", "local"):
            return True, False
        if type(x) is Bin and x.op in ("+", "-", "*"):
            args = (x.left, x.right)
        elif type(x) is Builtin and x.name in ("sum", "length") and len(x.args) == 1 and type(x.args[0]) is ListLit:
            return all(scalar(a, stack)[0] for a in x.args[0].items), True
        elif type(x) is Call:
            sig = x.func
            if (sig.name in stack or len(stack) >= 32 or not sig.returns or sig.dispatch
                    or sig.member_of or sig.part or sig.uses_bot or len(sig.body) != 1
                    or type(sig.body[0]) is not Return or sig.body[0].expr is None):
                return False, False
            args = (*x.args, sig.body[0].expr)
            stack = (*stack, sig.name)
        else:
            return False, False
        parts = [scalar(a, stack) for a in args]
        return all(ok for ok, _ in parts), any(alloc for _, alloc in parts)

    observed = False

    def statements(body):
        nonlocal observed
        for s in body:
            if type(s) is FuncDef:
                continue  # Reachable functions are checked transitively at each call.
            if type(s) is Repeat and scalar(s.count) == (True, False):
                statements(s.body)
                continue
            if type(s) is Print and s.parts:
                parts = [scalar(p) for p in s.parts]
                if all(ok for ok, _ in parts):
                    observed |= any(alloc for _, alloc in parts)
                    continue
            if (type(s) in (Assign, AddTo) and type(s.target) is Var and s.target.scope == "global"
                    and types.of(s.target) == INT and scalar(s.expr) == (True, False)
                    and (type(s) is Assign or s.kind == "num")):
                continue
            raise EngError("WASI region memory needs closed whole-number calculations; only repeat, scalar set/add, "
                           "and say with temporary number lists are supported.", s.line, s.file or file)

    statements(prog)
    if not observed:
        raise EngError("WASI region memory needs a printed whole-number result using a temporary number list.", 0, file)
    return True
