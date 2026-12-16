"""From source text to canonical tokens: sentences, tokens, normalization, synonyms."""

import re
import json
import os
from dataclasses import dataclass, field

from .errors import EngError

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Lexicon:
    def __init__(self, path=os.path.join(HERE, "lexicon.json")):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.edition = data["edition"]
        self.articles = set(data["articles"])
        self.filler = set(data["filler"])
        self.label_words = set(data["label_words"])
        self.contractions = data["contractions"]
        self.numbers = data["numbers"]
        self.repeat_words = data["repeat_words"]
        self.symbols = data["symbols"]
        self.currencies = data.get("currencies", {})   # code -> {"name": "dollars", "digits": 2}
        self.phrases = {}  # tuple of words -> canonical keyword
        for kw, forms in data["words"].items():
            for form in forms:
                self.phrases[tuple(form.split())] = kw
        self.max_phrase = max(len(p) for p in self.phrases)
        # Only lengths with a matching first word can produce a synonym.
        lengths = {}
        for phrase in self.phrases:
            if phrase:
                lengths.setdefault(phrase[0], set()).add(len(phrase))
        self.phrase_lengths = {word: tuple(sorted(sizes, reverse=True)) for word, sizes in lengths.items()}
        self.phrase_starts = {p[:2] for p in self.phrases if len(p) > 1}
        self.print_forms = {p[0] for p, kw in self.phrases.items() if kw in ("PRINT", "REPLY") and len(p) == 1}
        self.single_forms = sorted(p[0] for p in self.phrases if len(p) == 1)
        self.protected = set()   # field names: never dropped as label words ("the value of a node")


@dataclass
class Tok:
    kind: str           # WORD NUM DEC STR COMMA LP RP or a canonical keyword (PRINT, IS, ...)
    value: object       # lowercase word / number / string / keyword source text
    text: str = ""      # original spelling, used for unquoted text and messages
    sym: bool = False   # operator written as a symbol (+ * >) rather than a word
    pos: int = field(default=0, compare=False)   # place in the sentence after synonyms are applied

    def __repr__(self):
        return f"{self.kind}({self.value!r})" if self.kind in ("WORD", "NUM", "DEC", "STR") else self.kind


@dataclass
class Sentence:
    text: str
    line: int
    file: str
    header_colon: bool = False  # sentence ended with ':' and the body follows on the same line


def normalize_quotes(src):
    return (src.replace("“", '"').replace("”", '"')
               .replace("‘", "'").replace("’", "'"))


def is_apostrophe(s, i):
    return 0 < i < len(s) - 1 and s[i - 1].isalnum() and s[i + 1].isalnum()


def is_comment(line):
    s = line.strip().lower()
    return s.startswith("note:") or s.startswith("#")


CONTINUE_WORDS = {"and", "or", "with", "of", "to", "by"}


def continues(text):
    """A line that ends with a comma or a joining word goes on to the next line."""
    t = text.rstrip()
    if not t or t.endswith((".", ":", '"', "'")):
        return False
    if t.endswith(","):
        return True
    words = t.lower().split()
    return words[-1] in CONTINUE_WORDS or (len(words) > 1 and words[-2:] in (["and", "then"], ["followed", "by"]))


def logical_lines(src, origins=False):
    """Source lines with long sentences joined back together; comments and empty lines dropped."""
    out = []
    for lineno, raw in enumerate(normalize_quotes(src).split("\n"), 1):
        if not raw.strip() or is_comment(raw):
            continue
        start = raw.strip().lower()
        if out and (continues(out[-1][1]) or start.startswith(("and then ", "followed by "))):
            previous = out[-1][1].rstrip()
            joined = previous + " " + raw.strip()
            if origins:
                left = len(raw) - len(raw.lstrip())
                right = len(raw.rstrip())
                mapping = out[-1][2][:len(previous)] + [None]
                mapping.extend((lineno, i + 1) for i in range(left, right))
                out[-1] = (out[-1][0], joined, mapping)
            else:
                out[-1] = (out[-1][0], joined)
        elif origins:
            out.append((lineno, raw, [(lineno, i + 1) for i in range(len(raw))]))
        else:
            out.append((lineno, raw))
    return out


