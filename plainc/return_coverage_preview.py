"""Schema 2 preview: only explicitly authored statements in local screenless tests."""
import json
import sys

from .app_tests import run_tests


def run_preview(source, path, compile_source, *, statements=False, branches=False):
    label = "Source" if branches else "Statement" if statements else "Return"
    kind = "points" if branches else "statements" if statements else "returns"
    rows = {}
    complete = True

    def record(_name, points):
        nonlocal complete
        if points is None:
            complete = False
            return
        for point, hit in points.items():
            rows[point] = rows.get(point, False) or hit

    status = run_tests(source, path, compile_source, unit_return_trace=record, unit_statements=statements,
                       unit_branches=branches)
    if complete:
        print(f"{label} coverage preview: {sum(rows.values())}/{len(rows)} authored {kind}.")
        for (file, span, arm), hit in sorted(rows.items()):
            if not hit:
                print(f"  not covered: {file}:{span[0]}:{span[1]} ({arm})")
    else:
        print(f"{label} coverage preview incomplete: a test worker did not finish.")
    points = []
    if complete:
        for (file, span, arm), hit in sorted(rows.items()):
            if arm in ("then", "else"):
                points.append(dict(file=file, span=list(span), kind="branch", arm=arm, hit=hit))
            else:
                points.append(dict(file=file, span=list(span), kind="statement", statement=arm, hit=hit))
    print(json.dumps(dict(version=2, format=f"plain-{label.lower()}-coverage-preview",
                          complete=complete, points=points)), file=sys.stderr)
    return status or int(not complete)
