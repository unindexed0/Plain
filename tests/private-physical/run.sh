set -eu
here=$(cd "$(dirname "$0")" && pwd)
sdk=${SDK:?Set SDK to a working LLVM/Boehm sysroot}
export PATH="$sdk/usr/lib/llvm-19/bin:$PATH"
export LD_LIBRARY_PATH="$sdk/usr/lib/x86_64-linux-gnu"
export CPATH="$sdk/usr/include"
export LIBRARY_PATH="$sdk/usr/lib/x86_64-linux-gnu"
cd "$here/../.."
build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
OUT="$build" python3 - <<'PY'
from engc import compile_source
from plainc.llvm import Gen
from pathlib import Path
import os
source=Path('bench/cpu-profile.eng').read_text().partition('say the checksum')[0]+'''to find the combined checksum of a limit
  set run to a function that turns count into the checksum of count.
  set first to run applied to limit.
  give back first plus the checksum of limit.
that's all.
say the combined checksum of 50000.
wait 50 milliseconds.
'''
Path(os.environ["OUT"],"case.eng").write_text(source)
p=compile_source(source, 'case.eng')
for mode in ('ordinary','profile','physical'):
    gen=Gen(p.prog,p.funcs,p.types,p.file)
    gen.cpu=mode!='ordinary'
    gen.cpu_physical_probe=mode=='physical'
    Path(os.environ['OUT'],mode+'.ll').write_text(gen.module())
PY
if grep -Eq 'pl_(probe|cpu)_' "$build/ordinary.ll"; then exit 1; fi
if grep -q pl_probe_ "$build/profile.ll"; then exit 1; fi
if [[ ${RUST_PROBE:-0} == 1 ]]; then
 PLAIN_PRIVATE_PROBE_TEST_DIR="$build" cargo test --offline --manifest-path compiler-rs/Cargo.toml private_physical_cpu_emit
 if grep -Eq 'pl_(probe|cpu)_' "$build/ordinary-rust.ll" || grep -q pl_probe_ "$build/profile-rust.ll"; then exit 1; fi
 grep -E '^(@pl.probe.name|@pl_probe_|define .*noinline|declare void @pl_probe_wait|  call void @pl_probe_wait)' "$build/physical.ll" | sort > "$build/physical-python.items"
 grep -E '^(@pl.probe.name|@pl_probe_|define .*noinline|declare void @pl_probe_wait|  call void @pl_probe_wait)' "$build/physical-rust.ll" | sort > "$build/physical-rust.items"
 diff -u "$build/physical-python.items" "$build/physical-rust.items"
fi
clang -O2 -c "$here/probe.c" -o "$build/probe.o"
for x in core map list; do clang -O2 -ffunction-sections -fdata-sections -c "runtime/$x.c" -o "$build/$x.o"; done
ll=("$build/physical.ll")
if [[ ${RUST_PROBE:-0} == 1 ]]; then ll+=("$build/physical-rust.ll"); fi
for ir in "${ll[@]}"; do
clang -O3 -fPIE -pie -Wno-override-module -Wl,--gc-sections "$ir" "$build/"*.o -lgc -lm -o "$build/prog"
"$build/prog" > "$build/out" 2>"$build/report"
echo "$ir"; cat "$build/out" "$build/report"
grep -qx 4130022606 "$build/out"
grep '^stack' "$build/report" | sort > "$ir.stacks"
grep -Eq '^stack( partial)? plain.checksum_.* plain.fn\..* plain.combined_checksum_.* main$' "$build/report"
grep -Eq '^stack( partial)? plain.checksum_.* plain.combined_checksum_.* main$' "$build/report"
grep -Eq '^function plain.fn\..* self=0 inclusive=[1-9][0-9]*$' "$build/report"
done
if [[ ${RUST_PROBE:-0} == 1 ]]; then cmp "$build/physical.ll.stacks" "$build/physical-rust.ll.stacks"; fi
clang -O2 "$here/wait-clock.c" -o "$build/wait-clock"
"$build/wait-clock"
 "$build/wait-clock" fail 2>"$build/clock-failure"
grep -qx 'physical probe unavailable' "$build/clock-failure"
