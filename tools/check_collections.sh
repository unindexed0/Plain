#!/usr/bin/env bash
set -euo pipefail
# Run from the repository root with clang and a built Rust compiler.
rust=${PLAIN_RUST:-compiler-rs/target/release/plain}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
app=registry/tests/collections.eng
expected=registry/tests/collections.expected
python tools/registry.py --check
python engc.py run "$app" | diff - "$expected"
for driver in python rust; do
  if [[ $driver == python ]]; then cmd=(python engc.py); else cmd=("$rust"); fi
  "${cmd[@]}" build "$app" -o "$tmp/program"
  "$tmp/program" | diff - "$expected"
  for op in queue stack heap; do
    case $op in
      queue) expression="the dequeued value of collection";;
      stack) expression="the popped value of collection";;
      heap) expression="the minimum extracted from collection";;
    esac
    printf 'use "%s".\nset collection to a new whole_%s with entries an empty list.\nsay %s.\n' "$(realpath registry/packages/collections/1.0.0/collections.eng)" "$op" "$expression" >"$tmp/empty.eng"
    "${cmd[@]}" build "$tmp/empty.eng" -o "$tmp/empty"
    if "$tmp/empty" >"$tmp/out" 2>"$tmp/err"; then exit 1; fi
    grep -F "The whole_${op} is empty." "$tmp/err"
    if [[ $driver == python ]]; then
      if python engc.py run "$tmp/empty.eng" >"$tmp/out" 2>"$tmp/err"; then exit 1; fi
      grep -F "The whole_${op} is empty." "$tmp/err"
    fi
  done
  printf 'use "%s".\nset h to a new whole_heap with entries an empty list.\noffer "wrong" to h.\n' "$(realpath registry/packages/collections/1.0.0/collections.eng)" >"$tmp/bad.eng"
  if "${cmd[@]}" build "$tmp/bad.eng" -o "$tmp/bad" >"$tmp/out" 2>"$tmp/err"; then exit 1; fi
  grep -F "is a list of whole numbers" "$tmp/err"
done
