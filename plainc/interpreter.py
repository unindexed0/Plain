"""Runs Core IR directly. This is the reference: native binaries must print the same."""

from copy import deepcopy
import hashlib
import hmac
import json
import math
import os
import random
import re
import secrets
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from .core import (AddTo, Ask, Assign, Bin, Break, Builtin, Call, CallStmt, Cmp, Concat, Continue, Dec, CopyFile, DeleteFile,
                   EmptyMap, Exit, ForEach, ForRange, FuncDef, Handler, If, Index, IsNum, ListLit, Logic, Lookup,
                   Msg, MsgNum, Name, Num, OneOf, Persist, Print, Random, RandomItem, RemoveAt, RemoveKey,
                   RemoveValue, Repeat, Reply, Return, Reverse, Slice, Sort, Text, BoolLit, Truth, Var, While, WriteFile,
                   english, New, Field, Nothing, Try, Fail, ErrorText, Comprehension, BestBy, FromJson, Eval,
                   Lambda, Apply, IsKind, Parallel, ToMoney, Foreign, PY_RUNNER, spec_phrase, Background,
                   Await, stored_lists, is_as_one, as_one_names, rule_temporaries, is_job, job_timing, job_first_run,
                   rule_kinds)
from .local_trace import current_trace, trace_span
from .errors import EngError
from . import values
from .types import prune
from .values import (app_piece, served_file, NUMBER_FORMATS, group_digits, number_format, JSON_WANTS, JsonPathError, json_at, DateError, TIME_UNITS, date_format, date_read, in_zone, moment_now, time_add, time_between,
                     PatternError, pattern_matches, pattern_replace, pattern_spans, DEC_RE, INT_RE, KINDS, Obj, fmt, from_data, fits, ratio_decimals, ratio_of_text, join_parts,
                     app_manifest, app_icon, ui_page, ui_part, json_text, lines_of, lower,
                     text_same, to_data, upper, words_of, wrap, CURRENCY, half_away, html_escape, fill_template,
                     form_fields, path_match, content_type)
from fractions import Fraction
from decimal import Decimal

ID_DIGITS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ID_STATE = {"ms": 0, "rnd": -1, "lock": threading.Lock()}


def copy_file_blocks(src, dst, size, limit=2**63-1):
    import tempfile
    if not 1 <= size <= 1048576 or limit < 0:
        raise ValueError("Invalid byte count")
    # Publish only after both closes succeed. Never unlink a destination.
    temp = None
    try:
        with open(src, "rb", buffering=0) as reader:
            with tempfile.NamedTemporaryFile(dir=os.path.dirname(dst) or ".",
                                             buffering=0, delete=False) as writer:
                temp = writer.name
                buf = memoryview(bytearray(size))
                while limit:
                    n = reader.readinto(buf[:limit])
                    if n == 0:
                        break
                    if n is None:
                        raise OSError("Incomplete transfer")
                    # Raw FileIO.write may legally consume only part of the block.
                    offset = 0
                    while offset < n:
                        wrote = writer.write(buf[offset:n])
                        if not wrote:
                            raise OSError("Incomplete transfer")
                        offset += wrote
                    limit -= n
        os.link(temp, dst)
    finally:
        if temp is not None:
            os.unlink(temp)


def new_id(prefix):
    """16 letters of Crockford's base 32: 10 for the milliseconds since 1970, 6 random (30 bits), so ids sort by
    when they were made. One made in the same millisecond takes the last random part plus one (runtime/core.c)."""
    ms, r = int(time.time() * 1000), secrets.randbits(30)
    with ID_STATE["lock"]:
        if ms > ID_STATE["ms"] or ID_STATE["rnd"] < 0:
            ID_STATE["ms"], ID_STATE["rnd"] = ms, r
        else:
            ID_STATE["rnd"] += 1
            if ID_STATE["rnd"] > 0x3FFFFFFF:
                ID_STATE["ms"], ID_STATE["rnd"] = ID_STATE["ms"] + 1, 0
        ms, r = ID_STATE["ms"], ID_STATE["rnd"]
    return prefix + "".join(ID_DIGITS[(ms >> (5 * k)) & 31] for k in range(9, -1, -1)) + \
        "".join(ID_DIGITS[(r >> (5 * k)) & 31] for k in range(5, -1, -1))


DATE_WORK = {"moment_now": lambda a: moment_now(time.time()), "in_zone": lambda a: in_zone(a[0], a[1]),
             "date_format": lambda a: date_format(a[0], a[1]), "date_read": lambda a: date_read(a[0], a[1])}
for _k, _u in enumerate(TIME_UNITS):
    DATE_WORK[_u + "s_after"] = lambda a, k=_k: time_add(a[0], a[1], k, False)
    DATE_WORK[_u + "s_before"] = lambda a, k=_k: time_add(a[0], a[1], k, True)
    DATE_WORK[_u + "s_between"] = lambda a, k=_k: time_between(a[0], a[1], k)
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class BreakSignal(Exception):
    pass


class ContinueSignal(Exception):
    pass


class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class ExitSignal(Exception):
    pass


def zero(t):
    """The value every name starts with: 0, 0.0, "", false, an empty list or table, or nothing."""
    if t.name == "List":
        return []
    if t.name == "Map":
        return {}
    if t.name == "Ratio":
        return Fraction(0)
    return {"Int": 0, "Float": 0.0, "Text": "", "Bool": False, "ByteBuffer": b""}.get(t.name)


def coerce(v, t):
    if t.name == "Float" and isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    if t.name == "Ratio" and isinstance(v, int) and not isinstance(v, bool):
        return Fraction(v)
    return v


class FnVal:
    """A function value: the function as written, and the outside values it copied when it was made."""
    __slots__ = ("lam", "env")

    def __init__(self, lam, env):
        self.lam = lam
        self.env = env


class JobVal:
    """Background work. The interpreter works it out at once: it can't see or change anything the
    program does meanwhile, so the result is the same as in a thread. An error waits for "the result of"."""
    __slots__ = ("value", "error")

    def __init__(self, value, error):
        self.value = value
        self.error = error


class ForeignVal:
    """A C or Python function as a value."""
    __slots__ = ("node",)

    def __init__(self, node):
        self.node = node


class Telegram:
    """Bot API client. Same behaviour as runtime/telegram.c."""

    def __init__(self):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not self.token:
            raise EngError("Set TELEGRAM_BOT_TOKEN to your bot's token first. "
                           "You get one from @BotFather in Telegram.")
        self.base = (os.environ.get("TELEGRAM_API_URL") or "https://api.telegram.org").rstrip("/")
        self.idle_exit = "PLAIN_BOT_EXIT_WHEN_IDLE" in os.environ
        self.offset = 0
        self.pending = []
        print("The bot is running. Press Ctrl+C to stop.", file=sys.stderr)

    def call(self, method, payload):
        req = urllib.request.Request(f"{self.base}/bot{self.token}/{method}",
                                     data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            data = json.load(e)
        except (urllib.error.URLError, OSError) as e:
            print(f"Network problem while talking to Telegram: {e}", file=sys.stderr)
            return None
        if not data.get("ok"):
            raise EngError(f"Telegram refused the request: {data.get('description', 'unknown error')}")
        return data

    def next(self):
        while True:
            while self.pending:
                u = self.pending.pop(0)
                self.offset = max(self.offset, u.get("update_id", 0) + 1)
                m = u.get("message") or {}
                if not isinstance(m.get("text"), str) or "id" not in m.get("chat", {}):
                    continue
                name = (m.get("from") or {}).get("first_name", "")
                print(f"[{name}] {m['text']}", file=sys.stderr)
                return m["chat"]["id"], m["text"], name
            data = self.call("getUpdates", {"offset": self.offset, "timeout": 0 if self.idle_exit else 30,
                                            "allowed_updates": ["message"]})
            if data is None:
                if self.idle_exit:
                    return None
                time.sleep(3)
                continue
            self.pending = list(data.get("result", []))
            if self.idle_exit and not self.pending:
                return None

    def send(self, chat, text, buttons):
        payload = {"chat_id": chat, "text": text or " "}
        if buttons:
            rows = [[{"text": b} for b in buttons[i:i + 3]] for i in range(0, len(buttons), 3)]
            payload["reply_markup"] = {"resize_keyboard": True, "keyboard": rows}
        self.call("sendMessage", payload)


class Interpreter:
    def __init__(self, prog, types, argv=(), out=sys.stdout, inp=sys.stdin):
        self.prog = prog
        for st in prog:
            if (isinstance(st, Persist) and isinstance(st.path, Text)
                    and st.path.value.startswith(("postgresql://", "postgres://"))):
                raise EngError("Shared PostgreSQL memory is supported by native Linux builds only.",
                               st.line, st.file)
        self.types = types
        self.argv = list(argv)
        self.out = out
        self.files_dir = None     # serve the files in the folder "public"
        self.database_paths = {}
        from .query_trace import threshold
        self.slow_query_ns = threshold()
        self.operations = None
        from .pyworker import PythonWorker, reuse_enabled
        self._python_worker = PythonWorker() if reuse_enabled() else None
        self.inp = inp
        self.line, self.file = 0, ""
        self.globals = {name: zero(t) for name, _, t in types.variables("global")}
        self.kept = {}
        self.stored = stored_lists(prog)
        if any(isinstance(s, Handler) and isinstance(s.cond, Builtin) and s.cond.name == "web_is" for s in prog):
            self.stored = set(self.stored) | set(rule_temporaries(prog))     # each request's own: not kept between runs
        self.user_types = {name: t for name, _, t in types.variables("user")}
        self.local_types = {}
        for name, func, t in types.variables("local"):
            self.local_types.setdefault(func, {})[name] = t
        self.frames = []
        self.error = ""          # text of the last error caught by "try"
        self.error_kind = "failure"
        self.exit_code = 0       # of the last command started with "run"
        self.users = {}
        KINDS.clear()
        if types.kinds:
            for kind in types.kinds.by_name.values():
                KINDS[kind.name] = [(f, kind.field_display[f], t) for f, t in types.kind_fields(kind)]
        self.ctx = {}
        self.bot = None
        self.debugger = None      # engc.py debug: called before every sentence
        self.calls = []           # the commands and functions running: (header, line called from, name)
        self.debug_sites = None   # DAP opts into tracking source and storage of named caller frames
        self.parents = {k.name: k.parent for k in types.kinds.by_name.values()} if types.kinds else {}
        CURRENCY.clear()
        CURRENCY.update(getattr(types, "currencies", {}))

    def is_a(self, obj, kind):
        name = obj.kind if obj is not None else ""
        while name:
            if name == kind:
                return True
            name = self.parents.get(name, "")
        return False

    def fail(self, msg):
        raise EngError(msg, self.line, self.file)

    def fail_as(self, kind, msg):
        raise EngError(msg, self.line, self.file, kind)

    def pattern(self, work, source):
        try:
            return work()
        except PatternError as why:
            self.fail_as("pattern", f'The pattern "{source}" is not understood: {why}.')

    def T(self, e):
        return self.types.of(e)

    # ── storage ──

    def scope(self, v):
        if v.scope == "global":
            return self.globals
        if v.scope == "local":
            return self.frames[-1]
        if self.ctx.get("chat") not in self.users:
            self.users[self.ctx["chat"]] = {n: zero(t) for n, t in self.user_types.items()}
        return self.users[self.ctx["chat"]]

    def get_index(self, c, i, kind):
        n = len(c)
        if i is None:
            if not n:
                self.fail_as("list" if kind == "list" else "text", "There is no last item: the list is empty." if kind == "list" else
                          "There is no last letter: the text is empty.")
            return c[-1]
        if i < 1 or i > n:
            self.fail_as("list" if kind == "list" else "text", f"There is no item {i}: the list has {n} item{'' if n == 1 else 's'}." if kind == "list" else
                      f"There is no letter {i}: the text has {n} letter{'' if n == 1 else 's'}.")
        return c[i - 1]

    def lookup(self, e, create=False):
        table, key = self.ev(e.table), self.ev(e.key)
        if key in table:
            return table[key]
        if e.or_zero or create:
            table[key] = zero(self.T(e))
            return table[key]
        shown = f'"{key}"' if isinstance(key, str) else str(key)
        self.fail_as("table", f"There is no {english(e.table)} of {shown}.")

    def store(self, target, value):
        t = self.T(target)
        value = coerce(value, t)
        if isinstance(target, Var):
            self.scope(target)[target.name] = value
        elif isinstance(target, Field):
            self.obj(target).fields[target.field] = value
        elif isinstance(target, Index):
            c = self.ev(target.container)
            i = self.ev(target.index) if target.index is not None else len(c)
            self.get_index(c, i, "list")
            c[i - 1] = value
        else:
            self.ev(target.table)[self.ev(target.key)] = value

    def obj(self, e):
        o = self.ev(e.obj)
        if o is None:
            self.fail_as("nothing", f"There is no {e.kind.name} here: it is nothing.")
        return o

    # ── expressions ──

    def ev(self, e):
        if isinstance(e, (Num, Dec, Text)):
            return e.value
        if isinstance(e, BoolLit):
            return e.value
        if isinstance(e, Truth):
            return True
        if isinstance(e, Var):
            return self.scope(e)[e.name]
        if isinstance(e, Msg):
            return self.ctx["text"]
        if isinstance(e, Name):
            return self.ctx["name"]
        if isinstance(e, MsgNum):
            m = INT_RE.fullmatch(self.ctx["text"])
            return int(m.group(1)) if m else 0
        if isinstance(e, IsNum):
            return INT_RE.fullmatch(self.ctx["text"]) is not None
        if isinstance(e, Random):
            lo, hi = sorted((self.ev(e.low), self.ev(e.high)))
            return random.randint(lo, hi)
        if isinstance(e, OneOf):
            return coerce(self.ev(random.choice(e.items)), self.T(e))
        if isinstance(e, RandomItem):
            items = self.ev(e.items)
            if not items:
                self.fail_as("list", "I can't pick from an empty list.")
            return random.choice(items)
        if isinstance(e, Concat):
            return join_parts(fmt(self.ev(x), self.T(x)) for x in e.parts)
        if isinstance(e, ListLit):
            el = self.T(e).args[0]
            return [coerce(self.ev(x), el) for x in e.items]
        if isinstance(e, EmptyMap):
            return {}
        if isinstance(e, Bin):
            return self.arith(e)
        if isinstance(e, Cmp):
            return self.compare(e)
        if isinstance(e, Logic):
            if e.op == "not":
                return not self.ev(e.args[0])
            if e.op == "and":
                return all(self.ev(a) for a in e.args)      # stops at the first "no"
            return any(self.ev(a) for a in e.args)          # stops at the first "yes"
        if isinstance(e, Index):
            c = self.ev(e.container)
            return self.get_index(c, self.ev(e.index) if e.index is not None else None, e.kind)
        if isinstance(e, Slice):
            c = self.ev(e.container)
            a, b = max(self.ev(e.start), 1), min(self.ev(e.end), len(c))
            return c[a - 1:b] if a <= b else c[:0]
        if isinstance(e, Lookup):
            return self.lookup(e)
        if isinstance(e, Call):
            return self.call(e)
        if isinstance(e, Builtin):
            return self.builtin(e)
        if isinstance(e, Field):
            return self.obj(e).fields[e.field]
        if isinstance(e, Nothing):
            return None
        if isinstance(e, ErrorText):
            return self.error
        if isinstance(e, IsKind):
            return self.is_a(self.ev(e.expr), e.kind.name)
        if isinstance(e, FromJson) and getattr(e, "cast", False):
            o = self.ev(e.expr)
            if not self.is_a(o, e.spec[1].name):
                self.fail_as("kind", f'"{english(e.expr)}" is {"nothing" if o is None else "a " + o.kind}, '
                          f'not a {e.spec[1].name}.')
            return o
        if isinstance(e, FromJson):
            try:
                data = json.loads(self.ev(e.expr))
            except ValueError:
                self.fail_as("json", "The text is not valid JSON.")
            return from_data(data, self.T(e))
        if isinstance(e, Comprehension):
            out, el = [], self.T(e).args[0]
            for item in list(self.ev(e.items)):
                self.store(e.var, item)
                if e.cond is None or self.ev(e.cond):
                    out.append(item if e.expr is None else coerce(self.ev(e.expr), el))
            return out
        if isinstance(e, BestBy):
            items = list(self.ev(e.items))
            if not items:
                self.fail_as("list", f"There is no {'largest' if e.largest else 'smallest'} item in an empty list.")
            keys = self.keys(e.var, items, e.key)
            best = 0
            for i in range(1, len(items)):
                if (keys[i] > keys[best]) if e.largest else (keys[i] < keys[best]):
                    best = i
            return items[best]
        if isinstance(e, Lambda):
            return FnVal(e, {inner.name: self.ev(outer) for inner, outer in e.captures})
        if isinstance(e, Apply):
            return self.apply(e)
        if isinstance(e, Foreign):
            return ForeignVal(e)
        if isinstance(e, Parallel):
            return self.parallel(e)
        if isinstance(e, Background):
            fv, here = self.ev(e.work), (self.line, self.file)
            try:
                with trace_span("job.run"):
                    return JobVal(self.call_value(fv, []), None)
            except EngError as err:
                return JobVal(None, err)
            finally:
                self.line, self.file = here
        if isinstance(e, Await):
            job = self.ev(e.job)
            if job is None:
                self.fail_as("function", f'"{english(e.job)}" holds no background work yet.')
            if job.error is not None:
                err = job.error
                # Each waiter gets a fresh exception; raising the stored one
                # would accumulate its previous waiters' tracebacks.
                raise EngError(err.message, err.line, err.file, err.kind, payload=deepcopy(err.payload))
            return job.value
        if isinstance(e, ToMoney):
            v = self.ev(e.expr)
            if e.source == "int":
                return self.whole_money(v * 10 ** e.digits)
            if e.source == "written":
                return e.cents
            return self.exact(self.ratio_of(v) * 10 ** e.digits)
        if isinstance(e, New):
            fields = {f: zero(t) for f, _, t in KINDS[e.kind.name]}
            types = {f: t for f, _, t in KINDS[e.kind.name]}
            for key, x in e.inits:
                fields[key] = coerce(self.ev(x), types[key])
            return Obj(e.kind.name, fields)
        self.fail(f"internal: unknown expression {e}")

    @staticmethod
    def ratio_of(x):
        """A decimal number as an exact fraction, to nine places (the same as the runtime)."""
        return Fraction(half_away(x * 1e9), 10 ** 9)

    def whole_money(self, n):
        if not -(2 ** 63) <= n < 2 ** 63:
            self.fail_as("money", "This amount of money is too large.")
        return n

    def exact(self, f):
        if abs(f.numerator) >= 2 ** 63 or f.denominator >= 2 ** 63:
            self.fail_as("money", "This amount of money is too large.")
        return f

    def ratio(self, f):
        """An exact number must fit 64 bits on top and bottom, as in the runtime."""
        if abs(f.numerator) >= 2 ** 63 or f.denominator >= 2 ** 63:
            self.fail_as("math", "This exact number is too large.")
        return f

    def money_arith(self, e, a, b):
        if e.money == "rational":
            x, y = Fraction(a), Fraction(b) if e.op != "^" else b
            if e.op == "^":
                if x == 0 and y < 0:
                    self.fail_as("math", "Division by zero.")
                if abs(x.numerator) == x.denominator:      # 1 or -1: no need to multiply
                    return self.ratio(x ** (y % 2 if x.numerator < 0 else 0))
                r, base = Fraction(1), (1 / x if y < 0 else x)
                for _ in range(abs(y)):
                    r = self.ratio(r * base)
                return r
            if e.op == "/" and y == 0:
                self.fail_as("math", "Division by zero.")
            return self.ratio({"+": lambda: x + y, "-": lambda: x - y, "*": lambda: x * y, "/": lambda: x / y}[e.op]())
        if e.money == "money":
            return self.whole_money(a + b if e.op == "+" else a - b if e.op == "-" else a * b)
        if e.money == "ratio":
            if b == 0:
                self.fail_as("math", "Division by zero.")
            return a / b

        def frac(x, node):
            if isinstance(x, Fraction):
                return x
            if isinstance(x, float):
                return Fraction(Decimal(repr(x))) if isinstance(node, Dec) else self.ratio_of(x)
            return Fraction(x)
        x, y = frac(a, e.left), frac(b, e.right)
        if e.op == "/" and y == 0:
            self.fail_as("math", "Division by zero.")
        return self.exact({"+": lambda: x + y, "-": lambda: x - y, "*": lambda: x * y, "/": lambda: x / y}[e.op]())

    def arith(self, e):
        a, b = self.ev(e.left), self.ev(e.right)
        if getattr(e, "money", None):
            return self.money_arith(e, a, b)
        if self.T(e).name == "Float":
            a, b = float(a), float(b)
            if e.op in ("/", "%") and b == 0:
                self.fail_as("math", "Division by zero.")
            return {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b, "/": lambda: a / b,
                    "%": lambda: math.fmod(a, b), "^": lambda: self.fpow(a, b)}[e.op]()
        if e.op in ("/", "%") and b == 0:
            self.fail_as("math", "Division by zero.")
        if e.op == "/":
            return self.idiv(a, b)
        if e.op == "%":
            return a - b * self.idiv(a, b)
        if e.op == "^":
            if b < 0:
                self.fail_as("math", "A whole number to a negative power is a fraction. Use a decimal, for example 2.0.")
            r = 1
            for _ in range(min(b, 64) if a in (0, 1, -1) else b):
                r = wrap(r * a)
            return r
        return wrap({"+": a + b, "-": a - b, "*": a * b}[e.op])

    def fpow(self, a, b):
        try:
            return math.pow(a, b)
        except (OverflowError, ValueError):
            return float("nan") if a < 0 else float("inf")

    @staticmethod
    def idiv(a, b):
        q = abs(a) // abs(b)
        return q if (a >= 0) == (b >= 0) else -q

    def compare(self, e):
        a, b = self.ev(e.left), self.ev(e.right)
        if "Secret" in (self.T(e.left).name, self.T(e.right).name):
            return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8")) == (e.op == "==")
        if e.op == "~=":
            return text_same(a, b)
        if e.op == "contains":
            if e.kind == "text":
                return lower(b) in lower(a)
            return b in a
        if e.op == "starts":
            return lower(a).startswith(lower(b))
        if e.op in ("pattern", "pattern_in"):
            return self.pattern(lambda: pattern_matches(a, b, e.op == "pattern"), b)
        if e.op == "password":
            m = re.fullmatch(r"pbkdf2-sha256\$([1-9][0-9]*)\$([0-9a-f]{32})\$([0-9a-f]{64})", b)
            if not m or int(m.group(1)) > 10000000:
                return False
            got = hashlib.pbkdf2_hmac("sha256", a.encode("utf-8"), bytes.fromhex(m.group(2)), int(m.group(1)))
            return hmac.compare_digest(got.hex(), m.group(3))
        return {">": lambda: a > b, "<": lambda: a < b, ">=": lambda: a >= b, "<=": lambda: a <= b,
                "==": lambda: a == b, "!=": lambda: a != b}[e.op]()

    def builtin(self, e):
        n = e.name
        site = (self.file, self.line) if n == "db_query" and self.slow_query_ns is not None else None
        args = [self.ev(a) for a in e.args]
        a = args[0] if args else None
        if n.startswith("sock_"):
            if not sys.platform.startswith("linux") or self.ctx.get("request_path") or self.ctx.get("method"):
                self.fail_as("socket", "Loopback sockets need a Linux console program.")
            from .socket_loopback import LoopSockets, SocketFault
            if not hasattr(self, "loop_sockets"):
                self.loop_sockets = LoopSockets()
            try:
                return getattr(self.loop_sockets, n[5:])(*args)
            except SocketFault as error:
                self.fail_as("socket", str(error))

        if n == "c_packet":
            import ctypes
            from ctypes.util import find_library

            class Header(ctypes.Structure):
                _fields_ = [("tag", ctypes.c_int64), ("scale", ctypes.c_double)]

            data, tag, scale, symbol, library = args
            try:
                lib = ctypes.CDLL(find_library(library) or f"lib{library}.so")
                call = getattr(lib, symbol)
                release = getattr(lib, symbol + "_release")
            except (AttributeError, OSError):
                self.fail_as("library", f'Cannot find the C packet "{symbol}" and its release in "{library}".')
            octet = ctypes.POINTER(ctypes.c_uint8)
            call.argtypes = [ctypes.POINTER(Header), octet, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
            call.restype = octet
            release.argtypes = [octet]
            release.restype = None
            incoming = (ctypes.c_uint8 * max(1, len(data)))()
            if data:
                ctypes.memmove(incoming, data, len(data))
            count = ctypes.c_size_t()
            owned = call(ctypes.byref(Header(tag, scale)), incoming, len(data), ctypes.byref(count))
            if not owned:
                self.fail_as("library", "The C packet function did not return a buffer.")
            try:
                if count.value > 1048576:
                    self.fail_as("library", "The C packet function returned more than 1048576 bytes.")
                return ctypes.string_at(owned, count.value)
            finally:
                release(owned)
        if n == "buffer_new":
            if not 0 <= a <= 1048576:
                self.fail_as("buffer", "A byte buffer size must be from 0 to 1048576.")
            return bytes(a)
        if n in ("buffer_read_int", "buffer_read_float", "buffer_write_int", "buffer_write_float"):
            width, i, order = args[1:4]
            floating = n.endswith("_float")
            if width not in ((4, 8) if floating else (1, 2, 4, 8)):
                self.fail_as("buffer", "Unsupported binary field width.")
            if order not in ("big", "little"):
                self.fail_as("buffer", 'Binary byte order must be "big" or "little".')
            if i < 1 or i > len(a) or width > len(a) - i + 1:
                self.fail_as("buffer", f"Binary field at position {i} needs {width} bytes.")
            first = i - 1
            last = first + width
            encoding = ("<" if order == "little" else ">") + ("f" if width == 4 else "d")
            if n.startswith("buffer_read_"):
                if not floating:
                    return int.from_bytes(a[first:last], order, signed=True)
                result, = struct.unpack(encoding, a[first:last])
                if not math.isfinite(result):
                    self.fail_as("buffer", "Binary decimal must be finite and fit its width.")
                return result
            if floating:
                if not math.isfinite(args[4]) or (width == 4 and abs(args[4]) > float.fromhex("0x1.fffffep127")):
                    self.fail_as("buffer", "Binary decimal must be finite and fit its width.")
                encoded = struct.pack(encoding, args[4])
            else:
                try:
                    encoded = args[4].to_bytes(width, order, signed=True)
                except OverflowError:
                    self.fail_as("buffer", "Binary integer does not fit its width.")
            return a[:first] + encoded + a[last:]
        if n in ("buffer_get", "buffer_set", "buffer_slice"):
            i = args[1]
            end = args[2] if n == "buffer_slice" else i
            if not 1 <= i <= end <= len(a):
                self.fail_as("buffer", "That position is outside the byte buffer.")
            if n == "buffer_get":
                return a[i - 1]
            if n == "buffer_slice":
                return a[i - 1:end]
            if not 0 <= args[2] <= 255:
                self.fail_as("buffer", "A byte must be from 0 to 255.")
            return a[:i - 1] + bytes([args[2]]) + a[i:]
        if n in ("graph_copy", "graph_snapshot"):
            return deepcopy(a)
        if n == "length":
            return len(a)
        if n == "sum" and self.T(e).name == "Ratio":
            total = Fraction(0)
            for x in a:
                total = self.ratio(total + x)
            return total
        if n == "sum":
            kind = self.T(e).name
            if kind.startswith("Money:"):
                return self.whole_money(sum(a))
            if kind == "Int":
                return wrap(sum(a))
            return sum(a, 0.0 if kind == "Float" else 0)
        if n == "average":
            if not a:
                self.fail_as("list", "There is no average of an empty list.")
            if self.T(e).name == "Ratio":
                total = Fraction(0)
                for x in a:
                    total = self.ratio(total + x)
                return self.ratio(total / len(a))
            if self.T(e).name.startswith("Exact:"):
                return self.exact(Fraction(sum(a), len(a)))
            return sum(float(x) for x in a) / len(a)
        if n in ("largest", "smallest"):
            if not a:
                self.fail_as("list", f"There is no {n} item in an empty list.")
            return max(a) if n == "largest" else min(a)
        if n == "sqrt":
            if a < 0:
                self.fail_as("math", "I can't take the square root of a negative number.")
            return math.sqrt(a)
        if n == "abs":
            return abs(a)
        if n == "squared":
            if isinstance(a, Fraction):
                return self.ratio(a * a)
            return a * a if isinstance(a, float) else wrap(a * a)
        if n == "to_exact":
            at = self.T(e.args[0]).name
            if at == "Int":
                return Fraction(a)
            if at == "Ratio":
                return a
            got = ratio_of_text(repr(a) if at == "Float" else a) if at != "Float" or "e" not in repr(a) else \
                Fraction(repr(a))
            if got is None:
                self.fail_as("number", f'"{a}" is not a number.')
            if got == "large":
                self.fail_as("math", "This exact number is too large.")
            return self.ratio(got)
        if n == "round" and self.T(e.args[0]).name == "Ratio":
            q, r = divmod(abs(a.numerator), a.denominator)
            return int(math.copysign(q + (2 * r >= a.denominator and r > 0), a.numerator))
        if n == "round":
            if isinstance(a, Fraction):
                q, r = divmod(abs(a.numerator), a.denominator)
                return self.exact(Fraction(int(math.copysign(q + (2 * r >= a.denominator), a.numerator)))).numerator
            return a if isinstance(a, int) else int(math.copysign(math.floor(abs(a) + 0.5), a))
        if n == "round_up":
            return a if isinstance(a, int) else math.ceil(a)
        if n == "round_down":
            return a if isinstance(a, int) else math.floor(a)
        if n == "ui_page":
            return ui_page(a, args[1], self.ctx.get("nonce", ""))
        if n == "ui_list":
            el = self.T(e.args[0]).args[0]
            return ui_part(n, [fmt(x, el) for x in a])
        if n.startswith("ui_"):
            return ui_part(n, args, self.csrf() if n == "ui_form" and "nonce" in self.ctx else "")
        if n == "password_hash":
            salt = os.urandom(16)
            key = hashlib.pbkdf2_hmac("sha256", a.encode("utf-8"), salt, 600000)
            return f"pbkdf2-sha256$600000${salt.hex()}${key.hex()}"
        if n in NUMBER_FORMATS or n == "chart_value":     # a chart's value is written with thousands separators
            at = self.T(e.args[0])
            if at.name.startswith("Money:"):           # 1,234,567.50 dollars
                return group_digits(fmt(a, at))
            return number_format(a, at.name == "Int", "thousands" if n == "chart_value" else n)
        if n in ("unicode_nfc", "unicode_lower", "unicode_upper", "unicode_grapheme_count"):
            from . import unicode16
            if n == "unicode_grapheme_count":
                return len(unicode16.graphemes(a))
            return {"unicode_nfc": unicode16.nfc, "unicode_lower": unicode16.lower, "unicode_upper": unicode16.upper}[n](a)
        if n == "upper":
            return upper(a)
        if n == "path_part":                 # a value in an address: every byte but letters, digits and -._~ as %XX
            from urllib.parse import quote
            return quote(a, safe="")
        if n == "lower":
            return lower(a)
        if n == "trim":
            return a.strip(" \t\r\n")
        if n == "words":
            return words_of(a)
        if n == "lines":
            return lines_of(a)
        if n == "letters":
            return list(a)
        if n == "split":
            if not args[1]:
                self.fail_as("text", "I can't split by an empty text.")
            return a.split(args[1])
        if n == "join":
            el = self.T(e.args[0]).args[0]
            return args[1].join(fmt(x, el) for x in a)
        if n == "or_else":
            return coerce(args[1], self.T(e)) if a is None else a
        if n.startswith("json_") and n[5:] in JSON_WANTS:
            try:
                return json_at(args[1], a, n[5:])
            except JsonPathError as why:
                self.fail_as("json", str(why))
        if n in DATE_WORK:
            try:
                return DATE_WORK[n](args)
            except DateError as why:
                self.fail_as("date", str(why))
        if n == "pattern_all":
            return self.pattern(lambda: [args[1][s:t] for s, t in pattern_spans(args[1], a)], a)
        if n == "pattern_replace":
            return self.pattern(lambda: pattern_replace(a, args[1], args[2]), args[1])
        if n == "replace":
            if not args[1]:
                return a
            return a.replace(args[1], args[2])
        if n == "to_float" and isinstance(a, Fraction) and self.T(e.args[0]).name == "Ratio":
            return float(a.numerator) / float(a.denominator)
        if n == "to_int":
            if isinstance(a, str):
                m = INT_RE.fullmatch(a)
                if not m:
                    self.fail_as("number", f'"{a}" is not a whole number.')
                return int(m.group(1))
            return int(a)
        if n == "to_float":
            if self.T(e.args[0]).name.startswith("Money:"):
                return a / 10 ** CURRENCY[self.T(e.args[0]).name[6:]]["digits"]
            if isinstance(a, str):
                m = DEC_RE.fullmatch(a)
                if not m:
                    self.fail_as("number", f'"{a}" is not a number.')
                return float(m.group(1))
            return float(a)
        if n == "to_text":
            return fmt(a, self.T(e.args[0]))
        if n == "is_number":
            return DEC_RE.fullmatch(a) is not None
        if n == "file_text":
            try:
                with open(a, encoding="utf-8", newline="") as f:
                    return f.read()
            except (OSError, UnicodeDecodeError):
                self.fail_as("file", f'I can\'t read the file "{a}".')
        if n == "file_exists":
            return os.path.isfile(a)
        if n == "arguments":
            return list(self.argv)
        if n == "known":
            return args[1] in a
        if n == "raise_record":
            if args[1] is None:
                self.fail_as("nothing", "An error payload cannot be nothing.")
            raise EngError(a, self.line, self.file, args[1].kind, payload=deepcopy(args[1]))
        if n == "catch_record":
            # The first statement in a typed handler runs inside Try's except.
            err = sys.exc_info()[1]
            if not self.is_a(err.payload, a):
                raise
            return err.payload
        if n == "error_kind":
            return self.error_kind
        if n == "web_is":
            if args[0] != "*" and self.ctx["method"] != args[0]:
                return False
            got = path_match(args[1], self.ctx["path"])
            if got is None:
                return False
            self.ctx["form"].update(got)
            return True
        if n in ("body_form_valid", "body_form_has", "body_form_value"):
            if "strict_form" not in self.ctx:
                self.ctx["strict_form"] = self.strict_body_form()
            fields = self.ctx["strict_form"]
            if n == "body_form_valid":
                return fields is not None
            if n == "body_form_has":
                return fields is not None and a in fields
            return fields.get(a, "") if fields is not None else ""
        if n == "form_value":
            return self.ctx["form"].get(a, "")
        if n == "form_choice":
            value = self.ctx["form"].get(a)
            if value is not None and value not in args[1]:
                self.fail_as("form", "The selected value is not one of the offered choices.")
            return value or ""
        if n == "request_path":
            return self.ctx["path"]
        if n == "form_token":
            return self.csrf()
        if n == "visitor_zone":
            if "visitor_zone" not in self.ctx:
                from .values import valid_visitor_zone
                cookies = self.ctx["headers"].get_all("Cookie", [])
                zones = [part.strip().partition("=")[2] for part in cookies[0].split(";")
                         if part.strip().partition("=")[0] == "plain_tz"] if len(cookies) == 1 else []
                self.ctx["visitor_zone"] = zones[0] if len(zones) == 1 and valid_visitor_zone(zones[0]) else "UTC"
            return self.ctx["visitor_zone"]
        if n == "https":
            import ssl
            self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
            try:
                self.tls.load_cert_chain(a, args[1])
            except (OSError, ValueError):
                self.fail_as("https", "I couldn't load the HTTPS certificate and key.")
            self.public_origin = os.environ.get("PLAIN_PUBLIC_ORIGIN", "")
            if self.public_origin and not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", self.public_origin):
                self.fail_as("https", "PLAIN_PUBLIC_ORIGIN must be an HTTPS origin.")
            return 0
        if n == "link_nonce":
            return secrets.token_hex(32)
        if n in ("link_digest", "link_stage"):
            if n == "link_stage":
                self.ctx["account_link_referrer"] = True
            return hmac.new(b"Plain account links v1", a.encode(), hashlib.sha256).hexdigest() if re.fullmatch(r"[0-9a-f]{64}", a) else ""
        if n == "account_link_origin":
            origin = os.environ.get("PLAIN_PUBLIC_ORIGIN", "")
            if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", origin):
                self.fail_as("email", "PLAIN_PUBLIC_ORIGIN must be an HTTPS origin for account links.")
            return origin
        if n == "signin_allowed":
            return self.signin_allowed(a)
        if n == "signin_result":
            if args[1]:
                self.signin_attempts.pop(lower(a.strip()), None)
            self.signin_log(a, "success" if args[1] else "failure")
            return 0
        if n == "request_body":
            return self.ctx["body"].split(b"\0", 1)[0].decode("utf-8", "replace")
        if n in ("request_header", "web_signature"):
            found = self.ctx["headers"].get_all(a, [])
            value = found[0].strip(" \t") if len(found) == 1 else ""
            if n == "request_header":
                return value
            if not args[1]:
                return False
            digest = hmac.digest(args[1].encode("utf-8"), self.ctx["body"], "sha256").hex()
            return self.verified_post(hmac.compare_digest(value.encode("utf-8"), b"sha256=" + digest.encode("ascii")))
        if n == "web_status":
            self.ctx["status"] = a
            self.ctx["redirect"] = None
            return 0
        if n == "web_csrf":
            sent = self.ctx["submitted_token"]
            headers = self.ctx["headers"].get_all("X-Plain-CSRF", [])
            if len(headers) == 1:
                sent = headers[0].strip()
            return self.verified_post(hmac.compare_digest(sent.encode("utf-8"), self.csrf().encode("ascii")))
        if n == "enable_uploads":
            backend = os.environ.get("PLAIN_UPLOAD_BACKEND", "local")
            if backend == "s3":
                raise EngError("S3 uploads require a native app build; the interpreter keeps local files only.")
            if backend != "local":
                raise EngError("PLAIN_UPLOAD_BACKEND must be local or s3.")
            self.uploads = True
            return 0
        if n == "has_upload":
            file = self.ctx.get("uploads", {}).get(a)
            return bool(file and (file[0] or file[1]))
        if n == "keep_upload":
            from .uploads import keep
            return keep(self.ctx["chat"], self.ctx["uploads"][a], args[1], args[2])
        if n == "app_piece":
            if a == "typed check":
                from .typed_request import validate
                return validate(self.ctx, *args[1], self.csrf())
            if a in ("websocket room", "websocket denied"):
                self.ctx["status"] = 403 if a == "websocket denied" else 426
                self.ctx["json_reply"] = True
                self.ctx["reply"].append('{"error":"Forbidden"}' if a == "websocket denied" else
                                         '{"error":"WebSocket rooms need a native build"}')
                return ""
            if a == "rest resource":
                from .rest_api import resource
                return resource(self.ctx, *args[1], self.csrf())
            if a == "rest denied":
                from .rest_api import reply
                reply(self.ctx, 403, '{"error":"Forbidden"}')
                return ""
            if a == "api json":
                self.ctx["json_reply"] = True
                data = args[1][0]
                if data == "null":
                    self.ctx["status"] = 404
                    return '{"error":"Not found"}'
                return data
            if a == "not found":                      # the screen for a thing that is not there
                self.ctx["status"] = 404
            if a == "not allowed":                    # a screen the visitor's role may not open
                self.ctx["status"] = 403
            if a == "fragment start":
                self.ctx["fragment_page"] = True
            if a == "page start":
                self.is_app = True                    # then /events is answered (live pages)
            nonce = self.ctx.get("nonce", "")
            if a in ("table start", "list start"):
                self.ctx["table_first"] = len(self.ctx["reply"]) + 1
            if a in ("table end", "list end"):
                lines = self.ctx["reply"]
                first = self.ctx["table_first"]
                if len(lines) - first > 100:
                    lines[first] = "<noscript data-plain-records>" + lines[first]
                    lines[-1] += "\n</noscript>"
            return app_piece(a, args[1], self.csrf() if nonce else "", nonce, "visitor_zone" in self.ctx)
        if n == "serve_files":
            self.files_dir = a
            return 0
        if n == "app_name":
            self.app_name = a
            return 0
        if n == "redirect":
            self.ctx["redirect"] = a
            return 0
        if n == "new_visit":                 # the visitor's values move to a new cookie: an old one is worth nothing
            old, new = self.ctx["chat"], secrets.randbits(62) + 1
            if old in self.users:
                self.users[new] = self.users.pop(old)
            self.ctx["chat"] = self.ctx["cookie"] = new
            return 0
        if n == "html":
            return html_escape(fmt(a, self.T(e.args[0])))
        if n == "fill":
            vt = self.T(e.args[1]).args[1]
            return fill_template(a, {k: fmt(v, vt) for k, v in args[1].items()})
        if n in ("redis_get", "redis_set", "redis_delete"):
            from .redis import command, RedisError
            try:
                return command(n, args)
            except RedisError as err:
                self.fail_as("redis", str(err))
        if n == "db_page":
            import sqlite3
            from .db_page import read
            try:
                return json.dumps(read(*args[:4],args[4:]),ensure_ascii=False,separators=(", ",": "))
            except (sqlite3.Error, OSError, ValueError) as err:
                self.fail_as("database",f"The database said: {err}.")
        if n == "db_query":
            return self.traced_query(e, args, *site) if site else self.db_query(e, args)
        if n == "db_indexes":
            return self.db_indexes(a, args[1], args[2])
        if n == "db_rows":
            return self.db_rows(a, args[1])
        if n == "db_keep":
            return self.db_keep(a, args[1], args[2])
        if n == "db_keep_pair":
            return self.db_keep_pair(a, *args[1:])
        if n == "kind_name":
            return "nothing" if a is None else a.kind
        if n == "now":
            t = time.localtime()
            return Obj("moment", {"year": t.tm_year, "month": t.tm_mon, "day": t.tm_mday, "hour": t.tm_hour,
                                  "minute": t.tm_min, "second": t.tm_sec, "weekday": WEEKDAYS[t.tm_wday]})
        if n == "timestamp":
            return int(time.time())
        if n == "millis":
            return int(time.time() * 1000)
        if n in ("new_id", "new_id_like"):
            return new_id(a if n == "new_id_like" else "")
        if n in ("sin", "cos", "tan"):
            return getattr(math, n)(a)
        if n == "log":
            if a <= 0:
                self.fail_as("math", "I can't take the logarithm of zero or a negative number.")
            return math.log(a)
        if n == "random_float":
            return args[0] + (args[1] - args[0]) * random.random()
        if n == "code":
            if not a:
                self.fail_as("text", "There is no letter to take the code of: the text is empty.")
            return ord(a[0])
        if n == "char":
            if a < 0 or a > 0x10FFFF or 0xD800 <= a <= 0xDFFF:
                self.fail_as("text", f"There is no letter with code {a}.")
            return chr(a)
        if n == "env":
            return os.environ.get(a, "")
        if n == "position":
            return args[1].find(a) + 1 if a in args[1] else 0
        if n in ("pad", "pad_left"):
            text = fmt(a, self.T(e.args[0]))
            return text.rjust(args[1]) if n == "pad_left" else text.ljust(args[1])
        if n == "repeat_text":
            return a * max(args[1], 0)
        if n == "decimals":
            if self.T(e.args[0]).name == "Ratio":
                return ratio_decimals(a, args[1])
            return f"{float(a):.{min(max(args[1], 0), 20)}f}"
        if n == "workspace_acl":
            from .owned_records import workspace
            active = e.args[-1]
            return workspace(self.ctx, args, self.csrf(), lambda value: self.store(active,value))
        if n == "owned_acl":
            from .owned_records import run
            return run(self.ctx, *args, self.csrf())
        if n in ("api_resource", "api_typed", "api_owned", "api_workspace"):
            return a
        if n in ("to_json", "api_data"):
            return json_text(a, self.T(e.args[0]))
        if n == "api_schema":
            return self.types.api_versions[args[0]] if args else self.types.api_schema
        if n == "setting":
            return os.environ.get(a, "")
        if n == "email":
            from .mail import send
            send(*args)
            return 0
        if n in ("fetch", "post", "fetch_with", "post_with", "fetch_header", "post_header"):
            return self.http(e, args)
        if n == "cancel_pending":
            # Eager jobs have already finished. Don't observe a saved failure here.
            if a is None:
                self.fail_as("function", f'"{english(e.args[0])}" holds no background work yet.')
            return 0
        if n == "wait":
            time.sleep(max(a * args[1] / 1000, 0))
            return 0
        if n in ("run", "run_output"):
            self.out.flush()
            sys.stdout.flush()
            p = subprocess.run(a, shell=True, stdout=subprocess.PIPE if n == "run_output" else None)
            self.exit_code = p.returncode
            return p.stdout.decode("utf-8", "replace") if n == "run_output" else p.returncode
        if n == "exit_code":
            return self.exit_code
        self.fail(f"internal: unknown builtin {n}")

    def http(self, e, args):
        with trace_span("http.client"):
            return self._http(e, args)

    def _http(self, e, args):
        from http.client import HTTPResponse, IncompleteRead
        import ssl

        custom = e.name.endswith("_header")
        header = args[-2:] if custom else ()
        if custom:
            args = args[:-2]
        options = custom or e.name.endswith("_with")
        timeout, attempts = args[-2:] if options else (60, 1)
        if e.name.startswith("fetch"):
            url, data, kind = args[0], None, None
        else:
            body, url = args[:2]
            bt = self.T(e.args[0])
            text = body if bt.name == "Text" else json_text(body, bt)
            json_like = bt.name != "Text" or text.strip().startswith(("{", "["))
            data, kind = text.encode("utf-8"), ("application/json" if json_like else "text/plain; charset=utf-8")
        headers = {"Content-Type": kind} if kind else {}
        open_url = urllib.request.urlopen
        if custom:
            if not url.startswith("https://") and not re.match(r"http://(?:localhost|127\.0\.0\.1)(?::[0-9]+)?(?:[/?#]|$)", url):
                self.fail_as("network", "A request with a custom header needs HTTPS or a loopback HTTP address.")
            if any(ord(c) < 32 or ord(c) > 126 for c in header[1]):
                self.fail_as("network", "A request header value must use printable ASCII.")
            headers[header[0]] = header[1]

            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    return None

            trace = current_trace()
            if (trace and header[0].lower() != "traceparent"
                    and re.match(r"http://127\.0\.0\.1(?::[0-9]+)?(?:[/?#]|$)", url)):
                headers["traceparent"] = trace
                open_url = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open
            else:
                open_url = urllib.request.build_opener(NoRedirect()).open
        for attempt in range(attempts):
            try:
                req = urllib.request.Request(url, data=data, headers=headers)
                deadline = time.monotonic() + timeout
                with open_url(req, timeout=timeout) as r:
                    if not options or not isinstance(r, HTTPResponse):
                        return r.read().decode("utf-8", "replace")
                    data_parts = bytearray()
                    while r.fp is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError()
                        r.fp.raw._sock.settimeout(remaining)
                        chunk = r.read1(65536)
                        if not chunk:
                            break
                        data_parts.extend(chunk)
                    if r.length:
                        raise IncompleteRead(b"", r.length)
                    return data_parts.decode("utf-8", "replace")
            except urllib.error.HTTPError as err:
                status = err.code
                err.close()
                message = (f"The request with a custom header failed with status {status}." if custom else
                           f"The request to {url} failed with status {status}.")
                retry = status == 429 or 500 <= status <= 599
            except (urllib.error.URLError, OSError, ValueError, IncompleteRead) as err:
                reason = getattr(err, "reason", err)
                retry = isinstance(reason, (OSError, IncompleteRead)) and not isinstance(reason, ssl.SSLError)
                message = "I couldn't finish the request with a custom header." if custom else f"I couldn't reach {url}."
            if not retry or attempt + 1 == attempts:
                self.fail_as("network", message)
            time.sleep((0.05 + secrets.randbelow(51) / 1000) * 2 ** attempt)

    def call(self, e):
        sig = e.func
        frame = {name: zero(t) for name, t in self.local_types.get(sig.name, {}).items()}
        for name, x, t in zip(sig.params, e.args, self.types.param_types(sig)):
            frame[name] = coerce(self.ev(x), t)
        self.frames.append(frame)
        saved = self.line, self.file
        self.calls.append((sig.display, self.line, sig.name))
        if self.debug_sites is not None:
            self.debug_sites.append((self.file, frame))
        try:
            self.run_block(sig.body)
            value = frame.get("result")
        except ReturnSignal as r:
            value = r.value
        finally:
            self.frames.pop()
            self.calls.pop()
            if self.debug_sites is not None:
                self.debug_sites.pop()
            self.line, self.file = saved
        if sig.returns:
            t = self.types.ret_type(sig)
            return zero(t) if value is None else coerce(value, t)
        return None

    def apply(self, e):
        fv = self.ev(e.fn)
        args = [self.ev(a) for a in e.args]
        if fv is None:
            self.fail_as("function", f'"{english(e.fn)}" holds no function yet.')
        return self.call_value(fv, args)

    def parallel(self, e):
        """Work that is checked to change nothing outside it, so one item after another gives the same
        result as the native threads."""
        items = list(self.ev(e.items))
        value = self.ev(e.value) if e.value is not None else None
        keep = self.ev(e.keep) if e.keep is not None else None
        out = []
        for item in items:
            if keep is None or self.call_value(keep, [item]):
                out.append(item if value is None else self.call_value(value, [item]))
        return out

    def call_foreign(self, node, args):
        ft = self.T(node)
        if node.lang == "C":
            import ctypes
            import ctypes.util
            kinds = {"Int": ctypes.c_longlong, "Float": ctypes.c_double, "Text": ctypes.c_char_p, "Bool": ctypes.c_int}
            try:
                lib = ctypes.CDLL(ctypes.util.find_library(node.library) or node.library) if node.library \
                    else ctypes.CDLL(None)
                fn = getattr(lib, node.symbol)
            except (OSError, AttributeError):
                where = f' in the library "{node.library}"' if node.library else ""
                self.fail_as("library", f'I can\'t find the C function "{node.symbol}"{where}.')
            fn.argtypes = [kinds[t.name] for t in ft.args[1:]]
            fn.restype = kinds[ft.args[0].name]
            got = fn(*[v.encode("utf-8") if t.name == "Text" else v for v, t in zip(args, ft.args[1:])])
            rt = ft.args[0].name
            return (got or b"").decode("utf-8", "replace") if rt == "Text" else (got != 0) if rt == "Bool" else got
        data = "[" + ", ".join(json_text(v, t) for v, t in zip(args, ft.args[1:])) + "]"
        self.out.flush()
        archive = node.symbol.startswith("_plain_std_archive.")
        if self._python_worker is not None and not archive:
            if not sys.platform.startswith("linux"):
                self.fail_as("python", "Python worker reuse is supported on Linux only.")
            status, raw = self._python_worker.call(node.symbol, data)
            if status == "error":
                self.fail_as("python", f'The Python function "{node.symbol}" failed: {raw}')
        else:
            if archive:
                runner_path = os.path.join(os.path.dirname(__file__), "..", "runtime", "archive_std.py")
                with open(runner_path, encoding="utf-8") as archive_source:
                    runner = archive_source.read()
            else:
                runner = PY_RUNNER
            argv = [os.environ.get("PLAIN_PYTHON") or "python3"] + (["-I"] if archive else [])
            p = subprocess.run([*argv, "-c", runner, node.symbol],
                               input=data.encode("utf-8"), capture_output=True)
            err = p.stderr.decode("utf-8", "replace")
            if p.returncode != 0:
                lines = [l for l in err.splitlines() if l.strip()]
                self.fail_as("python", f'The Python function "{node.symbol}" failed: {lines[-1] if lines else "no answer"}')
            sys.stderr.write(err)       # what the function printed
            raw = p.stdout.decode("utf-8", "replace")

        def strict(c):
            raise ValueError(c)
        try:
            data, ok = json.loads(raw, parse_constant=strict), True
            ok = fits(data, ft.args[0])
        except ValueError:
            ok = False
        if not ok:
            shown = raw if len(raw) <= 60 else raw[:57] + "..."
            self.fail_as("python", f'The Python function "{node.symbol}" gave back {shown}, which is not '
                                   f'{spec_phrase(node.ret)}.')
        return from_data(data, ft.args[0])

    def call_value(self, fv, args):
        if isinstance(fv, ForeignVal):
            return self.call_foreign(fv.node, args)
        lam = fv.lam
        ft = self.T(lam)
        frame = {name: zero(t) for name, t in self.local_types.get(lam.name, {}).items()}
        frame.update(fv.env)
        for name, v, t in zip(lam.params, args, ft.args[1:]):
            frame[name] = coerce(v, t)
        self.frames.append(frame)
        try:
            value = self.ev(lam.body)
        finally:
            self.frames.pop()
        return coerce(value, ft.args[0])

    # ── statements ──

    def run_block(self, body):
        for s in body:
            self.line, self.file = getattr(s, "line", self.line), getattr(s, "file", self.file)
            if self.debugger is None:
                self.stmt(s)
                continue
            self.debugger.at(s, len(self.calls))
            try:
                self.stmt(s)
            except EngError as error:
                capture = getattr(self.debugger, "record_error", None)
                if capture is not None:
                    capture(error)
                raise

    def loop_body(self, body):
        try:
            self.run_block(body)
        except ContinueSignal:
            pass

    def stmt(self, s):
        if isinstance(s, Assign):
            self.store(s.target, self.ev(s.expr))
        elif isinstance(s, AddTo):
            self.add_to(s)
        elif isinstance(s, Print):
            text = join_parts(fmt(self.ev(p), self.T(p)) for p in s.parts)
            if self.operations:
                self.operations.log("info", "say", line=self.line, message=text)
            else:
                self.out.write(text + "\n")
                self.out.flush()
        elif isinstance(s, WriteFile):
            path = self.ev(s.path)
            text = join_parts(fmt(self.ev(p), self.T(p)) for p in s.parts)
            if not text.endswith("\n"):
                text += "\n"
            try:
                with open(path, "a" if s.append else "w", encoding="utf-8", newline="") as f:
                    f.write(text)
            except OSError:
                self.fail_as("file", f'I can\'t write to the file "{path}".')
        elif isinstance(s, CopyFile):
            args = [self.ev(e) for e in s.args]
            try:
                copy_file_blocks(*args)
            except (OSError, ValueError):
                self.fail_as("file", "I can't copy the file.")
        elif isinstance(s, DeleteFile):
            path = self.ev(s.path)
            if os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    self.fail_as("file", f'I can\'t delete the file "{path}".')
        elif isinstance(s, Reply):
            text = join_parts(fmt(self.ev(p), self.T(p)) for p in s.parts)
            buttons = [self.ev(b) for b in s.buttons]
            if "reply" in self.ctx:                 # a site: the text goes into the page
                self.ctx["reply"].append(text)
            else:
                self.bot.send(self.ctx["chat"], text, buttons)
        elif isinstance(s, Repeat):
            try:
                for _ in range(self.ev(s.count)):
                    self.loop_body(s.body)
            except BreakSignal:
                pass
        elif isinstance(s, While):
            try:
                while self.ev(s.cond):
                    self.loop_body(s.body)
            except BreakSignal:
                pass
        elif isinstance(s, ForEach):
            items = self.ev(s.items)
            if s.kind == "map":
                items = list(items.keys())
            elif s.kind == "text":
                items = list(items)
            try:
                i = 0
                while i < len(items):
                    self.store(s.var, items[i])
                    self.loop_body(s.body)
                    i += 1
            except BreakSignal:
                pass
        elif isinstance(s, ForRange):
            a, b = self.ev(s.start), self.ev(s.end)
            step = -1 if s.down else 1
            try:
                for v in range(a, b + step, step):
                    self.store(s.var, v)
                    self.loop_body(s.body)
            except BreakSignal:
                pass
        elif isinstance(s, If):
            self.run_block(s.then if self.ev(s.cond) else (s.else_ or []))
        elif isinstance(s, Break):
            raise BreakSignal()
        elif isinstance(s, Continue):
            raise ContinueSignal()
        elif isinstance(s, Exit):
            raise ExitSignal()
        elif isinstance(s, Return):
            raise ReturnSignal(self.ev(s.expr) if s.expr is not None else None)
        elif isinstance(s, RemoveValue):
            items, v = self.ev(s.items), self.ev(s.value)
            if v in items:
                items.remove(v)
        elif isinstance(s, RemoveAt):
            items, i = self.ev(s.items), self.ev(s.index)
            self.get_index(items, i, "list")
            del items[i - 1]
        elif isinstance(s, RemoveKey):
            self.ev(s.table).pop(self.ev(s.key), None)
        elif isinstance(s, Sort):
            items = self.ev(s.items)
            if s.key is None:
                items.sort(reverse=s.descending)
            else:
                keys = self.keys(s.var, list(items), s.key)
                order = sorted(range(len(items)), key=lambda i: keys[i], reverse=s.descending)
                items[:] = [items[i] for i in order]
        elif is_as_one(s):
            self.as_one(s)
        elif isinstance(s, Try):
            try:
                self.run_block(s.body)
            except EngError as err:
                self.error, self.error_kind = err.message, err.kind
                self.run_block(s.handler or [])
        elif isinstance(s, Eval):
            self.ev(s.expr)
        elif isinstance(s, Fail):
            raise EngError(join_parts(fmt(self.ev(p), self.T(p)) for p in s.parts), self.line, self.file,
                           s.kind or "failure")
        elif isinstance(s, Reverse):
            self.ev(s.items).reverse()
        elif isinstance(s, Ask):
            self.store(s.target, self.ask(self.ev(s.prompt), self.T(s.target)))
        elif isinstance(s, CallStmt):
            self.call(s.call)
        elif isinstance(s, (Persist, FuncDef, Handler)):
            pass
        else:
            self.fail(f"internal: unknown statement {s}")

    def as_one(self, s):
        """do the following as one change: if anything in it fails, every name, list, table and thing it could
        change is put back as it was (in place, so other names holding the same ones see it too), and the error
        goes on."""
        names = as_one_names(s.body, self.prog, None)
        values = []
        for v in names:
            sc = self.scope(v)
            if v.name in sc:
                values.append((sc, v.name, sc[v.name]))
        kept, seen, todo = [], set(), [x for _, _, x in values]
        while todo:
            x = todo.pop()
            if not isinstance(x, (list, dict, Obj)) or id(x) in seen:
                continue
            seen.add(id(x))
            if isinstance(x, list):
                kept.append((x, list(x)))
                todo.extend(x)
            elif isinstance(x, dict):
                kept.append((x, dict(x)))
                todo.extend(x.values())
            else:
                kept.append((x, dict(x.fields)))
                todo.extend(x.fields.values())
        try:
            self.run_block(s.body)
        except EngError:
            for x, old in kept:
                if isinstance(x, list):
                    x[:] = old
                elif isinstance(x, dict):
                    x.clear()
                    x.update(old)
                else:
                    x.fields = old
            for sc, name, value in values:
                sc[name] = value
            raise

    def keys(self, var, items, key):
        out = []
        for item in items:
            self.store(var, item)
            out.append(self.ev(key))
        return out

    def add_to(self, s):
        t = s.target
        if s.kind == "list":
            items = self.lookup(t, create=True) if isinstance(t, Lookup) else self.ev(t)
            items.append(coerce(self.ev(s.expr), self.T(t).args[0]))
            return
        current = self.lookup(t, create=True) if isinstance(t, Lookup) else self.ev(t)
        v = self.ev(s.expr)
        if s.kind == "text":
            self.store(t, current + v)
        elif isinstance(current, float) or isinstance(v, float):
            self.store(t, float(current) + float(v))
        else:
            self.store(t, wrap(current + v))

    def ask(self, prompt, t):
        while True:
            text = prompt if not prompt or prompt[-1] in " \n" else prompt + " "
            self.out.write(text)
            self.out.flush()
            line = self.inp.readline()
            if not line:
                self.fail_as("input", "There is no more input to read.")
            line = line.rstrip("\n").rstrip("\r")
            if t.name == "Text":
                return line
            m = (INT_RE if t.name == "Int" else DEC_RE).fullmatch(line)
            if m:
                return int(m.group(1)) if t.name == "Int" else float(m.group(1))
            self.out.write("Please type a whole number.\n" if t.name == "Int" else "Please type a number.\n")

    # ── whole program ──

    def run(self):
        try:
            missing = [name for name in self.types.settings if not os.environ.get(name)]
            if missing:
                self.fail_as("setting", "Missing settings: " + ", ".join(missing) + ".")
            self.run_block([s for s in self.prog if not isinstance(s, (Handler, FuncDef))])
            handlers = [s for s in self.prog if isinstance(s, Handler) and not is_job(s)]
            if handlers and isinstance(handlers[0].cond, Builtin) and handlers[0].cond.name == "web_is":
                self.handlers_ = handlers
                self.kinds_ = rule_kinds(self.prog, rule_temporaries(self.prog))
                self.serve_web(handlers)
            elif handlers:
                self.serve(handlers)
        except ExitSignal:
            pass
        finally:
            self.out.flush()

    def traced_query(self, e, args, file, line):
        from .query_trace import finish, now
        start = now() if line > 0 else None
        if start is None:
            return self.db_query(e, args)
        failed = True
        try:
            result = self.db_query(e, args)
            failed = False
            return result
        finally:
            finish(self.slow_query_ns, start, file, line, failed)

    def db_query(self, e, args):
        with trace_span("db.query"):
            return self._db_query(e, args)

    def _db_query(self, e, args):
        """A query with its values bound in place of ?, the rows as JSON text (the same as runtime/db.c)."""
        import sqlite3
        db, sql = args[0], args[1]
        if db.startswith(("postgresql://", "postgres://")):
            from . import postgres
            values = []
            for x, v in zip(e.args[2:], args[2:]):
                kind = self.T(x).name
                digits = CURRENCY[kind[6:]]["digits"] if kind.startswith("Money:") else 0
                values.append(postgres.param(v, kind, digits))
            return self.pg_operation(db, postgres.query, db, sql, values)
        values = []
        for x, v in zip(e.args[2:], args[2:]):
            t = self.T(x)
            if t.name.startswith("Money:"):
                v = v / 10 ** CURRENCY[t.name[6:]]["digits"]
            elif t.name == "Bool":
                v = int(v)
            values.append(v)
        try:
            con = sqlite3.connect(db)
            self.track_database(db)
            try:
                cur = con.execute(sql, values)
                cols = [c[0] for c in cur.description] if cur.description else []
                rows = [dict(zip(cols, [None if isinstance(x, bytes) else x for x in r])) for r in cur.fetchall()]
                con.commit()
            finally:
                con.close()
        except sqlite3.Error as err:
            self.fail_as("database", f"The database said: {err}.")
        return json.dumps(rows, ensure_ascii=False, separators=(", ", ": "))

    # ── kinds kept in a database by themselves: the same tables and writes as runtime/db.c ──

    def track_database(self, file):
        if file not in ("", ":memory:") and file not in self.database_paths and len(self.database_paths) < 64:
            self.database_paths[file] = None

    def pg_operation(self, db, operation, *args):
        from .postgres import Error
        try:
            result = operation(*args)
            self.track_database(db)
            return result
        except Error as err:
            self.fail_as("database", f"The database said: {str(err).rstrip('.')}.")

    def kept_open(self, file):
        import sqlite3
        try:
            con = sqlite3.connect(file, isolation_level=None)
            self.track_database(file)
            return con
        except sqlite3.Error as err:
            self.fail_as("database", f"The database said: {err}.")

    def db_indexes(self, file, table, plan):
        import sqlite3
        quote = lambda name: '"' + name.replace('"', '""') + '"'
        q = quote(table)
        columns, indexes = json.loads(plan)
        con = self.kept_open(file)
        try:
            con.execute("BEGIN IMMEDIATE")
            ascii_lower = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
            have = {c[0].translate(ascii_lower) for c in con.execute(f"SELECT * FROM {q} LIMIT 0").description}
            from .db_migrations import apply_columns
            apply_columns(con, table, [col for col in columns if col.translate(ascii_lower) not in have])
            for name, sql in indexes:
                existing = con.execute("SELECT sql FROM sqlite_master WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
                if existing is None:
                    con.execute(sql)
                elif existing[0] != sql:
                    raise sqlite3.OperationalError("A declared index name is already used by a different schema")
            con.execute("COMMIT")
            return 0
        except sqlite3.Error as err:
            self.fail_as("database", f"The database said: {err}.")
        finally:
            con.close()

    def db_rows(self, file, table):
        with trace_span("db.load"):
            return self._db_rows(file, table)

    def _db_rows(self, file, table):
        """The rows of the table as a JSON list of things in their order; "" when the table is new."""
        if file.startswith(("postgresql://", "postgres://")):
            from . import postgres
            return self.pg_operation(file, postgres.rows, file, table)
        import sqlite3
        q = '"' + table.replace('"', '""') + '"'
        rows = []
        self.kept[(file, table)] = rows
        con = self.kept_open(file)
        try:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? COLLATE NOCASE", (table,)).fetchall():
                con.execute(f'CREATE TABLE {q} (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL)')
                return ""
            cur = con.execute(f'SELECT * FROM {q} ORDER BY "_order", _id')
            # SQLite folds ASCII case for identifiers. Only normalize our metadata.
            lower_ascii = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
            cols = []
            for name, *_ in cur.description:
                folded = name.translate(lower_ascii)
                cols.append(folded if folded in ("_id", "_order") else name)
            out = []
            for n, r in enumerate(cur.fetchall(), 1):
                fields = []
                for c, x in zip(cols, r):
                    if c in ("_id", "_order") or x is None:
                        continue
                    if isinstance(x, bytes):
                        val = x.decode("utf-8", "replace")
                    else:
                        val = json.dumps(x, ensure_ascii=False)
                    fields.append(json.dumps(c, ensure_ascii=False) + ": " + val)
                out.append("{" + ", ".join(fields) + "}")
                row = dict(zip(cols, r))
                rows.append([row.get("_id", n), row.get("_order", n), None])
            return "[" + ", ".join(out) + "]"
        except sqlite3.Error as err:
            self.fail_as("database", f"The database said: {err}.")
        finally:
            con.close()

    def db_keep(self, file, table, text):
        with trace_span("db.keep"):
            return self._db_keep(file, table, text)

    def _db_keep(self, file, table, text, *, con=None, staged=None):
        """Write what changed in the list since it was read or written last, in one transaction."""
        if file.startswith(("postgresql://", "postgres://")):
            from . import postgres
            return self.pg_operation(file, postgres.keep, file, table, text)
        import sqlite3
        q = lambda name: '"' + name.replace('"', '""') + '"'
        key = (file,table)
        rows = self.kept.setdefault(key, []) if staged is None else staged.setdefault(key,[r[:] for r in self.kept[key]])
        items = [json.dumps(x, ensure_ascii=False, separators=(", ", ": ")) for x in json.loads(text or "[]")]
        if rows and rows[0][2] is None and len(rows) == len(items):     # just read back: the same things
            for r, x in zip(rows, items):
                r[2] = x
            return 0
        n, m = len(rows), len(items)
        pre = post = 0
        while pre < n and pre < m and rows[pre][2] == items[pre]:
            pre += 1
        while post < n - pre and post < m - pre and rows[n - 1 - post][2] == items[m - 1 - post]:
            post += 1
        if pre == n == m:
            return 0
        olds, news = n - pre - post, m - pre - post
        both = min(olds, news)

        def values(x):
            out = []
            for k, v in json.loads(x).items():
                if k in ("_id", "_order"):
                    continue
                if isinstance(v, bool) or isinstance(v, (list, dict)):
                    v = json.dumps(v, ensure_ascii=False, separators=(", ", ": ")).encode()
                out.append((k, v))
            return out

        owns_connection = con is None
        if owns_connection:
            con = self.kept_open(file)
        try:
            if owns_connection:
                con.execute("BEGIN IMMEDIATE")
            # SQLite folds ASCII letters in identifiers, but not Unicode.
            lower_ascii = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
            have = {c[1].translate(lower_ascii) for c in con.execute(f"PRAGMA table_info({q(table)})")}
            additions = []
            for x in items[pre:pre + news]:
                for k, _ in values(x):
                    key = k.translate(lower_ascii)
                    if key not in have:
                        additions.append(k)
                        have.add(key)
            from .db_migrations import apply_columns
            apply_columns(con, table, additions)
            out = rows[:pre]
            for i in range(both):                    # changed in place
                r = rows[pre + i]
                vs = values(items[pre + i])
                if vs:
                    con.execute(f"UPDATE {q(table)} SET " + ", ".join(f"{q(k)} = ?" for k, _ in vs) + " WHERE _id = ?",
                                [v for _, v in vs] + [r[0]])
                out.append([r[0], r[1], items[pre + i]])
            for i in range(both, olds):              # taken out
                con.execute(f"DELETE FROM {q(table)} WHERE _id = ?", (rows[pre + i][0],))
            before = out[-1][1] if out else 0
            after = rows[n - post][1] if post else None
            for i in range(both, news):              # added
                order = (before + after) / 2 if after is not None else before + 1
                vs = values(items[pre + i])
                cur = con.execute(f'INSERT INTO {q(table)} ("_order"' + "".join(", " + q(k) for k, _ in vs) +
                                  ") VALUES (?" + ", ?" * len(vs) + ")", [float(order)] + [v for _, v in vs])
                out.append([cur.lastrowid, order, items[pre + i]])
                before = order
            out += rows[n - post:]
            if owns_connection:
                con.execute("COMMIT")
        except sqlite3.Error as err:
            self.fail_as("database", f"The database said: {err}.")
        finally:
            if owns_connection:
                con.close()
        rows[:] = out
        return 0


    def db_keep_pair(self, file, first, first_json, second, second_json):
        with trace_span("db.keep"):
            return self._db_keep_pair(file, first, first_json, second, second_json)

    def _db_keep_pair(self, file, first, first_json, second, second_json):
        if file.startswith(("postgresql://", "postgres://")):
            self.fail_as("database", "Paired kept writes require SQLite.")
        import sqlite3
        fold = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
        if (not file or file == ":memory:" or first.translate(fold) == second.translate(fold)
                or (file,first) not in self.kept or (file,second) not in self.kept):
            self.fail_as("database", "One SQLite change needs two initialized kept tables.")
        con = self.kept_open(file)
        staged = {}
        try:
            con.execute("BEGIN IMMEDIATE")
            self._db_keep(file,first,first_json,con=con,staged=staged)
            self._db_keep(file,second,second_json,con=con,staged=staged)
            con.execute("COMMIT")
        except sqlite3.Error as err:
            self.fail_as("database", f"The database said: {err}.")
        finally:
            con.close()                         # rolls back if either write or commit failed
        for key, rows in staged.items():
            self.kept[key][:] = rows
        return 0

    def serve_web(self, handlers):
        """A site: every request runs the first rule that matches it. "their ..." belongs to the visitor.
        Requests are received and answered in their own threads; the rules run one at a time."""
        import threading
        import socket
        import signal
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from .operations import Operations
        rules = threading.Lock()
        self.csrf_key = secrets.token_bytes(32)
        self.signin_attempts = {}
        tls = getattr(self, "tls", None)
        admission = threading.Lock()
        slots = threading.BoundedSemaphore(256)
        rates = {}
        done = threading.Event()
        changed = threading.Condition()     # what every visitor shares was changed: open pages hear it
        answered = [0]
        persist = next((s for s in self.prog if isinstance(s, Persist)), None)
        path = self.ev(persist.path) if persist else None
        if path:
            self.load(path)
        interp = self
        left = int(os.environ.get("PLAIN_WEB_EXIT_AFTER", "0") or 0)
        dev_key = os.environ.get("PLAIN_DEV_CSRF_KEY")
        if dev_key is not None:
            if left <= 0 or not re.fullmatch(r"[0-9a-f]{64}", dev_key):
                self.fail_as("site", "The development session key requires a loopback server and 64 hexadecimal digits.")
            self.csrf_key = bytes.fromhex(dev_key)
        ops = self.operations = Operations(self.out)

        import json
        rest_paths = {path.strip("/") for path, ops in json.loads(self.types.api_schema)["paths"].items()
                      if "x-plain-access" in ops.get("get", {})}

        class Site(BaseHTTPRequestHandler):
            timeout = 15          # a visitor that sends nothing is let go

            def log_message(self, *a):
                pass

            def do_GET(self):
                self.answer("GET")

            def do_POST(self):
                self.answer("POST")

            def __getattr__(self, name):
                if name.startswith("do_") and any(path_match(p, self.path.partition("?")[0]) is not None for p in rest_paths):
                    return lambda: self.answer(name[3:])
                raise AttributeError(name)

            def answer(self, method):
                from .uploads import MAX_BODY
                now = time.monotonic()
                with admission:
                    address = self.client_address[0]
                    if address not in rates and len(rates) >= 1024:
                        rates.pop(min(rates, key=lambda key: rates[key][1]))
                    old, at = rates.get(address, (120, now))
                    available = min(120, old + (now - at) * 30)
                    rates[address] = (available - 1 if available >= 1 else available, now)
                if available < 1:
                    ops.request(method, self.path, 429, time.monotonic() - now, 0)
                    self.send_response(429)
                    self.send_header("Retry-After", "1")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                if len(self.headers.get_all("Content-Length", [])) > 1 or "Transfer-Encoding" in self.headers:
                    n = -1
                if n < 0 or n > MAX_BODY:
                    code = 413 if n > MAX_BODY else 400
                    ops.request(method, self.path, code, time.monotonic() - now, 0)
                    self.send_error(code)
                    return
                body = self.rfile.read(n) if n else b""
                if len(body) != n:
                    return
                if method == "GET" and self.path == "/events" and getattr(interp, "is_app", False):
                    ops.request(method, self.path, 200, time.monotonic() - now, 0)
                    return self.watch()
                with rules:
                    with ops.lock:
                        ops.busy += 1
                    try:
                        incoming = self.headers.get_all("traceparent", [])
                        with trace_span("http.server", incoming[0].strip(" \t") if len(incoming) == 1 else "") as trace:
                            status, headers, text = interp.web_request(method, self.path, body, self.headers.get("Cookie", ""),
                                                                       self.headers, self.client_address[0])
                            trace["error"] = status >= 400
                            ops.request(method, self.path, status, time.monotonic() - now, interp.ctx.get("rule_line", 0))
                    except ExitSignal:
                        self.close_connection = True
                        done.set()
                        return
                    finally:
                        with ops.lock:
                            ops.busy -= 1
                    headers = [(k, v) for k, v in headers if k not in ("Cache-Control", "X-Content-Type-Options")]
                    nonce, token = interp.ctx["nonce"], interp.csrf()
                    account_link_referrer = interp.ctx.get("account_link_referrer", False)
                    if path:
                        interp.save(path)
                    live = interp.ctx.get("live")
                if live:
                    with changed:
                        changed.notify_all()
                data = b"" if status in (204, 304) else text if isinstance(text, bytes) else text.encode("utf-8")
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                for k, v in interp.security_headers(nonce, account_link_referrer):
                    self.send_header(k, v)
                if tls:
                    self.send_header("Strict-Transport-Security", "max-age=31536000")
                self.send_header("X-Plain-CSRF", token)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                with rules:
                    answered[0] += 1
                    if left and answered[0] >= left:
                        done.set()

            def watch(self):
                """GET /events: an app's open page hears when what every visitor shares changes (runtime/web.c)."""
                self.close_connection = True
                self.send_response(200)
                for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-cache"),
                             ("X-Accel-Buffering", "no")):
                    self.send_header(k, v)
                if tls:
                    self.send_header("Strict-Transport-Security", "max-age=31536000")
                self.end_headers()
                with rules:
                    answered[0] += 1
                    if left and answered[0] >= left:
                        done.set()
                told = values.LIVE[0]
                with ops.lock:
                    ops.watchers += 1
                try:
                    self.wfile.write(f"retry: 2000\n\ndata: {told}\n\n".encode())
                    self.wfile.flush()
                    quiet = 0.0
                    while not done.is_set():
                        with changed:
                            changed.wait(0.5)
                        if values.LIVE[0] != told:
                            told = values.LIVE[0]
                            self.wfile.write(f"data: {told}\n\n".encode())
                            quiet = 0.0
                        elif quiet >= 20:
                            self.wfile.write(b": still here\n\n")
                            quiet = 0.0
                        else:
                            quiet += 0.5
                            continue
                        self.wfile.flush()
                except OSError:
                    pass
                finally:
                    with ops.lock:
                        ops.watchers -= 1

        class Server(ThreadingHTTPServer):
            daemon_threads = False        # the last answers are sent before the program ends

            def process_request(self, request, address):
                if not slots.acquire(blocking=False):
                    self.shutdown_request(request)
                    return
                try:
                    super().process_request(request, address)
                except BaseException:
                    slots.release()
                    raise

            def process_request_thread(self, request, address):
                try:
                    if tls:
                        request.settimeout(15)
                        try:
                            if request.recv(1, socket.MSG_PEEK) == b"\x16":
                                request = tls.wrap_socket(request, server_side=True)
                            else:
                                with request.makefile("rb") as stream:
                                    line = stream.readline(8192).split(b" ")
                                path = line[1] if len(line) >= 3 else b"/"
                                if not path.startswith(b"/") or path.startswith(b"//") or any(c < 33 or c > 126 for c in path):
                                    path = b"/"
                                origin = interp.public_origin or f"https://localhost:{self.server_address[1]}"
                                method = line[0].decode("ascii", errors="replace")
                                ops.request(method, path.decode("ascii"), 308, 0, 0)
                                request.sendall(b"HTTP/1.1 308 Permanent Redirect\r\nLocation: " + origin.encode("ascii") + path +
                                                b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                                self.shutdown_request(request)
                                return
                        except OSError:
                            self.shutdown_request(request)
                            return
                    super().process_request_thread(request, address)
                finally:
                    slots.release()

        server = Server(("127.0.0.1" if left else "0.0.0.0", int(os.environ.get("PORT", "8080"))), Site)
        signals = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                signals[sig] = signal.signal(sig, lambda *_: done.set())
        jobs = [threading.Thread(target=self.job_loop, args=(job, rules, done, path, changed))
                for job in self.prog if is_job(job)]
        for job in jobs:
            job.start()
        scheme = "https" if tls else "http"
        print(f"The site is running at {scheme}://localhost:{server.server_address[1]}", file=sys.stderr, flush=True)
        server.timeout = 0.2
        try:
            while not done.is_set():
                server.handle_request()
        finally:
            done.set()
            with changed:
                changed.notify_all()
            server.server_close()
            for job in jobs:
                job.join()
            if path:
                self.save(path)
            for sig, previous in signals.items():
                signal.signal(sig, previous)
            self.operations = None

    def job_loop(self, job, rules, done, path, changed):
        """every 5 minutes, …: the job runs alone, like a rule that changes what visitors share. A failing run is
        reported and the next one comes as usual."""
        import time
        timing = job_timing(job.cond)
        due = job_first_run(timing, time.time())
        while not done.wait(max(0.0, due - time.time())):
            with rules:
                if done.is_set():
                    return
                values.LIVE[0] += 1
                self.ctx = {"chat": None, "method": "", "path": "", "form": {}, "reply": [], "redirect": None,
                            "text": "", "name": ""}
                try:
                    self.run_block(job.body)
                except ExitSignal:
                    done.set()
                    return
                except EngError as err:
                    print(err.report(), file=sys.stderr, flush=True)
                    with self.operations.lock:
                        self.operations.failed += 1
                with self.operations.lock:
                    self.operations.jobs += 1
                if path:
                    self.save(path)
                self.out.flush()
            with changed:
                changed.notify_all()
            now = time.time()
            due += timing[0]
            while due <= now:          # a run that took too long skips the times it missed
                due += timing[0]

    def strict_body_form(self):
        from urllib.parse import unquote_to_bytes
        import re
        ctx = self.ctx
        media = ctx["headers"].get("Content-Type", "").split(";", 1)[0].lower()
        body = ctx["body"]
        if ctx["method"] != "POST" or media != "application/x-www-form-urlencoded" or len(body) > 65536 or b"\0" in body:
            return None
        result = {}
        for pair in body.split(b"&") if body else ():
            key, eq, value = pair.partition(b"=")
            if not eq or len(result) >= 128 or re.search(rb"%(?![0-9a-fA-F]{2})|%00", pair):
                return None
            key = unquote_to_bytes(key.replace(b"+", b" "))
            if not re.fullmatch(rb"[a-zA-Z0-9_.%|~-]+", key):
                return None
            key = key.decode("ascii")
            if key in result:
                return None
            try:
                result[key] = unquote_to_bytes(value.replace(b"+", b" ")).decode("utf-8")
            except UnicodeDecodeError:
                return None
        return result

    def web_request(self, method, target, body, cookie, request_headers, address):
        path, _, query = target.partition("?")
        sid, new = None, False
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "plain_id" and len(v) <= 19 and v.isascii() and v.isdigit() and 0 < int(v) < (1 << 62):
                sid = int(v)
        if sid is None:
            sid, new = secrets.randbits(62) + 1, True
        form = form_fields(query)
        self.ctx = {"chat": sid, "method": method, "path": path, "query": query, "form": form, "reply": [], "redirect": None,
                    "body": body, "headers": request_headers, "text": "", "name": "",
                    "nonce": secrets.token_hex(16), "submitted_token": "", "address": address}
        secure = "; Secure" if getattr(self, "tls", None) else ""
        headers = [("Set-Cookie", f"plain_id={sid}; Path=/; HttpOnly; SameSite=Lax{secure}")] if new else []
        if method == "GET" and path == "/health":
            from .operations import databases_healthy
            ok = databases_healthy(self.database_paths)
            return (200 if ok else 503), headers + [("Content-Type", "text/plain; charset=utf-8")], \
                ("ok\n" if ok else "Database unavailable.\n")
        if method == "GET" and path == "/metrics":
            if not self.operations.may_read_metrics(address, request_headers):
                return 404, headers + [("Content-Type", "text/plain; charset=utf-8")], "Not found"
            return 200, headers + [("Content-Type", "text/plain; version=0.0.4; charset=utf-8")], self.operations.metrics()
        try:
            fields = None
            if getattr(self, "uploads", False):
                from . import uploads
                if method == "GET" and path.startswith(uploads.PREFIX):
                    file = uploads.read(sid, path)
                    if file:
                        return 200, headers + [("Content-Type", file[0]), ("Cache-Control", "no-store"),
                                               ("X-Content-Type-Options", "nosniff")], file[1]
                    return 404, headers + [("Content-Type", "text/plain; charset=utf-8")], "Not found"
                media = request_headers.get("Content-Type", "")
                if media.lower().startswith("multipart/form-data"):
                    fields, self.ctx["uploads"] = uploads.parse(media, body)
            if fields is None:
                fields = form_fields(body.split(b"\0", 1)[0].decode("utf-8", "replace"))
            self.ctx["submitted_token"] = fields.get("_csrf", "")
            form.update(fields)
            for h, kind in zip(self.handlers_, self.kinds_):
                self.line, self.file = h.line, h.file
                if self.ev(h.cond):
                    self.ctx["rule_line"] = h.line
                    self.ctx["shared_post"] = kind == 2 and method == "POST"
                    self.run_block(h.body)
                    break
            else:
                app = getattr(self, "app_name", "") or \
                    os.path.splitext(os.path.basename(self.handlers_[0].file or "site"))[0]
                found = served_file(self.files_dir, path) if method == "GET" else None
                if found:
                    return 200, headers + [("Content-Type", found[0])], found[1]
                if path == "/manifest.webmanifest":      # what makes the site installable on a phone
                    return 200, headers + [("Content-Type", "application/manifest+json")], app_manifest(app)
                if path == "/icon.svg":
                    return 200, headers + [("Content-Type", "image/svg+xml")], app_icon(app)
                return 404, headers + [("Content-Type", "text/plain; charset=utf-8")], "Not found"
        except EngError as err:
            if err.kind in ("form", "upload"):
                return 400, headers + [("Content-Type", "text/plain; charset=utf-8")], err.message
            print(err.report(), file=sys.stderr, flush=True)
            return 500, headers + [("Content-Type", "text/plain; charset=utf-8")], \
                f"Something went wrong: {err.message}"
        if self.ctx.get("cookie"):
            headers = [("Set-Cookie", f"plain_id={self.ctx['cookie']}; Path=/; HttpOnly; SameSite=Lax{secure}")]
        if self.ctx["redirect"] is not None:
            return 303, headers + [("Location", self.ctx["redirect"])], ""
        text = "\n".join(self.ctx["reply"])
        if method == "GET" and self.ctx.get("fragment_page") and self.ctx.get("status", 200) == 200:
            from .live_fragments import render
            offered = (request_headers.get_all("X-Plain-Fragments", []) if hasattr(request_headers, "get_all")
                       else [request_headers.get("X-Plain-Fragments", "")])
            text, fragments = render(text, offered[0].strip(" \t") if len(offered) == 1 else "", self.ctx["nonce"])
            if fragments:
                return 200, headers + [("Content-Type", "application/vnd.plain.fragments+json"),
                                       ("Cache-Control", "no-store")], text
        if self.ctx.get("workspace_sse"):
            return 200, headers + [("Content-Type","text/event-stream"), ("Cache-Control","no-store")], text
        if self.ctx.get("json_reply"):
            return self.ctx.get("status", 200), headers + self.ctx.get("rest_headers", []) + [("Content-Type", "application/json; charset=utf-8"),
                                                           ("Cache-Control", "no-store")], text
        return self.ctx.get("status", 200), headers + [("Content-Type", content_type(text))], text

    def csrf(self):
        return hmac.digest(self.csrf_key, str(self.ctx["chat"]).encode("ascii"), "sha256").hex()

    def signin_allowed(self, name):
        name = lower(name.strip())
        now = time.monotonic()
        attempts = self.signin_attempts
        if name not in attempts and len(attempts) >= 1024:
            expired = [key for key, (_, started) in attempts.items() if now - started >= 300]
            if not expired:
                self.signin_log(name, "locked")
                return False
            for key in expired:
                del attempts[key]
        times, started = attempts.get(name, (0, now))
        if now - started >= 300:
            times, started = 0, now
        if times >= 5:
            self.signin_log(name, "locked")
            return False
        attempts[name] = (times + 1, started)
        return True

    def signin_log(self, account, result):
        account = lower(account.strip()).encode("utf-8")[:254].decode("utf-8", errors="ignore")
        record = {"event": "signin", "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "account": account, "address": self.ctx["address"], "result": result}
        print(json.dumps(record, ensure_ascii=False, separators=(",", ":")), file=sys.stderr, flush=True)

    def verified_post(self, ok):
        if ok and self.ctx.get("shared_post"):
            values.LIVE[0] += 1
            self.ctx["live"] = True
        return ok

    @staticmethod
    def security_headers(nonce, account_link_referrer=False):
        return [
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer" if account_link_referrer else "strict-origin-when-cross-origin"),
            ("X-Frame-Options", "DENY"),
            ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
            ("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'self'; "
             "frame-ancestors 'none'; form-action 'self'; img-src 'self' https: data:; "
             f"script-src 'self' 'nonce-{nonce}'; style-src 'self' 'nonce-{nonce}'; style-src-attr 'unsafe-inline'"),
        ]

    def serve(self, handlers):
        persist = next((s for s in self.prog if isinstance(s, Persist)), None)
        path = self.ev(persist.path) if persist else None
        if path:
            self.load(path)
        self.bot = Telegram()
        while True:
            msg = self.bot.next()
            if msg is None:
                return
            self.ctx["chat"], self.ctx["text"], self.ctx["name"] = msg
            for h in handlers:          # the first rule that matches wins
                self.line, self.file = h.line, h.file
                if self.ev(h.cond):
                    self.run_block(h.body)
                    break
            if path:
                self.save(path)

    # ── bot memory on disk: same JSON as runtime/telegram.c ──

    def save(self, path):
        enc = to_data
        data = {"globals": {n: enc(self.globals[n], t) for n, _, t in self.types.variables("global")
                            if n not in self.stored},
                "users": {str(chat): {n[len("their."):]: enc(v, self.user_types[n]) for n, v in vals.items()}
                          for chat, vals in self.users.items()}}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)

    def load(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return

        dec = from_data
        for n, _, t in self.types.variables("global"):
            if n in data.get("globals", {}) and n not in self.stored:
                self.globals[n] = dec(data["globals"][n], t)
        for chat, vals in data.get("users", {}).items():
            try:
                chat_id = int(chat)
            except ValueError:
                continue
            user = {n: zero(t) for n, t in self.user_types.items()}
            for n, t in self.user_types.items():
                short = n[len("their."):]
                if short in vals:
                    user[n] = dec(vals[short], t)
            self.users[chat_id] = user


def run(prog, types, argv=(), out=sys.stdout, inp=sys.stdin):
    vm = Interpreter(prog, types, argv, out, inp)
    try:
        vm.run()
    finally:
        if vm._python_worker is not None:
            vm._python_worker.close()
