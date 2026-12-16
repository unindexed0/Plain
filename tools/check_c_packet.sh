#!/usr/bin/env bash
# Run from the root, using the Linux native toolchain and a built Rust compiler.
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cc=${CC:-clang}
"$cc" -Wall -Wextra -Werror -shared -fPIC -I runtime examples/c_packet/fixture.c -o "$tmp/libpacket_fixture.so"
"$cc" -Wall -Wextra -Werror -I runtime examples/c_packet/control.c -L"$tmp" -lpacket_fixture -o "$tmp/control"
export PACKET_RELEASE_LOG="$tmp/release.log"
export LD_LIBRARY_PATH="$tmp${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export LIBRARY_PATH="$tmp${LIBRARY_PATH:+:$LIBRARY_PATH}"
rust=${PLAIN_C_PACKET_BIN:-compiler-rs/target/release/plain}
app=examples/c_packet/exchange.eng
touch "$PACKET_RELEASE_LOG"
run_releases() {
  local expected=$1
  shift
  : >"$PACKET_RELEASE_LOG"
  "$@" >"$tmp/output"
  test "$(wc -l <"$PACKET_RELEASE_LOG")" -eq "$expected"
}
run_releases 1 "$tmp/control"
cp "$tmp/output" "$tmp/expected"
diff examples/c_packet/fixture.expected.txt "$tmp/expected"
run_releases 1 python engc.py run "$app"
diff "$tmp/expected" "$tmp/output"
for compiler in python rust; do
  if [[ $compiler == python ]]; then command=(python engc.py); else command=("$rust"); fi
  "${command[@]}" build "$app" -o "$tmp/exchange"
  run_releases 1 "$tmp/exchange"
  diff "$tmp/expected" "$tmp/output"
  for kind in zero oversized null; do
      case $kind in
        zero) tag=0; ;;
        oversized) tag=-2; ;;
        null) tag=-1; ;;
      esac
      sed -n '1,4p' "$app" | sed "s/with 7 /with $tag /" >"$tmp/edge.eng"
      if [[ $kind == zero ]]; then
          sed -i '/^set byte/d;s/buffer of size 3/buffer of size 0/' "$tmp/edge.eng"
      fi
      "${command[@]}" build "$tmp/edge.eng" -o "$tmp/edge"
      if [[ $kind == zero ]]; then
          run_releases 1 "$tmp/edge"
          run_releases 1 python engc.py run "$tmp/edge.eng"
      else
          count=1
          if [[ $kind == null ]]; then count=0; fi
          : >"$PACKET_RELEASE_LOG"
          if "$tmp/edge" >"$tmp/output" 2>"$tmp/native-error"; then exit 1; fi
          test "$(wc -l <"$PACKET_RELEASE_LOG")" -eq "$count"
          : >"$PACKET_RELEASE_LOG"
          if python engc.py run "$tmp/edge.eng" >"$tmp/output" 2>"$tmp/python-error"; then exit 1; fi
          test "$(wc -l <"$PACKET_RELEASE_LOG")" -eq "$count"
          diff "$tmp/native-error" "$tmp/python-error"
          cat "$tmp/native-error"
      fi
  done
done
for kind in type symbol library placement collision; do
    case $kind in
      type) sed 's/1.25/"wrong"/' "$app" >"$tmp/invalid.eng"; ;;
      symbol) sed 's/plain_packet_fixture/invalid.name/' "$app" >"$tmp/invalid.eng"; ;;
      library) sed 's/from "packet_fixture"/from "..\/packet_fixture"/' "$app" >"$tmp/invalid.eng"; ;;
      placement) sed -n '1,4p' "$app" | sed 's/set out to/say/' >"$tmp/invalid.eng"; ;;
      collision)
          printf 'set scalar to the C function "plain_packet_fixture_release" from "packet_fixture" taking a number and giving back a number.\n' >"$tmp/invalid.eng"
          cat "$app" >>"$tmp/invalid.eng"; ;;
    esac
    if python engc.py check "$tmp/invalid.eng" >"$tmp/out" 2>"$tmp/python-error"; then exit 1; fi
    if "$rust" check "$tmp/invalid.eng" >"$tmp/out" 2>"$tmp/native-error"; then exit 1; fi
    diff "$tmp/python-error" "$tmp/native-error"
    cat "$tmp/python-error"
done
for stage in check core ir explain fmt; do
  diff <(python engc.py "$stage" "$app") <("$rust" "$stage" "$app")
done
echo "PASS: matching C control, embedded NUL, release counts, error and compiler parity"
