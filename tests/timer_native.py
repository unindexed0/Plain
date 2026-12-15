"""Opt-in Linux integration: cargo build --manifest-path compiler-rs/Cargo.toml
then python3 tests/timer_native.py [path/to/plain]. Requires native build tools.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DELAY = """to find the delayed of a number
  wait 500 milliseconds.
  give back the number.
that's all.
"""
# The sole worker must finish the first job while joining it from the second.
JOIN = DELAY + """set seed to 10.
set long to the delayed of seed, in the background.
set seed to 11.
set short to the result of long + 2, in the background.
say the result of short.
say the result of long.
"""
# Main must publish a due result even if no worker is available.
BLOCKED = DELAY.replace("500 milliseconds", "50 milliseconds") + """to find the adjusted of a number
  wait 15 seconds.
  give back the number + 1.
that's all.
set seed to 10.
set firstjob to the delayed of seed, in the background.
set ignored to the adjusted of seed, in the background.
say the result of firstjob.
"""
# One worker runs the FIFO sentinel only after parking the earlier timer.
CANCEL = DELAY.replace("500 milliseconds", "60 seconds") + """set seed to 10.
set task to the delayed of seed, in the background.
set sentinel to seed + 1, in the background.
say the result of sentinel.
cancel pending task.
cancel pending task.
try to say the result of task, and if that fails, say the error kind.
try to say the result of task, and if that fails, say the error kind.
"""
MANY = (ROOT / "bench/timers/preview.eng").read_text(encoding="utf-8")


def check(compiler, folder, name, source, enabled, expected, workers, timeout=60):
    path = folder / (name + ".eng")
    path.write_text(source, encoding="utf-8")
    exe = folder / name
    env = os.environ.copy()
    env.pop("PLAIN_EXPERIMENTAL_TIMER", None)
    if enabled:
        env["PLAIN_EXPERIMENTAL_TIMER"] = "1"
    ir = subprocess.check_output([*compiler, "ir", path], cwd=ROOT, env=env, timeout=120)
    # Output alone cannot distinguish a parked job from blocking fallback.
    calls = (ir.count(b"call ptr @pl_job_start_timer("), ir.count(b"call ptr @pl_job_start("))
    if calls != ((1, 1) if enabled else (0, 2)):
        raise AssertionError(f"{name}: unexpected timer/ordinary calls: {calls}")
    subprocess.run([*compiler, "build", path, "-o", exe], cwd=ROOT, env=env,
                   check=True, timeout=120)
    env.pop("PLAIN_EXPERIMENTAL_TIMER", None)
    for count in workers:
        env.update(PLAIN_WORKERS=str(count), PLAIN_QUEUE_LIMIT="0", GC_MARKERS="1")
        actual = subprocess.check_output([exe], cwd=folder, env=env, timeout=timeout)
        if actual != expected:
            raise AssertionError(f"{name} workers={count}: expected {expected!r}, got {actual!r}")
        print(f"PASS {name} workers={count} calls={calls} exact lines={len(actual.splitlines())}")


if __name__ == "__main__":
    rust = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "compiler-rs/target/debug/plain"
    results = b"1001\n" + b"".join(b"%d\n" % n for n in range(1, 1001))
    with tempfile.TemporaryDirectory() as tmp:
        for label, command in (("rust", [rust]), ("python", [sys.executable, ROOT / "engc.py"])):
            check(command, Path(tmp), label + "-cancel", CANCEL, True, b"11\ncancelled\ncancelled\n", (1,), timeout=8)
            check(command, Path(tmp), label + "-blocked", BLOCKED, True, b"10\n", (1,), timeout=8)
            check(command, Path(tmp), label + "-default", JOIN, False, b"12\n10\n", (1,))
            check(command, Path(tmp), label + "-join", JOIN, True, b"12\n10\n", (1,))
            check(command, Path(tmp), label + "-many", MANY, True, results, (1, 4))
