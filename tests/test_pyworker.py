import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from plainc.pyworker import LIMIT, PythonWorker

ROOT = Path(__file__).resolve().parents[1]


class GeneratedWorker(unittest.TestCase):
    def test_native_worker_matches_interpreter_source(self):
        subprocess.run([sys.executable, str(ROOT / "tools/make_python_worker.py"), "--check"],
                       check=True)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux local worker")
class Worker(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, PYTHONPATH=str(ROOT / "examples/python_worker"),
                                 PLAIN_PYTHON=sys.executable)
        environment.start()
        self.addCleanup(environment.stop)
        self.worker = PythonWorker()
        self.addCleanup(self.worker.close)

    def test_requests_are_serialized_with_separate_worker_state(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            got = list(pool.map(lambda _: self.worker.call("worker_example.next_count", "[0]"),
                                range(10)))
        self.assertTrue(all(status == "ok" for status, _ in got))
        self.assertEqual(sorted(json.loads(value) for _, value in got), list(range(1, 11)))
        second = PythonWorker()
        self.addCleanup(second.close)
        self.assertEqual(second.call("worker_example.next_count", "[0]"), ["ok", "1"])

    def test_large_request_never_starts_worker(self):
        reply = self.worker.call("builtins.len", json.dumps(["a" * LIMIT]))
        self.assertEqual(reply[0], "error")
        self.assertIn("request exceeds", reply[1])
        self.assertIsNone(self.worker.process)

    def test_batch_boundary_preserves_worker(self):
        symbol = "worker_example.squares_plus"
        normal = list(range(256))
        status, value = self.worker.call(symbol, json.dumps([normal]))
        self.assertEqual(status, "ok")
        self.assertEqual(json.loads(value), [n*n+1 for n in normal])
        pid = self.worker.process.pid
        status, value = self.worker.call(symbol, json.dumps([normal + [256]]))
        self.assertEqual(status, "error")
        self.assertIn("256 items", value)
        self.assertEqual(self.worker.process.pid, pid)


if __name__ == "__main__":
    unittest.main()
