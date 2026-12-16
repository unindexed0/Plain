"""Rules shared by the interpreter and runtime/*.c, so both print exactly the same thing."""

import json
import os
import re

NO_SPACE_BEFORE = ".,!?;:)]"
NO_SPACE_AFTER = "(["

# Upper -> lower case pairs: Latin, Latin-1 and supported Cyrillic characters.
# runtime/text.c has the same table.
_PAIRS = [(c, c + 32) for c in range(0x41, 0x5B)]
_PAIRS += [(c, c + 32) for c in range(0xC0, 0xDF) if c != 0xD7]
_PAIRS += [(c, c + 32) for c in range(0x410, 0x430)]
_PAIRS += [(c, c + 80) for c in range(0x400, 0x410)]
_PAIRS += [(0x492, 0x493), (0x49A, 0x49B), (0x4A2, 0x4A3), (0x4AE, 0x4AF), (0x4B0, 0x4B1), (0x4BA, 0x4BB),
           (0x4D8, 0x4D9), (0x4E8, 0x4E9)]
LOWER = {chr(u): chr(l) for u, l in _PAIRS}
UPPER = {chr(l): chr(u) for u, l in _PAIRS}

INT_RE = re.compile(r"[ \t\r\n]*([+-]?[0-9]{1,18})[ \t\r\n]*")
DEC_RE = re.compile(r"[ \t\r\n]*([+-]?[0-9]+(\.[0-9]+)?)[ \t\r\n]*")
SPACE = " \t\r\n"


def lower(s):
    return "".join(LOWER.get(c, c) for c in s)


def upper(s):
    return "".join(UPPER.get(c, c) for c in s)


def text_same(a, b):
    return lower(a.strip(SPACE)) == lower(b.strip(SPACE))


def join_parts(pieces):
    out = ""
    for s in pieces:
        if not s:
            continue
        if out and out[-1] not in SPACE and out[-1] not in NO_SPACE_AFTER and s[0] not in SPACE \
                and s[0] not in NO_SPACE_BEFORE:
            out += " "
        out += s
    return out


def fmt_float(x):
    s = f"{x:.12g}"
    if not any(c in s for c in ".eni"):
        s += ".0"
    return s


NUMBER_FORMATS = ("thousands", "bytes", "percent", "compact")


def plain_number(text):
    """12.0 -> 12, -0 -> 0"""
    text = text[:-2] if text.endswith(".0") else text
    return "0" if text == "-0" else text


def group_digits(text):
    """The digits a text starts with, in groups of three: 1234567.5 -> 1,234,567.5, also money (runtime/text.c)."""
    sign, text = ("-", text[1:]) if text.startswith("-") else ("", text)
    digits = len(text) - len(text.lstrip("0123456789"))
    if digits == 0 or text[digits:digits + 1] == "e":
        return sign + text
    head = text[:digits]
    return sign + ",".join(head[max(0, k - 3):k] for k in range(len(head) % 3 or 3, len(head) + 1, 3)) + text[digits:]


def number_format(x, whole, mode):
    """x with thousands separators, as bytes, as a percent, in compact form (runtime/text.c: pl_format_number)."""
    if mode == "thousands":
        return group_digits(str(x) if whole else fmt_float(float(x)))
    v = float(x)
    if mode == "percent":
        return plain_number(f"{v * 100:.1f}") + "%"
    units, step = (("B", "KB", "MB", "GB", "TB", "PB"), 1024) if mode == "bytes" else (("", "K", "M", "B", "T"), 1000)
    i = 0
    while abs(v) >= step and i < len(units) - 1:
        v /= step
        i += 1
    text = plain_number(f"{v:.0f}" if i == 0 and (whole or mode == "bytes") else f"{v:.1f}")
    return text + (" " if mode == "bytes" else "") + units[i]


def wrap(n):
    """64-bit wrap-around, like the machine code."""
    return ((n + 2 ** 63) % 2 ** 64) - 2 ** 63


def english_list(items):
    if not items:
        return "nothing"
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


KINDS = {}   # kind name -> [(field key, field words, field type)], set by the interpreter
MAX_DEPTH = 3   # things inside things inside things are shortened to "book (...)"


class Obj:
    """A thing of a declared kind. Compared by identity, like objects in Java and Python."""
    __slots__ = ("kind", "fields")

    def __init__(self, kind, fields):
        self.kind = kind
        self.fields = fields


CURRENCY = {}   # "usd" -> {"name": "dollars", "digits": 2}, set by the interpreter


def money_text(cents, cur):
    """1999 cents of dollars -> 19.99 dollars"""
    d, name = cur["digits"], cur["name"]
    sign, a = ("-" if cents < 0 else ""), abs(cents)
    if d == 0:
        return f"{sign}{a} {name}"
    return f"{sign}{a // 10 ** d}.{a % 10 ** d:0{d}d} {name}"


def half_away(x):
    """Round half away from zero, like C's llround."""
    import math
    return int(math.copysign(math.floor(abs(x) + 0.5), x))


def ratio_text(f):
    """An exact number: 0.25 and 3 when it has an end, otherwise a fraction, 1/3 (runtime: pl_ratio_text)."""
    from fractions import Fraction
    f = Fraction(f)
    d, twos, fives = f.denominator, 0, 0
    while d % 2 == 0:
        d //= 2
        twos += 1
    while d % 5 == 0:
        d //= 5
        fives += 1
    if d != 1:
        return f"{f.numerator}/{f.denominator}"
    k = max(twos, fives)
    scaled = abs(f.numerator) * 10 ** k // f.denominator
    digits = str(scaled).rjust(k + 1, "0")
    text = digits if k == 0 else digits[:-k] + "." + digits[-k:]
    return ("-" if f.numerator < 0 else "") + text


def ratio_decimals(f, places):
    """"x with 2 decimals" for an exact number, rounded half away from zero (runtime: pl_ratio_decimals)."""
    places = min(max(places, 0), 18)
    n = f.numerator * 10 ** places
    q, r = abs(n) // f.denominator, abs(n) % f.denominator
    if r * 2 >= f.denominator and r:
        q += 1
    digits = str(q).rjust(places + 1, "0")
    text = digits if places == 0 else digits[:-places] + "." + digits[-places:]
    return ("-" if n < 0 and q else "") + text


def ratio_of_text(s):
    """"  -12.345 " exactly, or None (runtime: pl_ratio_from_text). Gives "too large" as the string "large"."""
    t = s.lstrip(" \t\r\n")
    neg = t.startswith("-")
    if t[:1] in "-+" and t:
        t = t[1:]
    n, d, digits, point, i = 0, 1, 0, False, 0
    while i < len(t):
        c = t[i]
        if "0" <= c <= "9":
            if n > 2 ** 100 or d > 2 ** 100:
                return "large"
            n = n * 10 + int(c)
            if point:
                d *= 10
            digits += 1
        elif c == "." and not point:
            point = True
        else:
            break
        i += 1
    if not digits or t[i:].strip(" \t\r\n"):
        return None
    from fractions import Fraction
    return Fraction(-n if neg else n, d)


def fmt(v, t, depth=0):
    """Text of a value for printing; t is the value's type (types.Con)."""
    name = t.name
    if name == "Maybe":
        return "nothing" if v is None else fmt(v, t.args[0], depth)
    if name.startswith("Money:"):
        return money_text(v, CURRENCY[name[6:]])
    if name.startswith("Kind:"):
        if v is None:
            return "nothing"
        kind = v.kind             # the kind it really is: a dog kept as an animal prints as a dog
        if depth >= MAX_DEPTH:
            return f"{kind} (...)"
        return f"{kind} (" + ", ".join(f"{d}: {fmt(v.fields[k], ft, depth + 1)}" for k, d, ft in KINDS[kind]) + ")"
    if name == "Bool":
        return "true" if v else "false"
    if name == "Function":
        return "function"
    if name == "Job":
        return "background work"
    if name == "Ratio":
        return ratio_text(v)
    if name == "Float":
        return fmt_float(float(v))
    if name == "Int":
        return str(v)
    if name == "Text":
        return v
    if name == "List":
        return english_list([fmt(x, t.args[0], depth) for x in v])
    if not v:
        return "nothing"
    return ", ".join(f"{fmt(k, t.args[0], depth)}: {fmt(x, t.args[1], depth)}" for k, x in v.items())


def words_of(s):
    return [w for w in re.split(r"[ \t\r\n]+", s) if w]


def lines_of(s):
    lines = s.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [l[:-1] if l.endswith("\r") else l for l in lines]


# ── JSON: the same text as runtime/json.c ──

def to_data(v, t):
    """A value as plain data for JSON; fields use their key ("first_name")."""
    name = t.name
    if name == "Maybe":
        return None if v is None else to_data(v, t.args[0])
    if name.startswith("Kind:"):
        return None if v is None else {k: to_data(v.fields[k], ft) for k, _, ft in KINDS[v.kind]}
    if name == "List":
        return [to_data(x, t.args[0]) for x in v]
    if name == "Map":
        return {str(k): to_data(x, t.args[1]) for k, x in v.items()}
    if name == "Float":
        return float(v)
    if name in ("Function", "Job"):
        return None
    if name == "Ratio":
        return float(v.numerator) / float(v.denominator)
    if name.startswith("Money:"):
        return v / 10 ** CURRENCY[name[6:]]["digits"]
    return v


