"""Invoke actual llvm.build() with the stock Clang/LLD found on PATH."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import engc
from plainc import llvm
from plainc.constraint_replay import Recipes
from plainc.closed_check import ClosedChecks
from plainc.parser import parse_program
from plainc.types import check


def capture(exe):
    p = subprocess.run([str(exe)], capture_output=True, timeout=10)
    return p.returncode, p.stdout, p.stderr


print(subprocess.check_output(["clang", "--version"], text=True).splitlines()[0])
assert llvm.LTO == ["-flto", "-fuse-ld=lld"]
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    cache = root / "cache"
    cache.mkdir(mode=0o700)
    os.environ["PLAIN_OBJECT_CACHE"] = str(cache)

    def monitored_build(p, exe, private, profile=None, inject_failure=False):
        commands = []
        native_run = subprocess.run

        def monitor(cmd, *args, **kwargs):
            cmd = list(map(str, cmd))
            commands.append(cmd)
            if inject_failure and "-c" in cmd and any(a.endswith(".ll") for a in cmd):
                raise subprocess.CalledProcessError(12, cmd)
            return native_run(cmd, *args, **kwargs)

        with patch.object(subprocess, "run", monitor):
            llvm.build(p.prog, p.funcs, p.types, p.file, str(exe), profile=profile, _partition_cache=private)
        for cmd in commands:
            if any("partition-0.o" in arg for arg in cmd) and "-c" not in cmd:
                assert "-flto" in cmd and "-fuse-ld=lld" in cmd
        return commands

    src = root / "caller.eng"
    leaf = root / "leaf.eng"
    src.write_text('use "leaf.eng" only score as points.\n'
                   'to find total of a value, give back points of the value.\nsay total of 12.\n')

    def build(name, private, profile=None, inject_failure=False):
        p = engc.compile_file(str(src))
        exe = root / name
        cmds = monitored_build(p, exe, private, profile, inject_failure)
        count = sum("-c" in c and any(arg.endswith(".ll") for arg in c) for c in cmds)
        split = any("-c" not in c and any("partition-0.o" in arg for arg in c) for c in cmds)
        return exe, count, split

    leaf.write_text('use export score.\n\nto find score of a value, give back the value divided by 3.\n')
    ordinary, n, split = build("ordinary", False)
    assert (n, split) == (0, False)
    cold, n, split = build("cold", True)
    assert (n, split) == (3, True)
    warm, n, split = build("warm", True)
    assert (n, split) == (0, True)
    assert capture(ordinary) == capture(cold) == capture(warm) == (0, b"4\n", b"")
    assert cold.read_bytes() == warm.read_bytes()

    leaf.write_text(leaf.read_text().replace("divided by 3", "divided by 0"))
    changed, n, split = build("changed", True)
    assert (n, split) == (1, True)
    failed, _, _ = build("failed-normal", False)
    assert capture(changed) == capture(failed) == (1, b"", b"leaf.eng, line 3:\nDivision by zero.\n")

    leaf.write_text('use export score.\n\nto find score of a value, give back "new".\n')
    interface, n, split = build("interface", True)
    assert (n, split) == (3, True)
    assert capture(interface) == (0, b"new\n", b"")
    leaf.write_text(leaf.read_text().replace('"new"', '"fresh"'))
    compiled_fallback, n, split = build("compile-fallback", True, inject_failure=True)
    assert (n, split) == (1, False)
    assert capture(compiled_fallback) == (0, b"fresh\n", b"")

    src.write_text('set score to 3.\nsay score.\n')
    fallback, n, split = build("fallback", True)
    assert (n, split) == (0, False)
    fallback_normal, count, linked_split = build("fallback-normal", False)
    assert (count, linked_split) == (0, False)
    assert capture(fallback) == capture(fallback_normal) == (0, b"3\n", b"")
    # One check+build path, two independently imported providers.
    extra = root / "extra.eng"
    leaf.write_text('use export score.\nto find score of a value, give back the value divided by 3.\n')
    extra.write_text('use export bonus.\nto find bonus of a value, give back the value divided by 2.\n')
    src.write_text('use "leaf.eng" only score as points.\n'
                   'use "extra.eng" only bonus as awards.\n'
                   'to find total of a value, give back points of the value.\n'
                   'to find extra of a value, give back awards of the value.\n'
                   'say total of 12.\nsay extra of 12.\n')
    # A dedicated cache makes the initial comparison unambiguously cold.
    fresh_cache = root / "graph-cache"
    fresh_cache.mkdir(mode=0o700)
    os.environ["PLAIN_OBJECT_CACHE"] = str(fresh_cache)

    def fresh_ast():
        return parse_program(src.read_text(), str(src), _record_sources=True)

    recipes = Recipes(fresh_ast()[1])

    def checked_build(name, expected, misses, replayed):
        recipes.replays.clear()
        paths = (src, leaf, extra)
        snapshots = [p.read_bytes() for p in paths]
        prog, funcs = fresh_ast()
        p = engc.Program(prog, funcs, check(prog, funcs, _checker=recipes.checker), str(src))
        assert {key[0] for key, _ in recipes.replays} == {str(path) for path in replayed}
        clean = engc.compile_file(str(src))
        assert engc.emit_llvm(clean) == engc.emit_llvm(p)
        exe = root / name
        commands = monitored_build(p, exe, True)
        actual = sum("-c" in c and any(a.endswith(".ll") for a in c) for c in commands)
        assert actual == misses, commands
        assert capture(exe) == (0, expected, b"")
        assert [p.read_bytes() for p in paths] == snapshots
        return exe

    a = checked_build("graph-initial", b"4\n6\n", 5, [leaf, extra])
    b = checked_build("graph-warm", b"4\n6\n", 0, [leaf, extra])
    assert a.read_bytes() == b.read_bytes()
    leaf.write_bytes(leaf.read_bytes().replace(b"by 3.", b"by 4."))
    checked_build("graph-body", b"3\n6\n", 1, [extra])
    leaf.write_text('use export score.\nto find score of a value, give back "changed".\n')
    checked_build("graph-interface", b"changed\n6\n", 3, [extra])
    # Independently solved closed functions, not just memoized constraint recipes.
    src.write_text('use "leaf.eng" only score as points.\n'
                   'use "extra.eng" only bonus as awards.\n'
                   'to find total, give back points.\nto find extra, give back awards.\n'
                   'say total.\nsay extra.\n')
    extra.write_text('use export bonus.\nto find bonus, give back 6.\n')
    path = root / "closed-cache"
    path.mkdir(mode=0o700)
    os.environ["PLAIN_OBJECT_CACHE"] = str(path)
    closed = ClosedChecks()
    last = None
    for idx, (value, output, checks, objects) in enumerate((
        ("4", b"4\n6\n", 4, 5),
        ("4", b"4\n6\n", 0, 0),
        ("3", b"3\n6\n", 1, 1),
        ('"changed"', b"changed\n6\n", 2, 3),
    )):
        leaf.write_text(f'use export score.\nto find score, give back {value}.\n')
        prog, funcs = fresh_ast()
        p = engc.Program(prog, funcs, closed.check(prog, funcs), str(src))
        assert len(closed.checked) == checks
        assert len(closed.checked) + len(closed.reused) == 4
        assert engc.emit_llvm(p) == engc.emit_llvm(engc.compile_file(str(src)))
        exe = root / f"closed-{idx}"
        commands = monitored_build(p, exe, True)
        assert sum("-c" in c and any(a.endswith(".ll") for a in c) for c in commands) == objects
        assert capture(exe) == (0, output, b"")
        if idx == 0:
            last = exe.read_bytes()
        elif idx == 1:
            assert last == exe.read_bytes()
    print("stock Clang/LLD/LTO: five cold, zero warm, one body, three ABI; both fallbacks passed")
