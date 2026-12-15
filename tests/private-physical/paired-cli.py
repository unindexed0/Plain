"""Use matching Python and Rust console frontends in a Linux native toolchain."""
from pathlib import Path
import json
import re
import sys
import tempfile
from paired_helpers import run

root = Path(__file__).resolve().parents[2]
fixture = root / "bench/cpu-profile.eng"
tools = ([sys.executable, str(root / "engc.py")], [str(Path(sys.argv[1]).resolve())])




with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    argv = d / "argv.eng"
    argv.write_text("say (the arguments as json).\n")
    args = ("two words", "", "--physical", "--target", "wasm", "--edition", "2027")
    wait = d / "wait.eng"
    wait.write_text("wait 300 milliseconds.\n")
    explicit = []
    for i, tool in enumerate(tools):
        for flags in ((), ("--physical",)):
            r = run(tool, "profile", *flags, argv, *args)
            assert json.loads(r.stdout) == list(args), r.stdout
        assert run(tool,"profile","--physical",ok=False).stderr.strip() == "Write: profile --physical FILE [ARG ...]."
        incompatible = run(tool,"profile","--physical",fixture,ok=False,env={"PLAIN_LIST_PROFILE_LINE":"4"})
        assert "Use only one profiler at a time." in incompatible.stderr
        reject = run(tool,"build",fixture,"--profile","debug","--target","wasm",ok=False)
        assert "Profiles need a native build" in reject.stderr
        for flags in ((), ("--profile","debug")):
            exe = d / f"p{i}"
            run(tool,"build",fixture,"-o",exe,*flags)
            native = run([str(exe)])
            assert native.stdout == "207808717\n" and not native.stderr
        old = run(tool,"profile",fixture)
        assert old.stdout == "207808717\n" and old.stderr.startswith("CPU profile (partial; cooperative main-thread estimates)")
        physical = run(tool,"profile","--physical",fixture)
        assert physical.stdout == old.stdout
        assert physical.stderr.startswith("physical CPU estimate:")
        assert re.search(r"(?m)^hottest sampled source: .*cpu-profile\.eng:4 \(\d+ ns\) find the checksum", physical.stderr), physical.stderr
        origin = d / "höt\u2028loop.eng"
        origin.write_text(fixture.read_text().partition("say the checksum")[0], encoding="utf-8")
        imported = d / "imported.eng"
        imported.write_text(f'use "{origin.name}".\nsay the checksum of 5000000.\n', encoding="utf-8")
        result = run(tool,"profile","--physical",imported)
        assert result.stdout == old.stdout
        assert re.search(r"(?m)^hottest sampled source: .*höt\?loop\.eng:4 \(\d+ ns\) find the checksum",
                         result.stderr), result.stderr
        explicit.append(sorted(x for x in physical.stderr.splitlines() if x.startswith("stack ")))
        idle = run(tool,"profile","--physical",wait)
        assert not idle.stdout
        assert int(re.search(r"physical CPU estimate: (\d+) ns",idle.stderr)[1]) < 30_000_000
        print(f"frontend {i}: {physical.stderr.splitlines()[0]}; {idle.stderr.splitlines()[0]}")
    assert explicit[0] == explicit[1], explicit
print("paired CLI gates, forwarding, ordinary + debug, old profiles and physical stack parity passed")
