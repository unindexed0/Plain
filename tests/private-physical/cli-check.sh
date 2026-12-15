set -eu
cd "$(dirname "$0")/../.."
sdk=${SDK:?Set SDK to the working LLVM/Boehm sysroot}
export PATH="$sdk/usr/lib/llvm-19/bin:$PATH"
export LD_LIBRARY_PATH="$sdk/usr/lib/x86_64-linux-gnu" CPATH="$sdk/usr/include" LIBRARY_PATH="$sdk/usr/lib/x86_64-linux-gnu"
export PLAIN_NO_UPDATE_CHECK=1
prefix=$(mktemp -d)
trap 'rm -rf "$prefix"' EXIT
printf 'wait 300 milliseconds.\n' >"$prefix/wait.eng"
sed '/^wait /d' bench/cpu-profile.eng >"$prefix/compute.eng"
python3 engc.py build bench/cpu-profile.eng -o "$prefix/ordinary"
"$prefix/ordinary" >"$prefix/ordinary.out" 2>"$prefix/ordinary.err"
test ! -s "$prefix/ordinary.err"
python3 engc.py profile bench/cpu-profile.eng >"$prefix/old.out" 2>"$prefix/old.err"
grep -q '^CPU profile (partial; cooperative main-thread estimates)' "$prefix/old.err"
for mode in compute wait both; do
 src="$prefix/$mode.eng"; if [[ "$mode" == both ]]; then src=bench/cpu-profile.eng; fi
 python3 engc.py profile --physical "$src" >"$prefix/$mode.out" 2>"$prefix/$mode.err"
 echo "$mode"; sed -n '1,2p' "$prefix/$mode.err"
done
cmp "$prefix/ordinary.out" "$prefix/old.out"
cmp "$prefix/both.out" "$prefix/old.out"
cmp "$prefix/compute.out" "$prefix/old.out"
grep -q '^hottest sampled source: .*:4 ' "$prefix/both.err"
grep -q '^hottest sampled source: .*:4 ' "$prefix/compute.err"
test ! -s "$prefix/wait.out"
python3 - "$prefix" <<'PY'
from pathlib import Path
import re
import sys
from plainc.llvm import runtime_objects
p=Path(sys.argv[1])
def time(name):
    return int(re.search(r'physical CPU estimate: (\d+) ns', (p/f'{name}.err').read_text())[1])
assert time('wait') < 30_000_000 and time('wait') < time('compute'), 'wait exclusion regressed'
caches = [runtime_objects(False, profile=m) for m in (None, 'cpu','cpu-physical')]
assert len({Path(x[0]).parent for x in caches})==3
assert all(not any('cpu_physical.o' in name for name in x) for x in caches[:2])
assert any('cpu_physical.o' in name for name in caches[2]) and all('cpu_profile.o' not in name for name in caches[2])
print('ordinary output, original profile, physical hotspot and cache separation passed')
PY
