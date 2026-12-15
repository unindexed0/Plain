"""Build a portable intermediate table from an explicitly supplied, pinned UCD."""
import argparse
import hashlib
import json
import re
from pathlib import Path

VERSION = "16.0.0"
GCB = "auxiliary/GraphemeBreakProperty.txt"
EMOJI = "emoji/emoji-data.txt"
FILES = ("UnicodeData.txt", "SpecialCasing.txt", "DerivedNormalizationProps.txt",
         "DerivedCoreProperties.txt", GCB, EMOJI, "LICENSE.txt")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def inputs(root, manifest):
    require(manifest["version"] == VERSION, "wrong Unicode version")
    hashes = manifest["sha256"]
    require(set(hashes) == set(FILES), "manifest must pin every input, including LICENSE.txt")
    data = {}
    for name in FILES:
        raw = (root / name).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == hashes[name], f"{name}: SHA-256 mismatch")
        text = raw.decode("utf-8-sig")
        require(text.strip(), f"{name}: empty input")
        if name == EMOJI:
            require(re.search(r'\bEmoji Version 16\.0\b', text[:2048]), f"{name}: wrong Emoji version")
        elif name not in ("UnicodeData.txt", "LICENSE.txt"):
            require(f"{Path(name).stem}-{VERSION}.txt" in text[:1024], f"{name}: wrong version")
        data[name] = text
    return data


def point(token):
    require(re.fullmatch("[0-9A-F]{4,6}", token) and int(token, 16) <= 0x10ffff,
            f"invalid code point {token!r}")
    return int(token, 16)


def sequence(field):
    return [point(t) for t in field.split()]


def rows(data, name):
    for number, line in enumerate(data[name].splitlines(), 1):
        body = line.partition("#")[0].strip()
        if body:
            yield f"{name}:{number}", [s.strip() for s in body.split(";")]


def properties(data):
    result = {key: [] for key in ("Full_Composition_Exclusion", "Cased", "Case_Ignorable",
                                  "InCB", "GCB", "Extended_Pictographic")}
    for name in ("DerivedNormalizationProps.txt", "DerivedCoreProperties.txt", GCB, EMOJI):
        for loc, fields in rows(data, name):
            require(len(fields) >= 2, loc)
            code, prop = fields[:2]
            if name == GCB:
                require(prop in "CR LF Control Extend ZWJ Regional_Indicator Prepend SpacingMark L V T LV LVT".split(), loc)
                key, value = "GCB", [prop]
            elif name == "DerivedCoreProperties.txt" and prop == "InCB":
                require(len(fields) == 3 and fields[2] in ("Consonant", "Extend", "Linker"), loc)
                key, value = prop, [fields[2]]
            elif (name, prop) in {("DerivedNormalizationProps.txt", "Full_Composition_Exclusion"),
                                  ("DerivedCoreProperties.txt", "Cased"),
                                  ("DerivedCoreProperties.txt", "Case_Ignorable"),
                                  (EMOJI, "Extended_Pictographic")}:
                require(len(fields) == 2, loc)
                key, value = prop, []
            else:
                continue
            bounds = code.split("..")
            lo, hi = point(bounds[0]), point(bounds[-1])
            require(len(bounds) <= 2 and lo <= hi, loc)
            result[key].append([lo, hi, *value])
    for key, ranges in result.items():
        ranges.sort()
        require(ranges and all(a[1] < b[0] for a, b in zip(ranges, ranges[1:])),
                f"{key}: missing or overlapping ranges")
    return result


def generate(root, manifest):
    data = inputs(root, manifest)
    props = properties(data)
    excluded = {c for lo, hi in props["Full_Composition_Exclusion"] for c in range(lo, hi + 1)}
    ccc, decomp, lower, upper, conditional = {}, {}, {}, {}, []
    last = -1
    pending = None
    for loc, f in rows(data, "UnicodeData.txt"):
        require(len(f) == 15, loc)
        cp = point(f[0])
        require(cp > last and f[3].isdigit() and 0 <= int(f[3]) <= 255, loc)
        last = cp
        if pending is not None or f[1].endswith(", Last>"):
            require(pending is not None and f[1] == pending.replace(", First>", ", Last>"), loc)
            pending = None
        elif f[1].endswith(", First>"):
            pending = f[1]
        if f[1].endswith((", First>", ", Last>")):
            require(f[3] == "0" and not any((f[5], f[12], f[13])), loc)
            continue
        if int(f[3]):
            ccc[cp] = int(f[3])
        if f[5] and not f[5].startswith("<"):
            decomp[cp] = sequence(f[5])
            require(len(decomp[cp]) in (1, 2), loc)
        for table, field in ((upper, f[12]), (lower, f[13])):
            if field:
                table[cp] = [point(field)]
    require(pending is None and decomp and ccc and upper and lower, "incomplete UnicodeData")
    for loc, f in rows(data, "SpecialCasing.txt"):
        if len(f) == 6 and not f[-1]:
            f.pop()
        require(len(f) == 5, loc)
        cp, low, high, cond = point(f[0]), sequence(f[1]), sequence(f[3]), f[4]
        if cond.split()[:1] in (["tr"], ["az"], ["lt"]):
            continue  # locale-neutral full uppercase and lowercase only
        require(low and high and cond in ("", "Final_Sigma"), loc)
        if cond:
            conditional.append([cp, cond, low, high])
        else:
            lower[cp], upper[cp] = low, high
    require(len(conditional) == 1 and conditional[0][0] == 0x3a3, "missing Final_Sigma rule")
    compose = sorted([*pair, cp] for cp, pair in decomp.items() if len(pair) == 2 and cp not in excluded)
    require(len({(a, b) for a, b, _ in compose}) == len(compose), "duplicate composition")
    return {"schema": 1, "source": manifest, "license": data["LICENSE.txt"], "properties": props,
            "ccc": sorted(ccc.items()), "decompose": sorted(decomp.items()), "compose": compose,
            "lower": sorted(lower.items()), "upper": sorted(upper.items()), "conditional": conditional}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("ucd", "manifest", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    try:
        tables = generate(args.ucd, json.loads(args.manifest.read_text(encoding="utf-8")))
        payload = json.dumps(tables, sort_keys=True, separators=(",", ":")) + "\n"
        with args.output.open("xb") as out:
            out.write(payload.encode("ascii"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
