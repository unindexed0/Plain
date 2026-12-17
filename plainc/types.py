"""Type inference: type variables, unification and a few deferred decisions.

Nobody writes types in Plain. Every value gets a type variable; sentences add
equations between them. Some decisions wait until more is known ("add X to Y"
depends on whether Y is a number, a list or a text), so they are kept as
deferred constraints and solved in rounds.

Numbers: a name that only ever holds whole numbers is Int; if it ever holds a
decimal it is Float, and whole numbers stored in it are converted. That is the
only automatic conversion.
"""

import sys

from .core import (AddTo, Ask, Assign, Bin, Break, Builtin, Call, CallStmt, Cmp, Concat, Continue, Dec, CopyFile, DeleteFile,
                   EmptyMap, Exit, ForEach, ForRange, FuncDef, Handler, If, Index, IsNum, ListLit, Logic, Lookup,
                   Msg, MsgNum, Name, Num, OneOf, Persist, Print, Random, RandomItem, RemoveAt, RemoveKey,
                   RemoveValue, Repeat, Reply, Return, Reverse, Slice, Sort, Text, BoolLit, Truth, Var, While, WriteFile,
                   english, New, Field, Nothing, FuncSig, clone_body, Try, Fail, ErrorText, Comprehension, BestBy,
                   FromJson, Eval, spec_words, Lambda, Apply, IsKind, Parallel, stmt_exprs, walk_expr,
                   lambdas_in, walk_stmts, ToMoney, Foreign, Background, Await)
from .errors import EngError
from .parser import english_choices
from .values import JSON_WANTS, NUMBER_FORMATS, TIME_UNITS, _parse_moment, pattern_problem



def joined_in_fields(e):
    """'add a new shard with … merkleRoot "0x" and then n to shards' joins the new shard with text; the writer
    likely meant the text for the last field."""
    if isinstance(e, Concat) and isinstance(e.parts[0], New) and e.parts[0].inits:
        kind = e.parts[0].kind
        key, value = e.parts[0].inits[-1]
        field = kind.field_display.get(key, key)
        return (f' "and then" joins everything before it, the new {kind.display} too. To join text for the {field}, '
                f'put brackets around it: {field} ({english(value)} and then ...).')
    return ""

class TVar:
    def __init__(self):
        self.ref = None
        self.cands = set()    # number kinds or kinds of things that flowed in before the type was known


class Con:
    def __init__(self, name, *args):
        self.name = name
        self.args = list(args)

    def __repr__(self):
        return self.name + (f"[{', '.join(map(repr, self.args))}]" if self.args else "")


BUFFER = Con("ByteBuffer")
INT, FLOAT, TEXT, BOOL, NOTHING = Con("Int"), Con("Float"), Con("Text"), Con("Bool"), Con("Nothing")
SECRET = Con("Secret")
# what dates and times take: the date first, then a count or a second text
DATE_BUILTINS = {"moment_now": [], "in_zone": [TEXT, TEXT], "date_format": [TEXT, TEXT], "date_read": [TEXT, TEXT]}
for _u in TIME_UNITS:
    DATE_BUILTINS.update({_u + "s_after": [TEXT, INT], _u + "s_before": [TEXT, INT], _u + "s_between": [TEXT, TEXT]})
RATIO = Con("Ratio")      # an exact number: "0.1 exactly"
NUMERIC = ("Int", "Float")


def ListT(t):
    return Con("List", t)


def MapT(k, v):
    return Con("Map", k, v)


CURRENCY = {}   # "usd" -> {"name": "dollars", "digits": 2}, set by check()


MAYBE_HINT = ' A value that may be nothing is used with "defaulting to": the phone of ana defaulting to "none".'


def maybe_hint(msg):
    """Messages about a value that may be nothing say how to use it (compiler-rs has the same rule)."""
    if " or nothing" in msg and "defaulting to" not in msg and '"... or nothing"' not in msg and "can't become" not in msg:
        return msg + MAYBE_HINT
    return msg


def MaybeT(t):
    """A value or nothing: "a phone (text or nothing)"."""
    return Con("Maybe", t)


def MoneyT(cur):
    """An exact amount of money: whole cents (or tiyn) of one currency."""
    return Con("Money:" + cur)


def ExactT(cur):
    """Money that still has to be rounded to whole cents: an exact fraction of cents."""
    return Con("Exact:" + cur)


def is_money(t):
    t = con(t)
    return t is not None and t.name.startswith(("Money:", "Exact:"))


def cents_of(value, digits):
    """The cents in a written amount like 19.99 (exactly, from its shortest spelling), or None if it has
    more places after the point than the currency has."""
    from decimal import Decimal
    d = Decimal(repr(value)) * (10 ** digits)
    return int(d) if d == d.to_integral_value() else None


OP_NAMES = {"%": "mod", "^": "to the power of", "+": "plus", "-": "minus", "*": "times", "/": "divided by"}

UNROUNDED = ('This amount of money still has to be rounded to whole {unit}: add "rounded", "rounded up" or '
             '"rounded down" after it, for example: (the price * 0.9) rounded.')


def FnT(ret, params):
    """A function value: what it gives back, then the values it takes."""
    return Con("Function", ret, *params)


def prune(t):
    while isinstance(t, TVar) and t.ref is not None:
        t = t.ref
    return t


def deep(t):
    """A fully known type: Con with known arguments all the way down."""
    t = prune(t)
    if isinstance(t, TVar):
        return INT
    return Con(t.name, *[deep(a) for a in t.args]) if t.args else t


def con(t):
    t = prune(t)
    return t if isinstance(t, Con) else None


def JobT(result):
    """Background work that gives result."""
    return Con("Job", result)


def is_fn(t):
    t = con(t)
    return t is not None and t.name == "Function"


def is_num(t):
    t = con(t)
    return t is not None and t.name in NUMERIC


def words(t, plural=False):
    t = prune(t)
    if isinstance(t, TVar):
        if t.cands:
            settled = settle_cands(t.cands)
            return words(settled, plural) if settled else ("things" if plural else "something")
        return "things" if plural else "something"
    if t.name == "ByteBuffer":
        return "byte buffers" if plural else "a byte buffer"
    if t.name == "Int":
        return "whole numbers" if plural else "a whole number"
    if t.name == "Float":
        return "decimal numbers" if plural else "a decimal number"
    if t.name == "Ratio":
        return "exact numbers" if plural else "an exact number"
    if t.name == "Text":
        return "texts" if plural else "text"
    if t.name == "Bool":
        return "yes/no values" if plural else "a yes/no value"
    if t.name == "Nothing":
        return "nothing"
    if t.name == "Maybe":
        return f"{words(t.args[0], plural)} or nothing"
    if t.name.startswith("Kind:"):
        return f"{t.name[5:]}s" if plural else f"a {t.name[5:]}"
    if t.name == "List":
        return "lists" if plural else f"a list of {words(t.args[0], True)}"
    if t.name.startswith("Money:"):
        return f"amounts in {CURRENCY[t.name[6:]]['name']}" if plural else \
            f"an amount in {CURRENCY[t.name[6:]]['name']}"
    if t.name.startswith("Exact:"):
        return f"amounts in {CURRENCY[t.name[6:]]['name']} that still have to be rounded" if plural else \
            f"an amount in {CURRENCY[t.name[6:]]['name']} that still has to be rounded"
    if t.name == "Function":
        n = len(t.args) - 1
        return "functions" if plural else f"a function of {'one value' if n == 1 else f'{n} values'}"
    if t.name == "Job":
        return "background jobs" if plural else "background work"
    return "tables" if plural else f"a table from {words(t.args[0], True)} to {words(t.args[1], True)}"


KIND_IDS = {}   # kind name -> number, set by check()


def kind_con(kind):
    return Con("Kind:" + kind.name)


def is_kind(t):
    t = con(t)
    return t is not None and t.name.startswith("Kind:")


def desc(t):
    """Short type code the runtime uses for printing and saving:
    i f s b, L<item>, M<key><value>, K<kind number>. (a thing of a declared kind)."""
    t = prune(t)
    if t.name.startswith("Kind:"):
        return f"K{KIND_IDS[t.name[5:]]}."
    if t.name == "Function":
        return "F"
    if t.name == "Job":
        return "J"
    if t.name == "Ratio":
        return "R"
    if t.name == "Maybe":
        return "?" + desc(t.args[0])
    if t.name.startswith("Money:"):
        cur = CURRENCY[t.name[6:]]
        return f"C{cur['digits']}{cur['name']}."
    return {"Int": "i", "Float": "f", "Text": "s", "Bool": "b"}.get(t.name) or \
        ("L" + desc(t.args[0]) if t.name == "List" else "M" + desc(t.args[0]) + desc(t.args[1]))


def has_tvar(t):
    t = prune(t)
    return isinstance(t, TVar) or any(has_tvar(a) for a in t.args)


def occurs(v, t):
    t = prune(t)
    if t is v:
        return True
    return isinstance(t, Con) and any(occurs(v, a) for a in t.args)


class Clash(Exception):
    pass


PARENT = {}   # kind name -> the kind it is a kind of ("" for none), for kinds that have a parent or children


def is_hier(t):
    """A kind of thing that has a parent or children: a value of it may stand where its parent is expected."""
    return isinstance(t, Con) and t.name.startswith("Kind:") and t.name[5:] in PARENT


def sub_name(a, b):
    """Kind a is kind b or a kind of it."""
    while a:
        if a == b:
            return True
        a = PARENT.get(a, "")
    return False


def sub_kind(s, d):
    return is_hier(s) and is_hier(d) and sub_name(s.name[5:], d.name[5:])


def common_kind(names):
    """The closest kind all of these are kinds of, or None."""
    first = names[0]
    while first:
        if all(sub_name(n, first) for n in names):
            return first
        first = PARENT.get(first, "")
    return None


def cands_fit(cands, b):
    kinds = [c[5:] for c in cands if c.startswith("Kind:")]
    if kinds:
        return len(kinds) == len(cands) and b.name.startswith("Kind:") and all(sub_name(k, b.name[5:]) for k in kinds)
    if b.name == "Ratio":
        return "Float" not in cands
    return b.name in NUMERIC and not ("Float" in cands and b.name == "Int") and "Ratio" not in cands


def settle_cands(cands):
    """The type a value takes from what flowed into it: Float over Int, the common kind of things."""
    kinds = [c[5:] for c in sorted(cands) if c.startswith("Kind:")]
    if kinds:
        common = common_kind(kinds) if len(kinds) == len(cands) else None
        return Con("Kind:" + common) if common else None
    if "Ratio" in cands:
        return None if "Float" in cands else RATIO
    return FLOAT if "Float" in cands else INT


