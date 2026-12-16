"""Explicit native smoke for both compilers: pass the candidate Rust binary."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
fixture = root / "tests/task_deadline_two_waits.eng"
timer = "PLAIN_EXPERIMENTAL_TIMER"
deadline = "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS"
channel = "PLAIN_EXPERIMENTAL_CHANNELS"


def check(frontend):
    env = dict(os.environ, PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="0", PLAIN_NO_UPDATE_CHECK="1")
    for name in (timer, deadline, channel, "PLAIN_EXPERIMENTAL_HTTP", "PLAIN_EXPERIMENTAL_SCALAR_STEPS",
                 "PLAIN_EXPERIMENTAL_NESTED_CANCEL", "PLAIN_OBJECT_CACHE", "PLAIN_LIST_PROFILE_LINE"):
        env.pop(name, None)
    with tempfile.TemporaryDirectory(prefix="deadline-native-") as tmp:
        work = Path(tmp)

        def cli(command, settings, *extra, succeeds=True):
            result = subprocess.run([*frontend, "--edition", "2026", command, str(fixture), *extra],
                                    cwd=work, env=env | settings, capture_output=True, timeout=120)
            if (result.returncode == 0) != succeeds:
                raise AssertionError((frontend, command, result))
            return result

        default = cli("ir", {}).stdout
        assert b"call ptr @pl_job_start(" in default and b"pl_job_start_budget" not in default
        for ms, expected in [
            ("100", fixture.with_suffix(".expected").read_bytes()),
            ("5000", b"42\n42\n"),
        ]:
            options = {timer: "1", deadline: ms}
            ir = cli("ir", options).stdout
            assert ir.count(b"call ptr @pl_job_start_budget(") == 1
            assert b"i64 60, i64 60, i64 " + ms.encode() in ir
            binary = work / ("task-" + ms)
            cli("build", options, "-o", str(binary))
            out = subprocess.run([binary], cwd=work, env=env, capture_output=True, timeout=6, check=True)
            assert out.stdout == expected and not out.stderr, (frontend, ms, out)
        for opts, expected in [
            ({deadline: "100"}, b"requires a native Linux timer build"),
            ({timer: "1", deadline: "60001"}, b"whole number from 1 to 60000"),
            ({timer: "1", deadline: "100", channel: "1"}, b"cannot be combined"),
            ({timer: "1", deadline: "100", "PLAIN_EXPERIMENTAL_HTTP": "1"}, b"Task deadline and HTTP previews cannot be combined."),
        ]:
            error = cli("ir", opts, succeeds=False)
            assert expected in error.stderr and not error.stdout, (frontend, opts, error)
            if "PLAIN_EXPERIMENTAL_HTTP" in opts:
                rejected = work / "rejected-http-deadline"
                build_error = cli("build", opts, "-o", str(rejected), succeeds=False)
                assert expected in build_error.stderr and not rejected.exists(), (frontend, build_error)


if __name__ == "__main__":
    rust = str(Path(sys.argv[1]).resolve(strict=True))
    for label, frontend in (("Python", [sys.executable, str(root / "engc.py")]), ("Rust", [rust])):
        check(frontend)
        print(label + ": default, actual timeout/success builds, and invalid option guards passed")
