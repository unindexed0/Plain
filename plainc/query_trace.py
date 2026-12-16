"""Opt-in slow-query events: never accept SQL, db names, values or errors."""
import os
import re
import sys
import time

SETTING = "PLAIN_SLOW_QUERY_MS"


def threshold():
    value = os.environ.get(SETTING, "")
    if re.fullmatch(r"[0-9]{1,10}", value) and int(value) <= 2147483647:
        return int(value) * 1_000_000
    return None


def now():
    try:
        return time.monotonic_ns()
    except OSError:
        return None


def finish(limit, start, file, line, failed):
    end = now()
    if end is None or end < start or end - start < limit:
        return
    file = os.fsencode(os.path.basename(file))[:256]
    label = re.sub(rb"[^A-Za-z0-9_.-]", b"_", file).decode("ascii") or "-"
    try:
        sys.stderr.write(f"plain_slow_query elapsed_ns={end-start} file={label} line={line} "
                         f"outcome={'error' if failed else 'ok'}\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass
