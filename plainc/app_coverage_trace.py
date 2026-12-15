"""Internal, process-shutdown-safe tracer for opt-in local app scenarios."""
import json
from pathlib import Path
from threading import Lock

from .branch_coverage import Tracer
from .core import AddTo, Assign, Break, Builtin, CallStmt, Continue, CopyFile, DeleteFile, Eval, Fail, ForEach, ForRange, Print, RemoveAt, RemoveKey, RemoveValue, Repeat, Return, Reverse, Sort, Try, Var, While, WriteFile, walk_stmts


class AppTrace(Tracer):
    def __init__(self, program, root, trace, *, returns=False, statements=False, branches=False):
        super().__init__(program, root)
        self.by_statement = {s: p for s, p in self.by_statement.items() if not Path(p[0]).is_absolute()}
        self.points = {k: v for k, v in self.points.items() if not Path(k[0]).is_absolute()}
        self.return_sites = {}
        if returns or statements:
            # Legacy return/statement previews do not include branch points.
            if not branches:
                self.points.clear()
                self.by_statement.clear()
            for statement in walk_stmts(program.prog):
                if isinstance(statement, Return):
                    arm = "return"
                elif statements and isinstance(statement, Print):
                    arm = "print"
                elif statements and isinstance(statement, WriteFile):
                    arm = "append_file" if statement.append else "write_file"
                elif statements and isinstance(statement, CopyFile):
                    arm = "copy_file"
                elif statements and isinstance(statement, Assign):
                    arm = next((tag for tag in ("read_file", "double", "halve", "set_field")
                                if hasattr(statement, f"authored_{tag}")), "assign")
                elif statements and isinstance(statement, AddTo) and statement.kind == "list":
                    arm = "add"
                elif (statements and isinstance(statement, AddTo) and statement.kind == "num"
                      and isinstance(statement.target, Var)):
                    arm = "add_number"
                elif statements and isinstance(statement, DeleteFile):
                    arm = "delete_file"
                elif statements and isinstance(statement, (RemoveAt, RemoveKey, RemoveValue)):
                    arm = "remove"
                elif statements and isinstance(statement, Break):
                    arm = "break"
                elif statements and isinstance(statement, Continue):
                    arm = "continue"
                elif statements and isinstance(statement, Fail):
                    arm = "fail"
                elif statements and isinstance(statement, Sort):
                    arm = "sort"
                elif statements and isinstance(statement, Reverse):
                    arm = "reverse"
                elif (statements and isinstance(statement, Eval) and isinstance(statement.expr, Builtin)
                      and statement.expr.name == "wait"):
                    arm = "wait"
                elif (statements and isinstance(statement, Eval) and isinstance(statement.expr, Builtin)
                      and statement.expr.name == "cancel_pending"):
                    arm = "cancel_pending"
                elif statements and isinstance(statement, CallStmt):
                    arm = "call"
                elif statements and isinstance(statement, Try):
                    arm = "try"
                elif statements and isinstance(statement, Repeat):
                    arm = "repeat"
                elif statements and isinstance(statement, ForEach):
                    arm = "for_each"
                elif statements and isinstance(statement, ForRange):
                    arm = "for_range"
                elif statements and isinstance(statement, While):
                    arm = "while" if hasattr(statement, "authored_while") else "until"
                else:
                    continue
                span = getattr(statement, "authored_add_candidate" if arm in ("add", "add_number") else f"authored_{arm}", None)
                if span is None:
                    continue
                source = Path(statement.file).resolve()
                if source.is_relative_to(root):
                    key = (str(source.relative_to(root)), (*span[0], *span[1]), arm)
                    self.return_sites[statement] = key
                    self.points[key] = False
        self.trace = trace
        self.lock = Lock()
        self.trace.write(json.dumps(sorted(self.points)) + "\n")
        self.trace.flush()

    def stmt(self, statement):
        if statement in self.return_sites:
            # Record entry before evaluating statement operands.
            self.record(self.return_sites[statement])
            return super().stmt(statement)
        point = self.by_statement.get(statement)
        if point is None:
            return super().stmt(statement)
        taken = bool(self.ev(statement.cond))
        key = (*point, "then" if taken else "else")
        self.record(key)
        self.run_block(statement.then if taken else (statement.else_ or []))

    def record(self, key):
        with self.lock:
            if not self.points[key]:
                self.trace.write(json.dumps(key) + "\n")
                self.trace.flush()
                self.points[key] = True


def read_points(path):
    def key(row):
        file, span, arm = row
        return file, tuple(span), arm

    with Path(path).open(encoding="utf-8") as trace:
        manifest = trace.readline()
        if not manifest.endswith("\n"):
            raise ValueError("App coverage trace did not finish the manifest.")
        points = {key(row): False for row in json.loads(manifest)}
        for line in trace:
            if not line.endswith("\n"):
                raise ValueError("App coverage trace did not finish a record.")
            hit = key(json.loads(line))
            if hit not in points:
                raise ValueError("App coverage trace contains an unknown point.")
            if points[hit]:
                raise ValueError("App coverage trace repeats a first-hit record.")
            points[hit] = True
    return points