def unify(a, b):
    a, b = prune(a), prune(b)
    if a is b:
        return
    if isinstance(b, TVar) and not isinstance(a, TVar):
        a, b = b, a
    if isinstance(a, TVar):
        if occurs(a, b):
            raise Clash()
        if isinstance(b, TVar):
            b.cands |= a.cands
        elif a.cands and not cands_fit(a.cands, b):
            raise Clash()
        a.ref = b
        return
    if a.name != b.name or len(a.args) != len(b.args):
        raise Clash()
    for x, y in zip(a.args, b.args):
        unify(x, y)


class Constraint:
    def __init__(self, step, line, file, weak=False):
        self.step = step      # step(final) -> True when solved
        self.line = line
        self.file = file
        self.weak = weak      # its fallback is only a guess: use it after every other decision


class Checker:
    def __init__(self, funcs, generic=(), lazy=False):
        self.funcs = funcs
        self.requirements = {} if lazy else funcs.constraints
        self.tvars = []
        self.vars = {}            # (scope, func, name) -> type
        self.kinds = getattr(funcs, "kinds", None)
        kinds = self.kinds.by_name.values() if self.kinds else []
        if lazy:     # a scratch check of one function: types of kinds and functions are made when first used
            self.kind_fields = OnDemand(self.lazy_fields)
            self.params, self.ret = OnDemand(self.lazy_sig("params")), OnDemand(self.lazy_sig("ret"))
        else:
            self.kind_fields = {k.name: {f: self.new() for f in k.fields} for k in kinds}
            if "moment" in self.kind_fields:
                for f, t in self.kind_fields["moment"].items():
                    unify(t, TEXT if f == "weekday" else INT)
            for k in kinds:
                for f, spec in k.field_specs.items():
                    unify(self.kind_fields[k.name][f], self.from_spec(spec))
            for k in kinds:
                if k.parent:
                    for f in self.kinds.by_name[k.parent].fields:
                        unify(self.kind_fields[k.name][f], self.kind_fields[k.parent][f])
            self.params, self.ret = {}, {}
            for sig in funcs.sigs:
                self.signature(sig)
        self.generic = set(generic)   # functions checked again for every use, with that use's types
        self.active = {}              # generic function -> the copy being checked (for recursion)
        self.instances = []
        self.deferred = []
        self.line, self.file = 0, ""
        self.func = None
        self.in_handler = False
        self.site = True
        self.socket_console = True
        self.has_buffers = False
        self.in_job = False       # every 5 minutes, …: no visitor, no request
        self.loops = 0
        self.direct_bot = set()   # functions that use bot words themselves
        self.calls = []           # (caller sig name or None, callee sig, in_handler, line, file)
        self.persist = None
        self.handlers = False
        self.parallel = []        # (work done at the same time, line, file), checked once types are known

    def lazy_fields(self, name):
        k = self.kinds.by_name[name]
        fields = {f: self.new() for f in k.fields}
        if name == "moment":
            for f, t in fields.items():
                unify(t, TEXT if f == "weekday" else INT)
        for f, spec in k.field_specs.items():
            unify(fields[f], self.from_spec(spec))
        if k.parent:
            parent = self.kind_fields[k.parent]
            for f in self.kinds.by_name[k.parent].fields:
                unify(fields[f], parent[f])
        return fields

    def lazy_sig(self, which):
        def make(name):
            by_name = getattr(self.funcs, "_by_name", None)
            if by_name is None or len(by_name) != len(self.funcs.sigs):
                by_name = self.funcs._by_name = {s.name: s for s in self.funcs.sigs}
            self.signature(by_name[name])
            return dict.__getitem__(getattr(self, which), name)
        return make

    def signature(self, sig):
        self.params[sig.name] = [self.new() for _ in sig.params]
        self.ret[sig.name] = self.new() if sig.returns else NOTHING
        for name, t in zip(sig.params, self.params[sig.name]):
            if name in sig.param_kinds:
                unify(t, kind_con(sig.param_kinds[name]))

    # ── helpers ──

    def new(self):
        v = TVar()
        self.tvars.append(v)
        return v

    def fail(self, msg, line=None, file=None):
        raise EngError(maybe_hint(msg), line or self.line, file or self.file)

    def eq(self, a, b, msg):
        try:
            unify(a, b)
        except Clash:
            self.fail(msg() if callable(msg) else msg)

    def defer(self, step, weak=False):
        self.deferred.append(Constraint(step, self.line, self.file, weak))

    def var_type(self, v):
        key = (v.scope, v.func, v.name)
        if key not in self.vars:
            self.vars[key] = self.new()
        return self.vars[key]

    def flow(self, src, dst, what):
        """A value of type src is stored where dst is expected. Int may go into Float."""
        def step(final):
            s, d = prune(src), prune(dst)
            if isinstance(s, Con) and s.name.startswith("Exact:"):
                self.fail(UNROUNDED.format(unit=self.unit(s)))
            if isinstance(s, Con) and isinstance(d, Con) and d.name == "Maybe" and s.name != "Maybe":
                self.flow(s, d.args[0], lambda a, b: what(a, d))     # a value goes where it may also be nothing
                return True
            if isinstance(s, Con) and isinstance(d, Con):
                if not (s.name == "Int" and d.name in ("Float", "Ratio")) and not sub_kind(s, d):
                    self.eq(s, d, lambda: what(s, d))
                return True
            if isinstance(s, Con):
                if s.name in NUMERIC + ("Ratio",) or is_hier(s):
                    if s.name in ("Float", "Ratio") and ({"Float", "Ratio"} - {s.name}) & d.cands:
                        self.fail(what(s, Con(({"Float", "Ratio"} - {s.name}).pop())))
                    d.cands.add(s.name)
                else:
                    self.eq(d, s, lambda: what(s, d))
                return True
            if isinstance(d, Con):
                if (d.name in ("Float", "Ratio") or is_hier(d)) and not final:
                    return False
                if d.name not in ("Float", "Ratio"):
                    self.eq(s, d, lambda: what(s, d))
                return True
            if final:
                self.eq(s, d, lambda: what(s, d))
                return True
            d.cands |= s.cands      # numbers and kinds that reach src reach dst too
            return False
        if not step(False):
            self.defer(step)

    def unit(self, t):
        return "yen" if CURRENCY[t.name[6:]]["digits"] == 0 else "cents"

    def rounded(self, t):
        """Money must be rounded before it is printed, compared, glued or kept."""
        self.when_known(t, lambda c: c.name.startswith("Exact:") and self.fail(UNROUNDED.format(unit=self.unit(c))),
                        lambda: None)

    def numeric(self, t, what, exact=False):
        def step(final):
            c = con(t)
            if c is None:
                if final:
                    self.eq(t, INT, what)
                    return True
                return False
            if c.name not in NUMERIC and not (exact and c.name == "Ratio"):
                self.fail(what() if callable(what) else what)
            return True
        if not step(False):
            self.defer(step)

    def when_known(self, t, decide, default=None, weak=False):
        """Run decide(con) once t is known; at the end use default() if it never becomes known."""
        def step(final):
            c = con(t)
            if c is not None:
                decide(c)
                return True
            if final:
                if default is None:
                    return False
                default()
                return True
            return False
        if not step(False):
            self.defer(step, weak)

    def bot_word(self, what):
        if self.func is not None:
            self.direct_bot.add(self.func.name)
        elif not self.in_handler:
            self.outside_rule(what)

    def outside_rule(self, what):
        if self.in_job:
            self.fail(f'Work on a schedule has no visitor and answers no one, so "{what}" can\'t be used in it. '
                      f'It can change what the app keeps for everyone.')
        self.fail(f'"{what}" only exists inside a rule: "when someone sends ..." or "when someone opens ...".')

    # ── expressions ──

    def expr(self, e):
        e.ty = self.expr_type(e)
        return e.ty

    def expr_type(self, e):
        if isinstance(e, Num):
            return INT
        if isinstance(e, Dec):
            return FLOAT
        if isinstance(e, Text):
            if e.strict_error:
                self.fail(e.strict_error)
            return TEXT
        if isinstance(e, BoolLit):
            return BOOL
        if isinstance(e, Truth):
            return BOOL
        if isinstance(e, Var):
            if e.scope == "user":
                if self.func is not None:
                    self.direct_bot.add(self.func.name)
                elif not self.in_handler:
                    self.outside_rule(e.display)
            return self.var_type(e)
        if isinstance(e, (Msg, Name)):
            self.bot_word(english(e))
            return TEXT
        if isinstance(e, MsgNum):
            self.bot_word(english(e))
            return INT
        if isinstance(e, IsNum):
            return BOOL
        if isinstance(e, Random):
            for x in (e.low, e.high):
                self.eq(self.expr(x), INT, "A random number needs whole numbers on both ends.")
            return INT
        if isinstance(e, OneOf):
            r = self.new()
            for x in e.items:
                self.flow(self.expr(x), r, lambda s, d: f'All choices in "{english(e)}" must be the same kind.')
            return r
        if isinstance(e, RandomItem):
            r = self.new()
            self.eq(self.expr(e.items), ListT(r), lambda: f'"{english(e.items)}" is not a list to pick from.')
            return r
        if isinstance(e, Concat):
            for x in e.parts:
                self.rounded(self.expr(x))
            return TEXT
        if isinstance(e, ListLit):
            el = self.new()
            for x in e.items:
                self.flow(self.expr(x), el, lambda s, d: f'All items of a list must be the same kind, but '
                          f'"{english(e)}" mixes {words(s, True)} and {words(d, True)}.')
            return ListT(el)
        if isinstance(e, EmptyMap):
            k, v = self.new(), self.new()
            self.when_known(k, lambda c: c.name in ("Int", "Text") or
                            self.fail("A table can only be looked up by text or whole numbers."))
            return MapT(k, v)
        if isinstance(e, Bin):
            l, r = self.expr(e.left), self.expr(e.right)
            res = self.new()
            self.arith(e, l, r, res)
            return res
        if isinstance(e, Cmp):
            self.compare(e)
            return BOOL
        if isinstance(e, Logic):
            for a in e.args:
                self.eq(self.expr(a), BOOL, lambda: f'"{english(a)}" is not a yes/no question.')
            return BOOL
        if isinstance(e, Index):
            return self.index(e, target=False)
        if isinstance(e, Slice):
            c = self.expr(e.container)
            for x in (e.start, e.end):
                self.eq(self.expr(x), INT, "Item positions must be whole numbers.")
            r = self.new()
            self.when_known(c, lambda k: self.eq(r, k, "") if k.name in ("List", "Text") else
                            self.fail(f'I can only take items of a list or letters of a text, and '
                                      f'"{english(e.container)}" is {words(k)}.'))
            return r
        if isinstance(e, Lookup):
            k, v = self.new(), self.new()
            self.eq(self.expr(e.table), MapT(k, v),
                    lambda: f'"{english(e.table)}" is {words(e.table.ty)}, not a table, so "{english(e)}" '
                            f'does not work.')
            self.eq(self.expr(e.key), k, lambda: f'The table "{english(e.table)}" is looked up by '
                                                 f'{words(k, True)}, not by {words(e.key.ty, True)}.')
            return v
        if isinstance(e, Call):
            return self.call(e)
        if isinstance(e, Builtin):
            return self.builtin(e)
        if isinstance(e, New):
            if e.kind.members:
                first = e.kind.members[0]
                self.fail(f'A {e.kind.name} is either {english_choices(e.kind.members)}, so make one of those, for '
                          f'example: a new {first}.')
            fields = self.kind_fields[e.kind.name]
            for key in e.kind.fields:
                if key in e.kind.required_fields and not any(name == key for name, _ in e.inits):
                    self.fail(f'To make a new {e.kind.name}, give the required field "{e.kind.field_display[key]}".')
            for key, x in e.inits:
                self.flow(self.expr(x), fields[key],
                          lambda s, d, key=key: f'The {e.kind.field_display[key]} of a {e.kind.name} holds '
                                                f'{words(d)}, so it can\'t be {words(s)}.')
            return kind_con(e.kind)
        if isinstance(e, Field):
            return self.field(e)
        if isinstance(e, ErrorText):
            return TEXT
        if isinstance(e, FromJson):
            t = self.expr(e.expr)
            e.cast = False
            if e.spec[0] == "kind":
                # "pet as a dog" for a thing; for text it reads JSON
                def decide(c):
                    if c.name.startswith("Kind:"):
                        e.cast = True
                        self.thing_of(t, e.expr, e.spec[1], f'"{english(e.expr)}" can\'t be seen as a {e.spec[1].name}')
                    else:
                        self.eq(t, TEXT, lambda: f'Only text can be read as {spec_words(e.spec)}.')
                self.when_known(t, decide, lambda: self.eq(t, TEXT, lambda: f'Only text can be read as '
                                                                              f'{spec_words(e.spec)}.'))
                return self.from_spec(e.spec)
            self.eq(t, TEXT, lambda: f'Only text can be read as {spec_words(e.spec)}.')
            return self.from_spec(e.spec)
        if isinstance(e, Comprehension):
            el = self.each_item(e.var, e.items)
            if e.cond is not None:
                self.eq(self.expr(e.cond), BOOL, lambda: f'"{english(e.cond)}" is not a yes/no question.')
            return ListT(self.expr(e.expr) if e.expr is not None else el)
        if isinstance(e, BestBy):
            el = self.each_item(e.var, e.items)
            self.sortable(self.expr(e.key))
            return el
        if isinstance(e, IsKind):
            self.thing_of(self.expr(e.expr), e.expr, e.kind,
                          f'Only things of a kind can be checked with "is a {e.kind.name}"')
            return BOOL
        if isinstance(e, Lambda):
            params = []
            for p in e.params:
                t = self.new()
                self.vars[("local", e.name, p)] = t
                params.append(t)
            for inner, outer in e.captures:
                self.eq(self.expr(inner), self.expr(outer), "")
            return FnT(self.expr(e.body), params)
        if isinstance(e, Apply):
            return self.apply(e)
        if isinstance(e, Foreign):
            return FnT(self.from_spec(e.ret), [self.from_spec(p) for p in e.params])
        if isinstance(e, Parallel):
            el = self.new()
            it = self.expr(e.items)
            self.eq(it, ListT(el), lambda: f'I can only go through a list here, and "{english(e.items)}" is {words(it)}.')
            out = el
            for lam in (e.value, e.keep):
                if lam is None:
                    continue
                ft = self.expr(lam)
                self.eq(ft.args[1], el, "")
                if lam is e.keep:
                    self.eq(ft.args[0], BOOL, lambda: f'"{english(lam.body)}" is not a yes/no question.')
                else:
                    out = ft.args[0]
            self.parallel.append((e, self.line, self.file))
            return ListT(out)
        if isinstance(e, Background):
            ft = self.expr(e.work)
            self.parallel.append((e, self.line, self.file))
            return JobT(ft.args[0])
        if isinstance(e, Await):
            res, jt = self.new(), self.expr(e.job)
            self.eq(jt, JobT(res), lambda: f'"{english(e.job)}" is {words(jt)}, not background work. Start the work '
                                           f'with: set job to ..., in the background.')
            return res
        if isinstance(e, ToMoney):
            t, res = self.expr(e.expr), self.new()

            def decide(c):
                if c.name == "Int":
                    e.source = "int"
                    self.eq(res, MoneyT(e.currency), "")
                elif c.name == "Float" and isinstance(e.expr, Dec):
                    e.source = "written"
                    e.cents = cents_of(e.expr.value, e.digits)
                    if e.cents is None:
                        self.fail(f'"{english(e)}" has more places after the point than {e.name} have '
                                  f'({e.digits}).')
                    self.eq(res, MoneyT(e.currency), "")
                elif c.name == "Float":
                    e.source = "float"
                    self.eq(res, ExactT(e.currency), "")
                else:
                    self.fail(f'Only a number can be an amount of money, and "{english(e.expr)}" is {words(c)}.')
            self.when_known(t, decide, lambda: (self.eq(t, INT, ""), decide(INT)))
            return res
        if isinstance(e, Nothing):
            t = self.new()
            self.when_known(t, lambda c: c.name.startswith("Kind:") or c.name == "Maybe" or self.fail(
                f'Only things of a kind you described (like "a book has a title") and values written as '
                f'"... or nothing" (like "a phone (text or nothing)") can be nothing, not {words(c)}.'))
            return t
        self.fail(f"internal: unknown expression {e}")

    def thing_of(self, t, x, kind, what):
        """x (of type t) must be a thing related to kind: the kind itself, a kind of it, or one it is a kind of."""

        def decide(c):
            if not c.name.startswith("Kind:") or not (sub_name(c.name[5:], kind.name) or sub_name(kind.name, c.name[5:])):
                self.fail(f'{what}, and "{english(x)}" is {words(c)}.')
        self.when_known(t, decide)

    def from_spec(self, spec):
        if spec[0] == "list":
            return ListT(self.from_spec(spec[1]))
        if spec[0] == "table":
            return MapT(TEXT, self.from_spec(spec[1]))
        if spec[0] == "kind":
            return kind_con(spec[1])
        if spec[0] == "money":
            return MoneyT(spec[1])
        if spec[0] == "maybe":
            return MaybeT(self.from_spec(spec[1]))
        return {"int": INT, "float": FLOAT, "text": TEXT, "bool": BOOL, "ratio": RATIO}[spec[0]]

    def each_item(self, var, items):
        """The type of the items of a list that var goes through."""
        el = self.new()
        it = self.expr(items)
        self.eq(it, ListT(el), lambda: f'I can only go through a list here, and "{english(items)}" is {words(it)}.')
        self.eq(self.target_type(var), el, lambda: f'"{var.display}" already holds something else.')
        return el

    def sortable(self, t):
        self.when_known(t, lambda c: c.name in NUMERIC + ("Text", "Bool", "Ratio") or c.name.startswith("Money:") or self.fail(
            f'I can\'t put {words(c, True)} in order. Sort by a number or a text instead, for example by a field.'))

    def field(self, e):
        o, r = self.expr(e.obj), self.new()

        def decide(c):
            if not c.name.startswith("Kind:"):
                self.fail(f'"{english(e.obj)}" is {words(c)}, so it has no {e.display}.')
            kname = c.name[5:]
            fields = self.kind_fields[kname]
            if e.field not in fields:
                self.fail(f'A {kname} has no {e.display}. It has: '
                          f'{", ".join(self.kinds.by_name[kname].field_display[f] for f in fields)}.')
            e.kind = self.kinds.by_name[kname]
            self.eq(r, fields[e.field], lambda: f'The {e.display} of a {kname} is {words(fields[e.field])}, '
                                                f'not {words(r)}.')
        self.when_known(o, decide)
        return r

    def arith(self, e, l, r, res):
        what = lambda: (f'I can only do arithmetic with numbers, but "{english(e)}" uses {words(l)} '
                        f'and {words(r)}.' + (' To glue texts together use "and then".' if
                                              con(l) is TEXT or con(r) is TEXT else ""))

        def step(final):
            a, b = con(l), con(r)
            if (a is not None and is_money(a)) or (b is not None and is_money(b)):
                if a is None or b is None:
                    if not final:
                        return False
                    self.eq(l if a is None else r, INT, what)
                    a, b = con(l), con(r)
                self.money_arith(e, a, b, res)
                return True
            if (a is not None and a.name == "Ratio") or (b is not None and b.name == "Ratio"):
                if a is None or b is None:
                    if not final:
                        return False
                    self.eq(l if a is None else r, INT, what)
                    a, b = con(l), con(r)
                self.ratio_arith(e, a, b, res)
                return True
            for c in (a, b):
                if c is not None and c.name not in NUMERIC:
                    self.fail(what())
            if a is not None and b is not None:
                both_int = a.name == "Int" and b.name == "Int"
                self.eq(res, INT if both_int else FLOAT, what)
                return True
            if not final:
                return False
            known = a or b
            for t in (l, r):
                if con(t) is None:
                    self.eq(t, known or INT, what)
            return step(False)
        if not step(False):
            self.defer(step)

    def money_arith(self, e, a, b, res):
        """Money keeps whole cents: money plus money, money times a whole number. Anything that can give part
        of a cent (times a decimal, divided by a number) is exact money that must be rounded before use."""
        ma, mb = is_money(a), is_money(b)
        cur = (a if ma else b).name[6:]
        name = CURRENCY[cur]["name"]
        if ma and mb and a.name[6:] != b.name[6:]:
            self.fail(f'"{english(e)}" mixes {words(a, True)} and {words(b, True)}. Work with one currency.')
        exact = a.name.startswith("Exact:") or b.name.startswith("Exact:")
        op = e.op
        if op in "+-":
            if not (ma and mb):
                plain = e.right if ma else e.left
                self.fail(f'Only money can be added to money. Write the amount with its currency: '
                          f'{english(plain, False)} {name}.')
            kind = "exact" if exact else "money"
        elif op == "*":
            if ma and mb:
                self.fail(f'"{english(e)}" multiplies money by money. Multiply money by a number.')
            other = b if ma else a
            if other.name not in NUMERIC:
                self.fail(f'Money can only be multiplied by a number, and "{english(e)}" uses {words(other)}.')
            kind = "exact" if exact or other.name == "Float" else "money"
        elif op == "/":
            if mb and not ma:
                self.fail(f'A number can\'t be divided by money, in "{english(e)}".')
            if ma and mb:
                if exact:
                    self.fail(UNROUNDED.format(unit=self.unit(a)))
                kind = "ratio"
            elif b.name in NUMERIC:
                kind = "exact"
            else:
                self.fail(f'Money can only be divided by a number or by money, and "{english(e)}" uses {words(b)}.')
        else:
            self.fail(f'"{OP_NAMES[op]}" doesn\'t work with money, in "{english(e)}".')
        e.money = kind
        self.eq(res, FLOAT if kind == "ratio" else (ExactT(cur) if kind == "exact" else MoneyT(cur)), "")

    def ratio_arith(self, e, a, b, res):
        """Exact numbers stay exact with exact and whole numbers; a decimal number is never mixed in."""
        other = b if a.name == "Ratio" else a
        if other.name == "Float":
            self.fail(f'"{english(e)}" mixes an exact number with a decimal number. Make the decimal exact '
                      f'(0.5 exactly) or the exact number a decimal (x as a decimal).')
        if other.name not in ("Int", "Ratio"):
            self.fail(f'I can only do arithmetic with numbers, but "{english(e)}" uses {words(other)}.')
        if e.op == "^" and b.name != "Int":
            self.fail(f'An exact number can only be raised to a whole number, in "{english(e)}".')
        if e.op == "%":
            self.fail(f'"mod" doesn\'t work with exact numbers, in "{english(e)}".')
        e.money = "rational"
        self.eq(res, RATIO, "")

    def check_pattern(self, p, whole):
        """A pattern written in the program is checked when compiling."""
        if isinstance(p, Text):
            why = pattern_problem(p.value, whole)
            if why:
                self.fail(f'The pattern "{p.value}" is not understood: {why}.')

    def compare(self, e):
        l, r = self.expr(e.left), self.expr(e.right)
        op = e.op
        bad = lambda: f'I can\'t compare {words(l)} with {words(r)} in "{english(e)}".'
        if op in ("==", "!=") and SECRET in (con(l), con(r)):
            self.eq(r if con(l) is SECRET else l, SECRET if con(l) is con(r) else TEXT, bad)
            return
        if op == "password":
            self.eq(l, TEXT, f'Only text can match a password hash, in "{english(e)}".')
            self.eq(r, TEXT, bad)
            return
        if op in ("pattern", "pattern_in"):
            self.eq(l, TEXT, f'Only text can be matched with a pattern, in "{english(e)}".')
            self.eq(r, TEXT, f'A pattern is text, in "{english(e)}".')
            self.check_pattern(e.right, op == "pattern")
            return
        if op in ("starts", "~="):
            self.eq(l, TEXT, f'Only text can start with something, in "{english(e)}".')
            self.eq(r, TEXT, bad)
            return
        if op == "contains":
            def decide(c):
                if c.name == "Text":
                    e.kind = "text"
                    self.eq(r, TEXT, bad)
                elif c.name == "List":
                    e.kind = "list"
                    self.same_kind(r, c.args[0], bad)
                elif c.name == "Map":
                    e.kind = "map"
                    self.eq(r, c.args[0], bad)
                else:
                    self.fail(f'"{english(e.left)}" is {words(c)}; only texts, lists and tables can contain '
                              f'something.')
            self.when_known(l, decide, lambda: (self.eq(l, TEXT, bad), decide(TEXT)))
            return
        self.rounded(l)
        self.rounded(r)
        if op in (">", "<", ">=", "<="):
            def check(c):
                if c.name not in NUMERIC + ("Text", "Ratio") and not c.name.startswith("Money:"):
                    self.fail(f'Only numbers and texts can be bigger or smaller, in "{english(e)}".')
            self.when_known(l, check)
            self.same_kind(l, r, bad)
            return
        self.same_kind(l, r, bad)

    def same_kind(self, a, b, msg):
        """Equal types, except that whole and decimal numbers may be compared."""
        def step(final):
            x, y = con(a), con(b)
            if x is not None and y is not None:
                pair = {x.name, y.name}
                if not (pair <= set(NUMERIC) or pair <= {"Int", "Ratio"}) and not sub_kind(x, y) and not sub_kind(y, x):
                    self.eq(x, y, msg)
                return True
            if x is not None and x.name not in NUMERIC + ("Ratio",):
                self.eq(b, x, msg)
                return True
            if y is not None and y.name not in NUMERIC + ("Ratio",):
                self.eq(a, y, msg)
                return True
            if final:
                self.eq(a, b, msg)
                return True
            return False
        if not step(False):
            self.defer(step)

    def index(self, e, target):
        c = self.expr(e.container)
        if e.index is not None:
            self.eq(self.expr(e.index), INT, "Item positions must be whole numbers.")
        r = self.new()

        def decide(k):
            if k.name == "List":
                e.kind = "list"
                self.eq(r, k.args[0], "")
            elif k.name == "Text":
                if target:
                    self.fail("Texts can't be changed letter by letter. Build a new text with \"and then\" instead.")
                e.kind = "text"
                self.eq(r, TEXT, "")
            else:
                self.fail(f'I can only take items of a list or letters of a text, and "{english(e.container)}" '
                          f'is {words(k)}.')
        self.when_known(c, decide)
        return r

    def require_operation(self, sig, arg, constraint):
        root, verb, items = constraint

        def check(final):
            t = prune(arg)
            if items and isinstance(t, Con) and t.name == "List":
                t = prune(t.args[0])
            elif items and isinstance(t, Con):
                self.fail(f'Call to "{sig.display}" requires a list whose items support "{verb}" on "{root}".')
            if isinstance(t, TVar):
                if not final:
                    return False
                self.fail(f'Call to "{sig.display}" needs a known type supporting "{verb}" on "{root}".')
            if not is_kind(t) or not sub_name(t.name[5:], root):
                self.fail(f'Call to "{sig.display}": {words(t)} does not support "{verb}" on "{root}".')
            return True

        if not check(False):
            self.defer(check)

    def call(self, e):
        sig = e.func
        # Queue the call-site check before instantiation adds constraints from the body.
        arg = None
        if sig.name in self.requirements:
            arg = self.expr(e.args[0])
            self.require_operation(sig, arg, self.requirements[sig.name])
        if sig.name in self.generic:
            sig = e.func = self.active.get(sig.name) or self.instantiate(sig)
        for a, p in zip(e.args, self.params[sig.name]):
            self.flow(arg if arg is not None else self.expr(a), p, lambda s, d: f'"{sig.display}" got {words(s)} for a value that is '
                                                    f'{words(d)} elsewhere.')
        self.calls.append((self.func.name if self.func else None, sig, "job" if self.in_job else self.in_handler,
                           self.line, self.file))
        return self.ret[sig.name]

    def apply(self, e):
        f = self.expr(e.fn)
        params, ret = [self.new() for _ in e.args], self.new()
        n = len(e.args)
        hint = "" if isinstance(e.fn, Var) else (" To use a function value right where it is written, put it in "
                                               "brackets: (a function that turns x into x plus 1) applied to 3.")
        self.eq(f, FnT(ret, params), lambda: f'"{english(e.fn)}" is {words(f)}, so it can\'t be applied to '
                                            f'{"one value" if n == 1 else f"{n} values"}.' +
                (hint if not is_fn(f) else ""))
        for a, p in zip(e.args, params):
            self.flow(self.expr(a), p, lambda s, d: f'"{english(e.fn)}" takes {words(d)} here, not {words(s)}.')
        return ret

    def instantiate(self, sig):
        """A copy of a generic function for one place where it is used."""
        inst = FuncSig(f"{sig.name}_v{len(self.instances)}", sig.display, sig.pattern, sig.params, sig.returns,
                       sig.line, sig.file, clone_body(sig.body, sig.name, f"{sig.name}_v{len(self.instances)}"),
                       param_kinds=sig.param_kinds, origin=sig)
        self.signature(inst)
        self.instances.append(inst)
        saved = self.func, self.loops, self.line, self.file, self.in_handler, self.in_job
        self.active[sig.name] = inst
        self.in_handler = self.in_job = False
        self.function(inst)
        del self.active[sig.name]
        self.func, self.loops, self.line, self.file, self.in_handler, self.in_job = saved
        return inst

    def builtin(self, e):
        n, args = e.name, e.args
        ts = [self.expr(a) for a in args]
        a0 = ts[0] if ts else None
        sub = english(args[0], False) if args else ""
        num_msg = lambda: f'"{english(e)}" needs a number, but "{sub}" is {words(a0)}.'
        if n in ("link_nonce", "account_link_origin"):
            return TEXT
        if n in ("link_digest", "link_stage"):
            self.eq(a0, TEXT, "An account link token is text.")
            return TEXT
        if n in ("buffer_read_int", "buffer_read_float", "buffer_write_int", "buffer_write_float"):
            self.has_buffers = True
            value = FLOAT if n.endswith("_float") else INT
            for t, want in zip(ts, [BUFFER, INT, INT, TEXT, value]):
                self.eq(t, want, "A binary field needs a byte buffer, whole-number width and position, byte order and a matching value.")
            return value if n.startswith("buffer_read_") else BUFFER

        if n.startswith("sock_"):
            if not self.socket_console or not sys.platform.startswith("linux"):
                self.fail("Loopback sockets need a Linux console program.")
            self.has_buffers = True
            for i, arg in enumerate(ts):
                want = BUFFER if (n, i) in (("sock_send", 1), ("sock_datagram", 2)) else INT
                self.eq(arg, want, "Socket send needs a byte buffer." if want == BUFFER else "Socket argument must be a whole number.")
            return BUFFER if n == "sock_receive" else INT

        if n == "c_packet":
            self.has_buffers = True
            for t, want in zip(ts, [BUFFER, INT, FLOAT, TEXT, TEXT]):
                self.eq(t, want, "A C packet needs a whole-number tag, a decimal scale and a byte buffer.")
            return BUFFER
        if n in ("buffer_new", "buffer_get", "buffer_slice", "buffer_set"):
            self.has_buffers = True
            for i, t in enumerate(ts):
                if i == 0 and n != "buffer_new":
                    self.eq(t, BUFFER, "This operation needs a byte buffer.")
                else:
                    self.eq(t, INT, "Byte buffer sizes, positions and values must be whole numbers.")
            return INT if n == "buffer_get" else BUFFER
        if n in ("graph_copy", "graph_snapshot"):
            return a0
        if n == "length":
            def decide(c):
                if c.name not in ("Text", "List", "Map"):
                    self.fail(f'Only texts, lists and tables have a length, and "{sub}" is {words(c)}.')
            self.when_known(a0, decide)
            return INT
        if n in ("sum", "average", "largest", "smallest"):
            el = self.new()
            self.eq(a0, ListT(el), lambda: f'"{english(e)}" needs a list, but "{sub}" is {words(a0)}.')
            if is_money(el):
                return ExactT(con(el).name[6:]) if n == "average" else el
            if con(el) is RATIO:
                return RATIO
            msg = lambda: f'I can only add up numbers, and "{sub}" holds {words(el, True)}.'
            if n == "average" and con(el) is None:
                res = self.new()      # decimal for numbers, money still to be rounded for money

                def decide(c):
                    if c.name.startswith("Money:"):
                        self.eq(res, ExactT(c.name[6:]), "")
                    elif c.name == "Ratio":
                        self.eq(res, RATIO, "")
                    elif c.name in NUMERIC:
                        self.eq(res, FLOAT, "")
                    else:
                        self.fail(msg())
                self.when_known(el, decide, lambda: (self.eq(el, INT, msg), decide(INT)))
                return res
            if n in ("sum", "average"):
                self.when_known(el, lambda c: c.name in NUMERIC + ("Ratio",) or c.name.startswith("Money:") or
                                self.fail(msg()),
                                lambda: self.eq(el, INT, msg))
            return FLOAT if n == "average" else el
        if n == "sqrt":
            self.numeric(a0, num_msg)
            return FLOAT
        if n in ("abs", "squared"):
            self.numeric(a0, num_msg, exact=True)
            return a0
        if n == "to_exact":
            def decide(c):
                if c.name == "Float" and not isinstance(e.args[0], Dec):
                    self.fail(f'Only a written number can become exact: 0.1 exactly. "{sub}" is a decimal number '
                              f'the program worked out, and it is already rounded.')
                if c.name not in ("Int", "Float", "Text", "Ratio"):
                    self.fail(f'{words(c).capitalize()} can\'t become an exact number.')
            self.when_known(a0, decide)
            return RATIO
        if n in ("round", "round_up", "round_down"):
            if is_money(a0):
                return MoneyT(con(a0).name[6:])
            if con(a0) is not None:
                self.numeric(a0, num_msg, exact=True)
                return INT
            res = self.new()          # whole cents for money, a whole number for numbers

            def decide(c):
                if c.name.startswith(("Money:", "Exact:")):
                    self.eq(res, MoneyT(c.name[6:]), "")
                elif c.name in NUMERIC + ("Ratio",):
                    self.eq(res, INT, "")
                else:
                    self.fail(num_msg())
            self.when_known(a0, decide, lambda: (self.eq(a0, INT, num_msg), decide(INT)))
            return res
        if n == "ui_list":
            self.eq(a0, ListT(self.new()), lambda: f'"{english(e)}" needs a list, but "{sub}" is {words(a0)}.')
            return TEXT
        if n.startswith("ui_"):
            for t in ts:
                self.eq(t, TEXT, lambda: f'"{english(e)}" needs text, but "{sub}" is {words(a0)}.')
            return TEXT
        if n == "password_hash":
            self.eq(a0, TEXT, lambda: f'Only text can be hashed as a password, and "{sub}" is {words(a0)}.')
            return TEXT
        if n in NUMBER_FORMATS or n == "chart_value":    # a number; money too with thousands separators and in a chart
            msg = (lambda: f'A chart shows numbers, and "{sub}" is {words(a0)}.') if n == "chart_value" else num_msg
            def step(final, a0=a0, n=n, msg=msg):
                c = con(a0)
                if c is None:
                    if final:
                        self.eq(a0, INT, msg)
                    return final
                if c.name not in NUMERIC and not (n in ("thousands", "chart_value") and c.name.startswith("Money:")):
                    self.fail(msg())
                return True
            if not step(False):
                self.defer(step)
            return TEXT
        if n in ("unicode_nfc", "unicode_lower", "unicode_upper", "unicode_grapheme_count"):
            self.eq(a0, TEXT, lambda: f'"{english(e)}" needs text, but "{sub}" is {words(a0)}.')
            return INT if n == "unicode_grapheme_count" else TEXT
        if n in ("upper", "lower", "trim", "path_part"):
            self.eq(a0, TEXT, lambda: f'"{english(e)}" needs text, but "{sub}" is {words(a0)}.')
            return TEXT
        if n in ("words", "lines", "letters", "split"):
            for t in ts:
                self.eq(t, TEXT, lambda: f'"{english(e)}" needs text, but "{sub}" is {words(a0)}.')
            return ListT(TEXT)
        if n == "join":
            self.eq(a0, ListT(self.new()), lambda: f'Only lists can be joined, and "{sub}" is {words(a0)}.')
            self.eq(ts[1], TEXT, "What goes between the items must be text.")
            return TEXT
        if n == "or_else":
            inner = self.new()
            self.eq(a0, MaybeT(inner), lambda: f'"{english(e.args[0])}" is {words(a0)}, which can\'t be nothing, so '
                                               f'it needs no "defaulting to".')
            self.flow(ts[1], inner, lambda s, d: f'"{english(e)}" needs {words(d)} after "defaulting to", '
                                                 f'not {words(s)}.')
            return inner
        if n.startswith("json_") and n[5:] in JSON_WANTS:
            for t in ts:
                self.eq(t, TEXT, lambda: f'"{english(e)}" needs a path and JSON, both text.')
            return {"text": TEXT, "int": INT, "float": FLOAT, "bool": BOOL, "json": TEXT, "items": ListT(TEXT),
                    "keys": ListT(TEXT), "shape": TEXT, "texts": ListT(TEXT), "ints": ListT(INT),
                    "floats": ListT(FLOAT)}[n[5:]]
        if n in DATE_BUILTINS:
            for t, want in zip(ts, DATE_BUILTINS[n]):
                self.eq(t, want, lambda want=want: f'"{english(e)}" needs a date (text like "2026-12-01") and a whole number.'
                        if want is INT else f'"{english(e)}" works with dates written as text, like "2026-12-01".')
            for k, arg in enumerate(e.args):     # a date written in the program is checked when compiling
                if isinstance(arg, Text) and (k == 0 or n.endswith("_between")) and n != "date_read":
                    if _parse_moment(arg.value) is None:
                        self.fail(f'The date "{arg.value}" is not understood. Write it like 2026-12-01 or '
                                  '2026-12-01T10:30:00.')
            return INT if n.endswith("_between") else TEXT
        if n in ("pattern_all", "pattern_replace"):
            for t in ts:
                self.eq(t, TEXT, lambda: f'"{english(e)}" works with texts only.')
            self.check_pattern(e.args[0 if n == "pattern_all" else 1], False)
            return ListT(TEXT) if n == "pattern_all" else TEXT
        if n == "replace":
            for t in ts:
                self.eq(t, TEXT, lambda: f'"{english(e)}" works with texts only.')
            return TEXT
        if n in ("to_int", "to_float"):
            def decide(c):
                if c.name.startswith("Money:") and n == "to_float":
                    return
                if c.name not in ("Text", "Int", "Float", "Ratio"):
                    self.fail(f'{words(c).capitalize()} can\'t be turned into a number.')
            self.when_known(a0, decide)
            return INT if n == "to_int" else FLOAT
        if n in ("owned_acl", "workspace_acl"):
            for t in ts[1:]:
                self.eq(t, TEXT, "An owned record route uses text configuration.")
            return a0
        if n in ("api_resource", "api_typed", "api_owned", "api_workspace"):
            return TEXT
        if n in ("to_text", "to_json", "api_data"):
            self.rounded(a0)
            return TEXT
        if n == "api_schema":
            return TEXT
        if n == "is_number":
            self.eq(a0, TEXT, lambda: f'Only text can be checked for being a number, and "{sub}" is {words(a0)}.')
            return BOOL
        if n in ("file_text", "file_exists"):
            self.eq(a0, TEXT, "A file name must be text in quotes.")
            return TEXT if n == "file_text" else BOOL
        if n == "arguments":
            return ListT(TEXT)
        if n == "now":
            return kind_con(self.kinds.by_name["moment"])
        if n in ("timestamp", "millis", "exit_code"):
            return INT
        if n == "new_id":
            return TEXT
        if n == "new_id_like":
            self.eq(a0, TEXT, lambda: f'What comes before a new id is text, like "ZK-", but "{sub}" is {words(a0)}.')
            return TEXT
        if n in ("sin", "cos", "tan", "log"):
            self.numeric(a0, num_msg)
            return FLOAT
        if n == "random_float":
            for t in ts:
                self.numeric(t, "A random decimal needs numbers on both ends.")
            return FLOAT
        if n == "setting":
            return SECRET
        if n == "email":
            for t in ts:
                self.eq(t, TEXT, "An email address, subject and body must be text.")
            return INT
        if n in ("fetch_header", "post_header"):
            self.eq(ts[0 if n == "fetch_header" else 1], TEXT, "An address must be text in quotes.")
            if con(ts[-1]) is not SECRET:
                self.eq(ts[-1], TEXT, "A request header value must be text or a setting.")
            return TEXT
        if n in ("code", "env", "fetch", "fetch_with", "run_output", "run"):
            self.eq(a0, TEXT, lambda: f'"{english(e)}" needs text, but "{sub}" is {words(a0)}.')
            return INT if n in ("code", "run") else TEXT
        if n == "char":
            self.eq(a0, INT, "A letter code must be a whole number.")
            return TEXT
        if n == "position":
            for t in ts:
                self.eq(t, TEXT, lambda: f'"{english(e)}" works with texts only.')
            return INT
        if n in ("post", "post_with"):
            self.eq(ts[1], TEXT, "An address must be text in quotes.")
            return TEXT
        if n in ("pad", "pad_left", "repeat_text", "decimals"):
            if n == "repeat_text":
                self.eq(a0, TEXT, lambda: f'Only text can be repeated, and "{sub}" is {words(a0)}.')
            if n == "decimals":
                self.numeric(a0, num_msg, exact=True)
            self.eq(ts[1], INT, "The width or number of decimals must be a whole number.")
            return TEXT
        if n == "cancel_pending":
            self.eq(a0, JobT(self.new()), "Only background work can be cancelled.")
            return INT
        if n == "wait":
            self.numeric(a0, "How long to wait must be a number.")
            return INT
        if n == "known":
            self.eq(a0, MapT(ts[1], self.new()), lambda: f'"{sub}" is not a table.')
            return BOOL
        if n == "raise_record":
            self.when_known(ts[1], lambda c: c.name.startswith("Kind:") or self.fail("An error payload must be a record."))
            return INT
        if n == "catch_record":
            return kind_con(self.kinds.by_name[args[0].value])
        if n in ("kind_name", "error_kind"):
            return TEXT
        if n == "mfa_refresh":
            return INT
        if n in ("web_is", "every", "web_csrf", "oidc_current"):
            return BOOL
        if n == "enable_uploads":
            return INT
        if n == "https":
            if not self.site:
                self.fail("HTTPS needs a site or an app with a request rule.")
            return INT
        if n in ("signin_allowed", "signin_result"):
            self.eq(a0, TEXT, "The sign-in name must be text.")
            return BOOL if n == "signin_allowed" else INT
        if n == "form_token":
            if not self.site:
                self.fail('"the form token" works inside a site or app request.')
            self.bot_word("the form token")
            return TEXT
        if n == "visitor_zone":
            if not self.site:
                self.fail('"their time zone" works inside a site or app request.')
            self.bot_word("their time zone")
            return TEXT
        if n == "has_upload":
            return BOOL
        if n == "keep_upload":
            return TEXT
        if n == "form_choice":
            self.eq(ts[1], ListT(TEXT), "Choice options must be texts.")
            return TEXT
        if n == "app_piece":          # a part of an app's screen, drawn as HTML (plainc/app.py makes these)
            self.eq(ts[1], ListT(TEXT), "internal: the parts of an app piece are texts")
            return TEXT
        if n == "serve_files":
            self.eq(a0, TEXT, lambda: f'The folder in "{english(e)}" is text, like "public".')
            return INT
        if n == "app_name":
            return INT
        if n in ("as_one_undo", "indexed_undo"):
            return INT
        if n == "new_visit":
            self.bot_word("start a new visit")
            return INT
        if n in ("request_body", "request_header", "web_status", "web_signature"):
            what = {"request_body": "the body of the request", "request_header": "the header",
                    "web_status": "reply with status", "web_signature": "verifying the signature"}[n]
            if not self.site:
                self.fail(f'"{what}" works inside a site or app request.')
            self.bot_word(what)
            if n == "web_signature":
                if con(ts[1]) is not SECRET:
                    self.eq(ts[1], TEXT, "The signature key must be text.")
                return BOOL
            return INT if n == "web_status" else TEXT
        if n in ("body_form_valid", "body_form_has"):
            return BOOL
        if n == "body_form_value":
            return TEXT
        if n in ("form_value", "request_path", "redirect"):
            self.bot_word({"form_value": "the form field", "request_path": "the request path",
                           "redirect": "go to"}[n])
            if args:
                self.eq(a0, TEXT, lambda: f'"{english(e)}" needs text, but "{sub}" is {words(a0)}.')
            return INT if n == "redirect" else TEXT
        if n == "html":
            self.rounded(a0)
            return TEXT
        if n == "fill":
            self.eq(a0, TEXT, lambda: f'Only text can be filled in, and "{sub}" is {words(a0)}.')
            self.eq(ts[1], MapT(TEXT, self.new()), lambda: f'"{english(e.args[1])}" must be a table from texts to values.')
            return TEXT
        if n in ("db_rows", "db_keep", "db_keep_pair", "db_indexes"):          # the app keeps shards in the database "ops.db"
            for t in ts:
                self.eq(t, TEXT, "A database file, its table and the rows are text.")
            return TEXT if n == "db_rows" else INT
        if n in ("redis_get", "redis_set", "redis_delete"):
            number_at = (3, 4) if n == "redis_set" else (2,)
            for i, t in enumerate(ts):
                if i in number_at:
                    self.eq(t, INT, "Redis TTL and timeout must be whole milliseconds.")
                else:
                    self.eq(t, TEXT, "Redis endpoint, key, value and password must be text.")
            return MaybeT(TEXT) if n == "redis_get" else INT
        if n == "db_page":
            for t in ts[:5]:
                self.eq(t, TEXT, "Page names and the filter value must be text.")
            if len(ts) == 7:
                self.when_known(ts[5], lambda t: t.name in ("Int", "Float", "Text")
                                or self.fail("A page sort cursor must be a number or text."))
                self.eq(ts[6], INT, "A page key cursor must be a whole number.")
            return TEXT
        if n == "db_query":
            for t in ts[:2]:
                self.eq(t, TEXT, "The query and the database file must be text in quotes.")
            for t in ts[2:]:
                self.when_known(t, lambda c: c.name in ("Int", "Float", "Text", "Bool") or c.name.startswith("Money:")
                                or self.fail("A value for a query must be a number, text, yes/no or money."))
            return TEXT
        self.fail(f"internal: unknown builtin {n}")

    # ── statements ──

    def target_type(self, t):
        if isinstance(t, Var):
            t.ty = self.expr(t)
            return t.ty
        if isinstance(t, Index):
            t.ty = self.index(t, target=True)
            return t.ty
        return self.expr(t)

    def stored(self, s, d):
        return f'{words(s).capitalize()} can\'t be stored where {words(d)} is kept.'

    def block(self, body):
        for s in body:
            self.line, self.file = getattr(s, "line", self.line), getattr(s, "file", self.file)
            self.stmt(s)

    def stmt(self, s):
        if isinstance(s, Assign):
            tt = self.target_type(s.target)
            vt = self.expr(s.expr)
            self.flow(vt, tt, lambda a, b: f'"{english(s.target)}" holds {words(b)}, so it can\'t become '
                                           f'{words(a)}.' + (' Write the first value as a decimal, for example 0.0.'
                                                             if con(a) is FLOAT and con(b) is INT else ""))
        elif isinstance(s, AddTo):
            self.add_to(s)
        elif isinstance(s, (Print, WriteFile)):
            if isinstance(s, WriteFile):
                self.eq(self.expr(s.path), TEXT, "A file name must be text in quotes.")
            for p in s.parts:
                self.rounded(self.expr(p))
        elif isinstance(s, Reply):
            self.bot_word("reply")
            for p in s.parts:
                self.rounded(self.expr(p))
            for b in s.buttons:
                self.eq(self.expr(b), TEXT, "Button labels must be text in quotes.")
        elif isinstance(s, Repeat):
            self.eq(self.expr(s.count), INT, "The number of times must be a whole number.")
            self.loop(s.body)
        elif isinstance(s, While):
            self.eq(self.expr(s.cond), BOOL, lambda: f'"{english(s.cond)}" is not a yes/no question.')
            self.loop(s.body)
        elif isinstance(s, ForEach):
            items, var = self.expr(s.items), self.target_type(s.var)

            def decide(c):
                if c.name == "List":
                    s.kind = "list"
                    self.eq(var, c.args[0], lambda: f'"{s.var.display}" already holds {words(var)}.')
                elif c.name == "Text":
                    s.kind = "text"
                    self.eq(var, TEXT, lambda: f'"{s.var.display}" already holds {words(var)}.')
                elif c.name == "Map":
                    s.kind = "map"
                    self.eq(var, c.args[0], lambda: f'"{s.var.display}" already holds {words(var)}.')
                else:
                    self.fail(f'I can only go through a list, a text or a table, and "{english(s.items)}" is '
                              f'{words(c)}.')
            self.when_known(items, decide)
            self.loop(s.body)
        elif isinstance(s, ForRange):
            self.eq(self.target_type(s.var), INT, lambda: f'"{s.var.display}" already holds something else.')
            for x in (s.start, s.end):
                self.eq(self.expr(x), INT, "Counting goes from one whole number to another.")
            self.loop(s.body)
        elif isinstance(s, If):
            self.eq(self.expr(s.cond), BOOL, lambda: f'"{english(s.cond)}" is not a yes/no question.')
            self.block(s.then)
            self.block(s.else_ or [])
        elif isinstance(s, (Break, Continue)):
            if not self.loops:
                self.fail(f'"{"stop the loop" if isinstance(s, Break) else "skip to the next one"}" only works '
                          f'inside a repeat or "for every".')
        elif isinstance(s, Exit):
            pass
        elif isinstance(s, Return):
            self.give_back(s)
        elif isinstance(s, RemoveValue):
            items, v = self.expr(s.items), self.expr(s.value)
            el = self.new()
            self.eq(items, ListT(el), lambda: f'I can only remove things from a list, and "{english(s.items)}" is '
                                              f'{words(items)}.')
            self.same_kind(v, el, lambda: f'"{english(s.items)}" holds {words(el, True)}, not {words(v, True)}.')
        elif isinstance(s, RemoveAt):
            items = self.expr(s.items)
            self.eq(items, ListT(self.new()), lambda: f'"{english(s.items)}" is not a list.')
            self.eq(self.expr(s.index), INT, "Item positions must be whole numbers.")
        elif isinstance(s, RemoveKey):
            self.eq(self.expr(s.table), MapT(self.expr(s.key), self.new()), lambda: f'"{english(s.table)}" is '
                                                                                     f'not a table.')
        elif isinstance(s, CopyFile):
            for p in s.args[:2]:
                self.eq(self.expr(p), TEXT, "A file name must be text in quotes.")
            for p in s.args[2:]:
                self.eq(self.expr(p), INT, "Byte counts must be whole numbers.")
        elif isinstance(s, DeleteFile):
            self.eq(self.expr(s.path), TEXT, "A file name must be text in quotes.")
        elif isinstance(s, Sort) and s.key is not None:
            self.each_item(s.var, s.items)
            self.sortable(self.expr(s.key))
        elif isinstance(s, Try):
            from .core import is_as_one
            if is_as_one(s) and cancels_work(s.body, set()):
                self.fail("Cancellation cannot be undone in one change.")
            self.block(s.body)
            self.block(s.handler or [])
        elif isinstance(s, Eval):
            self.expr(s.expr)
        elif isinstance(s, Fail):
            for p in s.parts:
                self.expr(p)
        elif isinstance(s, (Sort, Reverse)):
            el = self.new()
            items = self.expr(s.items)
            self.eq(items, ListT(el), lambda: f'Only lists can be sorted or reversed, and "{english(s.items)}" '
                                              f'is {words(items)}.')
            if isinstance(s, Sort):
                self.when_known(el, lambda c: c.name in NUMERIC + ("Text", "Bool", "Ratio") or c.name.startswith("Money:") or
                                self.fail(f'I can\'t sort {words(c, True)}.'))
        elif isinstance(s, Ask):
            if self.in_handler:
                self.fail('"ask" waits for someone typing in a terminal, so it can\'t be used in a bot.')
            self.expr(s.prompt)
            t = self.target_type(s.target)
            self.when_known(t, lambda c: c.name in ("Text", "Int", "Float") or self.fail(
                f'An answer can be text or a number, not {words(c)}.'), lambda: self.eq(t, TEXT, ""), weak=True)
        elif isinstance(s, CallStmt):
            self.expr(s.call)
        elif isinstance(s, Persist):
            self.eq(self.expr(s.path), TEXT, "A file name must be text in quotes.")
            self.persist = s
        elif isinstance(s, Handler):
            job = isinstance(s.cond, Builtin) and s.cond.name == "every"
            self.handlers = True
            self.in_handler, self.in_job = not job, job
            self.eq(self.expr(s.cond), BOOL, "")
            self.block(s.body)
            self.in_handler = self.in_job = False
        elif isinstance(s, FuncDef):
            if s.sig.name not in self.generic:
                self.function(s.sig)
        else:
            self.fail(f"internal: unknown statement {s}")

    def loop(self, body):
        self.loops += 1
        self.block(body)
        self.loops -= 1

    def add_to(self, s):
        tt, vt = self.target_type(s.target), self.expr(s.expr)
        msg = lambda a, b: f'I can\'t add {words(a)} to "{english(s.target)}", which is {words(b)}.'

        def as_kind(kind):
            s.kind = kind
            if kind == "num":
                self.numeric(vt, lambda: msg(vt, tt), exact=True)
                self.flow(vt, tt, msg)
            elif kind == "list":
                el = self.new()
                self.eq(tt, ListT(el), lambda: msg(vt, tt))
                self.flow(vt, el, lambda a, b: f'"{english(s.target)}" is a list of {words(b, True)}, so '
                                               f'{words(a)} can\'t go into it.{joined_in_fields(s.expr)}')
            else:
                self.eq(vt, TEXT, lambda: msg(vt, tt))

        def step(final):
            t = prune(tt)
            if isinstance(t, Con):
                if t.name in NUMERIC + ("Ratio",):
                    as_kind("num")
                elif t.name == "List":
                    as_kind("list")
                elif t.name == "Text":
                    as_kind("text")
                else:
                    self.fail(msg(vt, tt))
                return True
            if t.cands:
                as_kind("num")
                return True
            v = con(vt)
            if v is not None and (v.name in NUMERIC or s.create or final):
                as_kind("num" if v.name in NUMERIC else "list")
                return True
            if final:
                as_kind("num")
                return True
            return False
        if not step(False):
            self.defer(step)

    def return_message(self, sig, fallback):
        contract = self.funcs.contracts.get(sig.name)
        if not contract:
            return fallback
        return lambda a, b: f'Contract "{contract[0]}": "{sig.display}" gives back {words(a)}, expected {words(b)}.'

    def give_back(self, s):
        if self.func is None:
            self.fail('"give back" only works inside a definition that starts with "to find".')
        if not self.func.returns:
            if s.expr is not None:
                self.fail(f'"{self.func.display}" is a command, so it can\'t give back a value. '
                          f'Start the definition with "to find" to make it give back a value.')
            return
        if s.expr is None:
            self.fail(f'"{self.func.display}" has to give back a value, for example: give back the total.')
        self.flow_return(self.expr(s.expr))

    def flow_return(self, ty):
        self.flow(ty, self.ret[self.func.name],
                  self.return_message(self.func, lambda a, b:
                                      f'"{self.func.display}" gives back {words(a)} here and {words(b)} elsewhere.'))

    def function(self, sig):
        self.func = sig
        for name, t in zip(sig.params, self.params[sig.name]):
            self.vars[("local", sig.name, name)] = t
        saved = self.loops
        self.loops = 0
        self.block(sig.body)
        self.loops = saved
        result = self.vars.get(("local", sig.name, "result"))
        if sig.returns:
            gives = any(isinstance(x, Return) and x.expr is not None for x in walk(sig.body))
            if result is not None:
                self.flow(result, self.ret[sig.name],
                          self.return_message(sig, lambda a, b:
                                              f'The result of "{sig.display}" is {words(a)} but it gives back {words(b)}.'))
            elif not gives:
                self.fail(f'"{sig.display}" never gives back a value. Add "give back ..." or '
                          f'"the result is ...".', sig.line, sig.file)
        self.func = None

    # ── solving ──

    def solve(self):
        while True:
            progress = True
            while progress:
                progress = False
                for c in list(self.deferred):
                    self.line, self.file = c.line, c.file
                    if c.step(False):
                        self.deferred.remove(c)
                        progress = True
            # numbers whose kind was only seen through stored values
            bound = False
            for v in self.tvars:
                p = prune(v)
                if isinstance(p, TVar) and p.cands:
                    settled = settle_cands(p.cands)
                    if settled is None:
                        names = sorted(c[5:] if c.startswith("Kind:") else words(Con(c)) for c in p.cands)
                        self.fail(f'{" and ".join(names)} are different kinds of things, so they can\'t be kept in '
                                  f'one place. Describe a kind they are all kinds of, for example: '
                                  f'a {names[0]} is a kind of thing.')
                    p.ref = settled
                    bound = True
            if bound:
                continue
            if not self.deferred:
                break
            done = False
            for c in sorted(self.deferred, key=lambda c: c.weak):
                self.line, self.file = c.line, c.file
                if c.step(True):
                    self.deferred.remove(c)
                    done = True
                    break
            if not done:
                c = self.deferred[0]
                self.fail("I can't tell what kind of value this is. Give it a value first.", c.line, c.file)
        for v in self.tvars:
            if isinstance(prune(v), TVar):
                prune(v).ref = INT

    def settle(self):
        """Solve what can be solved without guessing (used to find generic functions)."""
        progress = True
        while progress:
            progress = False
            for c in list(self.deferred):
                if c.step(False):
                    self.deferred.remove(c)
                    progress = True

    def check_bot_calls(self):
        uses = set(self.direct_bot)
        changed = True
        while changed:
            changed = False
            for caller, callee, _, _, _ in self.calls:
                if caller and callee.name in uses and caller not in uses:
                    uses.add(caller)
                    changed = True
        for sig in self.funcs.sigs + self.instances:
            sig.uses_bot = sig.name in uses
        for caller, callee, in_handler, line, file in self.calls:
            if caller is None and in_handler == "job" and callee.name in uses:
                self.fail(f'"{callee.display}" uses the visitor or answers them, and work on a schedule has no '
                          f'visitor.', line, file)
            if caller is None and not in_handler and callee.name in uses:
                self.fail(f'"{callee.display}" answers Telegram messages, so it can only be used inside a '
                          f'"when someone sends ..." rule.', line, file)
        if self.persist is not None and not self.handlers:
            self.fail('"Remember everything in" works only in bots, programs with "when someone sends ..." rules.',
                      self.persist.line, self.persist.file)


