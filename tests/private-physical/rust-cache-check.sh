# Two independently built Rust binaries from the same baseline, with and without the patch.
set -eu
baseline=$(realpath "$1")
candidate=$(realpath "$2")
cd "$(dirname "$0")/../.."
fixture=bench/cpu-profile.eng
export PLAIN_NO_UPDATE_CHECK=1
TMPDIR=$(mktemp -d); export TMPDIR
trap 'rm -rf "$TMPDIR"' EXIT
"$baseline" build "$fixture" -o "$TMPDIR/old"
"$baseline" profile "$fixture" >"$TMPDIR/old.out" 2>"$TMPDIR/old.err"
find "$TMPDIR" -maxdepth 1 -type d -name 'plain-runtime-rs-*' | sort >"$TMPDIR/before"
"$candidate" build "$fixture" -o "$TMPDIR/new"
"$candidate" profile "$fixture" >"$TMPDIR/new.out" 2>"$TMPDIR/new.err"
find "$TMPDIR" -maxdepth 1 -type d -name 'plain-runtime-rs-*' | sort >"$TMPDIR/after"
cmp "$TMPDIR/before" "$TMPDIR/after"
cmp "$TMPDIR/old" "$TMPDIR/new"
cmp "$TMPDIR/old.out" "$TMPDIR/new.out"
"$candidate" profile --physical "$fixture" >"$TMPDIR/physical.out" 2>"$TMPDIR/physical.err"
find "$TMPDIR" -maxdepth 1 -type d -name 'plain-runtime-rs-*' | sort >"$TMPDIR/physical"
added=$(comm -13 "$TMPDIR/before" "$TMPDIR/physical")
test -f "$added/cpu_physical.o"
test ! -e "$added/cpu_profile.o"
sha256sum "$TMPDIR/old" "$TMPDIR/new"
echo 'ordinary ELF identical, ordinary and old profiler reused original caches, exactly one new physical cache'
