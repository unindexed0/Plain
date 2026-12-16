"""Bounded checks for the Linux benchmark; do not time a large compile in normal CI."""
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench/compile"))
import check_report
import measure


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux wait4 and RSS units")
class CompileBenchmark(unittest.TestCase):
    def test_cli_rejects_taken_report_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "missing.json"
            link = Path(tmp) / "report.json"
            link.symlink_to(target)
            existing = Path(tmp) / "existing.json"
            existing.write_text("prior")
            for path in (existing, link):
                result = subprocess.run(
                    [sys.executable, measure.__file__, "--plain", "/bin/false",
                     "--parts", "1", "--output", path], capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"choose a new report file", result.stderr)
            self.assertFalse(target.exists())
            self.assertEqual(existing.read_text(), "prior")

    def test_reproducible_large_input(self):
        src, edit, line = measure.inputs(3000, 2026)
        self.assertEqual(src.count(b"\n"), 102001)
        self.assertEqual(measure.digest(src), "dee79a1ba407e8b90cf388a8c773f1162aec53d17d43f7ed7c461fe600d0a932")
        self.assertEqual(len(src), len(edit))
        self.assertEqual([i for i, pair in enumerate(zip(src.splitlines(), edit.splitlines()), 1)
                          if pair[0] != pair[1]], [line])
        self.assertEqual((src, edit, line), measure.inputs(3000, 2026))

    def test_scenarios_cache_and_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "plain"
            fake.write_text("""#!/usr/bin/env python3
from pathlib import Path
import os, sys
assert os.environ["BENCH_CONTROL"] == "keep"
assert "PLAIN_EXPERIMENTAL_TIMER" not in os.environ
assert "PLAIN_EXPERIMENTAL_HTTP_GET" not in os.environ
assert "PLAIN_EXPERIMENTAL_HTTP" not in os.environ
assert "PLAIN_EXPERIMENTAL_SCALAR_STEPS" not in os.environ
assert "PLAIN_EXPERIMENTAL_NESTED_CANCEL" not in os.environ
assert "PLAIN_EXPERIMENTAL_ATOMIC_KEPT" not in os.environ
assert "PLAIN_EXPERIMENTAL_CHANNELS" not in os.environ
assert "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS" not in os.environ
assert "PLAIN_EXPERIMENTAL_PARALLEL_DEBUG" not in os.environ
assert "PLAIN_BENCH_MAIN_LTO_LINES" not in os.environ
if sys.argv[1] == "--version":
    print("plain 0.3.0 (edition 2026) " + os.getcwd())
    sys.exit(0)
assert os.environ["PLAIN_NO_UPDATE_CHECK"] == "1"
assert "PLAIN_HOME" not in os.environ
assert "PLAIN_LIST_PROFILE_LINE" not in os.environ
assert "PLAIN_OBJECT_CACHE" not in os.environ
cache = Path(os.environ["TMPDIR"]) / "marker"
if sys.argv[1] == "check":
    cache.write_text("checking")
else:
    if cache.exists():
        assert cache.read_text() == "building"
    else:
        assert not Path("big").exists()
    cache.write_text("building")
    Path("big").touch()
""", encoding="utf-8")
            fake.chmod(0o700)
            output = Path(tmp) / "result.json"
            with patch.dict(os.environ, {"BENCH_CONTROL": "keep", "PLAIN_EXPERIMENTAL_TIMER": "1",
                                         "PLAIN_EXPERIMENTAL_HTTP_GET": "1",
                                         "PLAIN_EXPERIMENTAL_HTTP": "1",
                                         "PLAIN_EXPERIMENTAL_SCALAR_STEPS": "1",
                                         "PLAIN_EXPERIMENTAL_NESTED_CANCEL": "propagate",
                                         "PLAIN_EXPERIMENTAL_ATOMIC_KEPT": "1",
                                         "PLAIN_EXPERIMENTAL_CHANNELS": "1",
                                         "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS": "100",
                                         "PLAIN_EXPERIMENTAL_PARALLEL_DEBUG": "1",
                                         "PLAIN_BENCH_MAIN_LTO_LINES": "1",
                                         "PLAIN_HOME": tmp, "PLAIN_LIST_PROFILE_LINE": "1",
                                         "PLAIN_OBJECT_CACHE": tmp}):
                self.assertEqual(measure.benchmark(fake, 2, 2026, 10, output), 0)
            raw = output.read_text(encoding="utf-8")
            self.assertNotIn(tmp, raw)
            self.assertNotIn(os.getcwd(), raw)
            report = json.loads(raw)
            self.assertEqual(report["compiler"]["plain"], "0.3.0 (edition 2026)")
            self.assertEqual(report["measurement_sha256"], sha256(Path(measure.__file__).read_bytes()).hexdigest())
            rows = report["scenarios"]
            self.assertEqual(tuple(row["name"] for row in rows), measure.SCENARIOS)
            self.assertTrue(all(r["peak_rss_kib"] > 0 and r["seconds"] >= 0 for r in rows))
            self.assertEqual(len({r["sha256"] for r in rows[:3]}), 1)
            self.assertNotEqual(rows[2]["sha256"], rows[3]["sha256"])

    def test_manual_report_gate_rejects_wrong_edit_and_incomplete_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "report.json"
            self.assertEqual(measure.benchmark(Path("/bin/true"), 2, 2026, 10, output), 0)
            report = json.loads(output.read_bytes())
            with patch.dict(check_report.WORKLOADS, {"small": (2, "default", 10)}):
                check_report.validate(report, "small")
                edited = report["scenarios"][-1]
                for code in (errno.EACCES, 0, None):
                    edited["launch_errno"] = code
                    with self.assertRaisesRegex(ValueError, "launch_errno"):
                        check_report.validate(report, "small")
                del edited["launch_errno"]
                expected = edited["sha256"]
                edited["sha256"] = report["scenarios"][0]["sha256"]
                with self.assertRaisesRegex(ValueError, "sha256"):
                    check_report.validate(report, "small")
                edited["sha256"] = expected
                report["scenarios"].pop()
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    check_report.validate(report, "small")

    def test_manual_200k_workload_changes_one_line(self):
        parts, profile, timeout = check_report.WORKLOADS["large-200k-default"]
        self.assertEqual((parts, profile, timeout), (6000, "default", 600))
        src, edit, line = measure.inputs(parts, 2026)
        self.assertEqual(src.count(b"\n"), 204001)
        self.assertEqual(len(src), len(edit))
        self.assertEqual([i for i, pair in enumerate(zip(src.splitlines(), edit.splitlines()), 1)
                          if pair[0] != pair[1]], [line])

    def test_explicit_profile_and_private_application_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "plain"
            fake.write_text('''#!/usr/bin/env python3
import os, sys
from pathlib import Path
if sys.argv[1] == "--version":
    sys.exit(0)
cache = Path(os.environ["PLAIN_OBJECT_CACHE"])
assert cache.is_dir() and cache.stat().st_mode & 0o777 == 0o700
if sys.argv[1] == "check":
    assert sys.argv[2:] == ["big.eng"]
else:
    assert sys.argv[2:] == ["big.eng", "--profile", "debug"]
    (cache / "marker").touch()
''', encoding="utf-8")
            fake.chmod(0o700)
            output = Path(tmp) / "result.json"
            self.assertEqual(measure.benchmark(fake, 2, 2026, 10, output, "debug", True), 0)
            report = json.loads(output.read_bytes())
            self.assertEqual(report["profile"], "debug")
            self.assertTrue(report["application_cache"])
            self.assertNotIn(tmp, output.read_text(encoding="utf-8"))

    def test_failure_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "plain"
            fake.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
            fake.chmod(0o700)
            output = Path(tmp) / "result.json"
            self.assertEqual(measure.benchmark(fake, 1, 2026, 10, output), 1)
            rows = json.loads(output.read_bytes())["scenarios"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["exit_code"], 7)
            self.assertFalse(rows[0]["timed_out"])

    def test_first_report_claim_does_not_overwrite_existing_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "report.json"
            target = root / "absent"
            output.symlink_to(target)
            with self.assertRaises(FileExistsError):
                measure.benchmark(Path("/bin/true"), 1, 2026, 10, output)
            self.assertEqual(output.readlink(), target)
            self.assertFalse(target.exists())
            self.assertEqual(list(root.iterdir()), [output])

    def test_interrupted_snapshot_keeps_previous_scenario(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "report.json"
            encode = json.dump

            def fail_later(data, stream, *args, **kwargs):
                if len(data["scenarios"]) > 1:
                    stream.write("{")
                    raise OSError("interrupted report write")
                return encode(data, stream, *args, **kwargs)

            with patch.object(json, "dump", side_effect=fail_later):
                with self.assertRaisesRegex(OSError, "interrupted report write"):
                    measure.benchmark(Path("/bin/true"), 1, 2026, 10, output)
            self.assertEqual([row["name"] for row in json.loads(output.read_bytes())["scenarios"]],
                             ["check"])
            self.assertEqual(list(root.iterdir()), [output])

    def test_nonexecutable_compiler_still_records_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "not executable"
            fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake.chmod(0o600)
            output = Path(tmp) / "result.json"
            self.assertEqual(measure.benchmark(fake, 1, 2026, 10, output), 1)
            raw = output.read_text(encoding="utf-8")
            self.assertNotIn(tmp, raw)
            row, = json.loads(raw)["scenarios"]
            self.assertEqual(row["name"], "check")
            self.assertEqual(row["exit_code"], 126)
            self.assertEqual(row["launch_errno"], errno.EACCES)
            self.assertIsNone(row["peak_rss_kib"])
            self.assertFalse(row["timed_out"])

    def test_failed_timer_start_terminates_and_reaps_child(self):
        children = []
        launch = subprocess.Popen

        def capture(*args, **kwargs):
            children.append(launch(*args, **kwargs))
            return children[-1]

        with patch.object(measure.subprocess, "Popen", capture), \
             patch.object(measure.threading.Timer, "start", side_effect=RuntimeError("no threads")):
            with self.assertRaisesRegex(RuntimeError, "no threads"):
                measure.measure(["/bin/sleep", "1"], ".", os.environ, 0.1)
        child, = children
        self.assertEqual(child.returncode, -measure.signal.SIGKILL)
        with self.assertRaises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)

    def test_interrupted_start_disarms_launched_timer(self):
        start = measure.threading.Timer.start
        timers = []

        def interrupt(timer):
            start(timer)
            timers.append(timer)
            raise KeyboardInterrupt

        with patch.object(measure.threading.Timer, "start", interrupt), \
             patch.object(os, "killpg", wraps=os.killpg) as kill:
            with self.assertRaises(KeyboardInterrupt):
                measure.measure(["/bin/sleep", "1"], ".", {}, 2)
            timer, = timers
            try:
                self.assertTrue(timer.finished.is_set())
                kill.side_effect = lambda *args: None
                timer.function()  # Model a callback already past cancellation.
                self.assertEqual(kill.call_count, 1)
            finally:
                timer.cancel()
                timer.join()

    def test_delayed_callback_cannot_signal_reaped_group(self):
        timers = []
        wait = os.wait4

        def reap(*args):
            result = wait(*args)
            timers[0].function()
            return result

        with patch.object(measure.threading.Timer, "start", lambda timer: timers.append(timer)), \
             patch.object(measure.threading.Timer, "join"), \
             patch.object(os, "wait4", reap), patch.object(os, "killpg") as kill:
            result = measure.measure(["/bin/true"], ".", {}, 2)
        kill.assert_not_called()
        self.assertFalse(result["timed_out"])
        self.assertEqual(result["exit_code"], 0)
        self.assertIsInstance(result["peak_rss_kib"], int)

    def test_timeout(self):
        result = measure.measure([sys.executable, "-c", "import time; time.sleep(10)"], ".", os.environ, 0.1)
        self.assertTrue(result["timed_out"])
        self.assertNotEqual(result["exit_code"], 0)
