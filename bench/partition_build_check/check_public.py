"""Cross-process checks for the opt-in frontends; requires stock Clang and LLD."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
COMPILERS = ([sys.executable, str(ROOT / "engc.py")], [str(Path(sys.argv[1]).resolve(strict=True))])


def run(compiler, *args, env=None):
    p = subprocess.run([*compiler, *map(str, args)], env=env, capture_output=True, timeout=60)
    return p.returncode, p.stdout, p.stderr


stock_env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
for key in ("PLAIN_OBJECT_CACHE", "PLAIN_EXPERIMENTAL_HTTP", "PLAIN_EXPERIMENTAL_CHANNELS",
            "PLAIN_EXPERIMENTAL_NESTED_CANCEL", "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS",
            "PLAIN_EXPERIMENTAL_PARALLEL_DEBUG", "PLAIN_EXPERIMENTAL_SCALAR_STEPS",
            "PLAIN_EXPERIMENTAL_TIMER", "PLAIN_LIST_PROFILE_LINE"):
    stock_env.pop(key, None)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    main, leaf, other = [root / n for n in ("app.eng", "leaf.eng", "other.eng")]
    source = ('use "leaf.eng" only score as points.\nuse "other.eng" only bonus as awards.\n'
              'to find total, give back points.\nto find extra, give back awards.\n'
              'say total.\nsay extra.\n')
    other.write_text("use export bonus.\nto find bonus, give back 6.\n")
    for prefix, compiler in zip(("py", "rs"), COMPILERS):
        main.write_text(source)
        cache = root / prefix
        cache.mkdir(mode=0o700)
        env = dict(stock_env, PLAIN_OBJECT_CACHE=str(cache))
        binary = None
        cases = (
            ("4", b"4\n6\n", (4, 0), 5),
            ("4", b"4\n6\n", (0, 4), 0),
            ("3", b"3\n6\n", (1, 3), 1),
            ('"changed"', b"changed\n6\n", (2, 2), 3),
        )
        for i, (value, output, counts, objects) in enumerate(cases):
            leaf.write_text(f"use export score.\n\nto find score, give back {value}.\n")
            before = [p.read_bytes() for p in (main, leaf, other)]
            out = root / f"{prefix}-{i}"
            code, stdout, stderr = run(compiler, "build", main, "--incremental", "-o", out, env=env)
            assert not code, (compiler, stdout, stderr)
            assert f"incremental check: checked {counts[0]}, reused {counts[1]}\n".encode() in stderr, stderr
            body = int(re.search(rb"incremental objects: built (\d+)", stderr)[1])
            assert body == objects, stderr
            assert run([str(out)]) == (0, output, b"")
            if i == 0:
                binary = out.read_bytes()
            elif i == 1:
                assert out.read_bytes() == binary
            assert [p.read_bytes() for p in (main, leaf, other)] == before
            cold = run(compiler, "check", main, env=stock_env)
            assert not cold[0] and b"incremental" not in cold[2]
            checked = run(compiler, "check", main, "--incremental", env=env)
            assert checked[:2] == cold[:2] and b"checked 0, reused 4" in checked[2]
        for preview, selected in (
            ("PLAIN_EXPERIMENTAL_SCALAR_STEPS", "1"),
            ("PLAIN_EXPERIMENTAL_NESTED_CANCEL", "parent-only"),
            ("PLAIN_EXPERIMENTAL_CHANNELS", "1"),
        ):
            rejected = run(compiler, "check", main, "--incremental", env=dict(env, **{preview: selected}))
            assert rejected == (2, b"", b"--incremental cannot be combined with scalar, nested-cancel or channel preview modes.\n")
        http_conflict = run(compiler, "build", main, "--incremental",
                            env=dict(env, PLAIN_EXPERIMENTAL_HTTP="1"))
        assert http_conflict == (2, b"", b"--incremental cannot be combined with the HTTP preview.\n")
        debug_conflict = run(compiler, "check", main, "--incremental",
                             env=dict(env, PLAIN_EXPERIMENTAL_PARALLEL_DEBUG="1"))
        assert debug_conflict == (2, b"", b"--incremental cannot be combined with the parallel-debug preview.\n")
        for value in ("25", "", "0"):
            rejected = run(compiler, "build", main, "--incremental",
                           env=dict(env, PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS=value))
            assert rejected == (2, b"", b"--incremental cannot be combined with the task-deadline preview.\n")
        # Cache corruption must not admit typed results.
        solved = cache / f"{prefix}-checked-modules.json"
        solved.write_bytes(b"truncated")
        cold_again = run(compiler, "check", main, "--incremental", env=env)
        assert cold_again[0] == 0 and b"checked 4, reused 0" in cold_again[2], cold_again
        # Context-sensitive operations are unsupported; diagnostics must be stock.
        main.write_text(source.replace("say total.", "say total divided by 2."))
        assert run(compiler, "check", main, env=stock_env) == run(compiler, "check", main, "--incremental", env=env)
        # Unsupported but legal mutable code must still build and run conventionally.
        main.write_text("set number to 3.\nsay number.\n")
        out = root / f"{prefix}-fallback"
        code, _, err = run(compiler, "build", main, "--incremental", "-o", out, env=env)
        assert not code and b"stock fallback" in err and run([str(out)]) == (0, b"3\n", b""), err
        # Untoggled ordinary debugger path still starts and runs normally.
        dbg = subprocess.run([*compiler, "debug", str(main)], env=stock_env,
                             input=b"continue\n", capture_output=True, timeout=30)
        assert dbg.returncode == 0 and dbg.stdout == b"3\n" and b"task " not in dbg.stderr, dbg
print("both CLIs: durable 4/0/1/2 checks, 5/0/1/3 objects, exact warm binaries, stock negatives")