SIDE_EFFECTS = {Print: "say something", Reply: "reply", WriteFile: "write to a file", CopyFile: "copy a file", DeleteFile: "delete a file",
                Ask: "ask the user", Persist: "save the memory", Exit: "stop the program"}
CHANGES = (Assign, AddTo, RemoveValue, RemoveAt, RemoveKey, Sort, Reverse)


def root_var(x):
    """The name a target belongs to: the guests for item 2 of the guests."""
    while True:
        if isinstance(x, Var):
            return x
        if isinstance(x, Index):
            x = x.container
        elif isinstance(x, Lookup):
            x = x.table
        elif isinstance(x, Field):
            x = x.obj
        else:
            return None


def cancels_work(body, seen):
    """Follow named calls too: undoing data cannot put a job back in the queue."""
    for stmt in walk_stmts(body):
        for top in stmt_exprs(stmt):
            for x in walk_expr(top):
                if isinstance(x, Builtin) and x.name == "cancel_pending":
                    return True
                if isinstance(x, Call) and x.func.name not in seen:
                    seen.add(x.func.name)
                    if cancels_work(x.func.body, seen):
                        return True
                    if x.func.dispatch and any(cancels_work(v.body, seen) for v, _ in x.func.dispatch[1]):
                        return True
    return False


