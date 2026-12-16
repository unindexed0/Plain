"""Local Linux benchmark. Measure each compiler invocation with a fresh wait4 result."""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
DEFAULT_PLAIN = HERE.parents[1] / "compiler-rs/target/release/plain"
SCENARIOS = ("check", "clean_build", "warm_build", "edited_build")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def measurement_sha256():
    return digest(Path(__file__).read_bytes())


def inputs(parts, seed):
    # Keep the original corpus byte-for-byte. Only the edited part depends on the seed.
    original = subprocess.check_output([sys.executable, HERE / "make_big.py", str(parts)])
    lines = original.splitlines(keepends=True)
    targets = [i for i, line in enumerate(lines) if line.endswith(b"the thing times 3.\n")]
    if len(targets) != parts:
        raise ValueError("Unexpected score count; check the generator")
    index = targets[int(digest(str(seed).encode()), 16) % parts]
    lines[index] = lines[index].replace(b"times 3.", b"times 4.")
    return original, b"".join(lines), index + 1


def measure(cmd, cwd, env, timeout):
    expired = threading.Event()

    stop_lock = threading.Lock()
    disarmed = False

    def stop():
        # start() may raise after launching the timer. Never signal a group
        # twice, especially after the context manager has reaped its leader.
        with stop_lock:
            if disarmed or expired.is_set():
                return
            expired.set()
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    start = time.perf_counter()
    try:
        child = subprocess.Popen(cmd, cwd=cwd, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        # No child was created: there is no process RSS or wait status to report.
        return {"seconds": round(time.perf_counter() - start, 6), "peak_rss_kib": None,
                "exit_code": 127 if error.errno == errno.ENOENT else 126,
                "timed_out": False, "launch_errno": error.errno}
    with child as proc:
        timer = None
        try:
            timer = threading.Timer(timeout, stop)
            timer.start()
        except BaseException:
            if timer is not None:
                timer.cancel()
            stop()
            raise
        try:
            # Keep the group leader unreaped until the watchdog is disarmed.
            os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        except ChildProcessError:
            # No waitable child: never signal an unowned numeric group.
            raise
        except BaseException:
            stop()
            raise
        finally:
            with stop_lock:
                disarmed = True
            timer.cancel()
            timer.join()
        _, status, usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)

    return {"seconds": round(time.perf_counter() - start, 6), "peak_rss_kib": usage.ru_maxrss,
            "exit_code": proc.returncode, "timed_out": expired.is_set()}


def version(command, pattern, env):
    try:
        result = subprocess.run([command, "--version"], env=env, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(pattern, result.stdout.decode(errors="replace"))
    return match.group(1) if match else None


def benchmark_env():
    """Keep ambient instrumentation and experimental build settings out of all probes and runs.

    The incremental preview additionally requires an explicit command option;
    benchmark command lines deliberately do not request it.
    """
    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
    for name in ("PLAIN_HOME", "PLAIN_LIST_PROFILE_LINE", "PLAIN_OBJECT_CACHE", "PLAIN_SLOW_QUERY_MS",
                 "PLAIN_BENCH_MAIN_LTO_LINES", "PLAIN_EXPERIMENTAL_TIMER",
                 "PLAIN_EXPERIMENTAL_HTTP_GET", "PLAIN_EXPERIMENTAL_HTTP",
                 "PLAIN_EXPERIMENTAL_SCALAR_STEPS",
                 "PLAIN_EXPERIMENTAL_NESTED_CANCEL", "PLAIN_EXPERIMENTAL_CHANNELS",
                 "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS", "PLAIN_EXPERIMENTAL_PARALLEL_DEBUG", "PLAIN_EXPERIMENTAL_ATOMIC_KEPT"):
        env.pop(name, None)
    return env


def publish_report(report, output, first):
    # Use a trusted output directory. A complete first snapshot claims the
    # name without overwriting any entry, including a dangling symlink.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                     prefix=".compile-report-", delete=False) as stream:
        staged = Path(stream.name)
        try:
            json.dump(report, stream, indent=2)
            stream.write("\n")
            stream.close()
            if first:
                os.link(staged, output)
            else:
                os.replace(staged, output)
        finally:
            staged.unlink(missing_ok=True)


def benchmark(plain, parts, seed, timeout, output, profile=None, application_cache=False):
    plain = plain.resolve(strict=True)
    env = benchmark_env()
    original, edited, line = inputs(parts, seed)
    report = {
        "schema": 1, "profile": profile or "default", "application_cache": application_cache, "parts": parts, "seed": seed, "edit_line": line, "timeout_seconds": timeout,
        "generator_sha256": digest((HERE / "make_big.py").read_bytes()),
        "measurement_sha256": measurement_sha256(),
        "machine": {"os": "Linux", "arch": platform.machine(), "cpu_count": len(os.sched_getaffinity(0)),
                    "python": platform.python_version()},
        "compiler": {"sha256": digest(plain.read_bytes()),
                     "plain": version(plain, r"^plain ([0-9]+\.[0-9]+\.[0-9]+ \(edition [0-9]+\))", env),
                     "clang": version("clang", r"clang version ([0-9.]+)", env)},
        "memory": "Linux wait4 ru_maxrss: largest single-process RSS, not simultaneous tree RSS",
        "scenarios": [],
    }
    with tempfile.TemporaryDirectory(prefix="plain-bench-") as temp:
        work = Path(temp).resolve()
        source = work / "big.eng"
        source.write_bytes(original)
        if application_cache:
            objects = work / "application-objects"
            objects.mkdir(mode=0o700)
            env["PLAIN_OBJECT_CACHE"] = str(objects)
        for name in SCENARIOS:
            cache = work / ("checking" if name == "check" else "building")
            cache.mkdir(exist_ok=True)
            data = edited if name == "edited_build" else original
            if name == "edited_build":
                source.write_bytes(data)
            cmd = [plain, "check" if name == "check" else "build", source.name]
            if profile and name != "check":
                cmd.extend(("--profile", profile))
            row = measure(cmd, work, dict(env, TMPDIR=str(cache)), timeout)
            row.update(name=name, lines=data.count(b"\n"), bytes=len(data), sha256=digest(data))
            report["scenarios"].append(row)
            publish_report(report, output, first=len(report["scenarios"]) == 1)
            if row["exit_code"] or row["timed_out"]:
                return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plain", type=Path, default=DEFAULT_PLAIN)
    parser.add_argument("--parts", type=int, default=2)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--timeout", type=int, default=300, help="seconds per invocation")
    parser.add_argument("--profile", choices=("debug", "release"), help="native build profile")
    parser.add_argument("--application-cache", action="store_true", help="enable a fresh private application object cache")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("Linux is required for wait4 RSS in KiB")
    if not 1 <= args.parts <= 10000 or not 1 <= args.timeout <= 3600:
        parser.error("use 1..10000 parts and 1..3600 seconds")
    if args.output.exists() or args.output.is_symlink():
        parser.error("choose a new report file")
    try:
        return benchmark(args.plain, args.parts, args.seed, args.timeout, args.output,
                         args.profile, args.application_cache)
    except FileExistsError as exc:
        if exc.filename2 != str(args.output):
            raise
        parser.error("choose a new report file")


if __name__ == "__main__":
    sys.exit(main())
