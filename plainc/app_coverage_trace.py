"""Internal, process-shutdown-safe tracer for opt-in local app scenarios."""
import json
from pathlib import Path
from threading import Lock

from .branch_coverage import Tracer


class AppTrace(Tracer):
    def __init__(self, program, root, trace):
        super().__init__(program, root)
        self.by_statement = {s: p for s, p in self.by_statement.items() if not Path(p[0]).is_absolute()}
        self.points = {k: v for k, v in self.points.items() if not Path(k[0]).is_absolute()}
        self.trace = trace
        self.lock = Lock()
        self.trace.write(json.dumps(sorted(self.points)) + "\n")
        self.trace.flush()

    def stmt(self, statement):
        point = self.by_statement.get(statement)
        if point is None:
            return super().stmt(statement)
        taken = bool(self.ev(statement.cond))
        key = (*point, "then" if taken else "else")
        with self.lock:
            if not self.points[key]:
                self.trace.write(json.dumps(key) + "\n")
                self.trace.flush()
                self.points[key] = True
        self.run_block(statement.then if taken else (statement.else_ or []))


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
