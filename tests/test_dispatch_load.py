"""Offline checks and an opt-in bounded native loopback acceptance test."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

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

    def test_extra_write_with_same_assigned_count(self):
        before = {"D01": ("Unassigned", "Unassigned"), "D02": ("Unassigned", "Unassigned"),
                  "D03": ("Courier A", "Assigned"), "D04": ("Courier B", "Assigned")}
        after = dict(before, D01=("Courier A", "Assigned"), D02=("Courier B", "Assigned"),
                     D04=("Courier A", "Assigned"))
        result = verify(before, after, ["D01", "D02"])
        self.assertFalse(result["ok"])
        self.assertEqual((result["assigned_expected"], result["assigned_after"]), (4, 4))
        self.assertEqual(result["unexpected_orders"], ["D04"])

    def test_unverified_origin(self):
        child = Mock()
        child.poll.return_value = None
        with self.assertRaisesRegex(RuntimeError, "listener"):
            verified_port(child, "The site is running at http://0.0.0.0:8000")
        child.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "listener"):
            verified_port(child, "The site is running at http://localhost:8000")

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux procfs")
    def test_listener_verification_ignores_closed_descriptor(self):
        child = Mock(pid=os.getpid())
        child.poll.return_value = None
        table = Path("/proc") / str(child.pid) / "fd"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            notice = f"The site is running at http://localhost:{port}"
            with os.fdopen(os.dup(listener.fileno())) as transient:
                closed = table / str(transient.fileno())
            with patch.object(Path, "iterdir", return_value=iter((closed, table / str(listener.fileno())))):
                self.assertEqual(verified_port(child, notice), port)
            with patch.object(Path, "iterdir", return_value=iter((closed,))):
                with self.assertRaisesRegex(RuntimeError, "No verified child-owned"):
                    verified_port(child, notice)

    def test_no_arguments(self):
        script = Path(__file__).resolve().parents[1] / "bench/dispatch/measure.py"
        result = subprocess.run([sys.executable, "-B", str(script), "--host"], capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("without arguments", result.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("PLAIN_DISPATCH_TEST_NATIVE") == "1",
                         "set PLAIN_DISPATCH_TEST_NATIVE=1 with the Linux native toolchain")
    def test_native_report_and_false_confirmation(self):
        root = Path(__file__).resolve().parents[1]
        script = root / "bench/dispatch/measure.py"

        def report(command, status):
            with tempfile.TemporaryDirectory() as directory:
                cwd = Path(directory)
                existing = {"dispatch.db": b"pre-existing database path", "fixture": b"pre-existing executable path"}
                for name, contents in existing.items():
                    (cwd / name).write_bytes(contents)
                result = subprocess.run([sys.executable, "-B", *command], cwd=cwd,
                                        env=dict(os.environ, PYTHONPATH=str(root)),
                                        capture_output=True, text=True, timeout=40)
                self.assertEqual({entry.name: entry.read_bytes() for entry in cwd.iterdir()}, existing)
            self.assertEqual(result.returncode, status, result.stderr)
            value = json.loads(result.stdout)
            self.assertEqual((value["clients"], value["orders"]), (2, 8))
            for op, attempts in (("read", 12), ("assign", 2), ("overall", 14)):
                self.assertEqual(value[op]["attempts"], attempts)
                self.assertEqual(value[op]["errors"], 0)
                p = value[op]["latency_ms"]
                self.assertTrue(0 < p["p50"] <= p["p95"] <= p["p99"])
            return value["ledger"]

        clean = report([str(script)], 0)
        self.assertTrue(clean["ok"])
        self.assertEqual(clean["assigned_after"], 4)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            source = (script.parent / "fixture.eng").read_text(encoding="utf-8")
            # Keep the success popup and courier update, but drop the status write.
            line = '    set the status of delivery to "Assigned".\n'
            self.assertEqual(source.count(line), 1)
            (path / "fixture.eng").write_text(source.replace(line, ""), encoding="utf-8")
            wrapper = ('import sys; from pathlib import Path; from bench.dispatch import measure; '
                       'measure.HERE = Path(sys.argv.pop()); raise SystemExit(measure.main())')
            failed = report(["-c", wrapper, str(path)], 1)
            self.assertFalse(failed["ok"])
            self.assertEqual((failed["assigned_expected"], failed["assigned_after"]), (4, 2))
            self.assertEqual(failed["unexpected_orders"], ["D01", "D02"])
