#!/usr/bin/env bash
# Run from the project root with a built native Rust compiler and clang.
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
rust=compiler-rs/target/release/plain
app=examples/binary_fields.eng
expected=examples/binary_fields.expected
python engc.py run "$app" | diff - "$expected"
for driver in python rust; do
    if [[ $driver == python ]]; then cmd=(python engc.py); else cmd=("$rust"); fi
    "${cmd[@]}" build "$app" -o "$tmp/demo"
    "$tmp/demo" | diff - "$expected"
    while IFS='|' read -r phrase message; do
        cat >"$tmp/test.eng" <<PROGRAM
set data to a byte buffer of size 2.
set earlier to data.
set below to -1.
set inf to a byte buffer of size 4.
set byte 1 of inf to 127.
set byte 2 of inf to 128.
$phrase
PROGRAM
        if python engc.py run "$tmp/test.eng" >"$tmp/out" 2>"$tmp/python-error"; then exit 1; fi
        grep -Fx "$message" "$tmp/python-error"
        "${cmd[@]}" build "$tmp/test.eng" -o "$tmp/test"
        if "$tmp/test" >"$tmp/out" 2>"$tmp/native-error"; then exit 1; fi
        diff "$tmp/python-error" "$tmp/native-error"
    done <<'CASES'
say binary integer 2 at 2 from data "big".|Binary field at position 2 needs 2 bytes.
say binary integer below at 1 from data "big".|Unsupported binary field width.
say binary integer 1 at below from data "big".|Binary field at position -1 needs 1 bytes.
say binary integer 1 at 1 from data "wrong".|Binary byte order must be "big" or "little".
set data to binary integer 1 at 2 in data "little" with 128.|Binary integer does not fit its width.
set data to binary decimal 4 at 1 in data "big" with 1.25.|Binary field at position 1 needs 4 bytes.
say binary decimal 4 at 1 from inf "big".|Binary decimal must be finite and fit its width.
set inf to binary decimal 4 at 1 in inf "big" with (100000000000000000000.0 times 100000000000000000000.0).|Binary decimal must be finite and fit its width.
CASES
done
for stage in check core ir explain fmt; do
    for case in "$app" examples/byte_buffer.eng; do
        python engc.py "$stage" "$case" >"$tmp/python"
        "$rust" "$stage" "$case" >"$tmp/rust"
        diff "$tmp/python" "$tmp/rust"
    done
done
echo "PASS: authored output, cross-backend diagnostics, and compiler parity"