def check_parallel(checker, prog):
    """Work done at the same time may only work out values: nothing it does may be seen outside of it.
    So it may not print, ask, write files or run commands, and it may not change names, lists, tables or
    things that existed before it started. Work in the background also may not read shared names: the
    program goes on and may change them meanwhile (what it uses from outside is copied when it starts)."""
    pure = {}           # function name -> what it does that is seen outside, or ""
    background = [False]

    def in_expr(e):
        for x in walk_expr(e):
            if isinstance(x, Builtin) and x.name == "cancel_pending":
                return "cancel background work"
            if isinstance(x, Builtin) and x.name == "c_packet":
                return "call a C packet function"
            if isinstance(x, Builtin) and x.name in ("run", "run_output"):
                return "run a command"
            if isinstance(x, Builtin) and x.name in ("redis_get", "redis_set", "redis_delete"):
                return "use Redis"
            if isinstance(x, Call):
                why = in_func(x.func)
                if why:
                    return f'{why} in "{x.func.display}"'
            if isinstance(x, Apply):
                why = in_values()
                if why:
                    return why
        return ""

    def in_values():
        """A function value could be any of those written in the program."""
        if "" not in pure:
            pure[""] = ""
            for lam in lambdas_in(prog):
                pure[""] = in_expr(lam.body)
                if pure[""]:
                    break
        return pure[""]

    def in_func(sig):
        if sig.name in pure:
            return pure[sig.name]
        pure[sig.name] = ""       # a function that calls itself is judged by the rest of its body
        why = ""
        if background[0]:
            for st in walk_stmts(sig.body):
                for top in stmt_exprs(st):
                    for x in walk_expr(top):
                        if isinstance(x, Var) and x.scope in ("global", "user"):
                            why = f'read the shared name "{x.display or x.name}"'
                            break
                    if why:
                        break
                if why:
                    break
        for st in ([] if why else walk_stmts(sig.body)):
            if type(st) in SIDE_EFFECTS:
                why = SIDE_EFFECTS[type(st)]
            elif isinstance(st, CHANGES):
                target = st.target if isinstance(st, (Assign, AddTo)) else (st.table if isinstance(st, RemoveKey)
                                                                            else st.items)
                v = root_var(target)
                if v is not None and (v.scope != "local" or v.name in sig.params):
                    why = f'change "{english(target)}"'
            if not why:
                for e in stmt_exprs(st):
                    why = in_expr(e)
                    if why:
                        break
            if why:
                break
        pure[sig.name] = why
        return why

    for e, line, file in [p for p in checker.parallel if isinstance(p[0], Parallel)]:
        for lam in (e.value, e.keep):
            why = in_expr(lam.body) if lam is not None else ""
            if why:
                raise EngError(f'Work done at the same time may only work out values, but here it would {why}. '
                               f'Do that after the work is done, with the values it gives back.', line, file)
    background[0] = True
    pure.clear()
    for e, line, file in [p for p in checker.parallel if isinstance(p[0], Background)]:
        why = in_expr(e.work.body)
        if why:
            raise EngError(f'Work in the background may only work out values from what it is given, but here it '
                           f'would {why}. Pass what it needs into it, and do the rest after "the result of".',
                           line, file)


