"""Core IR -> LLVM IR text, linked with runtime/*.c (and Boehm GC) into a native executable."""

import dataclasses
import hashlib
import re
import os
import shutil
import struct
import subprocess
import sys
import tempfile

from .core import (AddTo, Ask, Assign, Bin, Break, Builtin, Call, CallStmt, Cmp, Concat, Continue, Dec, CopyFile, DeleteFile,
                   EmptyMap, Exit, ForEach, ForRange, FuncDef, Handler, If, Index, IsNum, ListLit, Logic, Lookup,
                   Msg, MsgNum, Name, Num, OneOf, Persist, Print, Random, RandomItem, RemoveAt, RemoveKey,
                   RemoveValue, Repeat, Reply, Return, Reverse, Slice, Sort, Text, BoolLit, Truth, Var, While, WriteFile,
                   english, is_bot, walk_stmts, New, Field, Nothing, Try, Fail, ErrorText, Comprehension, BestBy,
                   FromJson, Eval, Lambda, Apply, lambdas_in, IsKind, Parallel, walk_expr, stmt_exprs, ToMoney,
                   Foreign, foreign_in, spec_phrase, Background, Await, english, stored_lists, is_as_one, as_one_names, rule_temporaries, rule_kinds, is_job, job_timing)
from fractions import Fraction
from decimal import Decimal
from .errors import EngError
from .types import BOOL, FLOAT, INT, RATIO, TEXT, desc
from .values import JSON_WANTS, NUMBER_FORMATS, TIME_UNITS

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME_DIR = os.path.join(HERE, "runtime")
CORE_SOURCES = ["core.c", "text.c", "list.c", "map.c", "files.c", "json.c", "crypto.c", "pattern.c", "time.c", "jsonpath.c"]
NET_SOURCES = ["net.c"]
BOT_SOURCES = ["telegram.c"]
WEB_SOURCES = ["telegram.c", "web.c"]     # visitors keep "their ..." the same way bot users do
DB_SOURCES = ["db.c"]


def is_web(prog):
    return any(isinstance(s, Handler) and isinstance(s.cond, Builtin) and s.cond.name == "web_is" for s in prog)

def shared_database(prog):
    """A literal PostgreSQL memory target enrolls this whole native app."""
    memories = [s for s in prog if isinstance(s, Persist)]
    selected = next((s for s in memories if isinstance(s.path, Text)
                     and s.path.value.startswith(("postgresql://", "postgres://"))), None)
    if selected is None:
        return None
    if (len(memories) != 1 or not is_web(prog) or not sys.platform.startswith("linux")
            or any(is_job(s) for s in prog) or not stored_lists(prog)):
        raise EngError("Shared PostgreSQL memory needs one native Linux app with a kept list and no schedules.",
                       selected.line, selected.file)
    target = selected.path.value
    for s in walk_stmts(prog):
        for root in stmt_exprs(s):
            for e in walk_expr(root):
                if isinstance(e, Builtin) and e.name == "workspace_acl":
                    raise EngError("Shared PostgreSQL memory does not support workspaces.", s.line, s.file)
                if isinstance(e, Builtin) and e.name in ("db_query", "db_keep_pair", "enable_uploads"):
                    raise EngError("Shared PostgreSQL memory does not support raw SQL, paired SQLite writes or uploads.",
                                   s.line, s.file)
                if isinstance(e, Builtin) and e.name in ("db_rows", "db_keep"):
                    if not isinstance(e.args[0], Text) or e.args[0].value != target:
                        raise EngError("Use the same literal PostgreSQL database for shared memory and app queries.",
                                       s.line, s.file)
    return target


LLT = {"ByteBuffer": "ptr", "Maybe": "ptr", "Int": "i64", "Float": "double", "Bool": "i1", "Text": "ptr", "List": "ptr", "Map": "ptr", "Nothing": "void",
       "Function": "ptr", "Job": "ptr", "Ratio": "ptr"}

with open(os.path.join(RUNTIME_DIR, "declarations.llvm"), encoding="utf-8") as _f:
    DECLS = _f.read().rstrip("\n")   # the runtime's functions, shared with compiler-rs


def llt(t):
    if t.name.startswith("Money:"):
        return "i64"
    if t.name.startswith("Exact:"):
        return "{i64, i64}"
    return "ptr" if t.name.startswith("Kind:") else LLT[t.name]


def int_like(t):
    """Whole numbers and money both live in an i64."""
    return t.name == "Int" or t.name.startswith("Money:")


def san(name):
    return "".join(ch if ch.isalnum() or ch in "._" else "_" for ch in name)


def fconst(x):
    return "0x" + struct.pack(">d", x).hex().upper()


class Fn:
    def __init__(self, gen, header):
        self.gen = gen
        self.header = header
        self.lines = []
        self.allocas = []
        self.prologue = []
        self.tmp = 0
        self.terminated = False
        self.loops = []           # (continue label, break label, "try" depth at the loop)
        self.tries = 0            # how many "try" blocks the code being emitted is inside
        self.volatile = False     # the function has "try": keep variables in memory across longjmp

    def t(self):
        self.tmp += 1
        return f"%t{self.tmp}"

    def label(self, hint):
        self.gen.lbl += 1
        return f"{hint}.{self.gen.lbl}"

    def emit(self, s):
        if self.terminated:
            self.start(self.label("dead"))
        if self.volatile:
            if " = load " in s:
                s = s.replace(" = load ", " = load volatile ", 1)
            elif s.startswith("store "):
                s = "store volatile " + s[6:]
        self.lines.append("  " + s)

    def start(self, label):
        if not self.terminated:
            self.lines.append(f"  br label %{label}")
        self.lines.append(f"{label}:")
        self.terminated = False

    def term(self, s):
        self.emit(s)
        self.terminated = True

    def alloca(self, name, ty):
        self.allocas.append(f"  {name} = alloca {ty}")

    def text(self):
        return "\n".join([self.header + " {", "entry:"] + self.allocas + self.prologue + self.lines + ["}"])


def _timer_delay(lam, types):
    """Only a single captured Int passed straight through a literal wait."""
    call = lam.body
    if lam.params or len(lam.captures) != 1 or not isinstance(call, Call) or len(call.args) != 1:
        return None
    inner, outer = lam.captures[0]
    arg = call.args[0]
    if not (isinstance(inner, Var) and isinstance(arg, Var) and arg.scope == "local"
            and arg.func == lam.name and arg.name == inner.name
            and types.of(arg).name == types.of(outer).name == "Int"):
        return None
    sig = call.func
    if (len(sig.params) != 1 or sig.dispatch is not None or sig.member_of or not sig.returns
            or sig.part or sig.uses_bot or len(sig.body) != 2
            or types.ret_type(sig).name != "Int" or types.param_types(sig)[0].name != "Int"):
        return None
    first, last = sig.body
    if not isinstance(first, Eval) or not isinstance(last, Return):
        return None
    wait, result = first.expr, last.expr
    if not (isinstance(result, Var) and result.scope == "local" and result.func == sig.name
            and result.name == sig.params[0] and isinstance(wait, Builtin)
            and wait.name == "wait" and len(wait.args) == 2):
        return None
    amount, unit = wait.args
    if isinstance(amount, Num) and isinstance(unit, Num) and unit.value in (1, 1000):
        ms = amount.value * unit.value
        if 1 <= ms <= 60_000:
            return ms
    return None


def _budget_delays(lam, types):
    """Only a single captured Int passed through two literal waits."""
    call = lam.body
    if lam.params or len(lam.captures) != 1 or not isinstance(call, Call) or len(call.args) != 1:
        return None
    inner, outer = lam.captures[0]
    arg = call.args[0]
    if not (isinstance(inner, Var) and isinstance(arg, Var) and arg.scope == "local"
            and arg.func == lam.name and arg.name == inner.name
            and types.of(arg).name == types.of(outer).name == "Int"):
        return None
    sig = call.func
    if (len(sig.params) != 1 or sig.dispatch is not None or sig.member_of or not sig.returns
            or sig.part or sig.uses_bot or len(sig.body) != 3
            or types.ret_type(sig).name != "Int" or types.param_types(sig)[0].name != "Int"):
        return None
    first, second, last = sig.body
    if not isinstance(first, Eval) or not isinstance(second, Eval) or not isinstance(last, Return):
        return None
    result = last.expr
    if not (isinstance(result, Var) and result.scope == "local" and result.func == sig.name
            and result.name == sig.params[0]):
        return None
    delays = []
    for stmt in (first, second):
        wait = stmt.expr
        if not isinstance(wait, Builtin) or wait.name != "wait" or len(wait.args) != 2:
            return None
        amount, unit = wait.args
        if not (isinstance(amount, Num) and isinstance(unit, Num) and unit.value in (1, 1000)):
            return None
        ms = amount.value * unit.value
        if not 1 <= ms <= 60000:
            return None
        delays.append(ms)
    return tuple(delays)


def scalar_tail_shape(lam, types, timers):
    def local(v, owner, name):
        return isinstance(v, Var) and v.scope == "local" and v.func == owner.name and v.name == name

    def direct(work):
        if work.params or len(work.captures) != 1 or not isinstance(work.body, Call):
            return None
        f = work.body.func
        if (len(f.params) != 1 or not f.returns or f.dispatch is not None
                or f.member_of or f.part or f.uses_bot or types.ret_type(f).name != "Int"
                or types.param_types(f)[0].name != "Int"):
            return None
        cap, outer = work.captures[0]
        if (len(work.body.args) == 1 and local(work.body.args[0], work, cap.name)
                and types.of(outer).name == "Int"):
            return f
        return None

    parent = direct(lam)
    if parent is None or len(parent.body) != 2:
        return None
    first, last = parent.body
    if not (isinstance(first, Assign) and isinstance(first.expr, Background)
            and isinstance(first.target, Var) and local(first.target, parent, first.target.name)
            and isinstance(last, Return) and isinstance(last.expr, Bin)
            and last.expr.op == "+" and isinstance(last.expr.left, Await)
            and local(last.expr.left.job, parent, first.target.name)
            and local(last.expr.right, parent, parent.params[0])
            and types.of(last.expr.left).name == "Int" and types.of(last.expr).name == "Int"):
        return None
    child = first.expr.work
    leaf = direct(child)
    if leaf is None or not local(child.captures[0][1], parent, parent.params[0]):
        return None
    delay = timers.get(child.name)
    if delay is not None:
        return leaf, first.line, last.line, delay
    if len(leaf.body) != 1:
        return None
    r = leaf.body[0]
    if (isinstance(r, Return) and isinstance(r.expr, Bin) and r.expr.op == "+"
            and local(r.expr.left, leaf, leaf.params[0]) and isinstance(r.expr.right, Num)
            and types.of(r.expr.right).name == "Int"):
        return leaf, first.line, last.line, None
    return None


def _probe_get(lam, types):
    call = lam.body
    if lam.captures or not isinstance(call, Call) or len(call.args) != 1:
        return None
    url = call.args[0]
    if not isinstance(url, Text) or not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/[a-zA-Z0-9/_-]*", url.value):
        return None
    if int(url.value.split(":")[2].split("/")[0]) > 65535:
        return None
    fn = call.func
    if (len(fn.params) != 1 or fn.dispatch or fn.member_of or fn.part or fn.uses_bot
            or types.ret_type(fn) != TEXT or len(fn.body) != 2):
        return None
    a, b = fn.body
    if not (isinstance(a, Assign) and isinstance(a.target, Var) and isinstance(b, Return)
            and isinstance(b.expr, Var) and a.target.name == b.expr.name and a.target.scope == b.expr.scope == "local"
            and a.target.func == b.expr.func == fn.name):
        return None
    e = a.expr
    if not isinstance(e, Builtin) or e.name != "fetch" or len(e.args) != 1:
        return None
    v = e.args[0]
    return (url.value, os.path.basename(a.file), a.line) if isinstance(v, Var) and v.scope == "local" and v.func == fn.name and v.name == fn.params[0] else None


@dataclasses.dataclass(frozen=True)
class FunctionOwnership:
    """Structured records of supported function emissions, not linkable units."""
    symbol: str
    file: str
    abi: tuple
    imports: tuple
    module_private_strings: tuple
    runtime_symbols: tuple
    module_private_constants: tuple = ()