def json_text(v, t):
    return json.dumps(to_data(v, t), ensure_ascii=False, separators=(", ", ": "))


def fits(v, t):
    """Whether JSON data has the shape of type t (fields of a thing may be missing)."""
    name = t.name
    if name == "Maybe":
        return v is None or fits(v, t.args[0])
    if v is None:
        return False
    if name.startswith("Kind:"):
        return isinstance(v, dict) and all(fits(v[k] if k in v else v[d], ft)
                                           for k, d, ft in KINDS[name[5:]] if k in v or d in v)
    if name == "List":
        return isinstance(v, list) and all(fits(x, t.args[0]) for x in v)
    if name == "Map":
        return isinstance(v, dict) and all(fits(x, t.args[1]) for x in v.values())
    number = isinstance(v, (int, float)) and not isinstance(v, bool)
    if name == "Int":
        return isinstance(v, int) and not isinstance(v, bool)
    if name in ("Float", "Ratio") or name.startswith("Money:"):
        return number
    if name == "Text":
        return isinstance(v, str)
    if name == "Bool":
        return isinstance(v, bool)
    return False


def from_data(v, t):
    """JSON data read into a type; anything missing or of the wrong kind becomes zero / empty."""
    name = t.name
    if name == "Maybe":
        return None if v is None else from_data(v, t.args[0])
    if name.startswith("Kind:"):
        if not isinstance(v, dict):
            return None
        fields = {}
        for k, d, ft in KINDS[name[5:]]:
            raw = v[k] if k in v else v.get(d)
            fields[k] = from_data(raw, ft)
        return Obj(name[5:], fields)
    if name == "List":
        return [from_data(x, t.args[0]) for x in v] if isinstance(v, list) else []
    if name == "Map":
        if not isinstance(v, dict):
            return {}
        out = {}
        for k, x in v.items():
            if t.args[0].name == "Int":
                m = INT_RE.fullmatch(k)
                if not m:
                    continue
                k = int(m.group(1))
            out[k] = from_data(x, t.args[1])
        return out
    if name in ("Function", "Job"):
        return None
    number = isinstance(v, (int, float)) and not isinstance(v, bool)
    if name == "Ratio":
        from fractions import Fraction
        text = f"{v:.12g}" if isinstance(v, float) and number else str(v if number else 0)
        got = ratio_of_text(text) if "e" not in text else None
        return Fraction(0) if got in (None, "large") else got
    if name.startswith("Money:"):
        return half_away(float(v) * 10 ** CURRENCY[name[6:]]["digits"]) if number else 0
    if name == "Float":
        return float(v) if number else 0.0
    if name == "Int":
        return int(v) if number else 0
    if name == "Bool":
        return v if isinstance(v, bool) else False
    return v if isinstance(v, str) else ""


# ── the web: the same rules as runtime/web.c ──

def html_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


def fill_template(text, values):
    """{{name}} in the text becomes the value of name, made safe for HTML; unknown names stay as they are."""
    out, i = [], 0
    while True:
        a = text.find("{{", i)
        b = text.find("}}", a + 2) if a >= 0 else -1
        if a < 0 or b < 0:
            out.append(text[i:])
            return "".join(out)
        name = text[a + 2:b]
        if name in values:
            out.append(text[i:a] + html_escape(values[name]))
        else:
            out.append(text[i:b + 2])
        i = b + 2


def url_decode(s, plus=True):
    raw = s.replace("+", " ") if plus else s
    out, i = bytearray(), 0
    data = raw.encode("utf-8")
    while i < len(data):
        c = data[i]
        if c == 0x25 and i + 2 < len(data) + 0 and all(chr(x) in "0123456789abcdefABCDEF" for x in data[i + 1:i + 3]) \
                and i + 2 < len(data):
            out.append(int(data[i + 1:i + 3], 16))
            i += 3
        else:
            out.append(c)
            i += 1
    return out.decode("utf-8", "replace")


def form_fields(text):
    fields = {}
    for part in text.split("&"):
        if not part:
            continue
        k, _, v = part.partition("=")
        fields[url_decode(k)] = url_decode(v)
    return fields


def path_match(pattern, path):
    """/notes/{id} against /notes/5: the values of the named parts, or None."""
    ps, xs = pattern.strip("/").split("/"), path.strip("/").split("/")
    if len(ps) != len(xs):
        return None
    got = {}
    for p, x in zip(ps, xs):
        if p.startswith("{") and p.endswith("}") and len(p) > 2:
            if not x:
                return None
            got[p[1:-1]] = url_decode(x, plus=False)
        elif p != x:
            return None
    return got


def content_type(body):
    s = body.lstrip(" \t\r\n")
    if s.startswith("<"):
        return "text/html; charset=utf-8"
    if s.startswith(("{", "[")):
        return "application/json"
    return "text/plain; charset=utf-8"


# ── pages: "a page titled ... with ...", built from parts; every text in them is escaped ──

PAGE_STYLE = (
    ":root{color-scheme:light dark;--fg:#1d1d1f;--bg:#fff;--soft:#f2f2f5;--accent:#2a5bd7}"
    "@media(prefers-color-scheme:dark){:root{--fg:#ececf0;--bg:#16161a;--soft:#25252b;--accent:#7aa2ff}}"
    "*{box-sizing:border-box}"
    "body{margin:0 auto;max-width:42rem;padding:1.25rem;font:1.05rem/1.55 system-ui,-apple-system,sans-serif;"
    "color:var(--fg);background:var(--bg)}"
    "h1{font-size:1.6rem;line-height:1.25;margin:.5rem 0 1rem}"
    "a{color:var(--accent)}"
    "form{display:grid;gap:.75rem;margin:1rem 0}"
    "label{display:grid;gap:.25rem;font-weight:600}"
    "input{font:inherit;padding:.6rem .7rem;border:1px solid #8888;border-radius:.5rem;background:var(--soft);"
    "color:inherit}"
    "button{font:inherit;font-weight:600;padding:.65rem 1rem;border:0;border-radius:.5rem;background:var(--accent);"
    "color:#fff;cursor:pointer}"
    "ul{padding-left:1.2rem}li{margin:.3rem 0}"
)


def ui_page(title, body, nonce=""):
    t = html_escape(title)
    attr = f' nonce="{nonce}"' if nonce else ""
    return ('<!doctype html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{t}</title><link rel="manifest" href="/manifest.webmanifest">'
            '<link rel="icon" href="/icon.svg"><meta name="theme-color" content="#2a5bd7">'
            f'<style{attr}>{PAGE_STYLE}</style></head><body>{body}</body></html>')


def ui_part(name, args, csrf=""):
    """The HTML of one part of a page (runtime: pl_ui_part)."""
    a = [html_escape(x) for x in args]
    if name == "ui_heading":
        return f"<h1>{a[0]}</h1>"
    if name == "ui_paragraph":
        return f"<p>{a[0]}</p>"
    if name == "ui_button":
        return f'<button type="submit">{a[0]}</button>'
    if name == "ui_field":
        return f'<label>{a[0]}<input name="{a[0]}" type="text"></label>'
    if name == "ui_password":
        return f'<label>{a[0]}<input name="{a[0]}" type="password"></label>'
    if name == "ui_link":
        return f'<a href="{a[1]}">{a[0]}</a>'
    if name == "ui_form":
        token = f'<input type="hidden" name="_csrf" value="{csrf}">' if csrf else ""
        return f'<form method="post" action="{a[0]}">{token}{args[1]}</form>'
    if name == "ui_list":
        return "<ul>" + "".join(f"<li>{x}</li>" for x in a) + "</ul>"
    raise ValueError(name)