def walk(body):
    for s in body:
        yield s
        for attr in ("body", "then", "else_", "handler"):
            sub = getattr(s, attr, None)
            if isinstance(sub, list):
                yield from walk(sub)


class Types:
    """The result of type checking, as the backends see it."""

    def __init__(self, checker):
        self.checker = checker
        self.params = checker.params
        self.ret = checker.ret
        self.kinds = checker.kinds
        self.currencies = dict(CURRENCY)

    def kind_fields(self, kind):
        return [(f, deep(self.checker.kind_fields[kind.name][f])) for f in kind.fields]

    def of(self, e):
        return deep(e.ty)

    def var(self, v):
        return deep(self.checker.vars[(v.scope, v.func, v.name)])

    def variables(self, scope):
        return [(key[2], key[1], deep(t)) for key, t in self.checker.vars.items() if key[0] == scope]

    def param_types(self, sig):
        return [deep(t) for t in self.params[sig.name]]

    def ret_type(self, sig):
        return deep(self.ret[sig.name])


class OnDemand(dict):
    """A table whose entries are made the first time they are asked for."""
    def __init__(self, make):
        super().__init__()
        self.make = make

    def __missing__(self, key):
        value = self.make(key)
        self[key] = value
        return value


def find_generic(funcs, checker=Checker):
    """Functions whose values stay open after checking the body on its own: they work with any type."""
    generic = set()
    for sig in funcs.sigs:
        scratch = checker(funcs, lazy=True)
        try:
            scratch.function(sig)
            scratch.settle()
        except EngError:
            continue
        if any(has_tvar(t) for t in scratch.params[sig.name] + ([scratch.ret[sig.name]] if sig.returns else [])):
            generic.add(sig.name)
    return generic


