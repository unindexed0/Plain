"""Schema 2 preview: only explicitly authored returns in local screenless tests."""
import json
import sys

from .app_tests import run_tests


def run_preview(source, path, compile_source):
    rows = {}
    complete = True

    def record(_name, points):
        nonlocal complete
        if points is None:
            complete = False
            return
        for point, hit in points.items():
            rows[point] = rows.get(point, False) or hit

    status = run_tests(source, path, compile_source, unit_return_trace=record)
    if complete:
        print(f"Return coverage preview: {sum(rows.values())}/{len(rows)} authored returns.")
        for (file, span, _arm), hit in sorted(rows.items()):
            if not hit:
                print(f"  not covered: {file}:{span[0]}:{span[1]} (return)")
    else:
        print("Return coverage preview incomplete: a test worker did not finish.")
    points = [dict(file=file, span=list(span), kind="statement", statement=arm, hit=hit)
              for (file, span, arm), hit in sorted(rows.items())] if complete else []
    print(json.dumps(dict(version=2, format="plain-return-coverage-preview",
                          complete=complete, points=points)), file=sys.stderr)
    return status or int(not complete)