class Gen:
    wasi_regions = False
    _ownership = None
    _partition_names = None

    def __init__(self, prog, funcs, types, file, *, _test_notes=False):
        self._test_notes = _test_notes
        self.scalar_resume_probe = False
        self.deadline_ms = None
        self.deadline_shape = None
        self.nested_cancel_policy = "legacy"
        self.nested_cancel_name = None
        self.profile_line = None
        self.cpu = False
        self.http_probe = not _test_notes and os.environ.get("PLAIN_EXPERIMENTAL_HTTP") == "1"
        self.cpu_physical_probe = False
        self.prog = prog
        self.funcs = funcs
        self.types = types
        self.file = file
        self.strings = {}
        self.lbl = 0
        self.f = None
        self.users = {name: k for k, (name, _, _) in enumerate(types.variables("user"))}
        self.user_types = {name: t for name, _, t in types.variables("user")}
        self.shared_db = shared_database(prog)
        self.globals_ = types.variables("global")
        web = is_web(prog)
        temps = rule_temporaries(prog) if web else []
        self.kinds = rule_kinds(prog, temps) if web else []
        self.temps = [g for g in self.globals_ if g[0] in temps]     # each request's own: locals of the rules
        self.globals_ = [g for g in self.globals_ if g[0] not in temps]
        self.temp_names = set(temps)
        self.main_locals = self.private_globals()
        self.builders = {(t.scope, t.name) for t in walk_all(prog)
                         if isinstance(t, AddTo) and t.kind == "text" and isinstance(t.target, Var)
                         for t in [t.target]}
        self.extra = []
        self.timer_enabled = (sys.platform.startswith("linux") and not is_web(prog) and not is_bot(prog)
                              and os.environ.get("PLAIN_EXPERIMENTAL_TIMER") == "1")
        self.timers = {}
        self.cdecls = {}          # C functions the program calls: symbol -> declaration
        self.links = []           # their libraries
        files = {os.path.basename(getattr(s, "file", "") or file) for s in walk_all(prog)}
        self.one_file = len(files) <= 1     # then the file name is set once, at start-up

    def private_globals(self):
        """Top-level variables that no function and no bot rule touches: they become locals of main,
        so LLVM can keep them in registers."""
        if any(isinstance(st, (Handler, Persist)) for st in self.prog):
            return set()
        used = set()
        for st in self.prog:
            if isinstance(st, FuncDef):
                used |= var_names(st.sig.body)
        return {name for name, _, _ in self.globals_} - used

    # ── helpers ──

    def T(self, e):
        return self.types.of(e)

    def string(self, s):
        if s not in self.strings:
            self.strings[s] = f"@.s{len(self.strings)}"
        symbol = self.strings[s]
        if self._ownership is not None:
            self._ownership["strings"][symbol] = s
        return symbol

    def call(self, ret, fn, args=""):
        if self._ownership is not None and fn in ("pl_out_int", "pl_out_text", "pl_out_print"):
            arg_types = {"pl_out_int": ("i64",), "pl_out_text": ("ptr",), "pl_out_print": ()}
            self._ownership["runtime"][fn] = ("runtime-function", ("void", arg_types[fn]))
        if ret == "{i64, i64}":     # a pair comes back through memory the function is given (as on every platform)
            slot = self.f.t()
            self.f.alloca(slot, ret)
            self.f.emit(f"call void @{fn}_to(ptr {slot}{', ' if args else ''}{args})")
            r = self.f.t()
            self.f.emit(f"{r} = load {ret}, ptr {slot}")
            return r
        if ret == "void":
            self.f.emit(f"call void @{fn}({args})")
            return None
        r = self.f.t()
        self.f.emit(f"{r} = call {ret} @{fn}({args})")
        return r

    def truthy(self, fn, args):
        r = self.call("i32", fn, args)
        b = self.f.t()
        self.f.emit(f"{b} = icmp ne i32 {r}, 0")
        return b

    def conv(self, v, src, dst):
        if dst.name == "Maybe" and src.name != "Maybe":      # a value goes where it may also be nothing
            inner = dst.args[0]
            v = self.conv(v, src, inner)
            if llt(inner) == "ptr":
                return v
            return self.call("ptr", "pl_box", f"i64 {self.to_slot(v, inner)}")
        if src.name == "Int" and dst.name == "Float":
            r = self.f.t()
            self.f.emit(f"{r} = sitofp i64 {v} to double")
            return r
        if src.name == "Int" and dst.name == "Ratio":
            return self.call("ptr", "pl_ratio_from_int", f"i64 {v}")
        return v

    def to_slot(self, v, t):
        if int_like(t):
            return v
        r = self.f.t()
        if t.name == "Float":
            self.f.emit(f"{r} = bitcast double {v} to i64")
        elif t.name == "Bool":
            self.f.emit(f"{r} = zext i1 {v} to i64")
        else:
            self.f.emit(f"{r} = ptrtoint ptr {v} to i64")
        return r

    def from_slot(self, v, t):
        if int_like(t):
            return v
        r = self.f.t()
        if t.name == "Float":
            self.f.emit(f"{r} = bitcast i64 {v} to double")
        elif t.name == "Bool":
            self.f.emit(f"{r} = trunc i64 {v} to i1")
        else:
            self.f.emit(f"{r} = inttoptr i64 {v} to ptr")
        return r

    def zero(self, t):
        if int_like(t):
            return "0"
        if t.name == "Float":
            return fconst(0.0)
        if t.name == "Bool":
            return "false"
        if t.name == "Text":
            return self.string("")
        if t.name.startswith("Kind:") or t.name in ("Function", "Job", "Maybe", "ByteBuffer"):
            return "null"
        if t.name == "Ratio":
            return self.call("ptr", "pl_ratio_from_int", "i64 0")
        if t.name == "List":
            return self.call("ptr", "pl_list_of", f"ptr {self.desc(t.args[0])}")
        return self.call("ptr", "pl_map_new", f"i32 {1 if t.args[0].name == 'Text' else 0}")

    def desc(self, t):
        return self.string(desc(t))

    def addr(self, v):
        if v.scope == "global" and v.name in self.temp_names:
            return f"%r.{san(v.name)}"
        if v.scope == "global":
            return f"%m.{san(v.name)}" if v.name in self.main_locals else f"@g.{san(v.name)}"
        if v.scope == "local":
            return f"%l.{san(v.name)}"
        return self.call("ptr", "pl_user_slot", f"i32 {self.users[v.name]}")

    # ── expressions ──

    def expr(self, e, share=True):
        """share=False: the value is only looked at right away (printed, compared, measured),
        so a text that is being built in place may stay unshared."""
        t = self.T(e)
        f = self.f
        if isinstance(e, Num):
            return str(e.value)
        if isinstance(e, Dec):
            return fconst(e.value)
        if isinstance(e, Text):
            return self.string(e.value)
        if isinstance(e, BoolLit):
            return str(e.value).lower()
        if isinstance(e, Truth):
            return "true"
        if isinstance(e, Var):
            a = self.addr(e)
            r = f.t()
            f.emit(f"{r} = load {llt(t)}, ptr {a}")
            if share and (e.scope, e.name) in self.builders:
                self.call("void", "pl_text_share", f"ptr {r}")
            return r
        if isinstance(e, Msg):
            return self.call("ptr", "pl_msg_text")
        if isinstance(e, Name):
            return self.call("ptr", "pl_msg_name")
        if isinstance(e, MsgNum):
            return self.call("i64", "pl_msg_number")
        if isinstance(e, IsNum):
            return self.truthy("pl_msg_is_number", "")
        if isinstance(e, Random):
            lo, hi = self.expr(e.low), self.expr(e.high)
            return self.call("i64", "pl_random", f"i64 {lo}, i64 {hi}")
        if isinstance(e, OneOf):
            vals = [self.conv(self.expr(x), self.T(x), t) for x in e.items]
            idx = self.call("i64", "pl_random", f"i64 0, i64 {len(vals) - 1}")
            acc = vals[-1]
            for k in range(len(vals) - 2, -1, -1):
                c, r = f.t(), f.t()
                f.emit(f"{c} = icmp eq i64 {idx}, {k}")
                f.emit(f"{r} = select i1 {c}, {llt(t)} {vals[k]}, {llt(t)} {acc}")
                acc = r
            return acc
        if isinstance(e, RandomItem):
            return self.from_slot(self.call("i64", "pl_list_random", f"ptr {self.expr(e.items)}"), t)
        if isinstance(e, Concat):
            vals = [(self.T(x), self.expr(x, False)) for x in e.parts]
            self.call("void", "pl_cat_begin")
            for pt, v in vals:
                self.out_value("cat", v, pt)
            return self.call("ptr", "pl_cat_end")
        if isinstance(e, ListLit):
            el = t.args[0]
            lst = self.call("ptr", "pl_list_of", f"ptr {self.desc(el)}")
            for x in e.items:
                v = self.to_slot(self.conv(self.expr(x), self.T(x), el), el)
                self.call("void", "pl_list_add", f"ptr {lst}, i64 {v}")
            return lst
        if isinstance(e, EmptyMap):
            return self.zero(t)
        if isinstance(e, Bin):
            return self.arith(e, t)
        if isinstance(e, Cmp):
            return self.compare(e)
        if isinstance(e, Logic):
            return self.logic(e)
        if isinstance(e, Index):
            c = self.expr(e.container)
            i = self.expr(e.index) if e.index is not None else "-1"
            if e.kind == "text":
                return self.call("ptr", "pl_text_char", f"ptr {c}, i64 {i}")
            if e.index is None:
                return self.from_slot(self.call("i64", "pl_list_get", f"ptr {c}, i64 {i}"), t)
            r = f.t()
            f.emit(f"{r} = load i64, ptr {self.item_ptr(c, i)}")
            return self.from_slot(r, t)
        if isinstance(e, Slice):
            c, a, b = self.expr(e.container), self.expr(e.start), self.expr(e.end)
            fn = "pl_text_slice" if t.name == "Text" else "pl_list_slice"
            return self.call("ptr", fn, f"ptr {c}, i64 {a}, i64 {b}")
        if isinstance(e, Lookup):
            return self.from_slot(self.lookup_slot(e, create=e.or_zero), t)
        if isinstance(e, Call):
            return self.call_fn(e)
        if isinstance(e, Builtin):
            return self.builtin(e, t)
        if isinstance(e, Nothing):
            return "null"
        if isinstance(e, ErrorText):
            return self.call("ptr", "pl_error_text")
        if isinstance(e, IsKind):
            return self.truthy("pl_is_kind", f"ptr {self.expr(e.expr)}, i32 {e.kind.id}")
        if isinstance(e, FromJson) and getattr(e, "cast", False):
            o = self.expr(e.expr)
            return self.call("ptr", "pl_as_kind", f"ptr {o}, i32 {e.spec[1].id}, ptr {self.string(english(e.expr))}")
        if isinstance(e, FromJson):
            v = self.call("i64", "pl_from_json", f"ptr {self.expr(e.expr)}, ptr {self.desc(t)}")
            return self.from_slot(v, t)
        if isinstance(e, Comprehension):
            items = self.expr(e.items)
            el, out_t = self.T(e.items).args[0], t.args[0]
            out = self.call("ptr", "pl_list_of", f"ptr {self.desc(out_t)}")

            def body(nxt):
                if e.cond is not None:
                    c = self.expr(e.cond)
                    take = f.label("each.take")
                    f.term(f"br i1 {c}, label %{take}, label %{nxt}")
                    f.start(take)
                v = self.conv(self.expr(e.expr), self.T(e.expr), out_t) if e.expr is not None else \
                    self.expr(e.var)
                self.call("void", "pl_list_add", f"ptr {out}, i64 {self.to_slot(v, out_t)}")
            self.each_item(items, el, e.var, body)
            return out
        if isinstance(e, BestBy):
            items = self.expr(e.items)
            keys, kt = self.keys_of(items, t, e.var, e.key)
            best = self.call("i64", "pl_list_best", f"ptr {items}, ptr {keys}, ptr {self.desc(kt)}, "
                                                    f"i32 {int(e.largest)}")
            return self.from_slot(best, t)
        if isinstance(e, Field):
            o = self.expr(e.obj)
            s = self.call("i64", "pl_obj_get", f"ptr {o}, i32 {e.kind.id}, i32 {e.kind.fields.index(e.field)}")
            return self.from_slot(s, t)
        if isinstance(e, Lambda):
            env = self.call("ptr", "pl_alloc", f"i64 {8 * (len(e.captures) + 1)}")
            f.emit(f"store ptr @plain.{san(e.name)}, ptr {env}")
            for k, (_, outer) in enumerate(e.captures, 1):
                v = self.to_slot(self.expr(outer), self.T(outer))
                p = f.t()
                f.emit(f"{p} = getelementptr inbounds i64, ptr {env}, i64 {k}")
                f.emit(f"store i64 {v}, ptr {p}")
            return env
        if isinstance(e, Apply):
            return self.apply(e)
        if isinstance(e, Background):
            lam = e.work
            if self.deadline_shape is not None and lam is self.deadline_shape[0]:
                first, second = self.deadline_shape[1]
                value = self.expr(lam.captures[0][1])
                self.cdecls["pl_job_start_budget"] = "declare ptr @pl_job_start_budget(i64, i64, i64, i64)"
                return self.call("ptr","pl_job_start_budget",
                                 f"i64 {value}, i64 {first}, i64 {second}, i64 {self.deadline_ms}")
            env = self.call("ptr", "pl_alloc", f"i64 {8 * (len(lam.captures) + 1)}")
            f.emit(f"store ptr @plain.{san(lam.name)}, ptr {env}")
            for k, (_, outer) in enumerate(lam.captures, 1):
                ot = self.T(outer)
                v = self.to_slot(self.expr(outer), ot)
                if ot.name in ("List", "Map", "Text", "Maybe") or ot.name.startswith("Kind:"):
                    v = self.call("i64", "pl_deep_copy", f"i64 {v}, ptr {self.desc(ot)}")   # the program goes on
                p = f.t()
                f.emit(f"{p} = getelementptr inbounds i64, ptr {env}, i64 {k}")
                f.emit(f"store i64 {v}, ptr {p}")
            if lam.name == self.nested_cancel_name:
                entry = "pl_nested_timer_" + self.nested_cancel_policy.replace("-", "_")
                self.cdecls[entry] = f"declare ptr @{entry}(ptr, ptr)"
                return self.call("ptr", entry, f"ptr @plain.{san(lam.name)}.job, ptr {env}")
            if lam.name in self.timers:
                name = san(lam.name)
                return self.call("ptr", "pl_job_start_timer",
                                 f"ptr @plain.{name}.job, ptr {env}, ptr @plain.{name}.timer_capture, "
                                 f"i64 {self.timers[lam.name]}")
            url = (_probe_get(lam, self.types) if self.http_probe and self.deadline_ms is None and self.nested_cancel_policy == "legacy" and not self.cpu and not self.profile_line
                   and sys.platform.startswith("linux") and not is_web(self.prog) and not is_bot(self.prog) else None)
            if url is not None:
                self.cdecls["pl_job_start_http_probe"] = "declare ptr @pl_job_start_http_probe(ptr, ptr, ptr, ptr, i32)"
                url, site, line = url
                return self.call("ptr", "pl_job_start_http_probe",
                                 f"ptr @plain.{san(lam.name)}.job, ptr {env}, ptr {self.string(url)}, ptr {self.string(site)}, i32 {line}")
            return self.call("ptr", "pl_job_start", f"ptr @plain.{san(lam.name)}.job, ptr {env}")
        if isinstance(e, Await):
            j = self.expr(e.job)
            slot = self.call("i64", "pl_job_wait", f"ptr {j}, ptr {self.string(english(e.job))}")
            return self.from_slot(slot, self.T(e))
        if isinstance(e, Foreign):
            env = self.call("ptr", "pl_alloc", "i64 8")
            f.emit(f"store ptr @plain.{san(e.name)}, ptr {env}")
            return env
        if isinstance(e, ToMoney):
            if e.source == "written":
                return str(e.cents)
            v = self.expr(e.expr)
            if e.source == "int":
                return self.call("i64", "pl_money_op", f"i64 {v}, i64 {10 ** e.digits}, i32 2")
            n, d = self.parts(self.call("{i64, i64}", "pl_float_ratio", f"double {v}"))
            return self.call("{i64, i64}", "pl_exact_mul", f"i64 {n}, i64 {d}, i64 {10 ** e.digits}, i64 1")
        if isinstance(e, Parallel):
            items = self.expr(e.items)
            args = [f"ptr {items}"]
            for lam in (e.value, e.keep):
                if lam is None:
                    args += ["ptr null", "ptr null"]
                else:
                    args += [f"ptr {self.expr(lam)}", f"ptr @plain.{san(lam.name)}.slot"]
            return self.call("ptr", "pl_par_map", ", ".join(args) + f", ptr {self.desc(t.args[0])}")
        if isinstance(e, New):
            o = self.call("ptr", "pl_obj_new", f"i32 {e.kind.id}")
            fields = dict(self.types.kind_fields(e.kind))
            for key, x in e.inits:
                v = self.conv(self.expr(x), self.T(x), fields[key])
                self.call("void", "pl_obj_set", f"ptr {o}, i32 {e.kind.id}, i32 {e.kind.fields.index(key)}, "
                                                f"i64 {self.to_slot(v, fields[key])}")
            return o
        raise EngError(f"internal: no code for {e}")

    def lookup_slot(self, e, create=False):
        m = self.expr(e.table)
        k = self.to_slot(self.expr(e.key), self.T(e.key))
        if create:
            return self.call("i64", "pl_map_get_or_new", f"ptr {m}, i64 {k}, ptr {self.desc(self.T(e))}")
        return self.call("i64", "pl_map_get", f"ptr {m}, i64 {k}, ptr {self.string(english(e.table))}")

    def parts(self, pair):
        n, d = self.f.t(), self.f.t()
        self.f.emit(f"{n} = extractvalue {{i64, i64}} {pair}, 0")
        self.f.emit(f"{d} = extractvalue {{i64, i64}} {pair}, 1")
        return n, d

    def exact_parts(self, x):
        """Numerator and denominator of a value taking part in exact money arithmetic."""
        t = self.T(x)
        if isinstance(x, Dec):
            q = Fraction(Decimal(repr(x.value)))
            return str(q.numerator), str(q.denominator)
        v = self.expr(x)
        if int_like(t):
            return v, "1"
        if t.name == "Float":
            return self.parts(self.call("{i64, i64}", "pl_float_ratio", f"double {v}"))
        return self.parts(v)

    def money_arith(self, e, t):
        f = self.f
        if e.money == "rational":
            lt, rt = self.T(e.left), self.T(e.right)
            a = self.conv(self.expr(e.left), lt, RATIO)
            if e.op == "^":
                return self.call("ptr", "pl_ratio_pow", f"ptr {a}, i64 {self.expr(e.right)}")
            b = self.conv(self.expr(e.right), rt, RATIO)
            return self.call("ptr", "pl_ratio_op", f"ptr {a}, ptr {b}, i32 {'+-*/'.index(e.op)}")
        if e.money == "money":
            a, b = self.expr(e.left), self.expr(e.right)
            return self.call("i64", "pl_money_op", f"i64 {a}, i64 {b}, i32 {'+-*'.index(e.op)}")
        if e.money == "ratio":
            a, b = self.expr(e.left), self.expr(e.right)
            x, y = f.t(), f.t()
            f.emit(f"{x} = sitofp i64 {a} to double")
            f.emit(f"{y} = sitofp i64 {b} to double")
            return self.call("double", "pl_fdiv", f"double {x}, double {y}")
        n1, d1 = self.exact_parts(e.left)
        n2, d2 = self.exact_parts(e.right)
        if e.op == "-":
            neg = f.t()
            f.emit(f"{neg} = sub i64 0, {n2}")
            n2 = neg
        if e.op in "+-":
            return self.call("{i64, i64}", "pl_exact_add", f"i64 {n1}, i64 {d1}, i64 {n2}, i64 {d2}")
        if e.op == "*":
            return self.call("{i64, i64}", "pl_exact_mul", f"i64 {n1}, i64 {d1}, i64 {n2}, i64 {d2}")
        return self.call("{i64, i64}", "pl_exact_mul", f"i64 {n1}, i64 {d1}, i64 {d2}, i64 {n2}")

    def arith(self, e, t):
        f = self.f
        if getattr(e, "money", None):
            return self.money_arith(e, t)
        a, b = self.expr(e.left), self.expr(e.right)
        r = f.t()
        if t.name == "Float":
            a, b = self.conv(a, self.T(e.left), FLOAT), self.conv(b, self.T(e.right), FLOAT)
            if e.op in "+-*":
                f.emit(f"{r} = {dict(zip('+-*', ['fadd', 'fsub', 'fmul']))[e.op]} double {a}, {b}")
                return r
            fn = {"/": "pl_fdiv", "%": "pl_fmod", "^": "pl_fpow"}[e.op]
            return self.call("double", fn, f"double {a}, double {b}")
        if e.op in "+-*":
            f.emit(f"{r} = {dict(zip('+-*', ['add', 'sub', 'mul']))[e.op]} i64 {a}, {b}")
            return r
        fn = {"/": "pl_div", "%": "pl_rem", "^": "pl_ipow"}[e.op]
        if self._ownership is not None and fn == "pl_div":
            self._ownership["runtime"][fn] = ("runtime-function", ("i64", ("i64", "i64")))
        return self.call("i64", fn, f"i64 {a}, i64 {b}")

    def compare(self, e):
        f = self.f
        lt, rt = self.T(e.left), self.T(e.right)
        a, b = self.expr(e.left, False), self.expr(e.right, False)
        if "Secret" in (lt.name, rt.name):
            value = self.truthy("pl_secret_eq", f"ptr {a}, ptr {b}")
            if e.op == "!=":
                negated = f.t()
                f.emit(f"{negated} = xor i1 {value}, true")
                return negated
            return value
        if e.op == "~=":
            return self.truthy("pl_text_same", f"ptr {a}, ptr {b}")
        if e.op == "starts":
            return self.truthy("pl_starts", f"ptr {a}, ptr {b}")
        if e.op == "password":
            return self.truthy("pl_password_check", f"ptr {a}, ptr {b}")
        if e.op in ("pattern", "pattern_in"):
            return self.truthy("pl_pattern_match", f"ptr {a}, ptr {b}, i32 {int(e.op == 'pattern')}")
        if e.op == "contains":
            if e.kind == "text":
                return self.truthy("pl_contains", f"ptr {a}, ptr {b}")
            if e.kind == "list":
                el = lt.args[0]
                v = self.to_slot(self.conv(b, rt, el), el)
                return self.truthy("pl_list_contains", f"ptr {a}, i64 {v}, ptr {self.desc(el)}")
            return self.truthy("pl_map_has", f"ptr {a}, i64 {self.to_slot(b, rt)}")
        r = f.t()
        if "Ratio" in (lt.name, rt.name):
            a, b = self.conv(a, lt, RATIO), self.conv(b, rt, RATIO)
            c = self.call("i32", "pl_ratio_cmp", f"ptr {a}, ptr {b}")
            pred = {">": "sgt", "<": "slt", ">=": "sge", "<=": "sle", "==": "eq", "!=": "ne"}[e.op]
            f.emit(f"{r} = icmp {pred} i32 {c}, 0")
            return r
        if lt.name in ("Int", "Float") and (lt.name == "Float" or rt.name == "Float"):
            a, b = self.conv(a, lt, FLOAT), self.conv(b, rt, FLOAT)
            pred = {">": "ogt", "<": "olt", ">=": "oge", "<=": "ole", "==": "oeq", "!=": "une"}[e.op]
            f.emit(f"{r} = fcmp {pred} double {a}, {b}")
            return r
        pred = {">": "sgt", "<": "slt", ">=": "sge", "<=": "sle", "==": "eq", "!=": "ne"}[e.op]
        if lt.name == "Text":
            c = self.call("i32", "pl_text_cmp", f"ptr {a}, ptr {b}")
            f.emit(f"{r} = icmp {pred} i32 {c}, 0")
            return r
        if lt.name.startswith("Kind:") or lt.name in ("Function", "Job", "Maybe"):
            f.emit(f"{r} = icmp {pred} ptr {a}, {b}")
            return r
        if lt.name in ("List", "Map"):
            raise EngError("Lists and tables can't be compared with \"is\". Compare their items instead.",
                           getattr(e, "line", None))
        f.emit(f"{r} = icmp {pred} {llt(lt)} {a}, {b}")
        return r

    def logic(self, e):
        f = self.f
        first = self.expr(e.args[0])
        if e.op == "not":
            r = f.t()
            f.emit(f"{r} = xor i1 {first}, true")
            return r
        slot = f.t().replace("%t", "%logic")
        f.alloca(slot, "i1")
        f.emit(f"store i1 {first}, ptr {slot}")
        done = f.label("logic.end")
        for a in e.args[1:]:
            more = f.label("logic.next")
            cur = f.t()
            f.emit(f"{cur} = load i1, ptr {slot}")
            if e.op == "and":
                f.term(f"br i1 {cur}, label %{more}, label %{done}")
            else:
                f.term(f"br i1 {cur}, label %{done}, label %{more}")
            f.start(more)
            v = self.expr(a)
            f.emit(f"store i1 {v}, ptr {slot}")
        f.start(done)
        r = f.t()
        f.emit(f"{r} = load i1, ptr {slot}")
        return r

    def function_symbol(self, sig):
        if self._partition_names is not None:
            return self._partition_names[sig.name]
        return f"plain.{sig.name}"

    def call_fn(self, e):
        sig = e.func
        args = []
        for x, pt in zip(e.args, self.types.param_types(sig)):
            args.append(f"{llt(pt)} {self.conv(self.expr(x), self.T(x), pt)}")
        ret = self.types.ret_type(sig) if sig.returns else None
        if self._ownership is not None:
            self._ownership["imports"][self.function_symbol(sig)] = self._function_abi(sig)
        return self.call(llt(ret) if ret else "void", self.function_symbol(sig), ", ".join(args))

    def apply(self, e):
        """f applied to x: a function value is a pointer to its code, followed by the values it copied."""
        f = self.f
        fv = self.expr(e.fn)
        ft = self.T(e.fn)
        ret, params = ft.args[0], ft.args[1:]
        args = [f"{llt(pt)} {self.conv(self.expr(x), self.T(x), pt)}" for x, pt in zip(e.args, params)]
        ok_c = f.t()
        f.emit(f"{ok_c} = icmp ne ptr {fv}, null")
        good, bad = f.label("fn.ok"), f.label("fn.none")
        f.term(f"br i1 {ok_c}, label %{good}, label %{bad}, !prof !0")
        f.start(bad)
        f.emit(f"call void @pl_no_function(ptr {self.string(english(e.fn))})")
        f.term("unreachable")
        f.start(good)
        code, r = f.t(), f.t()
        f.emit(f"{code} = load ptr, ptr {fv}")
        f.emit(f"{r} = call {llt(ret)} {code}(ptr {fv}{''.join(', ' + a for a in args)})")
        return r

    def builtin(self, e, t):
        f = self.f
        n = e.name
        ts = [self.T(a) for a in e.args]
        vs = [self.expr(a, n != "length") for a in e.args]
        a, at = (vs[0], ts[0]) if vs else (None, None)
        if n in ("link_nonce", "link_digest", "link_stage", "account_link_origin"):
            name = "pl_" + n
            arg = "ptr" if n in ("link_digest", "link_stage") else ""
            self.cdecls[name] = f"declare ptr @{name}({arg})"
            return self.call("ptr", name, f"ptr {a}" if arg else "")
        if n in ("buffer_read_int", "buffer_read_float", "buffer_write_int", "buffer_write_float"):
            name = "pl_" + n
            self.cdecls[name] = f"declare {llt(t)} @{name}(" + ", ".join(llt(tp) for tp in ts) + ")"
            return self.call(llt(t), name, ", ".join(f"{llt(tp)} {v}" for tp, v in zip(ts, vs)))

        if n.startswith("sock_"):
            if not sys.platform.startswith("linux") or is_web(self.prog) or is_bot(self.prog):
                raise EngError("Loopback sockets need a Linux console program.", 0, self.file)
            fn = "pl_" + n
            self.cdecls[fn] = f"declare {llt(t)} @{fn}({', '.join(llt(tp) for tp in ts)})"
            return self.call(llt(t), fn, ", ".join(f"{llt(tp)} {v}" for tp, v in zip(ts, vs)))

        if n == "c_packet":
            symbol, library = (v.value for v in e.args[3:])
            release = symbol + "_release"
            self.cdecls["pl_call_c_packet"] = "declare ptr @pl_call_c_packet(ptr, i64, double, ptr, ptr)"
            self.cdecls[symbol] = f"declare ptr @{symbol}(ptr, ptr, i64, ptr)"
            self.cdecls[release] = f"declare void @{release}(ptr)"
            if library not in self.links:
                self.links.append(library)
            return self.call("ptr", "pl_call_c_packet",
                             f"ptr {a}, i64 {vs[1]}, double {vs[2]}, ptr @{symbol}, ptr @{release}")
        if n in ("buffer_new", "buffer_get", "buffer_set", "buffer_slice"):
            actual = ", ".join(f"{llt(tp)} {v}" for tp, v in zip(ts, vs))
            return self.call(llt(t), "pl_" + n, actual)
        if n in ("graph_copy", "graph_snapshot") and at.name == "ByteBuffer":
            return a  # immutable backing; byte writes replace the binding
        if n in ("graph_copy", "graph_snapshot"):
            slot = self.to_slot(a, at)
            result = self.call("i64", "pl_graph_copy", f"i64 {slot}, ptr {self.desc(at)}")
            return self.from_slot(result, at)
        if n == "length":
            fn = {"Text": "pl_text_len", "List": "pl_list_len", "Map": "pl_map_len"}[at.name]
            return self.call("i64", fn, f"ptr {a}")
        if n in ("sum", "average") and t.name == "Ratio":
            return self.call("ptr", f"pl_ratio_{n}", f"ptr {a}")
        if n == "to_exact":
            if at.name == "Ratio":
                return a
            if at.name == "Int":
                return self.call("ptr", "pl_ratio_from_int", f"i64 {a}")
            if at.name == "Text":
                return self.call("ptr", "pl_ratio_from_text", f"ptr {a}")
            from fractions import Fraction
            q = Fraction(repr(e.args[0].value))
            if abs(q.numerator) >= 2 ** 63 or q.denominator >= 2 ** 63:
                self.call("void", "pl_ratio_too_large", "")
                return "null"
            return self.call("ptr", "pl_ratio_new", f"i64 {q.numerator}, i64 {q.denominator}")
        if n == "sum":
            if at.args[0].name == "Float":
                return self.call("double", "pl_list_sum_float", f"ptr {a}")
            name = "pl_money_sum" if t.name.startswith("Money:") else "pl_list_sum_int"
            return self.call("i64", name, f"ptr {a}")
        if n == "average":
            if t.name.startswith("Exact:"):
                return self.call("{i64, i64}", "pl_money_average", f"ptr {a}")
            return self.call("double", "pl_list_average", f"ptr {a}, ptr {self.desc(at.args[0])}")
        if n in ("largest", "smallest"):
            s = self.call("i64", "pl_list_extreme", f"ptr {a}, ptr {self.desc(at.args[0])}, "
                                                    f"i32 {1 if n == 'largest' else 0}")
            return self.from_slot(s, t)
        if n == "sqrt":
            return self.call("double", "pl_sqrt", f"double {self.conv(a, at, FLOAT)}")
        if n == "abs" and at.name == "Ratio":
            return self.call("ptr", "pl_ratio_abs", f"ptr {a}")
        if n == "squared" and at.name == "Ratio":
            return self.call("ptr", "pl_ratio_op", f"ptr {a}, ptr {a}, i32 2")
        if n == "abs":
            if at.name == "Float":
                return self.call("double", "llvm.fabs.f64", f"double {a}")
            neg, c, r = f.t(), f.t(), f.t()
            f.emit(f"{neg} = sub i64 0, {a}")
            f.emit(f"{c} = icmp slt i64 {a}, 0")
            f.emit(f"{r} = select i1 {c}, i64 {neg}, i64 {a}")
            return r
        if n == "squared":
            r = f.t()
            f.emit(f"{r} = {'fmul double' if at.name == 'Float' else 'mul i64'} {a}, {a}")
            return r
        if n in ("round", "round_up", "round_down") and at.name == "Ratio":
            return self.call("i64", "pl_ratio_round", f"ptr {a}, i32 {['round', 'round_up', 'round_down'].index(n)}")
        if n in ("round", "round_up", "round_down"):
            if at.name.startswith("Exact:"):
                num, den = self.parts(a)
                mode = {"round": 0, "round_up": 1, "round_down": 2}[n]
                return self.call("i64", "pl_exact_round", f"i64 {num}, i64 {den}, i32 {mode}")
            if int_like(at):
                return a
            return self.call("i64", {"round": "pl_round", "round_up": "pl_ceil", "round_down": "pl_floor"}[n],
                             f"double {a}")
        if n == "password_hash":
            return self.call("ptr", "pl_password_hash", f"ptr {a}")
        if n in ("ui_page", "ui_form"):
            return self.call("ptr", f"pl_{n}", f"ptr {a}, ptr {vs[1]}")
        if n == "ui_list":
            return self.call("ptr", "pl_ui_list", f"ptr {a}, ptr {self.desc(at.args[0])}")
        if n.startswith("ui_"):
            kind = ["ui_heading", "ui_paragraph", "ui_button", "ui_field", "ui_password", "ui_link"].index(n)
            return self.call("ptr", "pl_ui_part", f"i32 {kind}, ptr {a}, ptr {vs[1] if len(vs) > 1 else 'null'}")
        if n == "chart_value":           # a chart's value is written with thousands separators
            n = "thousands"
        if n in NUMBER_FORMATS and at.name.startswith("Money:"):
            text = self.call("ptr", "pl_to_text", f"i64 {self.to_slot(a, at)}, ptr {self.desc(at)}")
            return self.call("ptr", "pl_group_digits", f"ptr {text}")
        if n in NUMBER_FORMATS:
            whole = at.name == "Int"
            return self.call("ptr", "pl_format_number", f"double {self.conv(a, at, FLOAT) if not whole else '0.0'}, "
                                                        f"i64 {a if whole else 0}, i32 {int(whole)}, "
                                                        f"i32 {NUMBER_FORMATS.index(n)}")
        if n in ("unicode_nfc", "unicode_lower", "unicode_upper", "unicode_grapheme_count"):
            return self.call("i64" if n == "unicode_grapheme_count" else "ptr", f"pl_{n}", f"ptr {a}")
        if n in ("upper", "lower", "trim", "words", "lines", "letters", "path_part"):
            return self.call("ptr", f"pl_{n}", f"ptr {a}")
        if n == "or_else":           # the phone of ana defaulting to "none"
            inner = self.T(e)
            d = self.conv(vs[1], self.T(e.args[1]), inner)
            if llt(inner) == "ptr":
                null = f.t()
                f.emit(f"{null} = icmp eq ptr {a}, null")
                r = f.t()
                f.emit(f"{r} = select i1 {null}, ptr {d}, ptr {a}")
                return r
            slot = self.call("i64", "pl_unbox_or", f"ptr {a}, i64 {self.to_slot(d, inner)}")
            return self.from_slot(slot, inner)
        if n.startswith("json_") and n[5:] in JSON_WANTS:
            want = n[5:]
            if want == "int":
                return self.call("i64", "pl_json_at_int", f"ptr {vs[1]}, ptr {a}")
            if want == "float":
                return self.call("double", "pl_json_at_float", f"ptr {vs[1]}, ptr {a}")
            if want == "bool":
                return self.truthy("pl_json_at_bool", f"ptr {vs[1]}, ptr {a}")
            return self.call("ptr", "pl_json_at_ptr", f"ptr {vs[1]}, ptr {a}, i32 {JSON_WANTS.index(want)}")
        if n == "moment_now":
            return self.call("ptr", "pl_moment_now")
        if n == "new_id":
            return self.call("ptr", "pl_new_id", "ptr null")
        if n == "new_id_like":
            return self.call("ptr", "pl_new_id", f"ptr {a}")
        if n.endswith(("s_after", "s_before")) and n.split("s_")[0] in TIME_UNITS:
            unit = TIME_UNITS.index(n.split("s_")[0])
            return self.call("ptr", "pl_time_add", f"ptr {a}, i64 {vs[1]}, i32 {unit}, i32 {int(n.endswith('before'))}")
        if n.endswith("s_between") and n.split("s_")[0] in TIME_UNITS:
            return self.call("i64", "pl_time_between", f"ptr {a}, ptr {vs[1]}, i32 {TIME_UNITS.index(n.split('s_')[0])}")
        if n in ("in_zone", "date_format", "date_read"):
            return self.call("ptr", f"pl_{n}", f"ptr {a}, ptr {vs[1]}")
        if n == "pattern_all":
            return self.call("ptr", "pl_pattern_all", f"ptr {a}, ptr {vs[1]}")
        if n == "pattern_replace":
            return self.call("ptr", "pl_pattern_replace", ", ".join(f"ptr {v}" for v in vs))
        if n in ("split", "replace"):
            return self.call("ptr", f"pl_{n}", ", ".join(f"ptr {v}" for v in vs))
        if n == "join":
            return self.call("ptr", "pl_join", f"ptr {a}, ptr {self.desc(at.args[0])}, ptr {vs[1]}")
        if n == "to_int" and at.name == "Ratio":
            return self.call("i64", "pl_ratio_to_int", f"ptr {a}")
        if n == "to_float" and at.name == "Ratio":
            return self.call("double", "pl_ratio_to_float", f"ptr {a}")
        if n == "to_int":
            if at.name == "Text":
                return self.call("i64", "pl_text_to_int", f"ptr {a}")
            if at.name == "Float":
                r = f.t()
                f.emit(f"{r} = fptosi double {a} to i64")
                return r
            return a
        if n == "to_float":
            if at.name.startswith("Money:"):
                x, r = f.t(), f.t()
                f.emit(f"{x} = sitofp i64 {a} to double")
                f.emit(f"{r} = fdiv double {x}, {fconst(float(10 ** self.types.currencies[at.name[6:]]['digits']))}")
                return r
            if at.name == "Text":
                return self.call("double", "pl_text_to_float", f"ptr {a}")
            return self.conv(a, at, FLOAT)
        if n == "to_text":
            if at.name == "Text":
                return a
            return self.call("ptr", "pl_to_text", f"i64 {self.to_slot(a, at)}, ptr {self.desc(at)}")
        if n == "is_number":
            return self.truthy("pl_text_is_number", f"ptr {a}")
        if n == "file_text":
            if self._test_notes:
                if type(e.args[0]) is not Text or e.args[0].value != "state.txt":
                    raise ValueError("unattested file read")
                return self.call("ptr", "pl_test_state_read", "")
            return self.call("ptr", "pl_file_read", f"ptr {a}")
        if n == "file_exists":
            return self.truthy("pl_file_exists", f"ptr {a}")
        if n == "arguments":
            return self.call("ptr", "pl_arguments")
        if n == "known":
            return self.truthy("pl_map_has", f"ptr {a}, i64 {self.to_slot(vs[1], ts[1])}")
        if n == "kind_name":
            return self.call("ptr", "pl_kind_name", f"ptr {a}")
        if n == "raise_record":
            return self.call("i64", "pl_raise_record", f"ptr {a}, ptr {vs[1]}")
        if n == "catch_record":
            return self.call("ptr", "pl_catch_record", f"i32 {self.types.kinds.by_name[e.args[0].value].id}")
        if n == "error_kind":
            return self.call("ptr", "pl_error_kind")
        if n == "mfa_refresh":
            self.cdecls["pl_mfa_refresh"] = "declare i64 @pl_mfa_refresh(i32, i32)"
            slots = f"i32 {self.users['their.email']}, i32 {self.users['their.role']}"
            return self.call("i64", "pl_mfa_refresh", slots)
        if n == "oidc_current":
            self.cdecls["pl_oidc_current"] = "declare i32 @pl_oidc_current()"
            return self.truthy("pl_oidc_current", "")
        if n == "web_is":
            return self.truthy("pl_web_is", f"ptr {vs[0]}, ptr {vs[1]}")
        if n in ("body_form_valid", "body_form_has", "body_form_value"):
            symbol = "pl_" + n
            arg = "" if n == "body_form_valid" else f"ptr {a}"
            ret = "ptr" if n == "body_form_value" else "i32"
            self.cdecls[symbol] = f"declare {ret} @{symbol}({'ptr' if arg else ''})"
            return self.call(ret, symbol, arg) if ret == "ptr" else self.truthy(symbol, arg)
        if n == "form_value":
            return self.call("ptr", "pl_form_value", f"ptr {a}")
        if n == "form_choice":
            return self.call("ptr", "pl_form_choice", f"ptr {a}, ptr {vs[1]}")
        if n == "request_path":
            return self.call("ptr", "pl_request_path")
        if n == "request_body":
            return self.call("ptr", "pl_request_body")
        if n == "request_header":
            return self.call("ptr", "pl_request_header", f"ptr {a}")
        if n == "web_signature":
            return self.truthy("pl_web_signature", f"ptr {a}, ptr {vs[1]}")
        if n == "web_csrf":
            return self.truthy("pl_web_csrf", "")
        if n == "form_token":
            return self.call("ptr", "pl_current_form_token", "")
        if n == "visitor_zone":
            return self.call("ptr", "pl_visitor_zone", "")
        if n == "https":
            self.call("void", "pl_enable_https", f"ptr {a}, ptr {vs[1]}")
            return "0"
        if n == "signin_allowed":
            return self.truthy("pl_signin_allowed", f"ptr {a}")
        if n == "signin_result":
            self.call("void", "pl_signin_result", f"ptr {a}, i1 {vs[1]}")
            return "0"
        if n == "web_status":
            self.call("void", "pl_web_status", f"i64 {a}")
            return "0"
        if n == "enable_uploads":
            self.call("void", "pl_enable_uploads")
            return "0"
        if n == "has_upload":
            return self.truthy("pl_has_upload", f"ptr {a}")
        if n == "keep_upload":
            return self.call("ptr", "pl_keep_upload", f"ptr {a}, i64 {vs[1]}, ptr {vs[2]}")
        if n == "redirect":
            self.call("void", "pl_redirect", f"ptr {a}")
            return "0"
        if n == "new_visit":
            self.call("void", "pl_new_visit", "")
            return "0"
        if n == "app_piece":
            return self.call("ptr", "pl_app_piece", f"ptr {a}, ptr {vs[1]}")
        if n == "serve_files":
            self.call("void", "pl_serve_files", f"ptr {a}")
            return "0"
        if n == "app_name":
            self.call("void", "pl_app_name", f"ptr {a}")
            return "0"
        if n == "html":
            text = a if at.name == "Text" else self.call("ptr", "pl_to_text", f"i64 {self.to_slot(a, at)}, "
                                                                              f"ptr {self.desc(at)}")
            return self.call("ptr", "pl_html", f"ptr {text}")
        if n == "fill":
            return self.call("ptr", "pl_fill", f"ptr {a}, ptr {vs[1]}, ptr {self.desc(ts[1].args[1])}")
        if n == "db_indexes":
            self.cdecls["pl_db_indexes"] = "declare i64 @pl_db_indexes(ptr, ptr, ptr)"
            return self.call("i64", "pl_db_indexes", f"ptr {vs[0]}, ptr {vs[1]}, ptr {vs[2]}")
        if n == "db_rows":
            if self._test_notes:
                if not all(type(a) is Text for a in e.args[:2]) or [a.value for a in e.args[:2]] != ["notes.db", "notes"]:
                    raise ValueError("unattested notes fixture")
                return self.call("ptr", "pl_test_notes_rows", "")
            return self.call("ptr", "pl_db_rows", f"ptr {vs[0]}, ptr {vs[1]}")
        if n == "db_keep":
            if self._test_notes:
                if not all(type(a) is Text for a in e.args[:2]) or [a.value for a in e.args[:2]] != ["notes.db", "notes"]:
                    raise ValueError("unattested notes fixture")
                return self.call("i64", "pl_test_notes_keep", f"ptr {vs[2]}")
            return self.call("i64", "pl_db_keep", f"ptr {vs[0]}, ptr {vs[1]}, ptr {vs[2]}")
        if n == "db_keep_pair":
            self.cdecls["pl_db_keep_pair"] = "declare void @pl_db_keep_pair(ptr, ptr, ptr, ptr, ptr)"
            return self.call("void", "pl_db_keep_pair", ", ".join(f"ptr {v}" for v in vs))
        if n in ("redis_get", "redis_set", "redis_delete"):
            symbol = "pl_" + n
            sig = ", ".join(llt(tp) for tp in ts)
            self.cdecls[symbol] = f"declare {llt(t)} @{symbol}({sig})"
            actual = ", ".join(f"{llt(tp)} {v}" for tp, v in zip(ts, vs))
            return self.call(llt(t), symbol, actual)
        if n in ("db_query", "db_page"):
            offset = 4 if n == "db_page" else 2
            values = self.call("ptr", "pl_list_of", f"ptr {self.string('s')}")
            for v, t2 in zip(vs[offset:], ts[offset:]):
                self.call("void", "pl_list_add", f"ptr {values}, i64 {self.to_slot(v, t2)}")
            descs = self.string(",".join(desc(t2) for t2 in ts[offset:]))
            if n == "db_page":
                passed = ", ".join(f"ptr {v}" for v in [*vs[:offset], values, descs])
                return self.call("ptr", f"pl_{n}", passed)
            self.cdecls["pl_db_query_at"] = "declare ptr @pl_db_query_at(ptr, ptr, ptr, ptr, ptr, i32)"
            site = self.statement
            file = self.string(os.path.basename(site.file or self.file))
            return self.call("ptr", "pl_db_query_at",
                             f"ptr {vs[0]}, ptr {vs[1]}, ptr {values}, ptr {descs}, ptr {file}, i32 {site.line}")
        if n == "now":
            return self.call("ptr", "pl_now", f"i32 {self.types.kinds.by_name['moment'].id}")
        if n in ("timestamp", "millis", "exit_code"):
            return self.call("i64", f"pl_{n}")
        if n in ("sin", "cos", "tan"):
            return self.call("double", n, f"double {self.conv(a, at, FLOAT)}")
        if n == "log":
            return self.call("double", "pl_log", f"double {self.conv(a, at, FLOAT)}")
        if n == "random_float":
            lo, hi = self.conv(vs[0], ts[0], FLOAT), self.conv(vs[1], ts[1], FLOAT)
            return self.call("double", "pl_random_float", f"double {lo}, double {hi}")
        if n == "code":
            return self.call("i64", "pl_code", f"ptr {a}")
        if n == "char":
            return self.call("ptr", "pl_char", f"i64 {a}")
        if n in ("env", "fetch", "run_output"):
            return self.call("ptr", f"pl_{n}", f"ptr {a}")
        if n == "run":
            return self.call("i64", "pl_run", f"ptr {a}")
        if n == "position":
            return self.call("i64", "pl_position", f"ptr {a}, ptr {vs[1]}")
        if n in ("pad", "pad_left"):
            text = a if at.name == "Text" else self.call("ptr", "pl_to_text", f"i64 {self.to_slot(a, at)}, "
                                                                              f"ptr {self.desc(at)}")
            return self.call("ptr", "pl_pad", f"ptr {text}, i64 {vs[1]}, i32 {int(n == 'pad_left')}")
        if n == "repeat_text":
            return self.call("ptr", "pl_repeat_text", f"ptr {a}, i64 {vs[1]}")
        if n == "decimals" and at.name == "Ratio":
            return self.call("ptr", "pl_ratio_decimals", f"ptr {a}, i64 {vs[1]}")
        if n == "decimals":
            return self.call("ptr", "pl_decimals", f"double {self.conv(a, at, FLOAT)}, i64 {vs[1]}")
        if n == "workspace_acl":
            self.cdecls["pl_workspace_acl"] = "declare ptr @pl_workspace_acl(" + ", ".join(["ptr"] * 12) + ")"
            args = ", ".join(f"ptr {v}" for v in [*vs[:-1], self.addr(e.args[-1]), self.desc(ts[0])])
            return self.call("ptr", "pl_workspace_acl", args)
        if n == "owned_acl":
            self.cdecls["pl_owned_acl"] = "declare ptr @pl_owned_acl(ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr)"
            args = ", ".join(f"ptr {v}" for v in [*vs, self.desc(ts[0])])
            return self.call("ptr", "pl_owned_acl", args)
        if n in ("api_resource", "api_typed", "api_owned", "api_workspace"):
            return a
        if n in ("to_json", "api_data"):
            return self.call("ptr", "pl_to_json", f"i64 {self.to_slot(a, at)}, ptr {self.desc(at)}")
        if n == "api_schema":
            return self.string(self.types.api_versions[e.args[0].value] if e.args else self.types.api_schema)
        if n == "fetch_with":
            return self.call("ptr", "pl_fetch_with", f"ptr {a}, i64 {vs[1]}, i64 {vs[2]}")
        if n == "setting":
            return self.call("ptr", "pl_env", f"ptr {a}")
        if n == "email":
            self.call("void", "pl_email", f"ptr {a}, ptr {vs[1]}, ptr {vs[2]}")
            return "0"
        if n == "fetch_header":
            return self.call("ptr", "pl_fetch_header", f"ptr {a}, i64 {vs[1]}, i64 {vs[2]}, ptr {vs[3]}, ptr {vs[4]}")
        if n in ("post", "post_with", "post_header"):
            body = a if at.name == "Text" else self.call("ptr", "pl_to_json", f"i64 {self.to_slot(a, at)}, "
                                                                              f"ptr {self.desc(at)}")
            opts = f", i64 {vs[2]}, i64 {vs[3]}" if n != "post" else ""
            if n == "post_header":
                opts += f", ptr {vs[4]}, ptr {vs[5]}"
            return self.call("ptr", "pl_" + n, f"ptr {body}, ptr {vs[1]}, i32 {2 if at.name == 'Text' else 1}{opts}")
        if n == "cancel_pending":
            self.call("void", "pl_job_cancel", f"ptr {a}, ptr {self.string(english(e.args[0]))}")
            return "0"
        if n == "wait":
            amount = self.conv(a, at, FLOAT)
            ms = f.t()
            f.emit(f"{ms} = fmul double {amount}, {fconst(float(e.args[1].value))}")
            wait_fn = "pl_probe_wait" if self.cpu_physical_probe else "pl_wait"
            self.call("void", wait_fn, f"double {ms}")
            return "0"
        raise EngError(f"internal: no code for {n}")

    def out_value(self, kind, v, t):
        """Append one value to the output line ("out") or to glued text ("cat")."""
        if t.name == "Int":
            self.call("void", f"pl_{kind}_int", f"i64 {v}")
        elif t.name == "Float":
            self.call("void", f"pl_{kind}_float", f"double {v}")
        elif t.name == "Text":
            self.call("void", f"pl_{kind}_text", f"ptr {v}")
        elif t.name == "Bool":
            r = self.f.t()
            self.f.emit(f"{r} = select i1 {v}, ptr {self.string('true')}, ptr {self.string('false')}")
            self.call("void", f"pl_{kind}_text", f"ptr {r}")
        else:
            self.call("void", f"pl_{kind}_value", f"i64 {self.to_slot(v, t)}, ptr {self.desc(t)}")

    def glued(self, parts):
        vals = [(self.T(p), self.expr(p)) for p in parts]
        self.call("void", "pl_cat_begin")
        for t, v in vals:
            self.out_value("cat", v, t)
        return self.call("ptr", "pl_cat_end")

    # ── statements ──

    def write_target(self, target, v, vt):
        t = self.T(target)
        v = self.conv(v, vt, t)
        if isinstance(target, Var):
            self.f.emit(f"store {llt(t)} {v}, ptr {self.addr(target)}")
        elif isinstance(target, Field):
            o = self.expr(target.obj)
            k = target.kind
            self.call("void", "pl_obj_set", f"ptr {o}, i32 {k.id}, i32 {k.fields.index(target.field)}, "
                                            f"i64 {self.to_slot(v, t)}")
        elif isinstance(target, Index):
            c = self.expr(target.container)
            if target.index is None:
                self.call("void", "pl_list_set", f"ptr {c}, i64 -1, i64 {self.to_slot(v, t)}")
            else:
                slot = self.to_slot(v, t)
                self.f.emit(f"store i64 {slot}, ptr {self.item_ptr(c, self.expr(target.index))}")
        else:
            m = self.expr(target.table)
            k = self.to_slot(self.expr(target.key), self.T(target.key))
            self.call("void", "pl_map_set", f"ptr {m}, i64 {k}, i64 {self.to_slot(v, t)}")

    def item_at(self, lst, k):
        """Item k (counted from 0) of a list, already known to be there."""
        f = self.f
        pi, items, p, r = f.t(), f.t(), f.t(), f.t()
        f.emit(f"{pi} = getelementptr inbounds i8, ptr {lst}, i64 16")
        f.emit(f"{items} = load ptr, ptr {pi}")
        f.emit(f"{p} = getelementptr inbounds i64, ptr {items}, i64 {k}")
        f.emit(f"{r} = load i64, ptr {p}")
        return r

    def item_ptr(self, lst, i):
        """Address of item i (counted from 1) of a list, after checking that the item is there."""
        f = self.f
        k, n, ok, items, p = f.t(), f.t(), f.t(), f.t(), f.t()
        f.emit(f"{k} = sub i64 {i}, 1")
        f.emit(f"{n} = load i64, ptr {lst}")
        f.emit(f"{ok} = icmp ult i64 {k}, {n}")
        good, bad = f.label("item.ok"), f.label("item.bad")
        f.term(f"br i1 {ok}, label %{good}, label %{bad}, !prof !0")
        f.start(bad)
        f.emit(f"call void @pl_list_bad_index(ptr {lst}, i64 {i})")
        f.term("unreachable")
        f.start(good)
        pi = f.t()
        f.emit(f"{pi} = getelementptr inbounds i8, ptr {lst}, i64 16")
        f.emit(f"{items} = load ptr, ptr {pi}")
        f.emit(f"{p} = getelementptr inbounds i64, ptr {items}, i64 {k}")
        return p

    def read_target(self, target):
        if isinstance(target, Lookup):
            return self.from_slot(self.lookup_slot(target, create=True), self.T(target))
        return self.expr(target)

    def block(self, body):
        for s in body:
            if isinstance(s, (FuncDef, Handler, Persist)):
                continue
            line = getattr(s, "line", 0)
            if line:
                if self.cpu:
                    file = self.string(s.file or self.file)
                    function = self.string(self.sig.display if self.sig else "<main>")
                    wait = isinstance(s, Eval) and isinstance(s.expr, Builtin) and s.expr.name == "wait"
                    self.call("void", "pl_cpu_at", f"ptr {file}, i32 {line}, ptr {function}, i32 {int(wait)}")
                if self._ownership is not None:
                    self._ownership["runtime"]["pl_line"] = ("diagnostic-tls", "i32")
                self.f.emit(f"store i32 {line}, ptr @pl_line")
                if not self.one_file:
                    if self._ownership is not None:
                        self._ownership["runtime"]["pl_file"] = ("diagnostic-tls", "ptr")
                    self.f.emit(f"store ptr {self.string(os.path.basename(s.file or self.file))}, ptr @pl_file")
            if line == self.profile_line and (not s.file or s.file == self.file):
                self.call("void", "pl_profile_snapshot", f"i32 {line}")
            self.stmt(s)

    def loop(self, cont, brk, body):
        self.f.loops.append((cont, brk, self.f.tries))
        self.block(body)
        self.f.loops.pop()

    def leave_tries(self, depth):
        """Jumping out of "try" blocks: forget their error handlers."""
        for _ in range(self.f.tries - depth):
            self.call("void", "pl_try_pop")

    def each_item(self, items, el, var, body):
        """Go through a list (as it was at the start); body(next_label) is emitted for every item."""
        f = self.f
        n = self.call("i64", "pl_list_len", f"ptr {items}")
        ctr = f.t().replace("%t", "%item")
        f.alloca(ctr, "i64")
        f.emit(f"store i64 0, ptr {ctr}")
        cond, step, done = f.label("item.cond"), f.label("item.next"), f.label("item.end")
        f.start(cond)
        i, c = f.t(), f.t()
        f.emit(f"{i} = load i64, ptr {ctr}")
        f.emit(f"{c} = icmp slt i64 {i}, {n}")
        body_label = f.label("item.body")
        f.term(f"br i1 {c}, label %{body_label}, label %{done}")
        f.start(body_label)
        pos = f.t()
        f.emit(f"{pos} = add i64 {i}, 1")
        got = f.t()
        f.emit(f"{got} = load i64, ptr {self.item_ptr(items, pos)}")    # the list may have shrunk meanwhile
        item = self.from_slot(got, el)
        self.write_target(var, item, el)
        body(step)
        f.start(step)
        i2, nx = f.t(), f.t()
        f.emit(f"{i2} = load i64, ptr {ctr}")
        f.emit(f"{nx} = add i64 {i2}, 1")
        f.emit(f"store i64 {nx}, ptr {ctr}")
        f.term(f"br label %{cond}")
        f.start(done)

    def keys_of(self, items, el, var, key):
        """A list with the key of every item, for sorting and for "with the largest"."""
        kt = self.T(key)
        keys = self.call("ptr", "pl_list_of", f"ptr {self.desc(kt)}")

        def body(nxt):
            k = self.expr(key)
            self.call("void", "pl_list_add", f"ptr {keys}, i64 {self.to_slot(k, kt)}")
        self.each_item(items, el, var, body)
        return keys, kt

    def stmt(self, s):
        self.statement = s
        f = self.f
        if isinstance(s, Assign):
            self.write_target(s.target, self.expr(s.expr), self.T(s.expr))
        elif isinstance(s, AddTo):
            t, vt = self.T(s.target), self.T(s.expr)
            if s.kind == "list":
                lst = self.read_target(s.target)
                v = self.expr(s.expr)
                el = t.args[0]
                value = self.to_slot(self.conv(v, vt, el), el)
                if self.profile_line:
                    source = self.string(os.path.basename(s.file or self.file))
                    self.call("void", "pl_profile_add", f"ptr {lst}, i64 {value}, ptr {source}, i32 {s.line}")
                else:
                    self.call("void", "pl_list_add", f"ptr {lst}, i64 {value}")
                return
            if s.kind == "text" and isinstance(s.target, Var):     # grows in place while nothing else holds it
                v = self.expr(s.expr, False)
                cur = self.expr(s.target, False)
                self.write_target(s.target, self.call("ptr", "pl_text_append", f"ptr {cur}, ptr {v}"), TEXT)
                return
            cur = self.read_target(s.target)
            v = self.expr(s.expr)
            if s.kind == "text":
                self.write_target(s.target, self.call("ptr", "pl_text_glue", f"ptr {cur}, ptr {v}"), TEXT)
                return
            if t.name == "Ratio":
                self.write_target(s.target, self.call("ptr", "pl_ratio_op", f"ptr {cur}, ptr {self.conv(v, vt, RATIO)}, "
                                                                           f"i32 0"), t)
                return
            r = f.t()
            if t.name == "Float":
                f.emit(f"{r} = fadd double {cur}, {self.conv(v, vt, FLOAT)}")
            else:
                f.emit(f"{r} = add i64 {cur}, {v}")
            self.write_target(s.target, r, t)
        elif isinstance(s, Print):
            if self.wasi_regions:
                self.call("void", "pl_wasi_region_begin")
            vals = [(self.T(p), self.expr(p, False)) for p in s.parts]
            if self.wasi_regions:
                self.call("void", "pl_wasi_region_end")
            for t, v in vals:
                self.out_value("out", v, t)
            self.call("void", "pl_out_print")
        elif isinstance(s, WriteFile):
            path = self.expr(s.path)
            text = self.glued(s.parts)
            if self._test_notes:
                if type(s.path) is not Text or s.path.value != "state.txt" or s.append:
                    raise ValueError("unattested file write")
                self.call("void", "pl_test_state_write", f"ptr {text}")
            else:
                self.call("void", "pl_file_write", f"ptr {path}, ptr {text}, i32 {1 if s.append else 0}")
        elif isinstance(s, CopyFile):
            a, b, size, *limit = map(self.expr, s.args)
            self.call("void", "pl_file_copy", f"ptr {a}, ptr {b}, i64 {size}, i64 {limit[0] if limit else 9223372036854775807}")
        elif isinstance(s, DeleteFile):
            self.call("void", "pl_file_delete", f"ptr {self.expr(s.path)}")
        elif isinstance(s, Reply):
            vals = [(self.T(p), self.expr(p)) for p in s.parts]
            buttons = [self.expr(b) for b in s.buttons]
            for t, v in vals:
                self.out_value("out", v, t)
            for b in buttons:
                self.call("void", "pl_button", f"ptr {b}")
            self.call("void", "pl_out_reply")
        elif isinstance(s, Repeat):
            n = self.expr(s.count)
            ctr = f.t().replace("%t", "%rep")
            f.alloca(ctr, "i64")
            f.emit(f"store i64 0, ptr {ctr}")
            cond, body, step, done = f.label("repeat.cond"), f.label("repeat.body"), f.label("repeat.next"), \
                f.label("repeat.end")
            f.start(cond)
            i, c = f.t(), f.t()
            f.emit(f"{i} = load i64, ptr {ctr}")
            f.emit(f"{c} = icmp slt i64 {i}, {n}")
            f.term(f"br i1 {c}, label %{body}, label %{done}")
            f.start(body)
            self.loop(step, done, s.body)
            f.start(step)
            i2, nx = f.t(), f.t()
            f.emit(f"{i2} = load i64, ptr {ctr}")
            f.emit(f"{nx} = add i64 {i2}, 1")
            f.emit(f"store i64 {nx}, ptr {ctr}")
            f.term(f"br label %{cond}")
            f.start(done)
        elif isinstance(s, While):
            cond, body, done = f.label("while.cond"), f.label("while.body"), f.label("while.end")
            f.start(cond)
            c = self.expr(s.cond)
            f.term(f"br i1 {c}, label %{body}, label %{done}")
            f.start(body)
            self.loop(cond, done, s.body)
            f.term(f"br label %{cond}")
            f.start(done)
        elif isinstance(s, ForEach):
            items = self.expr(s.items)
            if s.kind == "text":
                items = self.call("ptr", "pl_letters", f"ptr {items}")
            elif s.kind == "map":
                items = self.call("ptr", "pl_map_keys", f"ptr {items}")
            vt = self.T(s.var)
            ctr = f.t().replace("%t", "%each")
            f.alloca(ctr, "i64")
            f.emit(f"store i64 0, ptr {ctr}")
            cond, body, step, done = f.label("each.cond"), f.label("each.body"), f.label("each.next"), \
                f.label("each.end")
            f.start(cond)
            i, n, c = f.t(), f.t(), f.t()
            f.emit(f"{i} = load i64, ptr {ctr}")
            f.emit(f"{n} = call i64 @pl_list_len(ptr {items})")
            f.emit(f"{c} = icmp slt i64 {i}, {n}")
            f.term(f"br i1 {c}, label %{body}, label %{done}")
            f.start(body)
            pos = f.t()
            f.emit(f"{pos} = add i64 {i}, 1")
            v = self.from_slot(self.item_at(items, i), vt)   # i is below the length, checked above
            self.write_target(s.var, v, vt)
            self.loop(step, done, s.body)
            f.start(step)
            i2, nx = f.t(), f.t()
            f.emit(f"{i2} = load i64, ptr {ctr}")
            f.emit(f"{nx} = add i64 {i2}, 1")
            f.emit(f"store i64 {nx}, ptr {ctr}")
            f.term(f"br label %{cond}")
            f.start(done)
        elif isinstance(s, ForRange):
            a, b = self.expr(s.start), self.expr(s.end)
            ctr = f.t().replace("%t", "%count")
            f.alloca(ctr, "i64")
            f.emit(f"store i64 {a}, ptr {ctr}")
            stepv = -1 if s.down else 1
            cond, body, step, done = f.label("count.cond"), f.label("count.body"), f.label("count.next"), \
                f.label("count.end")
            f.start(cond)
            i, c = f.t(), f.t()
            f.emit(f"{i} = load i64, ptr {ctr}")
            f.emit(f"{c} = icmp {'sge' if s.down else 'sle'} i64 {i}, {b}")
            f.term(f"br i1 {c}, label %{body}, label %{done}")
            f.start(body)
            self.write_target(s.var, i, INT)
            self.loop(step, done, s.body)
            f.start(step)
            i2, nx = f.t(), f.t()
            f.emit(f"{i2} = load i64, ptr {ctr}")
            f.emit(f"{nx} = add i64 {i2}, {stepv}")
            f.emit(f"store i64 {nx}, ptr {ctr}")
            f.term(f"br label %{cond}")
            f.start(done)
        elif isinstance(s, If):
            c = self.expr(s.cond)
            yes, no, done = f.label("if.then"), f.label("if.else"), f.label("if.end")
            f.term(f"br i1 {c}, label %{yes}, label %{no}")
            f.start(yes)
            self.block(s.then)
            f.term(f"br label %{done}")
            f.start(no)
            self.block(s.else_ or [])
            f.term(f"br label %{done}")
            f.start(done)
        elif isinstance(s, Break):
            self.leave_tries(f.loops[-1][2])
            f.term(f"br label %{f.loops[-1][1]}")
        elif isinstance(s, Continue):
            self.leave_tries(f.loops[-1][2])
            f.term(f"br label %{f.loops[-1][0]}")
        elif is_as_one(s):
            # do the following as one change: keep what the names it can change hold, put it back if it fails
            snap = self.call("ptr", "pl_snap_new")
            kept = []
            for v in as_one_names(s.body, self.prog, self.sig.name if self.sig else ""):
                t = self.T(v)
                val = self.expr(v)
                self.call("void", "pl_snap_add", f"ptr {snap}, i64 {self.to_slot(val, t)}, ptr {self.desc(t)}")
                kept.append((v, val, t))
            jb = self.call("ptr", "pl_try_push")
            r, c = f.t(), f.t()
            f.emit(f"{r} = call i32 @_setjmp(ptr {jb}) returns_twice")
            f.emit(f"{c} = icmp eq i32 {r}, 0")
            body, failed, done = f.label("one.body"), f.label("one.failed"), f.label("one.end")
            f.term(f"br i1 {c}, label %{body}, label %{failed}")
            f.start(body)
            f.tries += 1
            self.block(s.body)
            f.tries -= 1
            self.call("void", "pl_try_pop")
            f.term(f"br label %{done}")
            f.start(failed)
            self.call("void", "pl_snap_restore", f"ptr {snap}")
            for v, val, t in kept:
                self.write_target(v, val, t)
            self.call("void", "pl_fail_again")
            f.term("unreachable")
            f.start(done)
        elif isinstance(s, Try):
            jb = self.call("ptr", "pl_try_push")
            r, c = f.t(), f.t()
            f.emit(f"{r} = call i32 @_setjmp(ptr {jb}) returns_twice")
            f.emit(f"{c} = icmp eq i32 {r}, 0")
            body, failed, done = f.label("try.body"), f.label("try.failed"), f.label("try.end")
            f.term(f"br i1 {c}, label %{body}, label %{failed}")
            f.start(body)
            f.tries += 1
            self.block(s.body)
            f.tries -= 1
            self.call("void", "pl_try_pop")
            f.term(f"br label %{done}")
            f.start(failed)
            self.block(s.handler or [])
            f.term(f"br label %{done}")
            f.start(done)
        elif isinstance(s, Eval):
            self.expr(s.expr)
        elif isinstance(s, Fail) and s.kind:
            text = self.glued(s.parts)
            self.call("void", "pl_raise_kind", f"ptr {text}, ptr {self.string(s.kind)}")
            f.term("unreachable")
        elif isinstance(s, Fail):
            self.call("void", "pl_raise", f"ptr {self.glued(s.parts)}")
            f.term("unreachable")
        elif isinstance(s, Exit):
            self.call("void", "pl_exit")
            f.term("unreachable")
        elif isinstance(s, Return):
            value = None
            if s.expr is not None:
                rt = self.types.ret_type(self.sig)
                value = self.conv(self.expr(s.expr), self.T(s.expr), rt)
            self.leave_tries(0)
            if s.expr is None:
                f.term("ret void")
            else:
                f.term(f"ret {llt(rt)} {value}")
        elif isinstance(s, RemoveValue):
            lst = self.expr(s.items)
            el = self.T(s.items).args[0]
            v = self.to_slot(self.conv(self.expr(s.value), self.T(s.value), el), el)
            self.call("void", "pl_list_remove_value", f"ptr {lst}, i64 {v}, ptr {self.desc(el)}")
        elif isinstance(s, RemoveAt):
            self.call("void", "pl_list_remove_at", f"ptr {self.expr(s.items)}, i64 {self.expr(s.index)}")
        elif isinstance(s, RemoveKey):
            m = self.expr(s.table)
            self.call("void", "pl_map_remove", f"ptr {m}, i64 {self.to_slot(self.expr(s.key), self.T(s.key))}")
        elif isinstance(s, Sort):
            lst = self.expr(s.items)
            el = self.T(s.items).args[0]
            if s.key is None:
                self.call("void", "pl_list_sort", f"ptr {lst}, ptr {self.desc(el)}, i32 {int(s.descending)}")
            else:
                keys, kt = self.keys_of(lst, el, s.var, s.key)
                self.call("void", "pl_list_sort_by", f"ptr {lst}, ptr {keys}, ptr {self.desc(kt)}, "
                                                     f"i32 {int(s.descending)}")
        elif isinstance(s, Reverse):
            self.call("void", "pl_list_reverse", f"ptr {self.expr(s.items)}")
        elif isinstance(s, Ask):
            pt = self.T(s.prompt)
            prompt = self.expr(s.prompt)
            if pt.name != "Text":
                prompt = self.call("ptr", "pl_to_text", f"i64 {self.to_slot(prompt, pt)}, ptr {self.desc(pt)}")
            t = self.T(s.target)
            fn, ret = {"Text": ("pl_ask_text", "ptr"), "Int": ("pl_ask_int", "i64"),
                       "Float": ("pl_ask_float", "double")}[t.name]
            self.write_target(s.target, self.call(ret, fn, f"ptr {prompt}"), t)
        elif isinstance(s, CallStmt):
            self.call_fn(s.call)
        else:
            raise EngError(f"internal: no code for {s}")

    # ── functions and the module ──

    def _function_abi(self, sig):
        ret = llt(self.types.ret_type(sig)) if sig.returns else "void"
        return ret, tuple(llt(t) for t in self.types.param_types(sig))

    def _ownership_supported(self, sig, targets):
        if self.cpu or self.profile_line is not None or self.http_probe:
            return False
        if not sig.returns or sig.dispatch or len(sig.body) != 1:
            return False
        abi = self._function_abi(sig)
        if abi[0] not in ("i64", "ptr") or any(t != "i64" for t in abi[1]):
            return False
        stmt = sig.body[0]
        if type(stmt) is not Return or stmt.expr is None:
            return False

        return (self.types.ret_type(sig).name == self.T(stmt.expr).name in ("Int", "Text")
                and self._ownership_expr(stmt.expr, sig, targets))

    def _ownership_expr(self, e, sig, targets):
        t = self.T(e).name
        if type(e) is Num:
            return t == "Int"
        if type(e) is Text:
            return t == "Text"
        if type(e) is Var:
            return sig is not None and t == "Int" and e.scope == "local" and e.func == sig.name and e.name in sig.params
        if type(e) is Call:
            return (e.func.name in targets and targets[e.func.name] is e.func
                    and e.func.returns and self._function_abi(e.func)[0] in ("i64", "ptr")
                    and all(pt.name == self.T(a).name == "Int" and self._ownership_expr(a, sig, targets)
                            for a, pt in zip(e.args, self.types.param_types(e.func)))
                    and len(e.args) == len(e.func.params))
        if type(e) is Bin:
            return e.op == "/" and t == "Int" and all(
                self.T(x).name == "Int" and self._ownership_expr(x, sig, targets) for x in (e.left, e.right))
        return False


    def entry_with_ownership(self):
        """Emit the synchronous direct-Print entry subset, or decline the whole entry."""
        targets = {s.sig.name: s.sig for s in self.prog if type(s) is FuncDef}
        kinds = self.types.kinds.by_name if self.types.kinds else {}
        if (self.cpu or self.profile_line is not None or self.http_probe or self.globals_ or self.users
                or self.types.settings or any(k.name != "moment" or k.file or k.line for k in kinds.values())
                or any(not self._ownership_supported(sig, targets) for sig in targets.values())):
            return None
        for stmt in self.prog:
            if type(stmt) is FuncDef:
                continue
            if type(stmt) is not Print or any(
                    self.T(e).name not in ("Int", "Text") or not self._ownership_expr(e, None, targets)
                    for e in stmt.parts):
                return None

        record = self._ownership = {"imports": {}, "strings": {}, "runtime": {}}
        try:
            code = self.main()
        finally:
            self._ownership = None
        if self.cdecls or self.links:
            return None
        return code, FunctionOwnership("main", self.file, ("i32", ("i32", "ptr")),
                                       tuple(record["imports"].items()), tuple(record["strings"].items()),
                                       tuple(record["runtime"].items()), tuple(self.extra))

    def _function_with_ownership(self, sig, targets, *, linkage="internal"):
        if not self._ownership_supported(sig, targets):
            return self.function(sig), None
        record = self._ownership = {"imports": {}, "strings": {}, "runtime": {}}
        try:
            code = self.function(sig, linkage=linkage)
        finally:
            self._ownership = None
        return code, FunctionOwnership(self.function_symbol(sig), sig.file, self._function_abi(sig),
                                       tuple(record["imports"].items()), tuple(record["strings"].items()),
                                       tuple(record["runtime"].items()))

    def function(self, sig, *, linkage="internal"):
        params = self.types.param_types(sig)
        ret = self.types.ret_type(sig) if sig.returns else None
        header = (f"define {linkage} {llt(ret) if ret else 'void'} @{self.function_symbol(sig)}(" +
                  ", ".join(f"{llt(t)} %p.{san(n)}" for n, t in zip(sig.params, params)) + ")")
        f = self.f = Fn(self, header)
        f.volatile = any(isinstance(x, Try) for x in walk_stmts(sig.body))
        self.sig = sig
        local_types = {name: t for name, func, t in self.types.variables("local") if func == sig.name}
        for name, t in local_types.items():
            f.alloca(f"%l.{san(name)}", llt(t))
        for name, t in zip(sig.params, params):
            f.emit(f"store {llt(t)} %p.{san(name)}, ptr %l.{san(name)}")
        for name, t in local_types.items():
            if name not in sig.params:
                f.emit(f"store {llt(t)} {self.zero(t)}, ptr %l.{san(name)}")
        self.block(sig.body)
        if ret is None:
            f.term("ret void")
        elif "result" in local_types:
            r = f.t()
            f.emit(f"{r} = load {llt(local_types['result'])}, ptr %l.result")
            f.term(f"ret {llt(ret)} {self.conv(r, local_types['result'], ret)}")
        else:
            f.term(f"ret {llt(ret)} {self.zero(ret)}")
        return f.text()

    def lambda_function(self, lam):
        """The code of a function value: it gets the value itself (with the copied names) and its arguments."""
        ft = self.T(lam)
        ret, params = ft.args[0], ft.args[1:]
        header = (f"define internal {llt(ret)} @plain.{san(lam.name)}(ptr %env" +
                  "".join(f", {llt(t)} %p.{san(n)}" for n, t in zip(lam.params, params)) + ")")
        f = self.f = Fn(self, header)
        self.sig = None
        local_types = {name: t for name, func, t in self.types.variables("local") if func == lam.name}
        for name, t in local_types.items():
            f.alloca(f"%l.{san(name)}", llt(t))
        for name, t in zip(lam.params, params):
            f.emit(f"store {llt(t)} %p.{san(name)}, ptr %l.{san(name)}")
        copied = [inner.name for inner, _ in lam.captures]
        for k, name in enumerate(copied, 1):
            t = local_types[name]
            p, v = f.t(), f.t()
            f.emit(f"{p} = getelementptr inbounds i64, ptr %env, i64 {k}")
            f.emit(f"{v} = load i64, ptr {p}")
            got = self.from_slot(v, t)
            f.emit(f"store {llt(t)} {got}, ptr %l.{san(name)}")
        for name, t in local_types.items():
            if name not in lam.params and name not in copied:
                f.emit(f"store {llt(t)} {self.zero(t)}, ptr %l.{san(name)}")
        r = self.expr(lam.body)
        f.term(f"ret {llt(ret)} {self.conv(r, self.T(lam.body), ret)}")
        return f.text()

    def foreign_function(self, node):
        """Calls a C function with C types, or a Python function with JSON."""
        ft = self.T(node)
        ret, params = ft.args[0], ft.args[1:]
        header = (f"define internal {llt(ret)} @plain.{san(node.name)}(ptr %env" +
                  "".join(f", {llt(t)} %p{k}" for k, t in enumerate(params)) + ")")
        f = self.f = Fn(self, header)
        self.sig = None
        if node.lang == "C":
            ctype = {"Int": "i64", "Float": "double", "Text": "ptr", "Bool": "i32"}
            args = []
            for k, t in enumerate(params):
                v = f"%p{k}"
                if t.name == "Bool":
                    r = f.t()
                    f.emit(f"{r} = zext i1 {v} to i32")
                    v = r
                args.append(f"{ctype[t.name]} {v}")
            if f"@{node.symbol}(" not in DECLS and node.symbol not in self.cdecls:
                self.cdecls[node.symbol] = (f"declare {ctype[ret.name]} @{node.symbol}(" +
                                            ", ".join(ctype[t.name] for t in params) + ")")
            if node.library and node.library not in self.links:
                self.links.append(node.library)
            r = f.t()
            f.emit(f"{r} = call {ctype[ret.name]} @{node.symbol}({', '.join(args)})")
            if ret.name == "Bool":
                b = f.t()
                f.emit(f"{b} = icmp ne i32 {r}, 0")
                r = b
            elif ret.name == "Text":
                r = self.call("ptr", "pl_strdup", f"ptr {r}")
            f.term(f"ret {llt(ret)} {r}")
            return f.text()
        f.alloca("%args", f"[{len(params)} x ptr]")
        for k, t in enumerate(params):
            j = self.call("ptr", "pl_to_json", f"i64 {self.to_slot(f'%p{k}', t)}, ptr {self.desc(t)}")
            g = f.t()
            f.emit(f"{g} = getelementptr inbounds [{len(params)} x ptr], ptr %args, i64 0, i64 {k}")
            f.emit(f"store ptr {j}, ptr {g}")
        sym = self.string(node.symbol)
        d = self.desc(ret)
        slot = self.call("i64", "pl_py_call", f"ptr {sym}, i32 {len(params)}, ptr %args, ptr {d}, "
                                              f"ptr {self.string(spec_phrase(node.ret))}")
        f.term(f"ret {llt(ret)} {self.from_slot(slot, ret)}")
        return f.text()

    def slot_function(self, lam):
        """The work for one item, as the runtime calls it from a thread: the item and the result as slots."""
        ft = self.T(lam)
        ret, pt = ft.args[0], ft.args[1]
        f = self.f = Fn(self, f"define internal i64 @plain.{san(lam.name)}.slot(ptr %env, i64 %item)")
        v = self.from_slot("%item", pt)
        r = f.t()
        f.emit(f"{r} = call {llt(ret)} @plain.{san(lam.name)}(ptr %env, {llt(pt)} {v})")
        f.term(f"ret i64 {self.to_slot(r, ret)}")
        return f.text()

    def job_function(self, lam):
        """Background work, as the runtime calls it from its thread: the result as a slot."""
        shape = (scalar_tail_shape(lam, self.types, self.timers)
                 if self.scalar_resume_probe and not self.profile_line and not self.cpu
                 and lam.name not in self.timers and not is_web(self.prog) and not is_bot(self.prog) else None)
        if shape:
            leaf, start, end, delay = shape
            if "pl_scalar_tail" not in self.cdecls:
                self.cdecls["pl_scalar_tail"] = "declare i64 @pl_scalar_tail(ptr, ptr, i64, i32, i32)"
                self.extra.append("""define internal i64 @plain.scalar_finish(i64 %value, i64 %live) {
  %sum = add i64 %value, %live
  ret i64 %sum
}""")
            call = f"@pl_scalar_tail(ptr @plain.{leaf.name}, ptr @plain.scalar_finish, i64 %live, i32 {start}, i32 {end})"
            if delay is not None:
                self.cdecls["pl_scalar_timer_tail"] = "declare i64 @pl_scalar_timer_tail(ptr, ptr, i64, i32, i32, i64)"
                call = f"@pl_scalar_timer_tail(ptr @plain.{leaf.name}, ptr @plain.scalar_finish, i64 %live, i32 {start}, i32 {end}, i64 {delay})"
            return f"""define internal i64 @plain.{san(lam.name)}.job(ptr %env) {{
  %capture = getelementptr inbounds i64, ptr %env, i64 1
  %live = load i64, ptr %capture
  %result = call i64 {call}
  ret i64 %result
}}"""
        ret = self.T(lam).args[0]
        f = self.f = Fn(self, f"define internal i64 @plain.{san(lam.name)}.job(ptr %env)")
        r = f.t()
        f.emit(f"{r} = call {llt(ret)} @plain.{san(lam.name)}(ptr %env)")
        f.term(f"ret i64 {self.to_slot(r, ret)}")
        return f.text()

    def main(self):
        f = self.f = Fn(self, "define i32 @main(i32 %argc, ptr %argv)")
        f.volatile = any(isinstance(x, Try) for x in walk_stmts([s for s in self.prog if not isinstance(s, FuncDef)])) \
            or is_web(self.prog)
        self.sig = None
        if self._ownership is not None:
            self._ownership["runtime"]["pl_init"] = ("runtime-function", ("void", ("i32", "ptr")))
            self._ownership["runtime"]["pl_file"] = ("diagnostic-tls", "ptr")
        f.emit("call void @pl_init(i32 %argc, ptr %argv)")
        if self.cpu:
            f.emit("call void @pl_cpu_start()")
        kinds = list(self.types.kinds.by_name.values()) if self.types.kinds else []
        if kinds:
            rows = []
            for k in kinds:
                fields = self.types.kind_fields(k)
                names = ", ".join(f"ptr {self.string(k.field_display[f])}" for f, _ in fields)
                descs = ", ".join(f"ptr {self.desc(t)}" for _, t in fields)
                self.extra.append(f"@pl.kind{k.id}.fields = private constant [{len(fields)} x ptr] [{names}]")
                self.extra.append(f"@pl.kind{k.id}.descs = private constant [{len(fields)} x ptr] [{descs}]")
                parent = self.types.kinds.by_name[k.parent].id if k.parent else -1
                rows.append(f"{{ptr, i32, ptr, ptr, i32}} {{ptr {self.string(k.name)}, i32 {len(fields)}, "
                            f"ptr @pl.kind{k.id}.fields, ptr @pl.kind{k.id}.descs, i32 {parent}}}")
            self.extra.append(f"@pl.kinds = private constant [{len(rows)} x {{ptr, i32, ptr, ptr, i32}}] "
                              f"[{', '.join(rows)}]")
            if self._ownership is not None:
                self._ownership["runtime"]["pl_register_kinds"] = ("runtime-function", ("void", ("ptr", "i32")))
            f.emit(f"call void @pl_register_kinds(ptr @pl.kinds, i32 {len(rows)})")
        f.emit(f"store ptr {self.string(os.path.basename(self.file))}, ptr @pl_file")
        if self.types.settings:
            names = ", ".join(f"ptr {self.string(name)}" for name in self.types.settings)
            count = len(self.types.settings)
            self.extra.append(f"@pl.settings = private constant [{count} x ptr] [{names}]")
            f.emit(f"call void @pl_check_settings(ptr @pl.settings, i32 {count})")
        for name, _, t in self.globals_:
            where = f"%m.{san(name)}" if name in self.main_locals else f"@g.{san(name)}"
            if name in self.main_locals:
                f.alloca(where, llt(t))
            f.emit(f"store {llt(t)} {self.zero(t)}, ptr {where}")
        if self.shared_db:
            self.cdecls["pl_shared_bootstrap"] = "declare void @pl_shared_bootstrap(ptr)"
            self.call("void", "pl_shared_bootstrap", f"ptr {self.string(self.shared_db)}")
        self.block([s for s in self.prog if not isinstance(s, (Handler, FuncDef))])
        handlers = [s for s in self.prog if isinstance(s, Handler) and not is_job(s)]
        if handlers:
            self.bot_loop(handlers)
        f.term("ret i32 0")
        return f.text()

    def web_loop(self, handlers):
        """A site: rule threads work on requests (runtime/web.c), job threads on the schedule; main waits."""
        for k, job in enumerate(s for s in self.prog if is_job(s)):
            every, at, weekday = job_timing(job.cond)
            self.f.emit(f"call void @pl_schedule(i64 {every}, i32 {at}, i32 {weekday}, ptr @pl.every.{k})")
        if os.environ.get("PLAIN_EXPERIMENTAL_OIDC") == "1":
            with open(os.path.join(RUNTIME_DIR, "oidc_worker.py"), encoding="utf-8") as worker:
                source = self.string(worker.read())
            self.cdecls["pl_enable_oidc"] = "declare void @pl_enable_oidc(ptr, i32, i32)"
            self.call("void", "pl_enable_oidc",
                      f"ptr {source}, i32 {self.users['their.email']}, i32 {self.users['their.role']}")
        if os.environ.get("PLAIN_PRIVATE_MFA_REFRESH") == "1":
            self.cdecls["pl_mfa_enable"] = "declare void @pl_mfa_enable()"
            self.call("void", "pl_mfa_enable", "")
        self.f.emit("call void @pl_web_serve(ptr @pl.rules)")

    def every_function(self, k, job):
        """every 5 minutes, …: what a job thread runs (runtime/web.c takes the lock and reports a failure)."""
        f = self.f = Fn(self, f"define internal void @pl.every.{k}()")
        f.volatile = any(isinstance(x, Try) for x in walk_stmts(job.body))
        self.sig = None
        f.emit(f"store i32 {job.line}, ptr @pl_line")
        self.block(job.body)
        f.term("ret void")
        return f.text()

    def rules_function(self, handlers):
        """A site's rules, as each rule thread calls them for its request: the first rule that matches runs, after
        taking the lock for what it may change (core.rule_kinds). A failing rule gives 500 (runtime/web.c)."""
        f = self.f = Fn(self, "define internal void @pl.rules()")
        f.volatile = any(isinstance(x, Try) for h in handlers for x in walk_stmts(h.body))
        self.sig = None
        for name, _, t in self.temps:
            f.alloca(f"%r.{san(name)}", llt(t))
            f.emit(f"store {llt(t)} {self.zero(t)}, ptr %r.{san(name)}")
        for h, kind in zip(handlers, self.kinds):          # the first rule that matches wins
            f.emit(f"store i32 {h.line}, ptr @pl_line")
            c = self.expr(h.cond)
            body, nxt = f.label("rule.body"), f.label("rule")
            f.term(f"br i1 {c}, label %{body}, label %{nxt}")
            f.start(body)
            self.call("void", "pl_rules_lock", f"i32 {kind}")
            self.block(h.body)
            f.term("ret void")
            f.start(nxt)
        f.term("ret void")
        return f.text()

    def bot_loop(self, handlers):
        f = self.f
        users = self.types.variables("user")
        names = [f"ptr {self.string(name[len('their.'):])}" for name, _, _ in users]
        descs = [f"ptr {self.desc(t)}" for _, _, t in users]
        self.extra.append(f"@pl.user_names = private constant [{len(names)} x ptr] [{', '.join(names)}]")
        self.extra.append(f"@pl.user_descs = private constant [{len(descs)} x ptr] [{', '.join(descs)}]")
        web = is_web(self.prog)
        f.emit(f"call void @pl_{'web' if web else 'bot'}_start(i32 {len(descs)}, ptr @pl.user_names, "
               f"ptr @pl.user_descs)")
        persist = next((s for s in self.prog if isinstance(s, Persist)), None)
        if persist is not None:
            rows = [f"{{ptr, ptr, ptr}} {{ptr {self.string(name)}, ptr {self.desc(t)}, ptr @g.{san(name)}}}"
                    for name, _, t in self.globals_ if self.shared_db or name not in stored_lists(self.prog)]
            self.extra.append(f"@pl.persist = private constant [{len(rows)} x {{ptr, ptr, ptr}}] "
                              f"[{', '.join(rows)}]")
            path = self.expr(persist.path)
            f.emit(f"call void @pl_persist(ptr {path}, ptr @pl.persist, i32 {len(rows)})")
        if web:
            app = os.path.splitext(os.path.basename(handlers[0].file or self.file or "site"))[0]
            f.emit(f"call void @pl_web_name(ptr {self.string(app)})")
            return self.web_loop(handlers)
        poll, stop = f.label("bot.poll"), f.label("bot.stop")
        f.start(poll)
        got = self.truthy("pl_bot_next", "")
        first = f.label("rule")
        f.term(f"br i1 {got}, label %{first}, label %{stop}")
        f.start(first)
        for h in handlers:          # the first rule that matches wins
            f.emit(f"store i32 {h.line}, ptr @pl_line")
            c = self.expr(h.cond)
            body, nxt = f.label("rule.body"), f.label("rule")
            f.term(f"br i1 {c}, label %{body}, label %{nxt}")
            f.start(body)
            self.block(h.body)
            f.term(f"br label %{poll}")
            f.start(nxt)
        f.term(f"br label %{poll}")
        f.start(stop)

    def module(self, *, ownership=None):
        if os.environ.get("PLAIN_EXPERIMENTAL_OIDC") == "1" and (
                not sys.platform.startswith("linux") or not is_web(self.prog)
                or not any(isinstance(s, Handler) and s.file == "accounts.eng" for s in self.prog)
                or not {"their.email", "their.role"} <= self.users.keys()):
            raise EngError("The OIDC preview needs a native Linux app with accounts.", 0, self.file)
        if os.environ.get("PLAIN_EXPERIMENTAL_OIDC") == "1" and any(
                isinstance(s, Persist) for s in walk_stmts(self.prog)):
            raise EngError("The OIDC preview does not support remember everything.", 0, self.file)
        if self.cpu_physical_probe:
            if not self.cpu:
                raise ValueError("Physical probe requires statement instrumentation")
            self.cdecls["pl_probe_wait"] = "declare void @pl_probe_wait(double)"
        if self.timer_enabled and not self.cpu and not self.profile_line:
            for lam in background_lambdas(self.prog):
                ms = _timer_delay(lam, self.types)
                if ms is not None:
                    self.timers[lam.name] = ms
        if self.nested_cancel_policy != "legacy":
            # Enroll exactly one direct top-level timer-aware scalar wrapper.
            candidates = []
            all_candidates = []
            for lam in background_lambdas(self.prog):
                shape = scalar_tail_shape(lam, self.types, self.timers) if lam.name not in self.timers else None
                if shape and shape[-1] is not None:
                    all_candidates.append(lam)
            for s in self.prog:
                if isinstance(s, Assign) and isinstance(s.target, Var) and s.target.scope == "global" \
                        and isinstance(s.expr, Background) and s.expr.work in all_candidates:
                    candidates.append(s.expr.work)
            if len(candidates) != 1 or len(all_candidates) != 1:
                raise EngError("Private timer cancellation needs exactly one direct nested timer parent.", 0, self.file)
            self.nested_cancel_name = candidates[0].name
        if self.deadline_ms is not None:
            matches = [(lam, delays) for lam in background_lambdas(self.prog)
                       if (delays := _budget_delays(lam,self.types)) is not None]
            if len(matches) != 1 or sum(isinstance(s, Assign) and isinstance(s.target, Var)
                    and s.target.scope == "global" and isinstance(s.expr, Background)
                    and s.expr.work is matches[0][0] for s in self.prog) != 1:
                raise EngError("The deadline preview needs exactly one direct two-wait background task.",0,self.file)
            self.deadline_shape = matches[0]
        sigs = [s.sig for s in self.prog if isinstance(s, FuncDef)]
        if ownership is None:
            fns = [self.function(sig) for sig in sigs]
        else:
            targets = {sig.name: sig for sig in sigs}
            fns = []
            for sig in sigs:
                code, record = self._function_with_ownership(sig, targets)
                fns.append(code)
                ownership[f"plain.{sig.name}"] = record
        fns += [self.lambda_function(lam) for lam in lambdas_in(self.prog)]
        fns += [self.slot_function(lam) for lam in parallel_lambdas(self.prog)]
        fns += [self.job_function(lam) for lam in background_lambdas(self.prog)]
        if self.timers:
            self.cdecls["pl_job_start_timer"] = "declare ptr @pl_job_start_timer(ptr, ptr, ptr, i64)"
            for name in self.timers:
                fns.append(f"""define internal i64 @plain.{san(name)}.timer_capture(ptr %env) {{
  %slot = getelementptr inbounds i64, ptr %env, i64 1
  %value = load i64, ptr %slot
  ret i64 %value
}}""")
        fns += [self.foreign_function(node) for node in foreign_in(self.prog)]
        main = self.main()
        if is_web(self.prog):
            fns.append(self.rules_function([s for s in self.prog if isinstance(s, Handler) and not is_job(s)]))
            fns += [self.every_function(k, s) for k, s in enumerate(s for s in self.prog if is_job(s))]
        out = ["; generated by engc from Plain source; link with runtime/*.c and -lgc"]
        out += [f"; plain-link: {lib}" for lib in self.links] + [""]
        for name, _, t in self.globals_:
            if name in self.main_locals:
                continue
            init = "0" if int_like(t) else {"Float": "0.0", "Bool": "false"}.get(t.name, "null")
            out.append(f"@g.{san(name)} = internal global {llt(t)} {init}")
        for s, g in self.strings.items():
            data = s.encode("utf-8") + b"\0"
            enc = "".join(chr(b) if 32 <= b < 127 and chr(b) not in '"\\' else f"\\{b:02X}" for b in data)
            out.append(f'{g} = private unnamed_addr constant [{len(data)} x i8] c"{enc}"')
        out += self.extra
        if self.cpu:
            out += ["declare void @pl_cpu_start()", "declare void @pl_cpu_at(ptr, i32, ptr, i32)"]
        if self.cpu_physical_probe:
            bodies, labels = [], []
            for body in [*fns, main]:
                header, rest = body.split(" {", 1)
                name = header.split("@", 1)[1].split("(", 1)[0]
                labels.append(name)
                bodies.append(header + ' noinline optnone uwtable "disable-tail-calls"="true" {' + rest)
            fns, main = bodies[:-1], bodies[-1]
            n = len(labels)
            addr, names = [], []
            for i, name in enumerate(labels):
                label = f"@pl.probe.name.{i}"
                out.append(f'{label} = private constant [{len(name)+1} x i8] c"{name}\\00"')
                addr.append(f"ptr @{name}")
                names.append(f"ptr {label}")
            out += [f"@pl_probe_count = constant i64 {n}",
                    f"@pl_probe_addrs = constant [{n} x ptr] [{', '.join(addr)}]",
                    f"@pl_probe_names = constant [{n} x ptr] [{', '.join(names)}]"]
        out += ["", DECLS] + list(self.cdecls.values()) + [""] + fns + [main, "",
                                                                     "!0 = !{!\"branch_weights\", i32 2000, i32 1}", ""]
        return "\n".join(out)