def check_snapshots(prog):
    """Only direct top-level projections can create aliases. Reject every other escape."""
    frozen = {}
    for s in walk_stmts(prog):
        if isinstance(s, Assign) and isinstance(s.expr, Builtin) and s.expr.name == "graph_snapshot":
            if s not in prog or not isinstance(s.target, Var) or s.target.scope != "global":
                raise EngError("Declare a snapshot at the top level.", s.line, s.file)
            frozen[s.target.name] = s
    if not frozen:
        return

    def mentions(e):
        return any(isinstance(x, Var) and x.scope == "global" and x.name in frozen for x in walk_expr(e))

    def path(e):
        while isinstance(e, (Field, Index, Lookup)):
            if isinstance(e, Field):
                e = e.obj
            elif isinstance(e, Index):
                if e.index is not None and mentions(e.index):
                    return False
                e = e.container
            else:
                if e.or_zero or mentions(e.key):
                    return False
                e = e.table
        return isinstance(e, Var) and e.scope == "global" and e.name in frozen

    # Declarations precede reads. A second pass checks earlier writes too.
    for s in prog:
        if (isinstance(s, Assign) and isinstance(s.target, Var) and s.target.scope == "global"
                and s.target.name not in frozen and path(s.expr)):
            frozen[s.target.name] = s

    def readable(e):
        return (not mentions(e) or path(e) or
                (isinstance(e, Builtin) and e.name in ("length", "buffer_get", "buffer_slice", "buffer_read_int", "buffer_read_float") and path(e.args[0]) and not any(mentions(a) for a in e.args[1:])))

    for s in walk_stmts(prog):
        if not any(mentions(e) for e in stmt_exprs(s)):
            continue
        if isinstance(s, Print) and all(readable(e) for e in s.parts):
            continue
        if isinstance(s, Assign) and isinstance(s.target, Var):
            expr = s.expr
            declared = s.target.scope == "global" and frozen.get(s.target.name) is s
            if declared and path(expr):
                continue
            if declared or not mentions(s.target):
                if isinstance(expr, Builtin) and expr.name in ("graph_copy", "graph_snapshot") and readable(expr.args[0]):
                    continue
                if isinstance(expr, Builtin) and expr.name in ("length", "buffer_get", "buffer_slice", "buffer_read_int", "buffer_read_float") and readable(expr):
                    continue
        raise EngError("A snapshot is read-only. Use set (copy) with a new name before changing or passing it.",
                       s.line, s.file)


