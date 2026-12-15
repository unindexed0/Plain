"""Check the Python reference against pinned, externally supplied Unicode 16.0.0 files."""
import argparse
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plainc.unicode16 import nfc, graphemes


def records(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"{path}: unexpected SHA-256")
    for line, text in enumerate(raw.decode("utf-8").splitlines(), 1):
        body = text.partition("#")[0].strip()
        if body and not body.startswith("@"):
            yield line, body


def check(root):
    count = 0
    path = root / "NormalizationTest.txt"
    for line, record in records(path, "d811971453e7075e1ad56fb1b301eece5aa80757b81f6156e74a1bfb3ae5ceb1"):
        cols = ["".join(chr(int(cp, 16)) for cp in field.split()) for field in record.split(";")[:5]]
        for i, text in enumerate(cols):
            expected = cols[1 if i < 3 else 3]
            actual = nfc(text)
            if actual != expected:
                raise ValueError(f"{path}:{line} c{i + 1}: {actual!a} != {expected!a}")
        count += 1
    print(f"NFC: {count} rows, {5 * count} checks")
    count = 0
    path = root / "auxiliary/GraphemeBreakTest.txt"
    for line, record in records(path, "ee2b9354d270ac061b29f09662cafea06341d77e704b8cc6bd72aaeeda363cb5"):
        expected = ["".join(chr(int(cp, 16)) for cp in part.split("×"))
                    for part in record.split("÷") if part.strip()]
        actual = graphemes("".join(expected))
        if actual != expected:
            raise ValueError(f"{path}:{line}: {actual!a} != {expected!a}")
        count += 1
    print(f"Grapheme breaks: {count} rows")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ucd", type=Path)
    check(parser.parse_args().ucd)
