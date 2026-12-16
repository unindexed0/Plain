"""Private checked synchronous partition build path. No CLI selector."""
from pathlib import Path
from collections import defaultdict
import platform
import shutil
import subprocess
import sys

from .core import FuncDef
from .object_cache import digest, object_bytes, private_root, publish, read_entry


def render(code, record):
    lines = ['source_filename = "plain-owned-unit"']
    for name, (ret, args) in record.imports:
        lines.append(f'declare hidden {ret} @{name}({", ".join(args)})')
    for name, (owner, signature) in record.runtime_symbols:
        if owner == "diagnostic-tls":
            lines.append(f"@{name} = external thread_local global {signature}")
        elif owner == "runtime-function":
            ret, args = signature
            lines.append(f'declare {ret} @{name}({", ".join(args)})')
        else:
            raise ValueError("unknown runtime owner")
    for symbol, value in record.module_private_strings:
        data = value.encode("utf-8") + b"\0"
        encoded = "".join(f"\\{b:02X}" for b in data)
        lines.append(f'{symbol} = private constant [{len(data)} x i8] c"{encoded}"')
    return "\n".join([*lines, *record.module_private_constants, code, ""])


def partitions(Gen, prog, funcs, types, file):
    defs = [s.sig for s in prog if type(s) is FuncDef]
    targets = {sig.name: sig for sig in defs}
    if len(targets) != len(defs) or len(defs) > 15:
        return None
    gen = Gen(prog, funcs, types, file)
    names, ordered = {}, []
    per_origin = defaultdict(int)
    for sig in defs:
        original = sig.origin or sig
        identity = (original.file, original.line, tuple(original.pattern))
        number = per_origin[identity]
        per_origin[identity] += 1
        slot = (identity, number)
        names[sig.name] = "plain.part." + digest([repr(slot), repr(gen._function_abi(sig))])
        ordered.append((slot, sig))
    gen._partition_names = names
    entry = gen.entry_with_ownership()
    if entry is None:
        return None
    units = [entry]
    for _, sig in sorted(ordered):
        gen = Gen(prog, funcs, types, file)
        gen._partition_names = names
        code, record = gen._function_with_ownership(sig, targets, linkage="hidden")
        if record is None or gen.extra or gen.cdecls or gen.links:
            return None
        units.append((code, record))
    exports = {r.symbol: r.abi for _, r in units}
    if len(exports) != len(units) or any(exports.get(n) != abi for _, r in units for n, abi in r.imports):
        return None
    return [(render(code, r), r) for code, r in units]


def application_inputs(Gen, prog, funcs, types, file, ll, flags, link_flags, runtime_objects):
    try:
        root = private_root()
        clang = shutil.which("clang")
        if root is None or not clang:
            return None
        units = partitions(Gen, prog, funcs, types, file)
        if units is None:
            return None
        cc = Path(clang).resolve(strict=True)
        version = subprocess.check_output([cc, "--version"], timeout=5)
        common = ["plain-py-partitions-v1", sys.version, sys.platform, platform.machine(),
                  cc, cc.read_bytes(), version, repr((flags, link_flags)),
                  *(Path(p).read_bytes() for p in runtime_objects)]
        stage = Path(ll).parent
        inputs = []
        reused = 0
        for i, (ir, record) in enumerate(units):
            # Fixed slots bound the number of retained objects; keys attest their contents.
            # Module path can change when only basename is exposed in emitted diagnostics.
            abi = (record.symbol, record.abi, record.imports, record.runtime_symbols)
            key = digest([*common, repr(abi), ir.encode()])
            cache = root / f"py-part-{i}.objcache"
            dst = stage / f"partition-{i}.o"
            data = read_entry(cache, key)
            if data is None:
                src = dst.with_suffix(".ll")
                src.write_text(ir, encoding="utf-8")
                subprocess.run([cc, *flags, "-Wno-override-module", "-c", src, "-o", dst], check=True)
                obj = dst.read_bytes()
                if not object_bytes(obj):
                    return None
                try:
                    publish(cache, key, obj)
                except OSError:
                    pass
            else:
                dst.write_bytes(data)
                reused += 1
            inputs.append(str(dst))
        print(f"incremental objects: built {len(inputs) - reused}, reused {reused}", file=sys.stderr)
        return inputs
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None
