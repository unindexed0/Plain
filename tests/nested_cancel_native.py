"""Explicit native acceptance: python tests/nested_cancel_native.py /path/to/plain."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
fixtures = root / "tests"
scalar = "PLAIN_EXPERIMENTAL_SCALAR_STEPS"
timer = "PLAIN_EXPERIMENTAL_TIMER"
nested = "PLAIN_EXPERIMENTAL_NESTED_CANCEL"


def check(compiler, work):
    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="0")
    for flag in (scalar, timer, nested, "PLAIN_LIST_PROFILE_LINE", "PLAIN_OBJECT_CACHE"):
        env.pop(flag, None)

    def call(command, fixture, settings, *extra, succeeds=True):
        result = subprocess.run([*compiler, "--edition", "2026", command, str(fixtures / fixture), *extra],
                                cwd=work, env=env | settings, capture_output=True, timeout=120)
        if (result.returncode == 0) != succeeds:
            raise AssertionError((compiler, command, fixture, result.returncode, result.stdout, result.stderr))
        return result

    def run(fixture, settings, expected):
        exe = work / "test-binary"
        call("build", fixture, settings, "-o", str(exe))
        result = subprocess.run([exe], cwd=work, env=env, capture_output=True, timeout=5, check=True)
        assert result.stdout == expected and not result.stderr, (compiler, fixture, result)
        exe.unlink()

    legacy = call("ir", "nested.eng", {}).stdout
    assert legacy == call("ir", "nested.eng", {nested: "0"}).stdout
    assert b"pl_nested_timer_" not in legacy
    scalar_legacy = call("ir", "nested.eng", {scalar: "1", timer: "1", nested: "0"}).stdout
    assert b"call i64 @pl_scalar_timer_tail(" in scalar_legacy and b"pl_nested_timer_" not in scalar_legacy
    run("queued_cancel_preview.eng", {}, b"cancelled\ncancelled\n")
    run("stock_timer_cancel_preview.eng", {timer: "1"}, b"77\ncancelled\ncancelled\n88\ncancelled\n")
    for policy, fixture, expected in [
        ("parent-only", "nested.eng", b"13\ncancelled\ncancelled\n14\ncancelled\n"),
        ("propagate", "full_capacity.eng", (fixtures / "full_capacity.expected").read_bytes()),
    ]:
        flags = {scalar: "1", timer: "1", nested: policy}
        ir = call("ir", fixture, flags).stdout
        assert ir.count(b"call ptr @pl_nested_timer_" + policy.replace("-", "_").encode() + b"(") == 1
        assert ir.count(b"call i64 @pl_scalar_timer_tail(") == 1
        run(fixture, flags, expected)
    rejected = work / "rejected-binary"
    err = call("build", "rolled_back.eng", {scalar: "1", timer: "1", nested: "propagate"},
               "-o", str(rejected), succeeds=False)
    assert not rejected.exists() and b"Cancellation effects could not be proven" in err.stderr
    err = call("ir", "nested.eng", {nested: "propagate"}, succeeds=False)
    assert not err.stdout and b"needs both scalar steps and timer previews" in err.stderr


if __name__ == "__main__":
    rust = Path(sys.argv[1]).resolve(strict=True)
    for language, cli in (("Python", [sys.executable, str(root / "engc.py")]), ("Rust", [str(rust)])):
        with tempfile.TemporaryDirectory(prefix="nested-cancel-native-") as tmp:
            check(cli, Path(tmp))
        print(language + ": default IR, queued/stock timer, scoped policies and negative cases passed")
