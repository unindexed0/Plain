"""Local wiring test for the manual benchmark. Run only on a trusted checkout."""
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
            "bounded-debug": (1000, "debug", 90)}


class WorkflowSmoke(unittest.TestCase):
    def test_dispatch(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/compile-benchmark.yml").read_text())
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        choice = workflow["on"]["workflow_dispatch"]["inputs"]["workload"]
        self.assertEqual(choice["type"], "choice")
        self.assertEqual(choice["default"], "large-default")
        self.assertCountEqual(choice["options"], EXPECTED.keys())
        job = workflow["jobs"]["measure"]
        self.assertEqual(job["timeout-minutes"], 55)
        run, verify, upload = job["steps"][-3:]
        for step in (run, verify):
            self.assertEqual(step["env"]["WORKLOAD"], "${{ inputs.workload }}")
            self.assertNotIn("if", step)
            self.assertFalse(step.get("continue-on-error"))
        self.assertEqual(run["shell"], "bash")
        self.assertTrue(upload["uses"].startswith("actions/upload-artifact@"))
        self.assertEqual(upload["if"], "always()")
        self.assertEqual(upload["with"]["name"], "compile-results-${{ inputs.workload }}")
        self.assertEqual(upload["with"]["path"], "compile-results.json")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        for workload in [*EXPECTED, "unknown"]:
            with self.subTest(workload=workload):
                self.exercise(run["run"], verify["run"], workload)
        self.exercise(run["run"], verify["run"], choice["default"], fail=True)

    def exercise(self, run, verify, workload, fail=False):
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
                                      env={"PATH": os.environ["PATH"], "WORKLOAD": workload})

            result = shell(run)
            path = root / "compile-results.json"
            if workload not in EXPECTED:
                self.assertEqual(result.returncode, 2)
                self.assertFalse(path.exists())
                return
            self.assertEqual(result.returncode, int(fail), result.stderr)
            report = json.loads(path.read_text())
            self.assertEqual((report["parts"], report["profile"], report["timeout_seconds"]),
                             EXPECTED[workload])
            self.assertEqual(report["seed"], 2026)
            if fail:
                self.assertEqual([(r["name"], r["exit_code"]) for r in report["scenarios"]],
                                 [("check", 0), ("clean_build", 25)])
            checked = shell(verify)
            self.assertEqual(checked.returncode, 2 if fail else 0, checked.stderr)


if __name__ == "__main__":
    unittest.main()
