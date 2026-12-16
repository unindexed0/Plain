"""Local wiring test for the weekly and manual benchmark. Run only on a trusted checkout."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = {"large-default": (3000, "default", 600),
            "large-200k-default": (6000, "default", 600),
            "large-200k-debug": (6000, "debug", 600),
            "bounded-debug": (1000, "debug", 90)}


class WorkflowSmoke(unittest.TestCase):
    def test_dispatch(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/compile-benchmark.yml").read_text())
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch", "schedule"})
        self.assertEqual(workflow["on"]["schedule"], [{"cron": "41 6 * * 4"}])
        choice = workflow["on"]["workflow_dispatch"]["inputs"]["workload"]
        self.assertEqual(choice["type"], "choice")
        self.assertEqual(choice["default"], "large-default")
        self.assertCountEqual(choice["options"], EXPECTED.keys())
        job = workflow["jobs"]["measure"]
        self.assertEqual(job["timeout-minutes"], 55)
        run, verify, upload = job["steps"][-3:]
        self.assertEqual(job["env"]["WORKLOAD"],
                         "${{ github.event_name == 'schedule' && 'large-200k-debug' || inputs.workload }}")
        record, checkout, install, build = job["steps"][:-3]
        for step in (record, checkout, install, build, run, verify):
            self.assertNotIn("WORKLOAD", step.get("env", {}))
            self.assertNotIn("if", step)
            self.assertFalse(step.get("continue-on-error"))
        for step in (install, build, run, verify):
            self.assertEqual(step["shell"], "bash")
        self.assertTrue(upload["uses"].startswith("actions/upload-artifact@"))
        self.assertEqual(upload["if"], "always()")
        self.assertEqual(upload["with"]["name"], "compile-results-${{ env.WORKLOAD }}")
        self.assertEqual(upload["with"]["path"].splitlines(),
                         ["compile-results.json", "${{ runner.temp }}/compile-run.log"])
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        for workload in [*EXPECTED, "unknown"]:
            with self.subTest(workload=workload):
                self.exercise(job, "workflow_dispatch", workload)
        self.exercise(job, "workflow_dispatch", choice["default"], fail=True)
        self.exercise(job, "schedule", "large-200k-debug")
        self.exercise(job, "schedule", "large-200k-debug", fail=True)
        self.exercise(job, "schedule", "large-200k-debug", setup_fail=True)

    def exercise(self, job, event, workload, fail=False, setup_fail=False):
        record, _, install, _, run, verify, _ = job["steps"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "bench/compile"
            scripts.mkdir(parents=True)
            for name in ("make_big.py", "measure.py", "check_report.py"):
                shutil.copy(ROOT / "bench/compile" / name, scripts)
            plain = root / "compiler-rs/target/release/plain"
            plain.parent.mkdir(parents=True)
            plain.write_text('#!/bin/sh\n' + ('if [ "$1" = build ]; then exit 25; fi\n' if fail else '')
                             + 'exit 0\n')
            plain.chmod(0o700)

            def shell(script):
                return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail",
                                       "-c", script], cwd=root, timeout=30, capture_output=True,
                                      env={"PATH": os.environ["PATH"], "WORKLOAD": workload,
                                           "RUNNER_TEMP": tmp, "GITHUB_EVENT_NAME": event,
                                           "GITHUB_SHA": "a" * 40, "GITHUB_REF": "refs/heads/main"})

            self.assertEqual(shell(record["run"]).returncode, 0)
            log = root / "compile-run.log"
            self.assertEqual(log.read_text().splitlines(),
                             ["event=" + event, "workload=" + workload, "commit=" + "a" * 40,
                              "ref=refs/heads/main"])
            if setup_fail:
                # Never execute package setup. Restrict PATH to a stub and tee.
                (root / "tee").symlink_to(shutil.which("tee"))
                setup = shell('PATH="$RUNNER_TEMP"; sudo() { echo failed >&2; return 23; }\n'
                              + install["run"])
                self.assertEqual(setup.returncode, 23)
                self.assertTrue(log.read_text().endswith("failed\n"))
                self.assertFalse((root / "compile-results.json").exists())
                self.assertNotIn("artifact_complete=", log.read_text())
                return
            result = shell(run["run"])
            path = root / "compile-results.json"
            if workload not in EXPECTED:
                self.assertEqual(result.returncode, 2)
                self.assertFalse(path.exists())
                self.assertEqual(shell(verify["run"]).returncode, 2)
                self.assertNotIn("artifact_complete=", log.read_text())
                return
            self.assertEqual(result.returncode, int(fail), result.stderr)
            report = json.loads(path.read_text())
            self.assertEqual((report["parts"], report["profile"], report["timeout_seconds"]),
                             EXPECTED[workload])
            self.assertEqual(report["seed"], 2026)
            if fail:
                self.assertEqual([(r["name"], r["exit_code"]) for r in report["scenarios"]],
                                 [("check", 0), ("clean_build", 25)])
            checked = shell(verify["run"])
            self.assertEqual(checked.returncode, 2 if fail else 0, checked.stderr)
            self.assertIn("incomplete scenario set" if fail else "origin not verified", log.read_text())
            lines = log.read_text().splitlines()
            if fail:
                self.assertNotIn("artifact_complete=1", lines)
                return
            compiler_hash = hashlib.sha256(plain.read_bytes()).hexdigest()
            report_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(report["compiler"]["sha256"], compiler_hash)
            self.assertIsNone(report["compiler"]["plain"])  # Stub tests content, not native evidence.
            self.assertEqual(lines[-3:], ["compiler_sha256=" + compiler_hash,
                                          "report_sha256=" + report_hash,
                                          "artifact_complete=1"])
            # check_report accepts a well-formed digest; the footer must compare it to the file.
            path.write_text(json.dumps(dict(report, compiler=dict(report["compiler"], sha256="0" * 64))))
            log.write_text("")
            rejected = shell(verify["run"])
            self.assertEqual(rejected.returncode, 1, rejected.stderr)
            self.assertIn(b"report compiler digest differs", rejected.stderr)
            self.assertNotIn("artifact_complete=", log.read_text())



if __name__ == "__main__":
    unittest.main()
