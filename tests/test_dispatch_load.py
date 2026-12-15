"""Offline checks for the Dispatch benchmark. No server or HTTP client is started."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock

from bench.dispatch.measure import metrics, verified_port, verify


class DispatchLoad(unittest.TestCase):
    def test_nearest_rank_and_rate(self):
        report = metrics([(3_000_000, False), (1_000_000, True)], 2)
        self.assertEqual(report["latency_ms"], {"p50": 1, "p95": 3, "p99": 3})
        self.assertEqual(report["error_rate"], 0.5)
        self.assertEqual(report["successes_per_second"], 0.5)

    def test_lost_write_and_wrong_courier(self):
        before = {"D01": ("Unassigned", "Unassigned"), "D02": ("Unassigned", "Unassigned"),
                  "D03": ("Courier A", "Assigned"), "D04": ("Courier B", "Assigned")}
        after = dict(before, D01=("Courier A", "Assigned"))
        lost = verify(before, after, ["D01", "D02"])
        self.assertFalse(lost["ok"])
        self.assertEqual((lost["assigned_expected"], lost["assigned_after"]), (4, 3))
        self.assertEqual(lost["unexpected_orders"], ["D02"])
        after["D02"] = ("Courier A", "Assigned")
        self.assertFalse(verify(before, after, ["D01", "D02"])["ok"])
        after["D02"] = ("Courier B", "Assigned")
        self.assertTrue(verify(before, after, ["D01", "D02"])["ok"])

    def test_unverified_origin(self):
        child = Mock()
        child.poll.return_value = None
        with self.assertRaisesRegex(RuntimeError, "listener"):
            verified_port(child, "The site is running at http://0.0.0.0:8000")
        child.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "listener"):
            verified_port(child, "The site is running at http://localhost:8000")

    def test_no_arguments(self):
        script = Path(__file__).resolve().parents[1] / "bench/dispatch/measure.py"
        result = subprocess.run([sys.executable, "-B", str(script), "--host"], capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("without arguments", result.stderr)