def check_buffers(prog):
    """Only standalone byte values: never pass a byte pointer to generic storage or formatting."""
    from .core import is_as_one
    storage = any(isinstance(s, Persist) or is_as_one(s) for s in walk_stmts(prog))
    scalar = {x.symbol for s in walk_stmts(prog) for e in stmt_exprs(s) for x in walk_expr(e)
              if isinstance(x, Foreign) and x.lang == "C"}
    libraries = {}
    for s in walk_stmts(prog):
        nodes = [x for e in stmt_exprs(s) for x in walk_expr(e)]
        for x in nodes:
            if isinstance(x, Builtin) and x.name == "c_packet":
                symbol, library = (t.value for t in x.args[3:])
                if symbol in scalar or symbol + "_release" in scalar or libraries.setdefault(symbol, library) != library:
                    raise EngError("A C packet symbol and its release must belong to one library and cannot also be scalar C functions.",
                                   s.line, s.file)
        buffers = [x for x in nodes if getattr(con(getattr(x, "ty", None)), "name", None) == "ByteBuffer"]
        if not buffers:
            continue
        allowed = set()
        if isinstance(s, Assign) and isinstance(s.target, Var) and s.target.scope != "user":
            allowed.update([id(s.target), id(s.expr)])
        for x in nodes:
            if isinstance(x, Builtin) and x.name in ("buffer_get", "buffer_set", "buffer_slice", "buffer_read_int", "buffer_read_float", "buffer_write_int", "buffer_write_float", "graph_copy", "graph_snapshot", "c_packet"):
                allowed.add(id(x.args[0]))
            if isinstance(x, Builtin) and x.name in ("sock_send", "sock_datagram"):
                allowed.add(id(x.args[1 if x.name == "sock_send" else 2]))
        if any(isinstance(x, Builtin) and x.name == "c_packet"
               and (not isinstance(s, Assign) or s.expr is not x or not isinstance(x.args[0], Var)) for x in nodes):
            raise EngError("Assign a C packet directly to a buffer name, with a buffer name as input.", s.line, s.file)
        if storage or any(id(x) not in allowed or not isinstance(x, (Var, Builtin)) for x in buffers):
            raise EngError("Keep byte buffers in standalone names without persistence. Read individual bytes instead.",
                           s.line, s.file)


