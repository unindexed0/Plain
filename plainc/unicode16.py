"""Unicode 16.0.0 reference algorithms. No implicit changes to legacy text operations."""
import json
from bisect import bisect_right
from pathlib import Path


def _property(ranges, default=False):
    starts = [r[0] for r in ranges]

    def lookup(cp):
        i = bisect_right(starts, cp) - 1
        if i < 0 or ranges[i][1] < cp:
            return default
        return ranges[i][2] if len(ranges[i]) == 3 else True

    return lookup


_data = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="ascii"))
_ccc = dict(_data["ccc"])
_parts = dict(_data["decompose"])
_pairs = {(a, b): c for a, b, c in _data["compose"]}
_lower = dict(_data["lower"])
_upper = dict(_data["upper"])
_sigma, _context, _final, _ = _data["conditional"][0]
_properties = _data["properties"]
_cased = _property(_properties["Cased"])
_ignorable = _property(_properties["Case_Ignorable"])
_gcb = _property(_properties["GCB"], "Other")
_incb = _property(_properties["InCB"], "None")
_picture = _property(_properties["Extended_Pictographic"])
del _data, _properties

# Hangul syllable arithmetic from Unicode 3.12.
_S, _L, _V, _T = 0xAC00, 0x1100, 0x1161, 0x11A7
_LN, _VN, _TN = 19, 21, 28
_N = _VN * _TN
_SN = _LN * _N


def _decompose(cp):
    if _S <= cp < _S + _SN:
        lv, t = divmod(cp - _S, _TN)
        yield _L + lv // _VN
        yield _V + lv % _VN
        if t:
            yield _T + t
    elif cp in _parts:
        for part in _parts[cp]:
            yield from _decompose(part)
    else:
        yield cp


def _ordered(text):
    marks = []
    for ch in text:
        for cp in _decompose(ord(ch)):
            if cp in _ccc:
                marks.append(cp)
            else:
                if marks:
                    yield from sorted(marks, key=_ccc.get)
                    marks.clear()
                yield cp
    yield from sorted(marks, key=_ccc.get)


def _compose(a, b):
    if _L <= a < _L + _LN and _V <= b < _V + _VN:
        return _S + ((a - _L) * _VN + b - _V) * _TN
    if _S <= a < _S + _SN and (a - _S) % _TN == 0 and _T < b < _T + _TN:
        return a + b - _T
    return _pairs.get((a, b))


def nfc(text):
    """Canonical composition; an intervening mark of equal or higher class blocks it."""
    out = []
    starter = None
    last = 0
    for cp in _ordered(text):
        cls = _ccc.get(cp, 0)
        if starter is not None and (last == 0 or last < cls):
            pair = _compose(out[starter], cp)
            if pair is not None:
                out[starter] = pair
                continue
        if not cls:
            starter = len(out)
        out.append(cp)
        last = cls
    return "".join(map(chr, out))


def upper(text):
    return "".join(chr(part) for cp in map(ord, text) for part in _upper.get(cp, (cp,)))


def lower(text):
    """Full default lowercase, with case-ignorable characters skipped for Final_Sigma."""
    out = []
    after_cased = False
    for i, ch in enumerate(text):
        cp = ord(ch)
        mapped = _lower.get(cp, (cp,))
        if cp == _sigma and after_cased:
            j = i + 1
            while j < len(text) and _ignorable(ord(text[j])):
                j += 1
            if j == len(text) or not _cased(ord(text[j])):
                mapped = _final
        out.extend(map(chr, mapped))
        if not _ignorable(cp):
            after_cased = _cased(cp)
    return "".join(out)


def _break(a, b, linked, emoji, odd_ri):
    if a == "CR" and b == "LF":  # GB3
        return False
    if a in ("Control", "CR", "LF") or b in ("Control", "CR", "LF"):  # GB4/5
        return True
    if a == "L" and b in ("L", "V", "LV", "LVT"):  # GB6
        return False
    if a in ("LV", "V") and b in ("V", "T"):  # GB7
        return False
    if a in ("LVT", "T") and b == "T":  # GB8
        return False
    if b in ("Extend", "ZWJ", "SpacingMark") or a == "Prepend":  # GB9/9a/9b
        return False
    return not (linked or emoji or (odd_ri and b == "Regional_Indicator"))  # GB9c/11/12/13/999


def graphemes(text):
    """Extended grapheme clusters (UAX #29), tracking left context in one pass."""
    result = []
    start = 0
    prev = None
    indic = 0  # 1 after consonant; 2 after at least one intervening linker
    pict_extend = pict_zwj = odd_ri = False
    for i, ch in enumerate(text):
        cp = ord(ch)
        g, inc, pict = _gcb(cp), _incb(cp), _picture(cp)
        if i and _break(prev, g, indic == 2 and inc == "Consonant", pict_zwj and pict, odd_ri):
            result.append(text[start:i])
            start = i
        if inc == "Consonant":
            indic = 1
        elif inc == "Linker" and indic:
            indic = 2
        elif inc != "Extend":
            indic = 0
        pict_zwj = pict_extend and g == "ZWJ"
        pict_extend = pict or (pict_extend and g == "Extend")
        odd_ri = g == "Regional_Indicator" and not odd_ri
        prev = g
    if text:
        result.append(text[start:])
    return result
