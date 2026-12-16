"""Refresh/check the C native runtime's embedded interpreter worker."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from plainc.pyworker import WORKER  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--check", action="store_true")
args = p.parse_args()
file = ROOT / "runtime" / "python.c"
text = file.read_text()
start = text.index("/* BEGIN GENERATED PYTHON WORKER */")
end = text.index("/* END GENERATED PYTHON WORKER */", start)
part = "/* BEGIN GENERATED PYTHON WORKER */\nstatic const char worker_code[] =\n"
part += "\n".join("    "+json.dumps(line) for line in WORKER.splitlines(keepends=True)) + ";\n"
new = text[:start] + part + text[end:]
if args.check:
    if new != text:
        sys.exit("Runtime Python worker is out of sync")
else:
    file.write_text(new)