def var_names(x, seen=None):
    """Names of the variables used anywhere inside a node or a list of them."""
    seen = set() if seen is None else seen
    out = set()
    if isinstance(x, (list, tuple)):
        for y in x:
            out |= var_names(y, seen)
        return out
    if not dataclasses.is_dataclass(x) or isinstance(x, type) or id(x) in seen or type(x).__name__ in ("FuncSig", "KindInfo"):
        return out
    seen.add(id(x))
    if isinstance(x, Var):
        out.add(x.name)
    if isinstance(x, FuncDef):
        out |= var_names(x.sig.body, seen)
    for fl in dataclasses.fields(x):
        out |= var_names(getattr(x, fl.name), seen)
    return out


def parallel_lambdas(prog):
    """The function values of work done at the same time, in a fixed order."""
    out, seen = [], set()
    for s in walk_stmts(prog):
        for top in stmt_exprs(s):
            for e in walk_expr(top):
                if isinstance(e, Parallel):
                    for lam in (e.value, e.keep):
                        if lam is not None and lam.name not in seen:
                            seen.add(lam.name)
                            out.append(lam)
    return out


def background_lambdas(prog):
    """The function values of background work, in a fixed order."""
    out, seen = [], set()
    for s in walk_stmts(prog):
        for top in stmt_exprs(s):
            for e in walk_expr(top):
                if isinstance(e, Background) and e.work.name not in seen:
                    seen.add(e.work.name)
                    out.append(e.work)
    return out


