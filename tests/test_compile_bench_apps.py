"""Contract for the separate local multi-app benchmark."""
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
import measure_apps


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux wait4 and RSS units")
class CompileAppsBenchmark(unittest.TestCase):
    def test_compiler_default_edition_provenance(self):
        self.assertEqual(measure_apps.plain_identity("plain 0.3.0 (edition 2026)"), ("0.3.0", 2026))
        self.assertEqual(measure_apps.plain_identity("plain version 1.0.0-rc.1"), ("1.0.0-rc.1", None))
        self.assertEqual(measure_apps.plain_identity("plain 1.0.0 (edition not-known)"), ("1.0.0", None))
        self.assertEqual(measure_apps.plain_identity("plain unexpected banner"), (None, None))
        self.assertEqual(measure_apps.plain_identity("plain 1.0.0/path"), (None, None))

    def test_canonical_aggregate_and_one_file_edit(self):
        sources, idx, line, edited = measure_apps.corpus(10, 300, 2026)
        self.assertEqual(len(set(sources)), 10)
        self.assertEqual(sum(s.count(b"\n") for s in sources), 102010)
        self.assertEqual((idx, line), (4, 4459))
        self.assertEqual(measure_apps.manifest(sources)[1],
                         "90d10882b16a17c865498c37ddd0fc5b7467634847f7393efab0693ea35cda73")
        changed = list(sources)
        changed[idx] = edited
        self.assertEqual([i for i, (a, b) in enumerate(zip(sources, changed)) if a != b], [idx])
        self.assertEqual([i for i, (a, b) in enumerate(zip(sources[idx].splitlines(), edited.splitlines()), 1)
                          if a != b], [line])
        self.assertIn(b"times 4.", edited.splitlines()[line - 1])

    def test_reporting_and_cache_contract(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake = root / "plain"
            fake.write_text("""#!/usr/bin/env python3
import os, sys
from pathlib import Path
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
    print("plain 0.3.0 (edition 2026)")
    sys.exit(0)
assert "PLAIN_OBJECT_CACHE" not in os.environ
cache = Path(os.environ["TMPDIR"]) / "common"
if sys.argv[1] == "check":
    assert cache.parent.name == "checking"
    assert not Path("app").exists()
    cache.touch()
else:
    assert sys.argv[2:] == ["main.eng", "--profile", "debug", "-o", "app"]
    assert cache.parent.name == "building"
    prior = Path("original")
    current = Path("main.eng").read_text()
    if prior.exists():
        assert Path("app").exists()
        assert "times 4." in current and prior.read_text() != current
    else:
        assert "times 4." not in current and not Path("app").exists()
        prior.write_text(current)
        Path("app").touch()
    cache.touch()
""", encoding="utf-8")
            fake.chmod(0o700)
            result = root / "report.json"
            with patch.dict(os.environ, {"BENCH_CONTROL": "keep", "PLAIN_EXPERIMENTAL_TIMER": "1",
                                         "PLAIN_EXPERIMENTAL_HTTP_GET": "1",
                                         "PLAIN_EXPERIMENTAL_HTTP": "1",
                                         "PLAIN_EXPERIMENTAL_SCALAR_STEPS": "1",
                                         "PLAIN_EXPERIMENTAL_NESTED_CANCEL": "propagate",
                                         "PLAIN_EXPERIMENTAL_ATOMIC_KEPT": "1",
                                         "PLAIN_EXPERIMENTAL_CHANNELS": "1",
                                         "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS": "100",
                                         "PLAIN_EXPERIMENTAL_PARALLEL_DEBUG": "1",
                                         "PLAIN_BENCH_MAIN_LTO_LINES": "1", "PLAIN_OBJECT_CACHE": str(root),
                                         "ImageOS": "ubuntu24", "ImageVersion": "/private/unknown"}):
                self.assertEqual(measure_apps.benchmark(fake, 3, 2, 2026, 5, 20, "debug", result), 0)
            plaintext = result.read_text()
            self.assertNotIn(temp, plaintext)
            report = json.loads(plaintext)
            self.assertTrue(report["complete"])
            self.assertFalse(report["application_cache"])
            self.assertEqual(report["workload"], "independent-app-entries")
            self.assertEqual(report["compiler"]["plain"], "0.3.0")
            self.assertEqual(report["compiler"]["plain_default_edition"], 2026)
            self.assertEqual(report["profile"], "debug")
            harness = Path(measure_apps.__file__)
            self.assertEqual(report["measurement_sha256"], sha256(harness.with_name("measure.py").read_bytes()).hexdigest())
            self.assertEqual(report["generator"], {
                "part_sha256": sha256(harness.with_name("make_big.py").read_bytes()).hexdigest(),
                "partition_sha256": sha256(harness.read_bytes()).hexdigest(),
            })
            self.assertEqual(report["machine"]["hosted_image_os"], "ubuntu24")
            self.assertNotIn("hosted_image_version", report["machine"])
            self.assertEqual(tuple(row["name"] for row in report["scenarios"]), measure_apps.SCENARIOS)
            self.assertEqual([len(row["entries"]) for row in report["scenarios"]], [3, 3, 1])
            for row in report["scenarios"]:
                self.assertEqual(row["planned_lines"], sum(e["lines"] for e in row["entries"]))
                self.assertEqual(row["planned_bytes"], sum(e["bytes"] for e in row["entries"]))
                self.assertEqual(row["peak_rss_kib"], max(entry["peak_rss_kib"] for entry in row["entries"]))
            edited = report["scenarios"][-1]["entries"][0]
            self.assertEqual(edited["entry"], report["edit"]["entry"])
            self.assertEqual(edited["sha256"], report["edit"]["sha256"])

    def test_failed_clean_build_preserves_cli_artifact(self):
        # Tiny local fixture with the weekly artifact basename; the hosted
        # configuration and the 204k native run are not part of this test.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake = root / "plain"
            fake.write_text("""#!/bin/sh
if [ "$1" = --version ]; then
    echo 'plain 0.3.0 (edition 2026)'
elif [ "$1" = build ] && [ "${PWD##*/}" = entry-0001 ]; then
    exit 17
fi
""", encoding="utf-8")
            fake.chmod(0o700)
            output = root / "compile-apps-200k.json"
            env = dict(os.environ, ImageOS="ubuntu24", ImageVersion="fixture.1")
            run = subprocess.run([
                sys.executable, measure_apps.__file__, "--plain", str(fake),
                "--profile", "debug", "--apps", "2", "--parts-per-app", "2",
                "--seed", "2026", "--invocation-timeout", "5", "--overall-timeout", "10",
                "--output", output.name,
            ], cwd=root, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 1, run.stderr)
            payload = output.read_text(encoding="utf-8")
            self.assertNotIn(temp, payload)
            report = json.loads(payload)
            self.assertFalse(report["complete"])
            self.assertEqual(report["stopped"], "compiler_failure")
            self.assertEqual(report["original_manifest_sha256"],
                             "eb314b42f195e86e57989cd30d6e0f53af1cf55320ea420dfbfb20c9008b39e3")
            self.assertEqual(report["edited_manifest_sha256"],
                             "ba777cb6e93cadabbd246b9ad46b36f971aa7118701db65001e83f57410c711d")
            self.assertEqual(report["machine"]["cpu_count"], len(os.sched_getaffinity(0)))
            self.assertEqual(report["machine"]["hosted_image_os"], "ubuntu24")
            self.assertEqual(report["machine"]["hosted_image_version"], "fixture.1")
            self.assertGreaterEqual(report["wall_seconds"], 0)
            check, clean = report["scenarios"]
            self.assertEqual((check["name"], clean["name"]), ("check_all", "clean_build_all"))
            self.assertTrue(check["complete"])
            self.assertFalse(clean["complete"])
            self.assertEqual([row["exit_code"] for row in check["entries"]], [0, 0])
            self.assertEqual([row["exit_code"] for row in clean["entries"]], [0, 17])
            self.assertFalse(any(row["timed_out"] for row in clean["entries"]))
            for stage in (check, clean):
                self.assertEqual(stage["planned_lines"], 138)
                self.assertEqual(stage["planned_bytes"], 6398)
                self.assertGreater(stage["seconds"], 0)
                self.assertGreater(stage["peak_rss_kib"], 0)
                self.assertEqual(stage["peak_rss_kib"], max(row["peak_rss_kib"] for row in stage["entries"]))
                self.assertEqual([row["sha256"] for row in stage["entries"]],
                                 [row["sha256"] for row in report["entries"]])

    def test_failed_checkpoint_replacement_preserves_previous_metrics(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "report.json"
            replace = os.replace
            published = []
            rejected = []

            def replace_report(staged, destination):
                if Path(destination) != output:
                    return replace(staged, destination)
                if len(published) == 2:  # initial report and first completed entry
                    rejected.append(json.loads(Path(staged).read_bytes()))
                    raise PermissionError("report replacement denied")
                replace(staged, destination)
                published.append(output.read_bytes())

            rows = [
                {"seconds": 0.25, "peak_rss_kib": 4096, "exit_code": 0, "timed_out": False},
                {"seconds": 0.5, "peak_rss_kib": 8192, "exit_code": 0, "timed_out": False},
            ]
            with patch.object(measure_apps, "measure", side_effect=rows), \
                    patch.object(measure_apps.os, "replace", side_effect=replace_report):
                with self.assertRaisesRegex(PermissionError, "report replacement denied"):
                    measure_apps.benchmark(Path(sys.executable), 2, 1, 2026, 5, 20, "debug", output)
            self.assertEqual(len(rejected), 1)
            self.assertEqual(output.read_bytes(), published[-1])
            self.assertEqual(list(root.iterdir()), [output])
            saved = json.loads(published[-1])
            self.assertFalse(saved["complete"])
            prior = saved["scenarios"][0]
            staged = rejected[0]["scenarios"][0]
            self.assertEqual((prior["name"], prior["planned_entries"]), ("check_all", 2))
            self.assertEqual(prior["peak_rss_kib"], 4096)
            self.assertEqual(staged["peak_rss_kib"], 8192)
            self.assertEqual([row["seconds"] for row in prior["entries"]], [0.25])
            self.assertEqual([row["seconds"] for row in staged["entries"]], [0.25, 0.5])
            self.assertEqual([row["entry"] for row in prior["entries"]], [0])
            self.assertEqual([row["entry"] for row in staged["entries"]], [0, 1])

    def test_timeout_preserves_partial_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake = root / "plain"
            fake.write_text('#!/bin/sh\n[ "$1" = "--version" ] && exit 0\nsleep 5\n')
            fake.chmod(0o700)
            result = root / "report.json"
            self.assertEqual(measure_apps.benchmark(fake, 2, 1, 2026, .1, 2, "debug", result), 1)
            report = json.loads(result.read_bytes())
            self.assertFalse(report["complete"])
            self.assertEqual(report["stopped"], "invocation_timeout")
            self.assertEqual(len(report["scenarios"]), 1)
            self.assertEqual(len(report["scenarios"][0]["entries"]), 1)
            self.assertTrue(report["scenarios"][0]["entries"][0]["timed_out"])

    def test_overall_deadline_limits_first_invocation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake = root / "plain"
            fake.write_text('#!/bin/sh\n[ "$1" = "--version" ] && exit 0\nsleep 5\n')
            fake.chmod(0o700)
            result = root / "report.json"
            self.assertEqual(measure_apps.benchmark(fake, 2, 1, 2026, .6, .6, "debug", result), 1)
            report = json.loads(result.read_bytes())
            self.assertFalse(report["complete"])
            self.assertEqual(report["stopped"], "overall_deadline")
            self.assertLess(report["wall_seconds"], 2)
