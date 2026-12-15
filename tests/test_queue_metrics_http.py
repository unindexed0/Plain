"""Read native queue telemetry via the actual loopback metrics endpoint."""
import http.client
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import tempfile
import unittest

from plainc import llvm

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """set gate to the C function "metricsgate" taking a number and giving back a number.
set running to gate applied to 1, in the background.
say gate applied to 2.
set pending to 20, in the background.
try the following.
  set extra to 30, in the background.
on error
  say the error kind.
that's all.
on the "Home" screen, say "Home".
when someone opens "/release"
  set unlocked to gate applied to 3.
  reply the result of pending.
that's all.
"""
GATE = """
#include <pthread.h>
#include <stdint.h>
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int started, released;
int64_t metricsgate(int64_t action) {
    pthread_mutex_lock(&mu);
    if (action == 1) {
        started = 1;
        pthread_cond_broadcast(&cv);
        while (!released) pthread_cond_wait(&cv, &mu);
    } else if (action == 2) {
        while (!started) pthread_cond_wait(&cv, &mu);
    } else {
        released = 1;
        pthread_cond_broadcast(&cv);
    }
    pthread_mutex_unlock(&mu);
    return action;
}
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux native runtime and pipe polling")
class QueueMetricsHTTP(unittest.TestCase):
    def test_full_queue_and_rejected_counter_visible_on_metrics(self):
        compilers = [[sys.executable, str(ROOT / "engc.py")]]
        if os.getenv("PLAIN_TRANSPORT_BIN"):
            compilers.append([os.environ["PLAIN_TRANSPORT_BIN"]])
        env = dict(os.environ, PORT="0", PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="1",
                   PLAIN_NO_UPDATE_CHECK="1", PLAIN_METRICS_TOKEN="", PLAIN_WEB_EXIT_AFTER="3", PLAIN_LOG_LEVEL="off")
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "metrics.eng"
            source.write_text(SOURCE, encoding="utf-8")
            ir, helper, exe = (source.with_suffix(s) for s in (".ll", ".c", ""))
            helper.write_text(GATE, encoding="utf-8")
            for compiler in compilers:
                with self.subTest(compiler=compiler):
                    ir.write_bytes(subprocess.check_output([*compiler, "ir", source], env=env, timeout=15))
                    subprocess.run(["clang", "-O2", *llvm.LTO, "-Wno-override-module", ir, helper,
                                    *llvm.runtime_objects(False, web=True), "-lgc", "-lm", "-ldl", "-o", exe],
                                   check=True, timeout=45)
                    self.probe(exe, folder, env)

    def probe(self, exe, cwd, env):
        with subprocess.Popen([exe], cwd=cwd, env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, text=True) as proc:
            try:
                self.assertTrue(select.select([proc.stderr], [], [], 5)[0], "server start timed out")
                startup = proc.stderr.readline()
                match = re.search(r"http://localhost:(\d+)", startup)
                self.assertIsNotNone(match, startup)
                port = int(match[1])

                def get(path):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", path)
                        with conn.getresponse() as response:
                            self.assertEqual(response.status, 200)
                            return response.read().decode()
                    finally:
                        conn.close()

                before = get("/metrics").splitlines()
                self.assertIn("plain_background_queue_length 1", before)
                self.assertIn("plain_background_rejections_total 1", before)
                self.assertEqual(get("/release"), "20")
                after = get("/metrics").splitlines()
                self.assertIn("plain_background_queue_length 0", after)
                self.assertIn("plain_background_rejections_total 1", after)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)
