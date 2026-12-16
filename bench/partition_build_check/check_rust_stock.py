"""Stock Rust/Python positive and diagnostic parity, never tests a Rust cache."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
PYTHON = [sys.executable, str(HERE.parents[1] / "engc.py")]
RUST = [str(Path(sys.argv[1]).resolve(strict=True))]


def run(*args):
    p = subprocess.run(args, capture_output=True, timeout=60, env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
    return p.returncode, p.stdout, p.stderr


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    src = root / "caller.eng"
    leaf = root / "leaf.eng"
    extra = root / "extra.eng"
    src.write_text('use "leaf.eng" only score as points.\n'
                   'use "extra.eng" only bonus as awards.\n'
                   'to find total of a value, give back points of the value.\n'
                   'to find extra of a value, give back awards of the value.\n'
                   'say total of 12.\nsay extra of 12.\n')
    extra.write_text('use export bonus.\nto find bonus of a value, give back the value divided by 2.\n')
    prefix = 'use export score.\n\nto find score of a value, give back '
    for body, outcome in (
        ("the value divided by 3", (0, b"4\n6\n", b"")),
        ("the value divided by 4", (0, b"3\n6\n", b"")),
        ('"changed"', (0, b"changed\n6\n", b"")),
        ("the value divided by 0", (1, b"", b"leaf.eng, line 3:\nDivision by zero.\n")),
    ):
        leaf.write_text(prefix + body + ".\n")
        for command in ("check", "core", "ir"):
            a, b = run(*PYTHON, command, str(src)), run(*RUST, command, str(src))
            assert a == b and not a[0], (command, a[2], b[2])
        for i, compiler in enumerate((PYTHON, RUST)):
            exe = root / f"output-{i}"
            native = run(*compiler, "build", str(src), "-o", str(exe))
            assert native[0] == 0, native
            assert run(str(exe)) == outcome
    assert run(*PYTHON, "check", str(src)) == run(*RUST, "check", str(src))
    src.write_text(src.read_text().replace("total of 12", 'total of "bad"'))
    cold_py, cold_rust = (run(*compiler, "check", str(src)) for compiler in (PYTHON, RUST))
    assert cold_py == cold_rust and cold_py[0] and b"leaf.eng, line 3:" in cold_py[2], (cold_py, cold_rust)
print("stock Rust/Python: compared check, Core and LLVM IR; native outputs/diagnostics matched")