def check_graph_copies(prog, checker):
    def safe(t, seen):
        if t.name in ("Int", "Float", "Bool", "Text", "Ratio") or is_money(t):
            return True
        if t.name in ("List", "Map", "Maybe"):
            return all(safe(a, seen) for a in t.args)
        if not t.name.startswith("Kind:"):
            return False
        name = t.name[5:]
        if name in seen:
            return True
        seen.add(name)
        return (all(safe(deep(x), seen) for x in checker.kind_fields[name].values()) and
                all(safe(Con("Kind:" + child), seen) for child, parent in PARENT.items() if parent == name))

    for s in walk_stmts(prog):
        if isinstance(s, Assign) and isinstance(s.expr, Builtin) and s.expr.name in ("graph_copy", "graph_snapshot"):
            if deep(s.expr.ty).name != "ByteBuffer" and not safe(deep(s.expr.ty), set()):
                raise EngError("A copy can only contain data, not functions, jobs or handles.", s.line, s.file)


def check_constants(prog, constants):
    if not constants:
        return
    for stmt in constants.values():
        if stmt not in prog:
            raise EngError("Declare a constant at the top level.", stmt.line, stmt.file)
        if getattr(con(stmt.target.ty), "name", None) not in ("Int", "Float", "Bool", "Text"):
            raise EngError("A constant must hold a whole number, decimal, yes/no or text.", stmt.line, stmt.file)
    for stmt in walk_stmts(prog):
        targets = [getattr(stmt, "target", None), getattr(stmt, "var", None)]
        targets.extend(e.var for top in stmt_exprs(stmt) for e in walk_expr(top)
                       if isinstance(e, (Comprehension, BestBy)))
        for target in targets:
            if isinstance(target, Var) and target.scope == "global" and target.name in constants:
                if constants[target.name] is not stmt or constants[target.name].target is not target:
                    raise EngError(f'You cannot change the constant "{target.display}".', stmt.line, stmt.file)


def _configure_kinds_and_currency(funcs):
    kinds = getattr(funcs, "kinds", None)
    KIND_IDS.clear()
    PARENT.clear()
    CURRENCY.clear()
    CURRENCY.update(getattr(funcs, "currencies", {}))
    if kinds:
        KIND_IDS.update({name: k.id for name, k in kinds.by_name.items()})
        children = {k.parent for k in kinds.by_name.values() if k.parent}
        PARENT.update({k.name: k.parent for k in kinds.by_name.values() if k.parent or k.name in children})


def check_page_scope(prog):
    page = None
    scoped = any(isinstance(s, Persist) and isinstance(s.path, Text)
                 and s.path.value.startswith(("postgresql://", "postgres://")) for s in prog)
    for statement in walk_stmts(prog):
        for root in stmt_exprs(statement):
            for value in walk_expr(root):
                if isinstance(value, Builtin):
                    if value.name == "workspace_acl":
                        scoped = True
                    elif value.name == "db_page":
                        page = statement
    if scoped and page is not None:
        raise EngError("Database pages require ordinary local SQLite, outside scoped storage.",
                       page.line, page.file)


def check(prog, funcs, *, _checker=Checker):
    check_page_scope(prog)
    names = required_settings(prog)
    _configure_kinds_and_currency(funcs)
    generic = find_generic(funcs, _checker) - funcs.contracts.keys()
    c = _checker(funcs, generic)
    for name, (_, result) in funcs.contracts.items():
        c.ret[name] = {"number": INT, "decimal": FLOAT, "text": TEXT}[result]
    c.socket_console = not any(isinstance(s, Handler) for s in prog)
    c.site = any(isinstance(s, Handler) and isinstance(s.cond, Builtin) and s.cond.name == "web_is" for s in prog)
    setup = [s for s in prog if not isinstance(s, (Handler, FuncDef))]
    c.block(setup)
    c.block([s for s in prog if isinstance(s, FuncDef)])
    c.block([s for s in prog if isinstance(s, Handler)])
    c.solve()
    check_constants(prog, funcs.constants)
    c.check_bot_calls()
    check_parallel(c, prog)
    # backends see one function per generic use, with known types
    prog[:] = [s for s in prog if not (isinstance(s, FuncDef) and s.sig.name in generic)] + \
        [FuncDef(i) for i in c.instances]
    if c.has_buffers:
        check_buffers(prog)
    check_graph_copies(prog, c)
    check_snapshots(prog)
    from .api import api_schemas
    types = Types(c)
    types.settings = names
    types.api_schema, types.api_versions = api_schemas(prog, types)
    return types


def required_settings(prog):
    """Settings stay at their permitted uses and out of variables, formatted values and saved memory."""
    names = set()
    for st in walk_stmts(prog):
        for expr in stmt_exprs(st):
            nodes = list(walk_expr(expr))
            allowed = set()
            for e in nodes:
                if isinstance(e, Cmp) and e.op in ("==", "!="):
                    allowed.update((id(e.left), id(e.right)))
                if isinstance(e, Builtin) and e.name in ("web_signature", "fetch_header", "post_header"):
                    allowed.add(id(e.args[-1]))
            for e in nodes:
                if isinstance(e, Builtin) and e.name == "setting":
                    if id(e) not in allowed:
                        raise EngError("Use a setting directly in a comparison, request header or signature check.",
                                       st.line, st.file)
                    names.add(e.args[0].value)
    return sorted(names)