def app_manifest(name):
    """What makes a site installable on a phone's home screen (runtime: web.c)."""
    return json.dumps({"name": name, "short_name": name, "start_url": "/", "display": "standalone",
                       "background_color": "#ffffff", "theme_color": "#2a5bd7",
                       "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}, ensure_ascii=False)


def app_icon(name):
    first = name[:1] or "P"
    letter = html_escape(first.upper() if first.isascii() else first)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="22" '
            'fill="#2a5bd7"/><text x="50" y="68" font-size="56" text-anchor="middle" fill="#fff" '
            f'font-family="sans-serif">{letter}</text></svg>')


# ───────────── patterns (regular expressions) ─────────────
# The same grammar and the same messages as runtime/pattern.c: this is a copy of its compiler that counts the
# instructions it would make (so "too long" is decided the same way) and writes a Python regular expression with
# the same meaning, which does the matching.

PATTERN_MAX_CODE = 100000
PATTERN_MAX_COUNT = 1000


class PatternError(Exception):
    pass


def _alnum(c):
    return c is not None and (48 <= c <= 57 or 65 <= c <= 90 or 97 <= c <= 122)


_SHORT = {"d": [(48, 57)], "w": [(48, 57), (65, 90), (97, 122), (95, 95)], "s": [(32, 32), (9, 13)]}


def _escaped(e):
    return 10 if e == ord("n") else 9 if e == ord("t") else e


def _class_rx(neg, ranges):
    body = "".join(f"\\U{lo:08x}" + (f"-\\U{hi:08x}" if hi != lo else "") for lo, hi in ranges)
    return "[" + ("^" if neg else "") + body + "]"


class _PatternCompiler:
    def __init__(self, source):
        self.p = [ord(c) for c in source]
        self.i = 0
        self.len = 0

    def emit(self, k=1):
        if self.len + k > PATTERN_MAX_CODE:
            raise PatternError("the pattern is too long")
        self.len += k

    def peek(self):
        return self.p[self.i] if self.i < len(self.p) else None

    def cls(self):
        neg = False
        ranges = []
        if self.peek() == ord("^"):
            neg = True
            self.i += 1
        first = True
        while True:
            ch = self.peek()
            if ch is None:
                raise PatternError("a [ is not closed")
            if ch == ord("]") and not first:
                break
            first = False
            self.i += 1
            lo = ch
            if ch == ord("\\"):
                e = self.peek()
                if e is None:
                    raise PatternError("it ends with \\")
                self.i += 1
                if chr(e) in _SHORT:
                    ranges += _SHORT[chr(e)]
                    continue
                if chr(e) in "DWS":
                    raise PatternError("\\D, \\W and \\S can't be inside [ ]")
                if _alnum(e) and chr(e) not in "nt":
                    raise PatternError("it has an escape it does not know")
                lo = _escaped(e)
            hi = lo
            if self.peek() == ord("-") and self.i + 1 < len(self.p) and self.p[self.i + 1] != ord("]"):
                self.i += 1
                hi = self.peek()
                self.i += 1
                if hi == ord("\\"):
                    e = self.peek()
                    if e is None:
                        raise PatternError("it ends with \\")
                    self.i += 1
                    if _alnum(e) and chr(e) not in "nt":
                        raise PatternError("it has an escape it does not know")
                    hi = _escaped(e)
                if hi < lo:
                    raise PatternError("a range in [ ] is the wrong way round")
            ranges.append((lo, hi))
        self.i += 1
        self.emit()
        return _class_rx(neg, ranges)

    def atom(self):
        """The Python form of one atom, or None if there is none here."""
        ch = self.peek()
        if ch is None or ch in (ord("|"), ord(")")):
            return None
        self.i += 1
        c = chr(ch)
        if c == "(":
            if self.peek() == ord("?"):
                if self.i + 1 < len(self.p) and self.p[self.i + 1] == ord(":"):
                    self.i += 2
                else:
                    raise PatternError("(? is only allowed as (?:")
            inner = self.alt()
            if self.peek() != ord(")"):
                raise PatternError("a ( is not closed")
            self.i += 1
            return "(?:" + inner + ")"
        if c == "[":
            return self.cls()
        if c in ".^$":
            self.emit()
            return {".": ".", "^": "^", "$": "\\Z"}[c]
        if c in "*+?{":
            raise PatternError("*, +, ? or { } has nothing to repeat")
        if c == "\\":
            e = self.peek()
            if e is None:
                raise PatternError("it ends with \\")
            self.i += 1
            if chr(e) in "dwsDWS":
                self.emit()
                return _class_rx(chr(e) in "DWS", _SHORT[chr(e).lower()])
            if _alnum(e) and chr(e) not in "nt":
                raise PatternError("it has an escape it does not know")
            self.emit()
            return re.escape(chr(_escaped(e)))
        self.emit()
        return re.escape(c)

    def number(self):
        v, any_ = 0, False
        while self.peek() is not None and 48 <= self.peek() <= 57:
            if v < 100000:
                v = v * 10 + self.peek() - 48
            self.i += 1
            any_ = True
        return v if any_ else None

    def seq(self):
        out = []
        while True:
            start = self.len
            a = self.atom()
            if a is None:
                return "".join(out)
            q = self.peek()
            if q == ord("*"):
                lo, hi, qs = 0, -1, "*"
            elif q == ord("+"):
                lo, hi, qs = 1, -1, "+"
            elif q == ord("?"):
                lo, hi, qs = 0, 1, "?"
            elif q == ord("{"):
                self.i += 1
                lo = self.number()
                if lo is None:
                    raise PatternError("{ } is not a count")
                hi = lo
                if self.peek() == ord(","):
                    self.i += 1
                    hi = self.number()
                    if hi is None:
                        hi = -1
                if self.peek() != ord("}"):
                    raise PatternError("{ } is not a count")
                if lo > PATTERN_MAX_COUNT or hi > PATTERN_MAX_COUNT:
                    raise PatternError("a count is too large")
                if hi != -1 and hi < lo:
                    raise PatternError("the counts in { } are the wrong way round")
                qs = "{%d}" % lo if hi == lo else "{%d,}" % lo if hi == -1 else "{%d,%d}" % (lo, hi)
            else:
                out.append(a)
                continue
            self.i += 1
            lazy = ""
            if self.peek() == ord("?"):
                lazy = "?"
                self.i += 1
            if self.peek() is not None and chr(self.peek()) in "*+?{":
                raise PatternError("*, +, ? or { } has nothing to repeat")
            blen = self.len - start
            self.len = start
            for _ in range(lo):
                self.emit(blen)
            if hi == -1:
                self.emit(2)
                self.emit(blen)
                self.emit(2)
            else:
                for _ in range(hi - lo):
                    self.emit(1)
                    self.emit(blen)
            out.append("(?:" + a + ")" + qs + lazy)

    def alt(self):
        start = self.len
        a = self.seq()
        if self.peek() != ord("|"):
            return a
        alen = self.len - start
        self.len = start
        self.emit(1)
        self.emit(alen)
        self.emit(1)
        self.i += 1
        return a + "|" + self.alt()


_PATTERNS = {}


def pattern_problem(source, whole=False):
    """Why the pattern can't be used, or None."""
    try:
        compile_pattern(source, whole)
    except PatternError as e:
        return str(e)
    return None


def compile_pattern(source, whole=False):
    key = (source, whole)
    if key not in _PATTERNS:
        c = _PatternCompiler(source)
        rx = c.alt()
        if c.peek() == ord(")"):
            raise PatternError("a ) has no (")
        c.emit(2 if whole else 1)
        _PATTERNS[key] = re.compile(rx, re.ASCII)
    return _PATTERNS[key]


def pattern_matches(text, source, whole):
    rx = compile_pattern(source, whole)
    return (rx.fullmatch(text) if whole else rx.search(text)) is not None


def pattern_spans(text, source):
    """Where every match is, left to right; a match of no letters is skipped."""
    rx = compile_pattern(source)
    out, pos = [], 0
    while pos <= len(text):
        m = rx.search(text, pos)
        if not m:
            break
        if m.end() == m.start():
            pos = m.start() + 1
            continue
        out.append(m.span())
        pos = m.end()
    return out


def pattern_replace(text, source, by):
    pieces, at = [], 0
    for s, e in pattern_spans(text, source):
        pieces += [text[at:s], by]
        at = e
    return "".join(pieces) + text[at:]


# ───────────── dates and times ─────────────
# ISO 8601 text: "2026-12-01", "2026-12-01T10:30:00", "2026-12-01T10:30:00+05:00". The same rules as
# runtime/time.c, which reads the time zone files the same way (not through the C library or zoneinfo).

class DateError(Exception):
    pass


MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December"]
WEEKDAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
TIME_UNITS = ["second", "minute", "hour", "day", "week", "month", "year"]
_UNIT_SECONDS = [1, 60, 3600, 86400, 604800]


def _leap(y):
    return (y % 4 == 0 and y % 100 != 0) or y % 400 == 0


def _month_days(y, m):
    return 29 if m == 2 and _leap(y) else [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]


def _days_from_civil(y, m, d):
    y -= m <= 2
    era = y // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def _civil_from_days(z):
    z += 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + 3 if mp < 10 else mp - 9
    return yoe + era * 400 + (m <= 2), m, d


class Moment:
    def __init__(self):
        self.y = self.mo = self.d = self.h = self.mi = self.s = 0
        self.has_time = self.has_zone = False
        self.off = 0

    def wall(self):
        return _days_from_civil(self.y, self.mo, self.d) * 86400 + self.h * 3600 + self.mi * 60 + self.s

    def set_wall(self, w):
        self.y, self.mo, self.d = _civil_from_days(w // 86400)
        sec = w % 86400
        self.h, self.mi, self.s = sec // 3600, sec // 60 % 60, sec % 60
        if not 1 <= self.y <= 9999:
            raise DateError("The date is outside the years 1 to 9999.")

    def valid(self):
        return (self.y >= 1 and 1 <= self.mo <= 12 and 1 <= self.d <= _month_days(self.y, self.mo) and self.h <= 23
                and self.mi <= 59 and self.s <= 59)

    def text(self):
        out = "%04d-%02d-%02d" % (self.y, self.mo, self.d)
        if self.has_time:
            out += "T%02d:%02d:%02d" % (self.h, self.mi, self.s)
        if self.has_zone:
            a = abs(self.off)
            out += "Z" if self.off == 0 else "%s%02d:%02d" % ("-" if self.off < 0 else "+", a // 3600, a // 60 % 60)
        return out


def _digits(s, i, n):
    part = s[i:i + n]
    return int(part) if len(part) == n and all("0" <= c <= "9" for c in part) else None


def _parse_moment(s):
    t = Moment()
    n = len(s)
    if n < 10 or s[4:5] != "-" or s[7:8] != "-":
        return None
    t.y, t.mo, t.d = _digits(s, 0, 4), _digits(s, 5, 2), _digits(s, 8, 2)
    if None in (t.y, t.mo, t.d):
        return None
    i = 10
    if i < n:
        if s[i] not in "T " or n < i + 6 or s[i + 3] != ":":
            return None
        t.h, t.mi = _digits(s, i + 1, 2), _digits(s, i + 4, 2)
        if t.h is None or t.mi is None:
            return None
        t.has_time = True
        i += 6
        if i < n and s[i] == ":":
            t.s = _digits(s, i + 1, 2)
            if t.s is None:
                return None
            i += 3
        if i < n and s[i] == "Z":
            t.has_zone = True
            i += 1
        elif i < n and s[i] in "+-":
            oh, om = _digits(s, i + 1, 2), _digits(s, i + 4, 2)
            if n < i + 6 or s[i + 3] != ":" or oh is None or om is None or oh > 23 or om > 59:
                return None
            t.has_zone, t.off = True, (-1 if s[i] == "-" else 1) * (oh * 3600 + om * 60)
            i += 6
    return t if i == n and t.valid() else None


def read_moment(s):
    t = _parse_moment(s)
    if t is None:
        raise DateError(f'The date "{s}" is not understood. Write it like 2026-12-01 or 2026-12-01T10:30:00.')
    return t


def _out_of_range():
    raise DateError("The date is outside the years 1 to 9999.")


def moment_now(now):
    t = Moment()
    t.has_time = t.has_zone = True
    t.set_wall(int(now))
    return t.text()


def time_add(text, n, unit, before):
    t = read_moment(text)
    if abs(n) > 1000000000000:
        _out_of_range()
    if before:
        n = -n
    if unit >= 5:
        if abs(n) > 1000000:
            _out_of_range()
        total = t.y * 12 + (t.mo - 1) + n * (12 if unit == 6 else 1)
        t.y, t.mo = total // 12, total % 12 + 1
        if not 1 <= t.y <= 9999:
            _out_of_range()
        t.d = min(t.d, _month_days(t.y, t.mo))
        return t.text()
    if unit <= 2:
        t.has_time = True
    t.set_wall(t.wall() + n * _UNIT_SECONDS[unit])
    return t.text()


def time_between(a, b, unit):
    x, y = read_moment(a), read_moment(b)
    if x.has_zone != y.has_zone:
        raise DateError(f'"{a}" and "{b}" can\'t be compared: only one of them has a time zone.')
    ax, by = x.wall() - x.off, y.wall() - y.off
    if unit <= 4:
        d, u = by - ax, _UNIT_SECONDS[unit]
        return -((-d) // u) if d < 0 else d // u
    sign = 1
    if by < ax:
        ax, by, sign = by, ax, -1
    p, q = Moment(), Moment()
    p.set_wall(ax)
    q.set_wall(by)
    months = (q.y * 12 + q.mo) - (p.y * 12 + p.mo)
    if q.d * 86400 + q.h * 3600 + q.mi * 60 + q.s < p.d * 86400 + p.h * 3600 + p.mi * 60 + p.s:
        months -= 1
    return sign * (int(months / 12) if unit == 6 else months)


class _Zone:
    def __init__(self):
        self.at, self.type, self.utoff = [], [], []
        self.has_rule = self.has_dst = False
        self.std_off = self.dst_off = 0
        self.sr = self.er = None
        self.stime = self.etime = 7200


def _tz_name(s, i):
    if s[i:i + 1] == "<":
        j = s.find(">", i)
        return None if j < 0 else j + 1
    j = i
    while j < len(s) and s[j].isascii() and s[j].isalpha():
        j += 1
    return j if j - i >= 3 else None


def _tz_time(s, i):
    sign = 1
    if s[i:i + 1] in ("+", "-") and s[i:i + 1]:
        sign = -1 if s[i] == "-" else 1
        i += 1
    if not (i < len(s) and s[i].isdigit()):
        return None
    v = 0
    for k in range(3):
        part, nd = 0, 0
        while i < len(s) and "0" <= s[i] <= "9" and nd < 3:
            part, i, nd = part * 10 + int(s[i]), i + 1, nd + 1
        if not nd:
            return None
        v += part * (3600, 60, 1)[k]
        if s[i:i + 1] != ":" or k == 2:
            break
        i += 1
    return sign * v, i


def _tz_number(s, i):
    v, nd = 0, 0
    while i < len(s) and "0" <= s[i] <= "9" and nd < 4:
        v, i, nd = v * 10 + int(s[i]), i + 1, nd + 1
    return (v, i) if nd else None


def _tz_rule(s, i):
    r = [0, 0, 0, 0]
    if s[i:i + 1] == "J":
        got = _tz_number(s, i + 1)
        if not got or not 1 <= got[0] <= 365:
            return None
        r[1], i = got
    elif s[i:i + 1] == "M":
        r[0] = 2
        i += 1
        for k in (1, 2, 3):
            got = _tz_number(s, i)
            if not got:
                return None
            r[k], i = got
            if k < 3:
                if s[i:i + 1] != ".":
                    return None
                i += 1
        if not (1 <= r[1] <= 12 and 1 <= r[2] <= 5 and r[3] <= 6):
            return None
    else:
        r[0] = 1
        got = _tz_number(s, i)
        if not got or got[0] > 365:
            return None
        r[1], i = got
    when = 7200
    if s[i:i + 1] == "/":
        got = _tz_time(s, i + 1)
        if not got:
            return None
        when, i = got
    return r, when, i


def _posix_tz(z, s):
    i = _tz_name(s, 0)
    got = _tz_time(s, i) if i is not None else None
    if not got:
        return False
    z.std_off, i = -got[0], got[1]
    z.has_rule = True
    if i == len(s):
        return True
    i = _tz_name(s, i)
    if i is None:
        return False
    z.has_dst, z.dst_off = True, z.std_off + 3600
    if i < len(s) and s[i] != ",":
        got = _tz_time(s, i)
        if not got:
            return False
        z.dst_off, i = -got[0], got[1]
    if i == len(s):
        z.sr, z.er, z.stime, z.etime = [2, 3, 2, 0], [2, 11, 1, 0], 7200, 7200
        return True
    if s[i] != ",":
        return False
    got = _tz_rule(s, i + 1)
    if not got:
        return False
    z.sr, z.stime, i = got
    if s[i:i + 1] != ",":
        return False
    got = _tz_rule(s, i + 1)
    if not got:
        return False
    z.er, z.etime, i = got
    return i == len(s)


def _weekday(days):
    return (days + 4) % 7


def _rule_day(r, y):
    jan1 = _days_from_civil(y, 1, 1)
    if r[0] == 0:
        return jan1 + r[1] - 1 + (1 if _leap(y) and r[1] >= 60 else 0)
    if r[0] == 1:
        return jan1 + r[1]
    first = _days_from_civil(y, r[1], 1)
    d = 1 + (r[3] - _weekday(first)) % 7 + (r[2] - 1) * 7
    while d > _month_days(y, r[1]):
        d -= 7
    return first + d - 1


def _rule_offset(z, t):
    if not z.has_dst:
        return z.std_off
    y = _civil_from_days((t + z.std_off) // 86400)[0]
    start = _rule_day(z.sr, y) * 86400 + z.stime - z.std_off
    end = _rule_day(z.er, y) * 86400 + z.etime - z.dst_off
    dst = start <= t < end if start < end else not (end <= t < start)
    return z.dst_off if dst else z.std_off


def _zone_offset(z, t):
    if not z.at or t < z.at[0]:
        if not z.at and z.has_rule:
            return _rule_offset(z, t)
        return z.utoff[0] if z.utoff else 0
    lo, hi = 0, len(z.at) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if z.at[mid] <= t:
            lo = mid
        else:
            hi = mid - 1
    if lo == len(z.at) - 1 and z.has_rule:
        return _rule_offset(z, t)
    return z.utoff[z.type[lo]]


_ZONES = {}


def _load_zone(name):
    if name in _ZONES:
        return _ZONES[name]
    z = None
    ok_name = (0 < len(name) <= 200 and name[0] != "/" and ".." not in name
               and all(c.isascii() and (c.isalnum() or c in "/_-+") for c in name))
    try:
        b = open("/usr/share/zoneinfo/" + name, "rb").read(1 << 20) if ok_name else b""
    except OSError:
        b = b""
    be = lambda p, n: int.from_bytes(b[p:p + n], "big", signed=True)
    if len(b) >= 44 and b[:4] == b"TZif":
        version, pos = b[4], 0
        for pas in range(2):
            if pos + 44 > len(b) or b[pos:pos + 4] != b"TZif":
                break
            isut, isstd, leapc, timec, typec, charc = (be(pos + 20 + 4 * k, 4) for k in range(6))
            if min(isut, isstd, leapc, timec, charc) < 0 or typec < 1 or timec > 100000 or typec > 256:
                break
            w = 4 if pas == 0 else 8
            need = timec * w + timec + typec * 6 + charc + leapc * (w + 4) + isstd + isut
            pos += 44
            if pos + need > len(b):
                break
            if pas == 1 or version < ord("2"):
                c = _Zone()
                c.at = [be(pos + i * w, w) for i in range(timec)]
                c.type = list(b[pos + timec * w:pos + timec * w + timec])
                if any(x >= typec for x in c.type):
                    break
                c.utoff = [be(pos + timec * w + timec + i * 6, 4) for i in range(typec)]
                pos += need
                if pas == 1 and b[pos:pos + 1] == b"\n":
                    e = b.find(b"\n", pos + 1)
                    if e > pos + 1:
                        rule = b[pos + 1:min(e, pos + 256)].decode("latin-1")
                        if not _posix_tz(c, rule):
                            break
                z = c
                break
            pos += need
    if len(_ZONES) >= 256:
        del _ZONES[next(iter(_ZONES))]
    _ZONES[name] = z
    return z


def valid_visitor_zone(name):
    return name == "UTC" or (0 < len(name) <= 200 and not name.startswith(("posix/", "right/"))
                             and _load_zone(name) is not None)


def _offset_in(name, t):
    if name in ("UTC", "Z"):
        return 0
    if name[:1] in ("+", "-") and len(name) == 6:
        oh, om = _digits(name, 1, 2), _digits(name, 4, 2)
        if oh is not None and om is not None and name[3] == ":" and oh <= 23 and om <= 59:
            return (-1 if name[0] == "-" else 1) * (oh * 3600 + om * 60)
    elif (z := _load_zone(name)) is not None:
        return _zone_offset(z, t)
    raise DateError(f'I don\'t know the time zone "{name}".')


def in_zone(text, zone):
    t = read_moment(text)
    if t.has_zone:
        utc = t.wall() - t.off
    else:
        w = t.wall()
        utc = w - _offset_in(zone, w - _offset_in(zone, w))
    off = _offset_in(zone, utc)
    r = Moment()
    r.has_time = r.has_zone = True
    r.off = off
    r.set_wall(utc + off)
    return r.text()


_DATE_TOKENS = ["YYYY", "Month", "Weekday", "MM", "DD", "hh", "mm", "ss"]


def _token_at(f, i):
    for k, tok in enumerate(_DATE_TOKENS):
        if f.startswith(tok, i):
            return k
    return -1


def date_format(text, fmt_):
    t = read_moment(text)
    out, i = [], 0
    while i < len(fmt_):
        k = _token_at(fmt_, i)
        if k < 0:
            out.append(fmt_[i])
            i += 1
            continue
        i += len(_DATE_TOKENS[k])
        if k == 1:
            out.append(MONTH_NAMES[t.mo - 1])
        elif k == 2:
            out.append(WEEKDAY_NAMES[_weekday(_days_from_civil(t.y, t.mo, t.d))])
        else:
            v = [t.y, 0, 0, t.mo, t.d, t.h, t.mi, t.s][k]
            out.append("%04d" % v if k == 0 else "%02d" % v)
    return "".join(out)


def date_read(text, fmt_):
    bad = DateError(f'"{text}" is not a date written as "{fmt_}".')
    s, i, fi = text, 0, 0
    t = Moment()
    seen = [False] * 8
    while fi < len(fmt_):
        k = _token_at(fmt_, fi)
        if k < 0:
            if s[i:i + 1] != fmt_[fi]:
                raise bad
            i, fi = i + 1, fi + 1
            continue
        fi += len(_DATE_TOKENS[k])
        seen[k] = True
        if k in (1, 2):
            names = MONTH_NAMES if k == 1 else WEEKDAY_NAMES
            found = next((j for j, nm in enumerate(names) if s[i:i + len(nm)].lower() == nm.lower()
                          and all(c.isascii() for c in s[i:i + len(nm)])), -1)
            if found < 0:
                raise bad
            i += len(names[found])
            if k == 1:
                t.mo = found + 1
            continue
        mx, nd, v = (4 if k == 0 else 2), 0, 0
        while nd < mx and i < len(s) and "0" <= s[i] <= "9":
            v, i, nd = v * 10 + int(s[i]), i + 1, nd + 1
        if nd < (4 if k == 0 else 1):
            raise bad
        setattr(t, ["y", "", "", "mo", "d", "h", "mi", "s"][k], v)
    if i != len(s) or not seen[0] or not (seen[1] or seen[3]) or not seen[4]:
        raise bad
    t.has_time = seen[5] or seen[6] or seen[7]
    if not t.valid():
        raise bad
    return t.text()


# ───────────── JSON of a shape nobody declared ─────────────
# "the text at the path "user.name" in data". The same scanner as runtime/jsonpath.c: the JSON is read where it
# lies, a part is given back exactly as written, the first of two equal keys is found, items count from 1.

class JsonPathError(Exception):
    pass


JSON_MAX_DEPTH = 500
JSON_WANTS = ["text", "int", "float", "bool", "json", "items", "keys", "shape", "texts", "ints", "floats"]


def _jws(s, i):
    while i < len(s) and s[i] in " \t\n\r":
        i += 1
    return i


def _jch(s, i):
    return s[i] if i < len(s) else ""


def _jdigit(c):
    return c != "" and "0" <= c <= "9"


def _jstring_end(s, i):
    i += 1
    while True:
        c = _jch(s, i)
        if c == '"':
            return i + 1
        if c == "" or ord(c) < 0x20:
            return 0
        if c == "\\":
            i += 1
            e = _jch(s, i)
            if e == "u":
                if not all(_jch(s, i + k) != "" and _jch(s, i + k) in "0123456789abcdefABCDEF" for k in range(1, 5)):
                    return 0
                i += 4
            elif e == "" or e not in '"\\/bfnrt':
                return 0
        i += 1


def _jnumber_end(s, i):
    if _jch(s, i) == "-":
        i += 1
    if _jch(s, i) == "0":
        i += 1
    elif _jch(s, i) != "" and "1" <= _jch(s, i) <= "9":
        while _jdigit(_jch(s, i)):
            i += 1
    else:
        return 0
    if _jch(s, i) == ".":
        i += 1
        if not _jdigit(_jch(s, i)):
            return 0
        while _jdigit(_jch(s, i)):
            i += 1
    if _jch(s, i) in ("e", "E"):
        i += 1
        if _jch(s, i) in ("+", "-"):
            i += 1
        if not _jdigit(_jch(s, i)):
            return 0
        while _jdigit(_jch(s, i)):
            i += 1
    return i


class _Deep(Exception):
    pass


def _jscan(s, i, depth):
    c = _jch(s, i)
    if c == '"':
        return _jstring_end(s, i)
    if c == "-" or _jdigit(c):
        return _jnumber_end(s, i)
    for word in ("true", "false", "null"):
        if s.startswith(word, i):
            return i + len(word)
    if c not in ("[", "{"):
        return 0
    if depth >= JSON_MAX_DEPTH:
        raise _Deep()
    close = "]" if c == "[" else "}"
    i = _jws(s, i + 1)
    if _jch(s, i) == close:
        return i + 1
    while True:
        if c == "{":
            if _jch(s, i) != '"':
                return 0
            i = _jstring_end(s, i)
            if not i:
                return 0
            i = _jws(s, i)
            if _jch(s, i) != ":":
                return 0
            i = _jws(s, i + 1)
        i = _jscan(s, i, depth + 1)
        if not i:
            return 0
        i = _jws(s, i)
        if _jch(s, i) == close:
            return i + 1
        if _jch(s, i) != ",":
            return 0
        i = _jws(s, i + 1)


def _jdecode(s, i):
    out = []
    i += 1
    while s[i] != '"':
        if s[i] != "\\":
            out.append(s[i])
            i += 1
            continue
        i += 1
        e = s[i]
        if e != "u":
            out.append({"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}.get(e, e))
            i += 1
            continue
        c = int(s[i + 1:i + 5], 16)
        i += 4
        if 0xD800 <= c <= 0xDBFF and s[i + 1:i + 3] == "\\u":
            lo = int(s[i + 3:i + 7], 16)
            if 0xDC00 <= lo <= 0xDFFF:
                c = 0x10000 + ((c - 0xD800) << 10) + (lo - 0xDC00)
                i += 6
        if 0xD800 <= c <= 0xDFFF:
            c = 0xFFFD
        out.append(chr(c))
        i += 1
    return "".join(out)


def _jshape(s, i):
    return {"{": "object", "[": "list", '"': "text", "t": "yes/no", "f": "yes/no", "n": "nothing"}.get(s[i], "number")


def _jshape_words(shape):
    return {"object": "an object", "list": "a list", "number": "a number"}.get(shape, shape)


def _jfind(s, path):
    i = _jws(s, 0)
    if path == "":
        return i
    for seg in path.split("."):
        if s[i] == "{":
            i = _jws(s, i + 1)
            found = -1
            while s[i] != "}":
                key = i
                i = _jws(s, _jstring_end(s, i))
                i = _jws(s, i + 1)
                if _jdecode(s, key) == seg:
                    found = i
                    break
                i = _jws(s, _jscan(s, i, 0))
                if s[i] == ",":
                    i = _jws(s, i + 1)
            if found < 0:
                return -1
            i = found
        elif s[i] == "[" and seg != "" and all("0" <= c <= "9" for c in seg) and len(seg) <= 9:
            want, k = int(seg), 1
            i = _jws(s, i + 1)
            if s[i] == "]" or want < 1:
                return -1
            while k < want:
                i = _jws(s, _jscan(s, i, 0))
                if s[i] == "]":
                    return -1
                i, k = _jws(s, i + 1), k + 1
        else:
            return -1
    return i


def _jwhole(raw):
    digits = raw[1:] if raw.startswith("-") else raw
    if not digits or len(digits) > 19 or not all("0" <= c <= "9" for c in digits):
        return None
    v = int(raw)
    return v if -2 ** 63 <= v < 2 ** 63 else None


def _jone(s, i, want, path, item):
    end = _jscan(s, i, 0)
    shape = _jshape(s, i)
    where = f"item {item} of " if item else ""
    if want == "int" and shape == "number":
        v = _jwhole(s[i:end])
        if v is None:
            raise JsonPathError(f'At {where}"{path}" there is {s[i:end]}, which is not a whole number.')
        return v
    need = {"text": "text", "int": "a whole number", "float": "a number", "bool": "yes/no"}[want]
    if shape != {"text": "text", "bool": "yes/no"}.get(want, "number"):
        raise JsonPathError(f'At {where}"{path}" there is {_jshape_words(shape)}, not {need}.')
    if want == "text":
        return _jdecode(s, i)
    if want == "bool":
        return s[i] == "t"
    return float(s[i:end])


def json_at(data, path, want):
    s = data
    start = _jws(s, 0)
    try:
        end = _jscan(s, start, 0)
    except _Deep:
        raise JsonPathError(f"The JSON is nested more than {JSON_MAX_DEPTH} deep.")
    if not end or _jws(s, end) != len(s):
        raise JsonPathError("The text is not valid JSON.")
    at = _jfind(s, path)
    if want == "shape":
        return "missing" if at < 0 else _jshape(s, at)
    if at < 0:
        raise JsonPathError(f'There is nothing at "{path}" in this JSON.')
    i = at
    if want == "json":
        return s[i:_jscan(s, i, 0)]
    if want in ("text", "int", "float", "bool"):
        return _jone(s, i, want, path, 0)
    if want == "keys":
        if s[i] != "{":
            raise JsonPathError(f'At "{path}" there is {_jshape_words(_jshape(s, i))}, not an object.')
        out = []
        i = _jws(s, i + 1)
        while s[i] != "}":
            out.append(_jdecode(s, i))
            i = _jws(s, _jws(s, _jstring_end(s, i)) + 1)
            i = _jws(s, _jscan(s, i, 0))
            if s[i] == ",":
                i = _jws(s, i + 1)
        return out
    if s[i] != "[":
        raise JsonPathError(f'At "{path}" there is {_jshape_words(_jshape(s, i))}, not a list.')
    each = {"texts": "text", "ints": "int", "floats": "float"}.get(want, "json")
    out, k = [], 1
    i = _jws(s, i + 1)
    while s[i] != "]":
        e = _jscan(s, i, 0)
        out.append(s[i:e] if each == "json" else _jone(s, i, each, path, k))
        i = _jws(s, e)
        if s[i] == ",":
            i = _jws(s, i + 1)
        k += 1
    return out


# ───────────── files served by a site ─────────────
# "serve the files in the folder "public"": what no rule answers is looked up there. runtime/web.c has the same
# rules: only GET, the path decoded once, no ".." or hidden names, "/" and folders give their index.html.

FILE_TYPES = {"html": "text/html; charset=utf-8", "htm": "text/html; charset=utf-8", "css": "text/css; charset=utf-8",
              "js": "text/javascript; charset=utf-8", "mjs": "text/javascript; charset=utf-8",
              "json": "application/json", "txt": "text/plain; charset=utf-8", "svg": "image/svg+xml",
              "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
              "avif": "image/avif", "ico": "image/x-icon", "woff": "font/woff", "woff2": "font/woff2",
              "ttf": "font/ttf", "otf": "font/otf", "pdf": "application/pdf", "mp3": "audio/mpeg",
              "mp4": "video/mp4", "webm": "video/webm", "wasm": "application/wasm",
              "webmanifest": "application/manifest+json", "xml": "application/xml"}
MAX_FILE = 64 * 1024 * 1024


def served_file(folder, path):
    """(content type, bytes) of the file for a request path, or None."""
    if not folder or not path.startswith("/"):
        return None
    rel = url_decode(path[1:], plus=False)
    if "\\" in rel or "\0" in rel or any(p.startswith(".") for p in rel.split("/") if p) or "//" in rel:
        return None
    full = os.path.join(folder, rel)
    if rel == "" or rel.endswith("/") or os.path.isdir(full):
        full = os.path.join(full, "index.html")
    ext = full.rsplit(".", 1)[-1].lower() if "." in os.path.basename(full) else ""
    try:
        inside = os.path.realpath(folder) + os.sep
        if not os.path.realpath(full).startswith(inside):    # a link that leads out of the folder
            return None
        if not os.path.isfile(full) or os.path.getsize(full) > MAX_FILE:
            return None
        with open(full, "rb") as f:
            return FILE_TYPES.get(ext, "application/octet-stream"), f.read()
    except OSError:
        return None


# ───────────── apps: how the parts of a screen are drawn ─────────────
# runtime/web.c: pl_app_piece draws them byte for byte the same.

def minify_js(text):
    """The app's script without comment lines and indentation."""
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line and not line.startswith("//"))


def minify_css(text):
    """CSS without comments and the spaces it doesn't need (tools/make_app_files.py does the same for web.c)."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r" ?([{};:,>]) ?", r"\1", text)
    text = re.sub(r"\( ", "(", text)
    text = re.sub(r" \)", ")", text)
    return text.replace(";}", "}").strip()


with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime", "app.css"),
          encoding="utf-8") as _f:
    APP_CSS = minify_css(_f.read())
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime", "app.js"),
          encoding="utf-8") as _f:
    APP_JS = minify_js(_f.read())

def read_icons(path):
    """runtime/icons.txt: a name, a tab and the inside of an SVG on each line; # starts a comment."""
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if line and not line.startswith("#"):
                name, inner = line.split("\t", 1)
                out[name] = inner
    return out


ICONS = read_icons(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime", "icons.txt"))


def icon(name):
    """The icon called name as an SVG (screen readers skip it: the words next to it say what it is), or nothing."""
    inner = ICONS.get(name)
    return f'<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">{inner}</svg>' if inner else ""


def nth(parts, i):
    return parts[i] if i < len(parts) else ""


RING_LENGTH = 32673       # the length of the ring's circle (r = 52), in hundredths


def badge(text):
    """A word in a colored pill; its color comes from the app's "a badge saying ... is green" (page start)."""
    t = html_escape(text)
    return f'<b class="badge" data-v="{t}">{t}</b>'


def is_numeral(text):
    """A number as a table shows it, to put on the right: 12, -3.5, 1,200."""
    return re.fullmatch(r"[+-]?[0-9][0-9,]*(\.[0-9]+)?", text) is not None


def number_of(text):
    """A number written in text, as the ring reads it (0 if it is none)."""
    m = re.match(r"[ \t]*([+-]?[0-9]+(\.[0-9]+)?)", text)
    return float(m.group(1)) if m else 0.0


CHART_COLORS = 8         # a pie shows at most this many slices; the rest are added up as "Other"


def chart_number(text):
    """The number a chart's value starts with, and the words after it: "1,999.50 dollars" -> 1999.5, " dollars"
    (with the 2 places it was written with, to write sums of money the same way)."""
    text = text.replace(",", "")
    m = re.match(r"-?[0-9]+(\.([0-9]+))?(e[+-][0-9]+)?", text)
    if m is None:
        return 0.0, "", 0
    return float(m.group(0)), text[m.end():], len(m.group(2) or "")


def chart_text(v, unit=("", 0)):
    """A value as a chart writes it: 1,240, 2.5, 0.0035; money with its places and name: 19.90 dollars."""
    tail, places = unit
    if not tail:
        return plain_number(number_format(v, False, "thousands"))
    s = f"{v:.{places}f}"
    if s.startswith("-") and s.strip("-0.") == "":       # -0.00 -> 0.00
        s = s[1:]
    return group_digits(s) + tail


def chart_points(parts):
    """The "label<tab>value" texts of a chart: [(label, value, unit)], those with the same label added up, in the
    order they first come. The unit is the name after the number (money) and its places."""
    order, sums = [], {}
    for p in parts:
        label, tab, value = p.rpartition("\t")
        if not tab:
            label, value = value, ""
        v, tail, places = chart_number(value)
        if label in sums:
            sums[label][0] += v
        else:
            sums[label] = [v, (tail, places)]
            order.append(label)
    return [(l, sums[l][0], sums[l][1]) for l in order]


def nice_step(raw):
    """The step between the lines of a chart: 1, 2, 2.5 or 5 times a power of ten, at least raw."""
    mag = 1.0
    while mag * 10 <= raw and mag < 1e300:
        mag *= 10
    while mag > raw and mag > 1e-300:
        mag /= 10
    for m in (1, 2, 2.5, 5):
        if m * mag >= raw:
            return m * mag
    return 10 * mag


def bar_chart(points):
    e = html_escape
    top = max(v for _, v, _ in points)
    out = '<div class="bars">'
    for label, v, tail in points:
        w = v / top * 100 if top > 0 and v > 0 else 0
        out += (f'<div><span>{e(label)}</span><span class="track">'
                + (f'<i style="width:max(4px,{w:.2f}%)"></i>' if w > 0 else "")
                + f"</span><b>{e(chart_text(v, tail))}</b></div>")
    return out + "</div>"


def line_chart(points):
    import math
    e = html_escape
    vals = [v for _, v, _ in points]
    lo, hi = min(vals), max(vals)       # a line shows change, so it need not start at 0 (bars do)
    if hi == lo:
        lo, hi = lo - 1, hi + 1
    step = nice_step((hi - lo) / 4)
    lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step
    compact = max(abs(lo), abs(hi)) >= 10000
    n = len(points)
    xs = [300.0 if n == 1 else i * 600 / (n - 1) for i in range(n)]
    ys = [(hi - v) / (hi - lo) * 200 for v in vals]
    base = 200.0
    ticks = [lo + k * step for k in range(int((hi - lo) / step + 0.5) + 1)]
    line = " ".join(f"{x:.2f},{y:.2f}" for x, y in zip(xs, ys))
    out = ('<div class="line"><div class="plot"><svg viewBox="0 0 600 200" preserveAspectRatio="none" '
           'aria-hidden="true">'
           + "".join(f'<line x1="0" x2="600" y1="{(hi - t) / (hi - lo) * 200:.2f}" y2="{(hi - t) / (hi - lo) * 200:.2f}"/>'
                     for t in ticks)
           + f'<path class="area" d="M{xs[0]:.2f},{base:.2f}L{line.replace(" ", "L")}L{xs[-1]:.2f},{base:.2f}Z"/>'
           + f'<polyline points="{line}"/></svg><div class="marks" aria-hidden="true">'
           + "".join(f'<span class="tick" style="top:{(hi - t) / (hi - lo) * 100:.2f}%">'
                     f'{e(number_format(t, False, "compact") if compact else chart_text(t))}</span>' for t in ticks)
           + f'<i class="end" style="left:{xs[-1] / 6:.2f}%;top:{ys[-1] / 2:.2f}%"></i>')
    width = 100.0 if n == 1 else 100 / (n - 1)
    for (label, v, tail), x, y in zip(points, xs, ys):
        out += (f'<span class="hit" style="left:{x / 6:.2f}%;width:{width:.2f}%;--y:{y / 2:.2f}%"><i></i>'
                f'<span class="tip">{e(label)} <b>{e(chart_text(v, tail))}</b></span></span>')
    shown = [0] if n == 1 else [0, (n - 1) // 2, n - 1] if n >= 3 else [0, n - 1]
    out += "</div></div><div class=\"xs\" aria-hidden=\"true\">" + "".join(
        f'<span style="left:{xs[i] / 6:.2f}%">{e(points[i][0])}</span>' for i in shown) + "</div>"
    out += ('<table class="sr">' + "".join(f"<tr><th>{e(l)}</th><td>{e(chart_text(v, t))}</td></tr>"
                                           for l, v, t in points) + "</table>")
    return out + "</div>"


def pie_chart(points):
    e = html_escape
    points = sorted([p for p in points if p[1] > 0], key=lambda p: -p[1])
    if not points:
        return chart_none()
    if len(points) > CHART_COLORS:
        rest = points[CHART_COLORS - 1:]
        points = points[:CHART_COLORS - 1] + [("Other", sum(v for _, v, _ in rest), rest[0][2])]
    total = sum(v for _, v, _ in points)
    gap = 0.6 if len(points) > 1 else 0.0
    out, at = '<div class="pie"><div class="donut"><svg viewBox="0 0 42 42" aria-hidden="true">', 0.0
    for i, (label, v, tail) in enumerate(points):
        share = v / total * 100
        dash = max(share - gap, 0.2)
        out += (f'<circle class="c{i + 1}" cx="21" cy="21" r="15.915" stroke-dasharray="{dash:.2f} {100 - dash:.2f}" '
                f'stroke-dashoffset="{100 - at:.2f}"/>')
        at += share
    big = abs(total) >= 100000          # in short form, to fit in the ring
    shown = number_format(total, False, "compact") + points[0][2][0] if big else chart_text(total, points[0][2])
    out += (f'</svg><div class="total"><b>{e(shown)}</b><small>Total</small></div></div>'
            '<ul class="legend">')
    for i, (label, v, tail) in enumerate(points):
        out += (f'<li><i class="c{i + 1}"></i><span>{e(label)}</span><b>{e(chart_text(v, tail))}</b>'
                f"<small>{v / total * 100:.0f}%</small></li>")
    return out + "</ul></div>"


def chart_none():
    return '<p class="chart-none">Nothing to show yet.</p>'


def chart(kind, parts):
    import math
    points = chart_points(parts)
    if not points or not all(math.isfinite(v) for _, v, _ in points):
        return chart_none()
    return {"bar chart": bar_chart, "line chart": line_chart, "pie chart": pie_chart}[kind](points)


LIVE = [0]      # how many times what every visitor shares was changed (a tap, work on a schedule): pages say it


def _route_coord(text, bound):
    value = text.strip(" \t\r\n")
    return (0 < len(value) <= 64 and re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", value)
            and abs(float(value)) <= bound)


def app_piece(kind, parts, csrf="", nonce="", visitor_zone=False):
    e = html_escape
    nonce_attr = f' nonce="{nonce}"' if nonce else ""
    if kind == "page start":
        name, screen, theme, accent, ink, here, popup, style, more = parts[:9]
        encoding = ' enctype="multipart/form-data"' if len(parts) > 9 and parts[9] else ""
        script = parts[10] if len(parts) > 10 else ""
        return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                f"<title>{e(screen)} · {e(name)}</title>"
                '<link rel="manifest" href="/manifest.webmanifest"><link rel="icon" href="/icon.svg">'
                f"<style{nonce_attr}>{APP_CSS}</style><style{nonce_attr}>:root{{--accent:{e(accent)};--ink:{e(ink)}}}{more}</style>"
                + (f'<link rel="stylesheet" href="{e(style)}">' if style else "")
                + (f'<script defer data-plain-components src="/components/{e(script)}"></script>' if script else "")
                + f'</head><body class="{e(theme)}" data-live="{LIVE[0]}"><main>'
                + (f'<div class="popup" role="status">{e(popup)}</div>' if popup else "")
                + f'<form method="post"{encoding} action="{e(here)}"><input type="hidden" name="_back" value="{e(here)}">'
                + (f'<input type="hidden" name="_csrf" value="{csrf}">' if csrf else ""))
    if kind == "file box":
        label, name, limit, allowed = parts
        accept = ",".join("." + ext for ext in allowed.split(","))
        return (f'<label for="{e(name)}">{e(label)}</label><input type="file" id="{e(name)}" name="{e(name)}" '
                f'accept="{e(accept)}" data-file-limit="{e(limit)}">')
    if kind == "fragment start":
        return f'<div data-plain-fragment="{e(parts[0])}">'
    if kind == "fragment end":
        return "</div><!--plain-fragment-end-->"
    if kind == "page end":
        here, n = parts[0], int(parts[1])
        icons = parts[2 + 2 * n:2 + 3 * n] if len(parts) == 3 + 3 * n else [""] * n     # when a screen has an icon
        labels, paths, brand = parts[2:2 + n], parts[2 + n:2 + 2 * n], parts[-1]
        out = "</form></main>"
        if n:
            out += ('<nav class="bar" aria-label="Screens">' + (f'<b class="brand">{e(brand)}</b>' if brand else "")
                    + "".join(f'<a href="{e(p)}"{" class=\"here\" aria-current=\"page\"" if p == here else ""}>'
                              f'{icon(i)}{e(l)}</a>' for l, p, i in zip(labels, paths, icons)) + "</nav>")
        if visitor_zone:
            out += '<span id="plain-zone-needed" hidden></span>'
        return out + f"<script{nonce_attr}>{APP_JS}</script></body></html>"
    if kind.startswith("list "):
        suffix = kind[5:]
        markup = app_piece("table " + suffix, parts, csrf, nonce, visitor_zone)
        if suffix == "start":
            return (markup.replace('data-table>', 'data-table data-record-list>')
                    .replace('Search the table', 'Search the list')
                    .replace('<table><thead><tr>', '<div class="list-heads">')
                    .replace('<th scope="col">', '<span>').replace('</th>', '</span>')
                    .replace('</tr></thead><tbody>', '</div><ul aria-label="Records">'))
        if suffix == "end":
            return markup.replace('</tbody></table>', '</ul>')
        return markup.replace('<tr', '<li', 1).replace('</tr>', '</li>').replace('<td', '<span').replace('</td>', '</span>')
    if kind == "table start":
        return ('<div class="table" data-table><input type="search" class="search" placeholder="Search" '
                'aria-label="Search the table" hidden><div class="scroll"><table><thead><tr>'
                + "".join(f'<th scope="col"><button type="button">{e(h)}</button></th>' for h in parts)
                + "</tr></thead><tbody>")
    if kind == "table row":
        return ("<tr>" + "".join(f"<td>{badge(c)}</td>" if k == "b" else f'<td class="num">{e(c)}</td>'
                                if is_numeral(c) else f"<td>{e(c)}</td>" for k, c in zip(parts[0].ljust(len(parts) - 1, "t"), parts[1:]))
                + "</tr>")
    if kind == "table link row":              # the first cell is the link; app.js lets the whole row open it
        href, kinds, cells = parts[0], parts[1], parts[2:]
        out = []
        for i, (k, c) in enumerate(zip(kinds.ljust(len(cells), "t"), cells)):
            inner = badge(c) if k == "b" else e(c)
            if i == 0:
                inner = f'<a class="row-link" href="{e(href)}">{inner}</a>'
            out.append(f'<td class="num">{inner}</td>' if k != "b" and is_numeral(c) else f"<td>{inner}</td>")
        return '<tr class="opens-row">' + "".join(out) + "</tr>"
    if kind == "table end":
        return '</tbody></table></div><p class="none" hidden>Nothing matches the search.</p></div>'
    if kind == "dependent start":
        state = " hidden disabled" if len(parts) > 2 else ""
        return f'<fieldset data-repeat-controller="{e(parts[0])}" data-repeat-when="{e(parts[1])}"{state}>'
    if kind == "dependent end":
        return "</fieldset>"
    if kind == "choice refresh":
        return f'<button type="submit" formaction="{e(parts[0])}" formnovalidate data-repeat-refresh>Show fields</button>'
    if kind == "group start":
        return f'<div class="{e(parts[0])}">'
    if kind == "group end":
        return "</div>"
    if kind == "tabs start":                   # app.js moves between the tabs (arrow keys too) and keeps the choice
        return ('<div class="tabs"><div class="tablist" role="tablist">'
                + "".join(f'<button type="button" role="tab" aria-selected="{"true" if i == 0 else "false"}"'
                          f'{"" if i == 0 else " tabindex=\"-1\""}>{e(t)}</button>' for i, t in enumerate(parts))
                + "</div>")
    if kind == "tab start":
        return '<section class="panel" role="tabpanel"' + ("" if parts[0] else " hidden") + ">"
    if kind == "tab end":
        return "</section>"
    if kind == "tabs end":
        return "</div>"
    if kind == "fold start":
        return f'<details class="fold"><summary>{e(parts[0])}</summary><div class="fold-body">'
    if kind == "fold end":
        return "</div></details>"
    if kind == "dialog start":                 # the button that opens it, then the dialog (app.js opens it)
        return (f'<button type="button" class="opens">{icon(parts[1])}{e(parts[0])}</button>'
                f'<dialog class="dialog" aria-label="{e(parts[0])}"><header><h2>{e(parts[0])}</h2>'
                f'<button type="button" class="close" aria-label="Close">{icon("close")}</button></header>')
    if kind == "dialog end":
        return "</dialog>"
    if kind == "heading":
        return f"<h1>{icon(nth(parts, 1))}{e(parts[0])}</h1>"
    if kind == "screen name":
        return f'<h1 class="sr">{e(parts[0])}</h1>'
    if kind == "title":
        return f"<h2>{icon(nth(parts, 1))}{e(parts[0])}</h2>"
    if kind == "text":
        return f"<p>{e(parts[0])}</p>"
    if kind == "link card":                   # a card that opens the screen for its thing
        inner = app_piece("card", parts[1:])
        return f'<a class="card link-card" href="{e(parts[0])}">' + inner[len('<div class="card">'):-len("</div>")] + "</a>"
    if kind == "card":
        kinds, lines = parts[0], parts[1:]
        kinds, _, sign = kinds.partition("|")         # "tb|server": the kinds of the lines, then the icon
        if not lines:
            return f'<div class="card">{icon(sign)}</div>'
        return ('<div class="card">' + (icon(sign) if kinds[:1] == "b" else "")
                + "".join(badge(x) if k == "b" else f"<strong>{icon(sign)}{e(x)}</strong>" if i == 0 else
                          f"<span>{e(x)}</span>" for i, (k, x) in enumerate(zip(kinds.ljust(len(lines), "t"), lines)))
                + "</div>")
    if kind == "badge":
        return badge(parts[0])
    if kind in ("bar chart", "line chart", "pie chart"):
        return chart(kind, parts)
    if kind == "chart start":
        return '<figure class="chart">' + (f"<figcaption>{e(parts[0])}</figcaption>" if parts[0] else "")
    if kind == "chart end":
        return "</figure>"
    if kind == "ring":
        value, total, label = parts
        v, t = number_of(value), number_of(total)
        done = 0 if t <= 0 else int(v / t * 1000)
        done = max(0, min(done, 1000))
        dash = done * RING_LENGTH // 1000
        return ('<div class="ring"><svg viewBox="0 0 120 120" aria-hidden="true"><circle class="track" cx="60" cy="60" r="52"/>'
                f'<circle class="done" cx="60" cy="60" r="52" stroke-dasharray="{dash // 100}.{dash % 100:02d} 326.73"/>'
                f"</svg><div><b>{e(value)}</b><small>/ {e(total)}</small>"
                + (f"<span>{e(label)}</span>" if label else "") + "</div></div>")
    if kind == "stat":
        return f'<div class="stat"><span>{icon(nth(parts, 2))}{e(parts[0])}</span><b>{e(parts[1])}</b></div>'
    if kind == "picture":
        return f'<img src="{e(parts[0])}" alt="{e(nth(parts, 1))}">'
    if kind == "link":
        return f'<a class="link" href="{e(parts[1])}">{icon(nth(parts, 2))}{e(parts[0])}</a>'
    if kind == "button":
        ask = f' data-ask="{e(parts[3])}"' if len(parts) > 3 and parts[3] else ""     # app.js asks before sending
        checks = nth(parts, 4)                 # the boxes its tap uses that check themselves, or none of them
        ask += ' formnovalidate' if checks == "none" else f' data-checks="{e(checks)}"' if checks else ""
        if nth(parts, 5) == "danger":          # its tap removes the thing of its screen
            ask += ' class="danger"'
        return f'<button type="submit" formaction="{e(parts[1])}"{ask}>{icon(nth(parts, 2))}{e(parts[0])}</button>'
    if kind in ("text box", "number box", "decimal box", "password box"):
        label, name, value = parts[:3]
        typ = {"text box": "", "number box": ' type="number" inputmode="numeric"',
               "decimal box": ' type="number" inputmode="decimal" step="any"'}.get(kind)
        if kind == "password box":           # never written back into the page; a box with a length is for a new one
            rules, i, new = parts[4:], 0, False
            while i < len(rules):
                new = new or rules[i] == "letters"
                i += 2 if rules[i] in ("required", "number") else 3 if rules[i] == "like" else 4
            typ = f' type="password" autocomplete="{"new-password" if new else "current-password"}"'
            value = ""
        if kind not in ("text box", "password box") and value in ("0", "0.0"):     # an empty box, not a zero to delete first
            value = ""
        if len(parts) == 3:
            return f'<label>{e(label)}<input name="{e(name)}"{typ} value="{e(value)}"></label>'
        problem, rules, i = parts[3], parts[4:], 0             # what it checks, and the message of a wrong tap
        while i < len(rules):
            r = rules[i]
            if r == "required":
                typ += f' required data-required="{e(rules[i + 1])}"'
                i += 2
            elif r == "number":
                typ += f' data-number="{e(rules[i + 1])}"'
                i += 2
            elif r == "matching":
                typ += f' data-matching="{e(rules[i + 1])}" data-matching-message="{e(rules[i + 2])}"'
                i += 3
            elif r == "like":
                typ += f' data-like="{e(rules[i + 1])}" data-like-message="{e(rules[i + 2])}"'
                i += 3
            else:
                lo, hi = ("min", "max") if r == "from" else ("minlength", "maxlength")
                typ += f' {lo}="{e(rules[i + 1])}" {hi}="{e(rules[i + 2])}" data-range="{e(rules[i + 3])}"'
                i += 4
        typ += f' aria-describedby="m-{e(name)}"' + (' aria-invalid="true"' if problem else "")
        return (f'<label>{e(label)}<input name="{e(name)}"{typ} value="{e(value)}"></label>'
                f'<small class="problem" id="m-{e(name)}" aria-live="polite">{e(problem)}</small>')
    if kind == "routemap":
        items = []
        for label, lat, lon, link in zip(parts[::4],parts[1::4],parts[2::4],parts[3::4]):
            invalid = "" if _route_coord(lat,90) and _route_coord(lon,180) else (
                " <strong>Invalid coordinates. Latitude must be -90 to 90 and longitude -180 to 180.</strong>")
            items.append(f'<li data-lat="{e(lat)}" data-lon="{e(lon)}"><a href="{e(link)}">{e(label)}</a> '
                         f'<span>({e(lat)}, {e(lon)})</span>{invalid}</li>')
        return ('<section data-route-map aria-label="Route map and stops"><div data-route-visual hidden></div>'
                '<p data-route-note role="status" hidden></p><h2>Route stops</h2><ol>'+''.join(items)+'</ol></section>')
    if kind == "keyedpicker":
        key, selected, label, event, *options = parts
        optimistic = event.startswith("optimistic-") and os.environ.get("PLAIN_EXPERIMENTAL_OPTIMISTIC_PICKER") == "1"
        current = f'<p>Current: <strong data-picker-display>{e(selected)}</strong></p>' if optimistic else ""
        return (f'<div data-keyed-picker="{e(key)}" data-picker-event="{e(event)}">{current}<label>{e(label)} {e(key)}<select>'
                + "".join(f'<option{" selected" if selected == v else ""} value="{e(v)}">{e(v)}</option>' for v in options)
                + '</select></label><button type="button" data-picker-save>Save choice</button>'
                  '<output aria-live="polite"></output></div>')
    if kind == "choice":
        label, name, value, opts = parts[0], parts[1], parts[2], parts[3:]
        return (f'<label>{e(label)}<select name="{e(name)}">'
                + "".join(f'<option{" selected" if o == value else ""}>{e(o)}</option>' for o in opts)
                + "</select></label>")
    return ""