def walk_all(prog):
    for s in walk_stmts(prog):
        yield s


def configure_deadline(gen, prog, file, unsupported=False):
    ms = os.environ.get("PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS")
    if ms is None:
        return
    if not ms.isascii() or not ms.isdigit() or len(ms) > 5 or not 1 <= int(ms) <= 60000:
        raise EngError("The deadline preview timeout is a whole number from 1 to 60000 milliseconds.",0,file)
    if unsupported or not gen.timer_enabled or gen.scalar_resume_probe or gen.nested_cancel_policy != "legacy":
        raise EngError("The deadline preview requires a native Linux timer build without other task previews.",0,file)
    if gen.http_probe:
        raise EngError("Task deadline and HTTP previews cannot be combined.", 0, file)
    from .cancel_effect_preview import check as check_cancel_effects
    check_cancel_effects(prog,file)
    gen.deadline_ms=int(ms)


def emit(prog, funcs, types, file=""):
    gen = Gen(prog, funcs, types, file)
    gen.scalar_resume_probe = scalar_preview(prog, file, unsupported=bool(os.environ.get("PLAIN_LIST_PROFILE_LINE")))
    configure_nested_cancel(gen, prog, file)
    configure_deadline(gen,prog,file,bool(os.environ.get("PLAIN_LIST_PROFILE_LINE")))
    return gen.module()


