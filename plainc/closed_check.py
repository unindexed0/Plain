"""Private independently checked result for acyclic zero-arg literal/forward modules.

The parser still resolves the whole project. This mode rejects the whole
project if any program context could constrain a provider's result.
"""
from dataclasses import dataclass

from . import types as ty
from .api import api_schemas
from .core import BoolLit, Call, FuncDef, Num, Print, Return, Text
from .errors import EngError


@dataclass(frozen=True)
class Solved:
    key: tuple
    result: str


class ClosedChecks:
    def __init__(self):
        self.results = {}
        self.checked = []
        self.reused = []

    def check(self, prog, funcs):
        self.checked.clear()
        self.reused.clear()
        try:
            types = self._closed(prog, funcs)
        except (EngError, RecursionError):
            types = None
        if types is None:
            self.checked.clear()
            self.reused.clear()
            return ty.check(prog, funcs)
        return types

    def _closed(self, prog, funcs):
        sources = {file: (edition, digest) for file, url, edition, digest
                   in funcs.modules.cache_sources if url is None}
        sigs = [s.sig for s in prog if type(s) is FuncDef]
        targets = {s.name: s for s in sigs}
        if (not sources or not sigs or len(sigs) > 128 or len(targets) != len(sigs)
                or set(sigs) != set(funcs.sigs) or funcs.contracts or funcs.constraints or funcs.constants
                or funcs.modules.package_users
                or any(k.name != "moment" or k.file or k.line for k in funcs.kinds.by_name.values())):
            return None

        def ref(e):
            return type(e) is Call and not e.args and targets.get(e.func.name) is e.func

        def literal(e):
            return type(e) in (BoolLit, Num) or (type(e) is Text and not e.strict_error)

        for s in prog:
            if type(s) is FuncDef:
                sig = s.sig
                if (sig.params or not sig.returns or sig.dispatch or sig.member_of or sig.adjective
                        or sig.part or sig.file not in sources or len(sig.body) != 1):
                    return None
                stmt, = sig.body
                if type(stmt) is not Return or not (literal(stmt.expr) or ref(stmt.expr)):
                    return None
            elif type(s) is not Print or any(not (literal(e) or ref(e)) for e in s.parts):
                return None

        # Stable authored identity, independent of current mangling and caller aliases.
        identity = {s.name: (s.file, s.line, tuple(s.pattern)) for s in sigs}
        if len(set(identity.values())) != len(sigs):
            return None
        order, visiting, done = [], set(), set()

        def visit(sig):
            if sig.name in visiting:
                raise ValueError("cycle")
            if sig.name not in done:
                visiting.add(sig.name)
                e = sig.body[0].expr
                if type(e) is Call:
                    visit(e.func)
                visiting.remove(sig.name)
                done.add(sig.name)
                order.append(sig)

        try:
            for sig in sigs:
                visit(sig)
        except ValueError:
            return None

        ty._configure_kinds_and_currency(funcs)
        c = ty.Checker(funcs)
        staged = {}
        simple = {"Int": ty.INT, "Bool": ty.BOOL, "Text": ty.TEXT}
        for sig in order:
            e = sig.body[0].expr
            dep = () if type(e) is not Call else (identity[e.func.name], c.ret[e.func.name].name)
            key = (sources[sig.file], sig.body[0].file, sig.body[0].line, dep)
            stable = identity[sig.name]
            old = self.results.get(stable)
            if old is not None and old.key == key:
                result = old
                self.reused.append(stable)
            else:
                # One independent stock checker. No constraints from callers or other module bodies.
                worker = ty.Checker(funcs, lazy=True)
                if type(e) is Call:
                    worker.params[e.func.name] = []
                    worker.ret[e.func.name] = c.ret[e.func.name]
                worker.function(sig)
                worker.solve()
                result = Solved(key, ty.deep(worker.ret[sig.name]).name)
                if result.result not in simple or ty.deep(e.ty).name != result.result:
                    return None
                self.checked.append(stable)
            c.ret[sig.name] = simple[result.result]
            e.ty = simple[result.result]
            staged[stable] = result
        # Preserve the stock generic specializer and symbol order. In this
        # closed syntax, numeric literals and forwarding recipes stay open in
        # the stock scratch check; Text and Bool literal bodies seal immediately.
        generic = {s.name for s in sigs if type(s.body[0].expr) in (Call, Num)}
        solved = {s.name: simple[staged[identity[s.name]].result] for s in sigs}

        class Assemble(ty.Checker):
            def function(self, sig):
                orig = sig.origin or sig
                self.func = sig
                try:
                    stmt, = sig.body
                    self.line, self.file = stmt.line, stmt.file
                    self.ret[sig.name] = solved[orig.name]
                    if type(stmt.expr) is Call:
                        # Keep the stock clone/rename mechanics for nested calls;
                        # no body constraints or solver work are replayed here.
                        self.expr(stmt.expr)
                    stmt.expr.ty = self.ret[sig.name]
                finally:
                    self.func = None

        c = Assemble(funcs, generic)
        for name in solved.keys() - generic:
            c.ret[name] = solved[name]
        c.block([s for s in prog if type(s) is Print])
        c.block([s for s in prog if type(s) is FuncDef])
        c.solve()  # Root Print only; provider constraints were closed independently.
        prog[:] = [s for s in prog if not (type(s) is FuncDef and s.sig.name in generic)] + [
            FuncDef(sig) for sig in c.instances]
        result = ty.Types(c)
        result.settings = []
        result.api_schema, result.api_versions = api_schemas(prog, result)
        self.results = staged
        return result


def durable_check(prog, funcs, root):
    """Versioned bounded trusted-private cache; no pickle or cached source AST."""
    import hashlib
    import json
    import os
    from pathlib import Path
    import stat
    import tempfile

    from .object_cache import digest

    path = root / "py-checked-modules.json"
    here = Path(__file__).parent
    version = digest(["plain-py-closed-v1", *(p.read_bytes() for p in
                      (here / "closed_check.py", here / "types.py", here / "parser.py", here / "modules.py",
                       here / "core.py", here / "syntax.py", here.parent / "lexicon.json"))])
    checks = ClosedChecks()

    def immutable(value):
        if type(value) is list:
            return tuple(immutable(x) for x in value)
        if type(value) in (int, str, bool):
            return value
        raise ValueError

    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if (stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
                    and stat.S_IMODE(st.st_mode) == 0o600 and st.st_size <= 1 << 20):
                blob = f.read((1 << 20) + 1)
                if blob[:64] == hashlib.sha256(blob[64:]).hexdigest().encode():
                    stamp, rows = json.loads(blob[64:])
                    if stamp == version and type(rows) is list and len(rows) <= 128:
                        fresh = {}
                        for token, key, result in rows:
                            if result not in ("Int", "Bool", "Text"):
                                raise ValueError
                            fresh[immutable(token)] = Solved(immutable(key), result)
                        checks.results = fresh
    except (OSError, ValueError, TypeError, RecursionError):
        pass

    result = checks.check(prog, funcs)
    if checks.checked or checks.reused:
        payload = json.dumps([version, [[token, value.key, value.result]
                                       for token, value in checks.results.items()]]).encode()
        temp = None
        if len(payload) + 64 <= 1 << 20:
            try:
                with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
                    temp = f.name
                    f.write(hashlib.sha256(payload).hexdigest().encode() + payload)
                os.replace(temp, path)
                temp = None
            except OSError:
                pass
            finally:
                if temp:
                    try:
                        os.unlink(temp)
                    except OSError:
                        pass
    return result, len(checks.checked), len(checks.reused)
