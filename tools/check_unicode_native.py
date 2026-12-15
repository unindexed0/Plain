"""Native Unicode 16 conformance on Linux; requires clang and libgc. Offline."""
import argparse
from collections import Counter
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from check_unicode16 import records
from plainc import unicode16 as ref

PROBE = r"""
#include <stdio.h>
#include <string.h>
#include "plain_rt.h"
void pl_init(int, char **);
char *pl_upper(const char *);
int main(int argc, char **argv) {
    pl_init(argc, argv);
    char s[262144];
    int op;
    while ((op = getchar()) != EOF) {
        size_t n = 0;
        int c;
        while ((c = getchar()) > 0) {
            if (n == sizeof s - 1) return 1;
            s[n++] = (char)c;
        }
        if (c == EOF) return 2;
        s[n] = 0;
        switch (op) {
        case 'n': fputs(pl_unicode_nfc(s), stdout); break;
        case 'u': fputs(pl_unicode_upper(s), stdout); break;
        case 'l': fputs(pl_unicode_lower(s), stdout); break;
        case 'g': printf("%lld", (long long)pl_unicode_grapheme_count(s)); break;
        case 'a': fputs(pl_upper(s), stdout); break;
        default: return 3;
        }
        putchar(0);
    }
    return ferror(stdout);
}
"""


def cases(root):
    path = root / "NormalizationTest.txt"
    for line, record in records(path, "d811971453e7075e1ad56fb1b301eece5aa80757b81f6156e74a1bfb3ae5ceb1"):
        cols = ["".join(chr(int(cp, 16)) for cp in field.split()) for field in record.split(";")[:5]]
        for i, text in enumerate(cols):
            yield "n", line, text, cols[1 if i < 3 else 3]
    path = root / "auxiliary/GraphemeBreakTest.txt"
    for line, record in records(path, "ee2b9354d270ac061b29f09662cafea06341d77e704b8cc6bd72aaeeda363cb5"):
        # Every prefix tests an individual boundary, not just the total.
        prefix = ""
        count = 0
        fields = record.split()
        for i in range(0, len(fields) - 1, 2):
            count += fields[i] == "\u00f7"
            prefix += chr(int(fields[i + 1], 16))
            yield "g", line, prefix, str(count)
    for text in ("", "A\u0301\u03a3\u0301", "A\u03a3\u0301B", "\u0130 \u03a3 \u03a3A", "Stra\u00dfe"):
        yield "u", "context", text, ref.upper(text)
        yield "l", "context", text, ref.lower(text)
    for op, mappings, func in (("u", ref._upper, ref.upper), ("l", ref._lower, ref.lower)):
        for cp in mappings:
            yield op, hex(cp), chr(cp), func(chr(cp))
    yield "a", "legacy uppercase", "Stra\u00dfe", "STRA\u00dfE"
    yield "g", "empty", "", "0"
    yield "n", "empty", "", ""
    text = "\u0301\u0327" * 20000
    yield "n", "long marks", text, ref.nfc(text)


def check(root):
    todo = list(cases(root))
    if any("\0" in text for _, _, text, _ in todo):
        raise ValueError("the native text ABI cannot represent embedded NUL")
    raw = b"".join((op + text + "\0").encode() for op, _, text, _ in todo)
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "check"
        subprocess.run(["clang", "-O2", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections",
                        "-Iruntime", "runtime/core.c", "runtime/text.c", "-x", "c", "-", "-o", str(exe),
                        "-lgc", "-lm", "-pthread"], cwd=ROOT, input=PROBE.encode(), check=True)
        actual = subprocess.run([str(exe)], input=raw, stdout=subprocess.PIPE, check=True).stdout.split(b"\0")
    if len(actual) != len(todo) + 1 or actual[-1]:
        raise ValueError("unexpected output length")
    for (op, line, text, expected), value in zip(todo, actual):
        if value != expected.encode():
            raise ValueError(f"{op} {line}: {text[:30]!a} produced {value[:80]!a}, expected {expected[:30]!a}")
    print("Passed:", dict(Counter(case[0] for case in todo)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ucd", type=Path)
    check(parser.parse_args().ucd)