def emit_with_function_ownership(prog, funcs, types, file=""):
    """Whole-module bytes with advisory ownership; unsupported functions map to None.

    This does not describe the entry/runtime initialization or permit independent
    linking. The caller must supply a checked program, as with emit().
    """
    ownership = {}
    code = Gen(prog, funcs, types, file).module(ownership=ownership)
    return code, ownership


# Link-time optimisation lets LLVM inline the runtime (list access, arithmetic helpers) into the program.
LTO = ["-flto", "-fuse-ld=lld"] if shutil.which("ld.lld") else []


def native_flags(profile=None):
    """Ordered application, runtime and extra link flags. Keep the legacy release defaults."""
    if profile == "debug":
        return ["-O0", "-g"], ["-O0", "-g"], []
    if profile == "cpu-physical":
        return ["-O2"], ["-O2"], []  # no LTO across the native probe/runtime boundary
    if profile not in (None, "release", "cpu"):
        raise ValueError("Unknown build profile")
    return ["-O3", *LTO[:1]], ["-O2", *LTO[:1]], LTO[1:]


_SCALAR_BUILD_ENV = "PLAIN_EXPERIMENTAL_SCALAR_STEPS"
_SCALAR_RUNTIME_DEFINE = "-DPLAIN_PRIVATE_SCALAR_STEPS"


