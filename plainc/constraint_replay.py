"""Private recipes for two pure polymorphic bodies; no stock checker consumer.

Memoizes a constraint program, never solved types, deferred closures or ASTs.
Uses the stock arithmetic defer/return flow, and binds each replay to the fresh
specialization and provider statement provenance. Unsupported shapes always
recheck through Checker.function.
"""
from dataclasses import dataclass

from .core import Bin, Num, Return, Var
from .types import Checker, INT


@dataclass(frozen=True)
class Recipe:
    source: tuple
    binder: str
    operation: str
    literal: object


def describe(sig):
    if (not sig.returns or len(sig.params) != 1 or len(sig.body) != 1
            or sig.param_kinds or sig.dispatch or sig.member_of or sig.adjective):
        return None
    stmt, = sig.body
    if type(stmt) is not Return or stmt.expr is None:
        return None
    expr = stmt.expr
    var = expr.left if type(expr) is Bin else expr
    param, = sig.params
    if type(var) is not Var or var.scope != "local" or var.func != sig.name or var.name != param:
        return None
    if type(expr) is Var:
        op, literal = "mirror", None
    elif type(expr) is Bin and expr.op == "/" and type(expr.right) is Num:
        op, literal = "divide", expr.right.value
    else:
        return None
    return Recipe((stmt.file, stmt.line), param, op, literal)


def identity(sig):
    original = sig.origin or sig
    # Preserve the resolved provider and authored pattern, not the caller's alias.
    return original.file, original.line, tuple(original.pattern), original.returns


class Recipes:
    def __init__(self, funcs):
        self.issued = {}
        self.replays = []
        sources = {file: (edition, digest) for file, url, edition, digest
                   in funcs.modules.cache_sources if url is None}
        for sig in funcs.sigs:
            recipe = describe(sig)
            key = identity(sig)
            if (recipe is not None and sig.file in funcs.modules.declarations
                    and sig.file in sources):
                if key in self.issued:
                    self.issued[key] = None  # fail closed on an ambiguous key
                else:
                    self.issued[key] = (sources[sig.file], recipe)

    def checker(self, funcs, generic=(), lazy=False):
        return ReplayingChecker(self, funcs, generic, lazy)


class ReplayingChecker(Checker):
    def __init__(self, recipes, funcs, generic=(), lazy=False):
        super().__init__(funcs, generic, lazy)
        self.recipes = recipes
        self.sources = {file: (edition, digest) for file, url, edition, digest
                        in funcs.modules.cache_sources if url is None}

    def function(self, sig):
        key = identity(sig)
        issued = self.recipes.issued.get(key)
        if (issued is None or issued != (self.sources.get(sig.file), describe(sig))
                or sig.file not in self.funcs.modules.declarations):
            return super().function(sig)
        _, recipe = issued
        self.recipes.replays.append((key, sig.name))
        self.func = sig
        try:
            param, = self.params[sig.name]
            self.vars[("local", sig.name, recipe.binder)] = param
            self.line, self.file = recipe.source[1], recipe.source[0]
            expr = sig.body[0].expr
            if recipe.operation == "mirror":
                expr.ty = param
            else:
                expr.left.ty, expr.right.ty = param, INT
                expr.ty = self.new()
                self.arith(expr, param, INT, expr.ty)
            self.flow_return(expr.ty)
        finally:
            self.func = None
