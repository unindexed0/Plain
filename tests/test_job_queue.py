"""Exercise backpressure and aggregate metrics without starting a web server."""
import ctypes.util
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plainc import llvm  # noqa: E402
from plainc.operations import Operations  # noqa: E402


class JobQueue(unittest.TestCase):
    def test_native_queue(self):
        source = Path(__file__).with_name("job_queue.c")
        objects = [obj for obj in llvm.runtime_objects(False) if Path(obj).name != "core.o"]
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "queue"
            subprocess.run(["clang", "-O2", *llvm.LTO, source, *objects, "-lgc", "-lm", "-o", exe], check=True)
            for limit in ("1", None, "0", "-1", "1x", "9999999999999999999999999"):
                with self.subTest(limit=limit):
                    env = dict(os.environ, PLAIN_WORKERS="1")
                    env.pop("PLAIN_QUEUE_LIMIT", None)
                    if limit is not None:
                        env["PLAIN_QUEUE_LIMIT"] = limit
                    command = [exe] if limit == "1" else [exe, "unlimited"]
                    subprocess.run(command, env=env, check=True, timeout=10)
                    if limit is None:
                        subprocess.run([exe, "shutdown"], env=env, check=True, timeout=10)
                    if limit == "1":
                        for scenario in ("contention", "contention-cancel"):
                            subprocess.run([exe, scenario], env=env, check=True, timeout=10)

    def test_plain_submission_catches_overload(self):
        source = """set gate to the C function "queuegate" taking a number and giving back a number.
set running to gate applied to 1, in the background.
say gate applied to 2.
set pending to 20, in the background.
try the following.
  set extra to 30, in the background.
on error
  say the error kind.
  say the error.
that's all.
cancel pending running.
cancel pending pending.
cancel pending pending.
try the following.
  wait for pending.
on error
  say the error kind.
that's all.
try the following.
  say the result of pending.
on error
  say the error kind.
that's all.
set replacement to 20, in the background.
say gate applied to 3.
say the result of running.
cancel pending running.
say the result of running.
say the result of replacement.
set later to 40, in the background.
say the result of later.
"""
        # Link a test-only local function. No sleeps, network calls, or production test hooks.
        gate = """
#include <pthread.h>
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;
static int started, released;
long long queuegate(long long action) {
    pthread_mutex_lock(&lock);
    if (action == 1) {
        started = 1;
        pthread_cond_broadcast(&changed);
        while (!released) pthread_cond_wait(&changed, &lock);
    } else if (action == 2) {
        while (!started) pthread_cond_wait(&changed, &lock);
    } else {
        released = 1;
        pthread_cond_broadcast(&changed);
    }
    pthread_mutex_unlock(&lock);
    return action;
}
"""
        env = dict(os.environ, PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="1", PLAIN_NO_UPDATE_CHECK="1")
        root = Path(__file__).resolve().parents[1]
        compilers = [[sys.executable, str(root / "engc.py")]]
        if os.environ.get("PLAIN_TRANSPORT_BIN"):
            compilers.append([os.environ["PLAIN_TRANSPORT_BIN"]])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "queue.eng"
            path.write_text(source, encoding="utf-8")
            helper = path.with_suffix(".c")
            helper.write_text(gate, encoding="utf-8")
            ir, exe = path.with_suffix(".ll"), path.with_suffix("")
            for compiler in compilers:
                with self.subTest(compiler=compiler):
                    ir.write_bytes(subprocess.check_output([*compiler, "ir", path], env=env, timeout=15))
                    subprocess.run(["clang", "-O2", *llvm.LTO, "-Wno-override-module", ir, helper,
                                    *llvm.runtime_objects(False), "-lgc", "-lm", "-o", exe], check=True)
                    result = subprocess.run([exe], env=env, check=True, capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.stdout, "2\noverload\nThe background queue is full.\ncancelled\ncancelled\n3\n1\n1\n20\n40\n")
                    self.assertEqual(result.stderr, "")

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("clang"),
                         "needs Linux and clang")
    def test_timer_progress_during_sqlite_contention(self):
        if not ctypes.util.find_library("sqlite3"):
            self.skipTest("needs SQLite")
        root = Path(__file__).resolve().parents[1]
        fixture = Path(__file__).with_name("timer_during_sqlite_busy.c")
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "timer"
            runtime = [root / "runtime" / (name + ".c") for name in ("map", "list", "json", "crypto")]
            subprocess.run(["clang", "-O2", "-ffunction-sections", "-fdata-sections",
                            "-Wl,--gc-sections", fixture, *runtime, "-lgc", "-lm", "-ldl", "-o", exe],
                           check=True, timeout=60, capture_output=True)
            env = dict(os.environ, PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="0", GC_MARKERS="1")
            result = subprocess.run([exe], cwd=folder, env=env, timeout=5, capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_eager_interpreter_metrics(self):
        lines = Operations(None).metrics().splitlines()
        self.assertIn("plain_background_queue_length 0", lines)
        self.assertIn("plain_background_rejections_total 0", lines)


if __name__ == "__main__":
    unittest.main()