def split_sentences(src, file=""):
    return _split_sentences(src, file, False)


def split_sentences_with_origins(src, file=""):
    """Pair each sentence with one physical (line, scalar column) per character.

    Coordinates are one-based; synthetic continuation spaces have no origin.
    """
    return _split_sentences(src, file, True)


def _split_sentences(src, file, origins):
    """Split source into sentences on '.', ':' and newlines, respecting quotes.

    Empty lines and comment lines ("Note: ..." or "# ...") are skipped. A line that ends
    with a comma or a joining word ("and", "and then", "or", "with", "of", "to", "by"),
    or a line that starts with "and then", continues the sentence before it.
    """
    out = []
    for logical in logical_lines(src, origins):
        lineno, raw = logical[:2]
        buf, quote, i, begin = "", None, 0, 0

        def push(colon=False):
            text = buf.strip()
            if not text:
                return
            sentence = Sentence(text, lineno, file, header_colon=colon)
            if origins:
                left = begin + len(buf) - len(buf.lstrip())
                out.append((sentence, tuple(logical[2][left:left + len(text)])))
            else:
                out.append(sentence)
        while i < len(raw):
            ch = raw[i]
            if quote:
                buf += ch
                if ch == "\\" and i + 1 < len(raw):
                    buf += raw[i + 1]       # an escaped character: \" \\ \n \t
                    i += 2
                    continue
                if ch == quote and not (quote == "'" and is_apostrophe(raw, i)):
                    quote = None
            elif ch == '"' or (ch == "'" and not (i > 0 and raw[i - 1].isalnum())):
                quote = ch
                buf += ch
            elif ch == "." and not (0 < i < len(raw) - 1 and raw[i - 1].isdigit() and raw[i + 1].isdigit()):
                push()
                buf, begin = "", i + 1
            elif ch == ":" and not (0 < i < len(raw) - 1 and raw[i - 1].isdigit() and raw[i + 1].isdigit()):
                rest = raw[i + 1:].strip().strip(".").strip()
                push(bool(rest))
                buf, begin = "", i + 1
            else:
                buf += ch
            i += 1
        if quote:
            raise EngError("A quote is opened but never closed.", lineno, file)
        push()
    return out


ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "'": "'"}


def time_of_day(s, i, j, line, file):
    """9:30 or 09:30:15, a time of day: text, like a date ("09:30")."""
    raw = s[i:j + 3]
    parts = [int(s[i:j]), int(s[j + 1:j + 3])]
    if s[j + 3:j + 4] == ":" and re.fullmatch(r"\d\d", s[j + 4:j + 6]):
        raw = s[i:j + 6]
        parts.append(int(s[j + 4:j + 6]))
    if parts[0] > 23 or any(p > 59 for p in parts[1:]):
        raise EngError(f"There is no time {raw}: hours go from 0 to 23, minutes and seconds from 0 to 59.", line, file)
    return Tok("STR", ":".join(f"{p:02d}" for p in parts), raw)


def tokenize(s, line, file=""):
    return _tokenize(s, line, file, None)


def tokenize_with_offsets(s, line, file=""):
    """Pair each raw token with zero-based scalar offsets [start, end)."""
    offsets = []
    return list(zip(_tokenize(s, line, file, offsets), offsets))


