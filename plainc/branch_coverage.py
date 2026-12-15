"""Opt-in source IF branch points for isolated screenless tests."""
import json
from pathlib import Path
import sys

from .core import If, walk_stmts
from .interpreter import Interpreter


def identity(statement, root):
    span = getattr(statement, "authored_if", None)
    if span is None:
        return None
    path = Path(statement.file).resolve()
    return str(path.relative_to(root) if path.is_relative_to(root) else path), (*span[0], *span[1])


class Tracer(Interpreter):
    def __init__(self, program, root):
        super().__init__(program.prog, program.types)
        self.points = {}
        self.by_statement = {}
        for statement in walk_stmts(program.prog):
            point = identity(statement, root) if isinstance(statement, If) else None
            if point is not None:
                self.by_statement[statement] = point
                for side in ("else", "then"):
                    self.points[(*point, side)] = False

    def stmt(self, statement):
        point = self.by_statement.get(statement)
        if point is None:
            return super().stmt(statement)
        taken = bool(self.ev(statement.cond))
        self.points[(*point, "then" if taken else "else")] = True
        self.run_block(statement.then if taken else (statement.else_ or []))


def child(file, last_line, destination):
    import engc

    program = engc.compile_source(sys.stdin.read(), file, authored_through=int(last_line))
    tracer = Tracer(program, Path(file).resolve().parent)
    try:
        tracer.run()
    finally:
        Path(destination).write_text(json.dumps([[*point, hit] for point, hit in tracer.points.items()]),
                                     encoding="utf-8")


def report(rows, destination, *, incomplete=False):
    if incomplete:
        print("Coverage incomplete: a test worker did not finish.")
        Path(destination).write_text(json.dumps(dict(version=1, complete=False, points=[]), indent=2) + "\n",
                                     encoding="utf-8")
        return
    points = []
    print(f"Coverage: {sum(rows.values())}/{len(rows)} branch points.")
    for (file, span, arm), hit in sorted(rows.items()):
        points.append(dict(file=file, span=list(span), kind="branch", arm=arm, hit=hit))
        if not hit:
            print(f"  not covered: {file}:{span[0]}:{span[1]} ({arm})")
    Path(destination).write_text(json.dumps(dict(version=1, points=points), indent=2) + "\n", encoding="utf-8")
