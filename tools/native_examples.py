"""Build every example with plain, run it in its folder, and compare with what it should print.
Used by CI on macOS (Linux runs the full test suite) and on each release archive: python3 tools/native_examples.py
PLAIN=/path/to/plain picks the plain to test."""

import glob
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, "examples")
PLAIN = os.environ.get("PLAIN") or os.path.join(ROOT, "compiler-rs", "target", "release", "plain")


def main():
    out = tempfile.mkdtemp(prefix="plain-examples-")
    paths = sorted(glob.glob(os.path.join(EX, "*.expected")) + glob.glob(os.path.join(EX, "*", "*.expected")))
    failed = 0
    for expected_path in paths:
        base = expected_path[:-len(".expected")]
        name = os.path.relpath(base, EX)
        folder = os.path.dirname(base)
        exe = os.path.join(out, name.replace(os.sep, "__"))
        p = subprocess.run([PLAIN, "build", base + ".eng", "-o", exe], cwd=folder, capture_output=True, text=True)
        if p.returncode != 0:
            failed += 1
            print(f"CAN'T BUILD {name}:\n{p.stderr}")
            continue
        given = open(base + ".input", encoding="utf-8").read() if os.path.exists(base + ".input") else ""
        with open(expected_path, encoding="utf-8") as f:
            expected = f.read()
        got = subprocess.run([exe], input=given, capture_output=True, text=True, cwd=folder, timeout=120)
        if got.stdout == expected:
            print(f"ok      {name}")
        else:
            failed += 1
            print(f"DIFFERS {name} (exit code {got.returncode})")
            for k, (a, b) in enumerate(zip(expected.split("\n"), got.stdout.split("\n")), 1):
                if a != b:
                    print(f"  line {k}: expected {a!r}\n          got      {b!r}")
                    break
            print("  " + got.stderr.strip()[:500])
    print(f"{len(paths) - failed} of {len(paths)} examples print what they should")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