_NESTED_CANCEL_ENV = "PLAIN_EXPERIMENTAL_NESTED_CANCEL"


def nested_cancel_mode(file):
    mode = os.environ.get(_NESTED_CANCEL_ENV, "0")
    if mode not in ("0", "parent-only", "propagate"):
        raise EngError(f"{_NESTED_CANCEL_ENV} must be 0, parent-only, or propagate.", 0, file)
    return "legacy" if mode == "0" else mode


def configure_nested_cancel(gen, prog, file):
    gen.nested_cancel_policy = nested_cancel_mode(file)
    if gen.nested_cancel_policy != "legacy":
        if not (gen.scalar_resume_probe and gen.timer_enabled):
            raise EngError("Nested cancellation preview needs both scalar steps and timer previews.", 0, file)
        from .cancel_effect_preview import check as check_cancel_effects
        check_cancel_effects(prog, file)


def scalar_preview(prog, file, *, unsupported=False):
    value = os.environ.get(_SCALAR_BUILD_ENV, "0")
    if value not in ("0", "1"):
        raise EngError(f"{_SCALAR_BUILD_ENV} must be 0 or 1.", 0, file)
    enabled = value == "1"
    if nested_cancel_mode(file) != "legacy" and not enabled:
        raise EngError("Nested cancellation preview needs both scalar steps and timer previews.", 0, file)
    if enabled and (unsupported or not sys.platform.startswith("linux") or is_web(prog) or is_bot(prog)):
        raise EngError("Scalar steps preview requires an uninstrumented native Linux console build.", 0, file)
    return enabled


