"""Request logs, process metrics and database readiness for a site."""
import hmac
import ipaddress
import json
import os
import sqlite3
import threading
from collections import Counter
from pathlib import Path
from .local_trace import current_trace


BUCKETS = (0.005, 0.025, 0.1, 0.5, 1, 5)
LEVELS = {"debug": 0, "info": 1, "warn": 2, "error": 3, "off": 4}


class Operations:
    def __init__(self, out):
        self.out = out
        self.lock = threading.Lock()
        self.minimum = LEVELS.get(os.getenv("PLAIN_LOG_LEVEL", "info"), 1)
        self.json_log = os.getenv("PLAIN_LOG_FORMAT") == "json"
        self.token = os.getenv("PLAIN_METRICS_TOKEN", "").encode()
        self.requests = Counter()
        self.durations = [0] * len(BUCKETS)
        self.total = 0
        self.seconds = 0.0
        self.jobs = 0
        self.failed = 0
        self.watchers = 0
        self.busy = 0

    def log(self, level, event, **fields):
        if LEVELS[level] < self.minimum:
            return
        if self.json_log:
            line = json.dumps(dict(level=level, event=event, **fields), ensure_ascii=False, separators=(",", ":"))
        else:
            line = f"{level} {event}" + "".join(f" {k}={json.dumps(v, ensure_ascii=False)}" for k, v in fields.items())
        with self.lock:
            self.out.write(line + "\n")
            self.out.flush()

    def request(self, method, path, status, seconds, rule):
        with self.lock:
            self.requests[rule, status] += 1
            self.total += 1
            self.seconds += seconds
            for i, bound in enumerate(BUCKETS):
                self.durations[i] += int(seconds <= bound)
        level = "error" if status >= 500 else "warn" if status >= 400 else "info"
        ctx = current_trace()
        if ctx:
            names = {"trace_id": ctx[3:35], "span_id": ctx[36:52]}
        else:
            names = {"method": method, "path": path.split("?", 1)[0].encode()[:512].decode(errors="ignore")}
        self.log(level, "request", **names, status=status, milliseconds=int(seconds * 1000), line=rule)

    def may_read_metrics(self, address, headers):
        if not self.token:
            return ipaddress.ip_address(address).is_loopback
        sent = headers.get_all("Authorization", [])
        return len(sent) == 1 and hmac.compare_digest(sent[0].encode(), b"Bearer " + self.token)

    def metrics(self):
        with self.lock:
            rows = ["# TYPE plain_requests_total counter"]
            rows += [f'plain_requests_total{{line="{line}",status="{status}"}} {count}'
                     for (line, status), count in sorted(self.requests.items())]
            rows.append("# TYPE plain_request_duration_seconds histogram")
            rows += [f'plain_request_duration_seconds_bucket{{le="{bound}"}} {count}'
                     for bound, count in zip(BUCKETS, self.durations)]
            rows += [f'plain_request_duration_seconds_bucket{{le="+Inf"}} {self.total}',
                     f"plain_request_duration_seconds_sum {self.seconds:.9f}",
                     f"plain_request_duration_seconds_count {self.total}",
                     "# TYPE plain_jobs_total counter", f"plain_jobs_total {self.jobs}",
                     "# TYPE plain_jobs_failed_total counter", f"plain_jobs_failed_total {self.failed}",
                     "# TYPE plain_live_watchers gauge", f"plain_live_watchers {self.watchers}",
                     "# TYPE plain_rule_threads_busy gauge", f"plain_rule_threads_busy {self.busy}",
                     # The interpreter runs background work immediately; nothing waits.
                     "# TYPE plain_background_queue_length gauge", "plain_background_queue_length 0",
                     "# TYPE plain_background_rejections_total counter", "plain_background_rejections_total 0"]
            return "\n".join(rows) + "\n"


def databases_healthy(paths):
    for path in paths:
        if str(path).startswith(("postgresql://", "postgres://")):
            from .postgres import healthy
            if not healthy(str(path)):
                return False
            continue
        try:
            db = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)
            try:
                db.execute("PRAGMA schema_version").fetchone()
            finally:
                db.close()
        except (OSError, sqlite3.Error, ValueError):
            return False
    return True