def _tokenize(s, line, file, offsets):
    toks, i = [], 0
    while i < len(s):
        start = i
        ch = s[i]
        if ch.isspace():
            i += 1
            continue
        elif ch == '"' or (ch == "'" and not (i > 0 and s[i - 1].isalnum())):
            j, text = i + 1, ""
            while j < len(s) and not (s[j] == ch and not (ch == "'" and is_apostrophe(s, j))):
                if s[j] == "\\" and j + 1 < len(s):
                    text += ESCAPES.get(s[j + 1], s[j + 1])
                    j += 2
                    continue
                text += s[j]
                j += 1
            toks.append(Tok("STR", text, s[i:j + 1]))
            i = j + 1
        elif ch.isdigit():
            j = i
            while j < len(s) and s[j].isdigit():
                j += 1
            if j - i <= 2 and s[j:j + 1] == ":" and re.fullmatch(r"\d\d", s[j + 1:j + 3]) and not s[j + 3:j + 4].isdigit():
                toks.append(time_of_day(s, i, j, line, file))
                i += len(toks[-1].text)
                if offsets is not None:
                    offsets.append((start, i))
                continue
            if j + 1 < len(s) and s[j] == "." and s[j + 1].isdigit():
                j += 1
                while j < len(s) and s[j].isdigit():
                    j += 1
                toks.append(Tok("DEC", float(s[i:j]), s[i:j]))
            else:
                toks.append(Tok("NUM", int(s[i:j]), s[i:j]))
            i = j
        elif ch.isalpha() or ch == "_":
            j = i
            while j < len(s) and (s[j].isalnum() or s[j] == "_" or
                                  (s[j] in "'-" and j + 1 < len(s) and s[j + 1].isalpha())):
                j += 1
            toks.append(Tok("WORD", s[i:j].lower(), s[i:j]))
            i = j
        elif s[i:i + 2] in (">=", "<=", "!="):
            toks.append(Tok("SYM", s[i:i + 2], s[i:i + 2]))
            i += 2
        elif ch in "+-*×/<>=%^":
            toks.append(Tok("SYM", ch, ch))
            i += 1
        elif ch == ",":
            toks.append(Tok("COMMA", ",", ","))
            i += 1
        elif ch in "()":
            toks.append(Tok("LP" if ch == "(" else "RP", ch, ch))
            i += 1
        else:
            raise EngError(f'I don\'t understand the symbol "{ch}". Put it inside quotes if it is part of a text.',
                           line, file)
        if offsets is not None:
            offsets.append((start, min(i, len(s))))
    return toks


def _inherit_offsets(token, first, last=None):
    """Copy one authored range or the hull of a transformed token group."""
    start = getattr(first, "_source_offsets", None)
    if start is not None:
        end = start if last is None else last._source_offsets
        token._source_offsets = (start[0], end[1])
    return token


def normalize(toks, lx):
    """Contractions, number words, possessives, articles and filler. Pure and deterministic."""
    out = []
    for t in toks:
        if t.kind == "WORD" and t.value in lx.contractions:
            out += [_inherit_offsets(Tok("WORD", w, w), t) for w in lx.contractions[t.value].split()]
        else:
            out.append(t)
    toks = out

    # number words: "twenty-one" -> 21, "twice" -> 2 times
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "WORD" and t.value in lx.repeat_words:
            out += [_inherit_offsets(Tok("NUM", lx.repeat_words[t.value], t.text), t),
                    _inherit_offsets(Tok("WORD", "times", "times"), t)]
            i += 1
            continue
        parts = []
        j = i
        while j < len(toks) and toks[j].kind == "WORD":
            pieces = toks[j].value.split("-")
            if pieces == ["one"] and ((j + 1 < len(toks) and toks[j + 1].value == "of") or
                                      (j > 0 and toks[j - 1].value in ("next", "this", "that", "each", "any"))):
                break  # "one of ..." picks a random value; "the next one" is not a number
            if all(p in lx.numbers for p in pieces):
                parts += pieces
                j += 1
            elif toks[j].value == "and" and parts and j + 1 < len(toks) and toks[j + 1].value in lx.numbers \
                    and parts[-1] in ("hundred", "thousand"):
                j += 1  # "one hundred and five"
            else:
                break
        if parts:
            total, cur = 0, 0
            for p in parts:
                n = lx.numbers[p]
                if n == 100:
                    cur = (cur or 1) * 100
                elif n == 1000:
                    total += (cur or 1) * 1000
                    cur = 0
                else:
                    cur += n
            out.append(_inherit_offsets(Tok("NUM", total + cur, " ".join(x.text for x in toks[i:j])), t, toks[j - 1]))
            i = j
        else:
            out.append(t)
            i += 1
    toks = out

    # possessives: "the user's score" -> one name, user.score
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "WORD" and t.value.endswith("'s") and i + 1 < len(toks) and toks[i + 1].kind == "WORD":
            base, fld = t.value[:-2], toks[i + 1]
            out.append(_inherit_offsets(Tok("WORD", f"{base}.{fld.value}", f"{t.text} {fld.text}"), t, fld))
            i += 2
        else:
            out.append(t)
            i += 1
    toks = out

    toks = [t for t in toks if not (t.kind == "WORD" and (t.value in lx.articles or t.value in lx.filler))]

    # label words: "print the word 'Hello'", "say the number 5"
    out = []
    for i, t in enumerate(toks):
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        prev = toks[i - 1] if i > 0 else None
        if t.kind == "WORD" and t.value in lx.label_words and t.value not in lx.protected and nxt is not None and (
                nxt.kind in ("STR", "NUM", "DEC") or
                (prev is not None and prev.kind == "WORD" and prev.value in lx.print_forms and nxt.kind == "WORD"
                 and (t.value, nxt.value) not in lx.phrase_starts)):
            continue
        out.append(t)
    return out


