"""Runtime failures and recursive cap in actual native physical profiles."""
from pathlib import Path
import re
import sys
import tempfile
from paired_helpers import run

root = Path(__file__).resolve().parents[2]
tools = ([sys.executable, str(root / "engc.py")], [str(Path(sys.argv[1]).resolve())])
compute = (root / "bench/cpu-profile.eng").read_text().partition("say the checksum")[0]

with tempfile.TemporaryDirectory() as d:
    path = Path(d)/"deep.eng"
    path.write_text(compute + """to find the recursive checksum of a depth
  if depth is less than 1
    give back the checksum of 50000.
  that's all.
  give back 1 plus the recursive checksum of (depth minus 1).
that's all.
say the recursive checksum of 32.
""")
    err = Path(d)/"error.eng"
    err.write_text('say "before".\nfail with "expected physical failure".\n')
    normalized = []
    for tool in tools:
        deep = run(tool,"profile","--physical",path)
        assert deep.stdout.strip().isdigit()
        stacks = re.findall(r"^stack partial (.*)$", deep.stderr, re.M)
        hot = next(s.split() for s in stacks if "plain.checksum_" in s)
        assert len(hot) <= 16 and len(hot) > 8 and "main" not in hot
        recurse = [x for x in hot if x.startswith("plain.recursive_checksum_")]
        assert len(recurse) > 8 and len(set(recurse)) == 1
        leaf = hot[0]
        self_ns, inclusive = map(int, re.search(rf"^function {re.escape(leaf)} self=(\d+) inclusive=(\d+)$",deep.stderr,re.M).groups())
        assert self_ns == inclusive and self_ns > 0
        inc = int(re.search(rf"^function {re.escape(recurse[0])} self=\d+ inclusive=(\d+)$",deep.stderr,re.M)[1])
        total = int(re.search(r"physical CPU estimate: (\d+) ns", deep.stderr)[1])
        assert self_ns <= inc <= total # recursive identities charge at most once per stack
        normal_error = run(tool,"profile",err,ok=False)
        physical_error = run(tool,"profile","--physical",err,ok=False)
        assert normal_error.stdout == physical_error.stdout == "before\n"
        assert normal_error.returncode == physical_error.returncode
        assert "expected physical failure" in physical_error.stderr
        assert "physical CPU estimate:" in physical_error.stderr
        normalized.append((deep.stdout, hot))
    assert normalized[0] == normalized[1]
print("bounded recursive stack, inclusive de-duplication and runtime failure passthrough passed")