def runtime_objects(bot, net=False, web=False, db=False, py=False, profile=None, *, scalar_steps=False, channel_steps=False, task_deadline=False, _http_probe=False, redis=False):
    """Compiled runtime, cached by the hash of its sources."""
    sources = CORE_SOURCES + (NET_SOURCES if net or bot or web else []) + (WEB_SOURCES if web else
                                                                         BOT_SOURCES if bot else []) + \
        (DB_SOURCES if db else []) + (["python.c"] if py else []) + (["redis.c"] if redis else [])
    mfa = web and os.environ.get("PLAIN_PRIVATE_MFA_REFRESH") == "1"
    if mfa:
        if not sys.platform.startswith("linux"):
            raise EngError("The private account authority requires native Linux.", 0, "")
        sources += ["account_app.c", "account_transport.c"]
    if profile == "cpu":
        sources.append("cpu_profile.c")
    if profile == "cpu-physical":
        sources.append("cpu_physical.c")
    h = hashlib.sha256()
    for name in sorted(os.listdir(RUNTIME_DIR)):
        if name == "redis.c" and not redis:
            continue
        if name == "http_preview.h" and not _http_probe:
            continue
        if name == "parallel_debug.h":
            continue  # native parallel debug is built by the Rust debugger entry
        if name == "channel_step.h" and not channel_steps:
            continue
        if name == "scalar_step.h" and not scalar_steps:
            continue
        if ((name == "cpu_profile.c" and profile != "cpu") or
            (name == "cpu_physical.c" and profile != "cpu-physical")):
            continue
        if name.endswith((".c", ".h")):
            with open(os.path.join(RUNTIME_DIR, name), "rb") as f:
                h.update(name.encode() + f.read())
    if _http_probe:
        with open(os.path.join(RUNTIME_DIR, "http_preview.inc"), "rb") as f:
            h.update(b"private-http-v2\0" + f.read())
    _, runtime_flags, _ = native_flags(profile)
    if mfa:
        runtime_flags.append("-DPL_ACCOUNT_RUNTIME")
    if scalar_steps or channel_steps:
        runtime_flags.append(_SCALAR_RUNTIME_DEFINE)
    if channel_steps:
        runtime_flags.append("-DPLAIN_PRIVATE_CHANNEL_STEPS")
    if task_deadline:
        runtime_flags.append("-DPLAIN_PRIVATE_TASK_DEADLINE")
    h.update((profile or "default").encode() + b"\0" + " ".join(runtime_flags).encode())
    cache = os.path.join(tempfile.gettempdir(), f"plain-runtime-{h.hexdigest()[:16]}")
    os.makedirs(cache, exist_ok=True)
    objs = []
    for name in sources:
        obj = os.path.join(cache, name[:-2] + ".o")
        if not os.path.exists(obj):
            tmp = obj + f".{os.getpid()}.tmp"
            private_flags = ["-DPL_HTTP_PRIVATE"] if _http_probe and name in ("core.c", "net.c") else []
            subprocess.run(["clang", *runtime_flags, *private_flags, "-c", "-DPLAIN_TELEGRAM", os.path.join(RUNTIME_DIR, name),
                            "-o", tmp], check=True)
            os.replace(tmp, obj)
        objs.append(obj)
    return objs