USER = "their."   # prefix of per-user variables: "their score" -> their.score


def apply_lexicon(toks, lx):
    """Map surface words and symbols to canonical keywords, longest phrase first."""
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "SYM":
            out.append(_inherit_offsets(Tok(lx.symbols[t.value], t.value, t.text, sym=True), t))
            i += 1
            continue
        if t.kind == "WORD":
            matched = False
            for n in lx.phrase_lengths.get(t.value, ()):
                if n > len(toks) - i:
                    continue
                window = toks[i:i + n]
                if all(w.kind == "WORD" for w in window):
                    key = tuple(w.value for w in window)
                    # "x is the number of items in y": "is number" is the test only when no "of" follows
                    of_next = i + n < len(toks) and toks[i + n].kind == "WORD" and toks[i + n].value == "of"
                    if key in lx.phrases and not (n == 2 and key[0] in lx.protected and key[1] == "of") and \
                            not (lx.phrases[key] in ("ISNUMBER", "ISNOTNUMBER") and of_next):
                        out.append(_inherit_offsets(Tok(lx.phrases[key], " ".join(key), " ".join(w.text for w in window)),
                                                    window[0], window[-1]))
                        i += n
                        matched = True
                        break
            if matched:
                continue
        out.append(t)
        i += 1

    # "their score": a variable that each Telegram user has separately
    merged, i = [], 0
    while i < len(out):
        t = out[i]
        if t.kind == "WORD" and t.value == "their" and i + 1 < len(out) and out[i + 1].kind == "WORD":
            other = out[i + 1]
            merged.append(_inherit_offsets(Tok("WORD", USER + other.value, f"{t.text} {other.text}"), t, other))
            i += 2
        else:
            merged.append(t)
            i += 1
    for k, t in enumerate(merged):
        t.pos = k
    return merged


def canonical(text, line, file, lx):
    return apply_lexicon(normalize(tokenize(text, line, file), lx), lx)


def show(toks):
    return " ".join(t.text or str(t.value) for t in toks)



def canonical_with_offsets(text, line, file, lx, *, after_comma=False):
    """Match canonical() with scalar ranges, optionally only the raw comma suffix."""
    raw = tokenize_with_offsets(text, line, file)
    if after_comma:
        cut = next((i for i, (token, _) in enumerate(raw) if token.kind == "COMMA"), len(raw))
        raw = raw[cut + 1:]
    tokens = []
    for token, offsets in raw:
        token._source_offsets = offsets
        tokens.append(token)
    out = []
    for token in apply_lexicon(normalize(tokens, lx), lx):
        out.append((token, token._source_offsets))
        del token._source_offsets
    return out