# What a program can't do on other platforms: (a call that shows it, what it does)
PLATFORM_LIMITS = [("call i64 @pl_sock_", "use loopback sockets"), ("call ptr @pl_sock_", "use loopback sockets"), ("call ptr @pl_fetch", "fetch pages from the network"), ("call ptr @pl_post", "send to the network"),
                   ("call void @pl_email(", "send email"),
                   ("call void @pl_web_serve(", "serve a site"), ("call i32 @pl_bot_next(", "answer messages"),
                   ("call ptr @pl_db_page(", "use a database"), ("call ptr @pl_db_query_at(", "use a database"), ("call ptr @pl_db_rows(", "use a database"),
                   (" @pl_redis_", "use Redis"),
                   ("call i64 @pl_py_call(", "call Python"),
                   ("call i64 @pl_run(", "run other programs"), ("call ptr @pl_run_output(", "run other programs"),
                   ("; plain-link: ", "call C libraries")]
WASI_LIMITS = [("call i64 @pl_db_indexes(", "use a database"),
               ("call i64 @pl_db_keep(", "use a database"),
               ("call void @pl_db_keep_pair(", "use a database")]
WASM_SOURCES = ["core.c", "text.c", "list.c", "map.c", "files.c", "json.c", "crypto.c", "pattern.c", "time.c", "jsonpath.c", "wasm/sjlj.c"]
WASM_FLAGS = ["--target=wasm32-wasi", "-nostdlibinc", "-isystem", "/usr/include/wasm32-wasi",
              "-mllvm", "-wasm-enable-sjlj", "-mexception-handling"]


def platform_ir(ir, target):
    """The LLVM IR made for Linux, adjusted for another platform, or an error if the program can't run there."""
    for call, what in PLATFORM_LIMITS + (WASI_LIMITS if target == "wasm" else []):
        if call in ir:
            name = {"wasm": "WebAssembly", "windows": "Windows"}[target]
            raise EngError(f"This program can't be built for {name}: it would {what}, and {name} programs can't. "
                           f"Build it without --target to run it on this computer.")
    if target == "wasm":
        ir = ir.replace("@_setjmp(", "@setjmp(").replace(" thread_local ", " ")
        ir = ir.replace("define i32 @main(i32 %argc, ptr %argv)", "define i32 @__main_argc_argv(i32 %argc, ptr %argv)")
    if target == "windows":       # MinGW's _setjmp also takes a frame; none means longjmp jumps without unwinding
        ir = re.sub(r"@_setjmp\(ptr (%[\w.]+)\)", r"@_setjmp(ptr \1, ptr null)", ir)
        ir = ir.replace("declare i32 @_setjmp(ptr)", "declare i32 @_setjmp(ptr, ptr)")
    return ir


WINDOWS_SOURCES = ["core.c", "text.c", "list.c", "map.c", "files.c", "json.c", "crypto.c", "pattern.c", "time.c", "jsonpath.c"]


def windows_flags():
    gc = os.environ.get("PLAIN_WINDOWS_GC", "")
    if not gc or not os.path.exists(os.path.join(gc, "lib", "libgc.a")):
        raise EngError("To build for Windows I need the Boehm GC built for MinGW-w64: set PLAIN_WINDOWS_GC to the folder "
                       "that has include/gc.h and lib/libgc.a (see SPEC section 12).")
    # thread-local memory is emulated, as GCC does on MinGW: clang's own kind, linked by GNU ld, crashes on Windows
    return ["--target=x86_64-w64-mingw32", "-femulated-tls", "-D__USE_MINGW_ANSI_STDIO=1", "-I",
            os.path.join(gc, "include")], gc


def wasi_setjmp():
    """LLVM 19 switched from the bundled old helpers to the wasi-libc ABI."""
    driver = ["clang", "--target=wasm32-wasi", "-L/usr/lib/wasm32-wasi"]
    try:
        version = subprocess.check_output([*driver, "-dumpversion"], text=True).strip()
        major = int(version.split(".", 1)[0])
        if major < 19:
            return version, []
        archive = subprocess.check_output([*driver, "-print-file-name=libsetjmp.a"], text=True).strip()
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise EngError("To build for WebAssembly, use a Clang driver with a matching WASI SDK.") from None
    if not os.path.isfile(archive):
        raise EngError("WebAssembly builds with Clang 19 or later need wasi-libc's libsetjmp.a for this target.")
    return version, [archive]


def build_for(ir, target, output, *, regions=False):
    """Build for another platform: "wasm" gives a WebAssembly (WASI) program, run with wasmtime, wasmer or node;
    "windows" gives a Windows program (cross-compiled with MinGW-w64)."""
    ir = platform_ir(ir, target)
    if target == "windows":
        return build_windows(ir, output)
    version, setjmp = wasi_setjmp()
    h = hashlib.sha256(version.encode() + b"\0" + b"\0".join(os.fsencode(p) for p in setjmp))
    if regions:
        h.update(b"wasi-regions-v1\0")
    for name in WASM_SOURCES + ["plain_rt.h", "plain_packet.h", "json.h", "unicode16.h", "unicode16_data.h", "wasm/gc.h", "wasm/pthread.h", "wasm/setjmp.h"]:
        with open(os.path.join(RUNTIME_DIR, name), "rb") as f:
            h.update(name.encode() + f.read())
    cache = os.path.join(tempfile.gettempdir(), f"plain-runtime-{target}-{h.hexdigest()[:16]}")
    os.makedirs(cache, exist_ok=True)
    flags = WASM_FLAGS + ["-I", os.path.join(RUNTIME_DIR, "wasm"), "-I", RUNTIME_DIR, "-O2"]
    if regions:
        flags.append("-DPLAIN_WASI_REGIONS")
    objs = []
    for name in WASM_SOURCES:
        obj = os.path.join(cache, os.path.basename(name)[:-2] + ".o")
        if not os.path.exists(obj):
            tmp = obj + f".{os.getpid()}.tmp"
            subprocess.run(["clang", *flags, "-c", os.path.join(RUNTIME_DIR, name), "-o", tmp], check=True)
            os.replace(tmp, obj)
        objs.append(obj)
    with tempfile.TemporaryDirectory() as d:
        ll = os.path.join(d, "out.ll")
        with open(ll, "w", encoding="utf-8") as f:
            f.write(ir)
        subprocess.run(["clang", *flags, "-Wno-override-module", ll, *objs, *setjmp, "-L/usr/lib/wasm32-wasi", "-lm",
                        "-o", output], check=True)


def build_windows(ir, output):
    flags, gc = windows_flags()
    h = hashlib.sha256((gc + " ".join(flags)).encode())     # the objects are built with these flags
    for name in WINDOWS_SOURCES + ["plain_rt.h", "plain_packet.h", "json.h", "unicode16.h", "unicode16_data.h"]:
        with open(os.path.join(RUNTIME_DIR, name), "rb") as f:
            h.update(name.encode() + f.read())
    cache = os.path.join(tempfile.gettempdir(), f"plain-runtime-windows-{h.hexdigest()[:16]}")
    os.makedirs(cache, exist_ok=True)
    objs = []
    for name in WINDOWS_SOURCES:
        obj = os.path.join(cache, name[:-2] + ".o")
        if not os.path.exists(obj):
            tmp = obj + f".{os.getpid()}.tmp"
            subprocess.run(["clang", *flags, "-O2", "-I", RUNTIME_DIR, "-c", os.path.join(RUNTIME_DIR, name), "-o", tmp],
                           check=True)
            os.replace(tmp, obj)
        objs.append(obj)
    with tempfile.TemporaryDirectory() as d:
        ll = os.path.join(d, "out.ll")
        with open(ll, "w", encoding="utf-8") as f:
            f.write(ir)
        subprocess.run(["clang", *flags, "-O2", "-Wno-override-module", ll, *objs, "-L", os.path.join(gc, "lib"),
                        "-static", "-lgc", "-lbcrypt", "-lpthread", "-lm", "-o", output], check=True)


def build(prog, funcs, types, file, output, target=None, profile=None, cache_cli=False, *,
          _http_probe=None, _partition_cache=False):
    cpu_profile = profile in ("cpu", "cpu-physical")
    if profile and not cpu_profile and (target or sys.platform == "win32"):
        raise EngError("Profiles need a native build on a non-Windows host.", 0, file)
    point = os.environ.get("PLAIN_LIST_PROFILE_LINE")
    scalar_steps = scalar_preview(prog, file, unsupported=bool(
        target or profile not in (None, "release") or point))
    gen = Gen(prog, funcs, types, file)
    gen.scalar_resume_probe = scalar_steps
    if _http_probe is not None:
        gen.http_probe = _http_probe
    gen.http_probe = gen.http_probe and not target and profile in (None, "release")
    configure_nested_cancel(gen, prog, file)
    if profile == "debug" or cpu_profile or target:
        gen.timer_enabled = False
    if cpu_profile:
        if not sys.platform.startswith("linux") or target or is_web(prog) or is_bot(prog):
            raise EngError("CPU profiling requires a native Linux console program.", 0, file)
        if point:
            raise EngError("Use only one profiler at a time.", 0, file)
        gen.cpu = True
        gen.cpu_physical_probe = profile == "cpu-physical"
    if point and not target:
        if not sys.platform.startswith("linux") or not point.isascii() or not point.isdigit() or len(point) > 9 or not int(point):
            raise EngError("List profiling needs a positive Linux source line (1 to 999999999).")
        gen.profile_line = int(point)
        gen.cdecls["pl_profile_snapshot"] = "declare void @pl_profile_snapshot(i32)"
        gen.cdecls["pl_profile_add"] = "declare void @pl_profile_add(ptr, i64, ptr, i32)"
    configure_deadline(gen,prog,file,bool(target or profile not in (None,"release") or point))
    if target == "wasm":
        from .wasi_regions import enabled
        gen.wasi_regions = enabled(prog, types, file)
        if gen.wasi_regions:
            for symbol in ("pl_wasi_region_begin", "pl_wasi_region_end"):
                gen.cdecls[symbol] = f"declare void @{symbol}()"
    ir = gen.module()
    if target:
        return build_for(ir, target, output, regions=gen.wasi_regions)
    bot = is_bot(prog)
    with tempfile.TemporaryDirectory() as d:
        ll = os.path.join(d, "out.ll")
        with open(ll, "w", encoding="utf-8") as f:
            f.write(ir)
        preview = "call ptr @pl_job_start_http_probe(" in ir
        net = preview or any(call in ir for call in ("call ptr @pl_fetch", "call ptr @pl_post", "call void @pl_email("))
        web = is_web(prog)
        workspace = "call ptr @pl_workspace_acl(" in ir
        db = workspace or "call ptr @pl_db_page(" in ir or "call ptr @pl_db_query_at(" in ir or "call ptr @pl_db_rows(" in ir
        py = "call i64 @pl_py_call(" in ir
        redis = workspace or " @pl_redis_" in ir
        links = [f"-l{lib[3:] if lib.startswith('lib') else lib}".split(".so")[0]
                 for lib in (line[len("; plain-link: "):] for line in ir.splitlines() if line.startswith("; plain-link: "))]
        # libcurl and SQLite are loaded when first needed (runtime/libs.h)
        libs = ["-lgc", "-lm"] + (["-ldl"] if (bot or net or web or db) and sys.platform.startswith("linux") else []) + links
        app_flags, runtime_flags, link_flags = native_flags(profile)
        objs = runtime_objects(bot and not web, net, web, db, py, profile, scalar_steps=scalar_steps, task_deadline=gen.deadline_ms is not None, _http_probe=preview, redis=redis)
        inputs = None
        if (_partition_cache and not redis and not gen.http_probe and not scalar_steps and gen.deadline_ms is None and profile is None and not point
                and os.environ.get("PLAIN_EXPERIMENTAL_CHANNELS", "0") in ("0", "")
                and os.environ.get("PLAIN_EXPERIMENTAL_PARALLEL_DEBUG", "0") in ("0", "")
                and not (bot or net or web or db or py or links)):
            from .partition_cache import application_inputs
            inputs = application_inputs(Gen, prog, funcs, types, file, ll, app_flags, link_flags, objs)
        if _partition_cache and inputs is None:
            print("incremental objects: stock fallback", file=sys.stderr)
        if inputs is None and not scalar_steps and gen.deadline_ms is None and cache_cli and os.environ.get("PLAIN_OBJECT_CACHE"):
            from .object_cache import application_input
            ll = application_input(ll, funcs.modules.cache_sources, profile, (app_flags, runtime_flags, link_flags), objs)
        subprocess.run(["clang", *app_flags, *link_flags, "-Wno-override-module"] + (inputs if inputs is not None else [ll]) +
                       objs + ["-o", output] + libs, check=True)
        if profile and not cpu_profile:
            print(f"profile {profile}: app {' '.join(app_flags)}; runtime {' '.join(runtime_flags)}; "
                  f"link {' '.join(link_flags) or 'default'}", file=sys.stderr)



def build_channel_ir(ir, output):
    app, _, link = native_flags()
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "channel.ll")
        with open(path, "w", encoding="utf-8") as f:
            f.write(ir)
        objects = runtime_objects(False, scalar_steps=True, channel_steps=True)
        subprocess.run(["clang", *app, *link, "-Wno-override-module", path, *objects,
                        "-o", output, "-lgc", "-lm"], check=True)
