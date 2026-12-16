"""Sentences -> Core IR.

Every parse function returns all successful parses (list-of-successes). This
gives the same answer as an Earley parser over the ambiguous grammar: if a
sentence has two different readings, both come back, and the compiler refuses
to guess.
"""

import difflib
import os
import re

from .core import (AddTo, Ask, Assign, Bin, Break, Builtin, Call, CallStmt, Cmp, Concat, Continue, Dec, CopyFile, DeleteFile,
                   ElseMark, EmptyMap, End, Exit, ForEach, ForRange, FuncDef, FuncSig, Handler, If, Index, IsNum,
                   ListLit, Logic, Lookup, Msg, MsgNum, Name, Num, OneOf, Persist, Print, Random, RandomItem,
                   RemoveAt, RemoveKey, RemoveValue, Repeat, Reply, Return, Reverse, Seq, Slice, Sort, Text, BoolLit, Truth,
                   Var, While, WriteFile, english, KindInfo, New, Field, Nothing, Try, Fail, ErrorText,
                   ErrorMark, Comprehension, BestBy, FromJson, Eval, Lambda, Apply, walk_expr, IsKind, Parallel,
                   ToMoney, Foreign, Background, Await, is_as_one, is_job, walk_stmts, WEEKDAYS, PERIODS)
from .app import PIECE_LIST, app_sentence, is_screen_header, lower as lower_app, new_app
from .errors import AmbiguityError, EngError
from .modules import Modules, directive
from .values import JSON_WANTS
from .syntax import (Sentence, USER, Lexicon, Tok, apply_lexicon, canonical, canonical_with_offsets, normalize,
                     show, split_sentences, split_sentences_with_origins, tokenize)

BINOPS = {"PLUS": ("+", 1), "MINUS": ("-", 1), "MUL": ("*", 2), "TIMES": ("*", 2), "DIV": ("/", 2),
          "MOD": ("%", 2), "POW": ("^", 3)}
CMPOPS = {"GT": ">", "LT": "<", "GE": ">=", "LE": "<=", "NE": "!=", "IS": "==",
          "CONTAINS": "contains", "STARTS": "starts", "PWMATCH": "password", "PATMATCH": "pattern",
          "PATFIND": "pattern_in"}
PREFIX_BUILTINS = {"LENGTH": "length", "SUM": "sum", "AVERAGE": "average", "LARGEST": "largest",
                   "SMALLEST": "smallest", "SQRT": "sqrt", "ABS": "abs", "WORDSOF": "words", "LINESOF": "lines",
                   "LETTERSOF": "letters", "CONTENTS": None, "SIN": "sin", "COS": "cos", "TAN": "tan",
                   "LOG": "log", "CODE_OF": "code", "CHAR_OF_CODE": "char", "ENV": "env", "FORM_VALUE": "form_value"}
NULLARY_BUILTINS = {"CURRENT_MOMENT": "moment_now", "CURRENT_TIME": "now", "TIMESTAMP": "timestamp", "MILLIS": "millis", "EXIT_CODE": "exit_code",
                    "REQUEST_PATH": "request_path", "REQUEST_BODY": "request_body"}
DATE_POSTFIX = {"IN_ZONE": "in_zone", "DATE_FORMAT": "date_format", "DATE_READ": "date_read"}
SPEC_WORDS = {"number": ("int",), "numbers": ("int",), "decimal": ("float",), "decimals": ("float",),
              "text": ("text",), "texts": ("text",), "word": ("text",), "words": ("text",)}
MOMENT_FIELDS = ["year", "month", "day", "hour", "minute", "second", "weekday"]
POSTFIX_BUILTINS = {"SQUARED": "squared", "ROUNDED": "round", "ROUNDUP": "round_up", "ROUNDDOWN": "round_down",
                    "UPPER": "upper", "LOWER": "lower", "TRIMMED": "trim", "ASNUMBER": "to_int",
                    "ASDECIMAL": "to_float", "ASTEXT": "to_text", "EXACTLY": "to_exact",
                    "HASHED_PW": "password_hash", "THOUSANDS": "thousands", "ASBYTES": "bytes",
                    "ASPERCENT": "percent", "COMPACT": "compact"}
INDEX_WORDS = {"item", "letter", "character"}
SLICE_WORDS = {"items", "letters", "characters"}
VALUE_MARKERS = {"find", "calculate", "compute", "get"}
PARAM_INTRO = {"a", "an", "some"}
PARAM_SELF = {"someone", "somebody"}
PLACEHOLDER = "zzparam"
UI_ONE = {"UI_HEADING": "ui_heading", "UI_PARAGRAPH": "ui_paragraph", "UI_BUTTON": "ui_button",
          "UI_FIELD": "ui_field", "UI_PASSWORD": "ui_password", "UI_LIST": "ui_list"}
# Words of the language that may also be names: commands that start a sentence. Once "set output to 5"
# makes "output" a name, "output" is read both ways, and a sentence that fits both is an error.
NAMEABLE = {"PRINT", "REPEAT", "ADD", "INC", "SUB", "DEC", "DOUBLE", "HALVE", "KEEP", "REPLY", "EXIT", "RETURN",
            "REMOVE", "SORT", "REVERSE", "ASK", "READ", "FETCH", "SEND", "WAIT", "RUN", "ANYTHING", "USE"}


def nameable(tok):
    return tok is not None and tok.kind in NAMEABLE and isinstance(tok.value, str) and tok.value[:1].isalpha() and \
        " " not in tok.value


def unique(items, key=str):
    seen, out = set(), []
    for it in items:
        k = key(it)
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out


def top_positions(toks, kinds):
    """Indexes of tokens of the given kinds that are not inside brackets."""
    out, depth = [], 0
    for i, t in enumerate(toks):
        if t.kind == "LP":
            depth += 1
        elif t.kind == "RP":
            depth -= 1
        elif depth == 0 and t.kind in kinds:
            out.append(i)
    return out


def split_top(toks, kinds):
    """Parts between the given separators outside brackets. Splitting at commas and "and", a comma right before
    "and" is one separator with it: "A, B, and C" is three parts, as "A, B and C" is."""
    parts, start = [], 0
    both = "COMMA" in kinds and "AND" in kinds
    for k in top_positions(toks, kinds):
        if k < start:   # the "and" of ", and"
            continue
        parts.append(toks[start:k])
        start = k + 2 if both and toks[k].kind == "COMMA" and k + 1 < len(toks) and toks[k + 1].kind == "AND" else k + 1
    return parts + [toks[start:]]


def strip_commas(toks):
    while toks and toks[0].kind == "COMMA":
        toks = toks[1:]
    while toks and toks[-1].kind == "COMMA":
        toks = toks[:-1]
    return toks


def is_word(tok, *values):
    return tok is not None and tok.kind == "WORD" and tok.value in values


def stmt_key(s):
    return "\n".join(s.dump("")) if hasattr(s, "dump") else str(s)


def english_stmt(s):
    if isinstance(s, Assign):
        return f"set {english(s.target)} to {english(s.expr)}"
    if isinstance(s, AddTo):
        return f"add {english(s.expr)} to {english(s.target)}"
    if isinstance(s, Print):
        return "say " + " and then ".join(english(p) for p in s.parts)
    if isinstance(s, Repeat) and len(s.body) == 1:
        return f"{english_stmt(s.body[0])}, {english(s.count, False)} times"
    if isinstance(s, CallStmt):
        return english(s.call)
    return stmt_key(s)


def ambiguity_text(readings):
    lines = [f"This sentence can mean {len(readings)} different things:"]
    lines += [f"  {i}) {r}" for i, r in enumerate(readings, 1)]
    lines.append("Please add brackets or rewrite it so that only one reading is possible.")
    return "\n".join(lines)


def describe(target):
    """A settable target in English: a name, item N of a list, or an entry of a table."""
    if target[0] == "var":
        return target[1].text
    if target[0] in ("index", "field"):
        return english(target[1])
    return f"{target[1].text} of {english(target[2])}"


def lit_match(el, tok):
    _, kind, value = el
    if tok.kind != kind:
        return False
    return tok.value == value if kind in ("WORD", "NUM") else True


# ───────────── kinds of things ─────────────

KIND_INTRO = ("a", "an", "every", "each")


def is_kind_of(words):
    """a dog is a kind of animal"""
    w = [x.lower() for x in words]
    return len(w) >= 6 and w[2] == "is" and w[3] in ("a", "an") and w[4] == "kind" and w[5] == "of"


def is_kind_decl(text):
    words = text.strip().split()
    if words and words[0].lower() in ("every", "each"):
        words = ["a"] + words[1:]
    return len(words) >= 4 and words[0].lower() in KIND_INTRO and (words[2].lower() in ("has", "have") or
                                                                   is_kind_of(words) or is_one_of(words))


def is_one_of(words):
    """a shape is either a circle or a square / a shape is one of a circle, a square and a triangle"""
    w = [x.lower() for x in words]
    return len(w) >= 5 and w[2] == "is" and (w[3] == "either" or w[3:5] == ["one", "of"])


def is_adjective_decl(text):
    """a number is even if it mod 2 is 0 / a text is an email if it matches the pattern ..."""
    w = text.strip().lower().split()
    if len(w) >= 7 and w[0] in KIND_INTRO and w[2] == "is" and w[3] in ("a", "an") and w[4] != "kind" and \
            w[5] in ("if", "when"):
        return True
    return len(w) >= 6 and w[0] in KIND_INTRO and w[2] == "is" and w[3] not in ("a", "an", "not", "the") and \
        w[4] in ("if", "when")


def adjective_header(sentence, lx, number, kinds):
    def fail(msg):
        raise EngError(msg, sentence.line, sentence.file)
    toks = canonical(sentence.text, sentence.line, sentence.file, lx)
    if toks and is_word(toks[0], "every", "each"):
        toks = toks[1:]
    if len(toks) < 5 or toks[0].kind != "WORD" or toks[1].kind != "IS" or toks[2].kind != "WORD" or \
            toks[3].kind != "IF":
        fail("Write it like: a number is even if it mod 2 is 0.")
    what, adj = toks[0], toks[2]
    sig = FuncSig(f"{adj.value}_{number}", sentence.text.strip().rstrip("."), [("param", what.value),
                  ("lit", "IS", "is"), ("lit", "WORD", adj.value)], [what.value], True, sentence.line, sentence.file)
    sig.adjective = True
    if what.value in kinds.by_name:
        sig.param_kinds = {what.value: kinds.by_name[what.value]}
    return sig


class Kinds:
    def __init__(self):
        self.by_name = {}         # "book" -> KindInfo
        self.fields = {}          # field key -> tuple of words, for every kind
        self.fields_first = {}    # first word -> field keys, in the order of self.fields
        self.by_header = {}       # (file, line) -> KindInfo

    def add(self, kind):
        kind.id = len(self.by_name)
        self.by_name[kind.name] = kind
        self.by_header[(kind.file, kind.line)] = kind
        self.register(kind)

    def register(self, kind):
        for key in kind.fields:
            if key not in self.fields:
                self.fields_first.setdefault(key.split("_")[0], []).append(key)
            self.fields[key] = tuple(key.split("_"))

    def match_field(self, toks, i):
        """Field names (longest first) whose words start at toks[i]."""
        out = []
        if i >= len(toks) or toks[i].kind != "WORD":
            return out
        for key in self.fields_first.get(toks[i].value, ()):
            words = self.fields[key]
            n = len(words)
            if all(i + k < len(toks) and is_word(toks[i + k], words[k]) for k in range(n)):
                out.append((key, i + n))
        return sorted(out, key=lambda c: -c[1])

    def display_of(self, key):
        """A field's name as the program writes it."""
        for kind in self.by_name.values():
            if key in kind.field_display:
                return kind.field_display[key]
        return key

    def depth(self, kind):
        n = 0
        while kind.parent:
            kind = self.by_name[kind.parent]
            n += 1
        return n

    def is_sub(self, kind, of):
        """kind is the kind "of", or a kind of it (a dog is an animal)."""
        while kind is not None:
            if kind.name == of.name:
                return True
            kind = self.by_name.get(kind.parent) if kind.parent else None
        return False

    def common(self, kinds):
        """The closest kind that all of these are kinds of, or None."""
        first = kinds[0]
        while first is not None:
            if all(self.is_sub(k, first) for k in kinds):
                return first
            first = self.by_name.get(first.parent) if first.parent else None
        return None


def field_list(toks, name, fail):
    """title, author and year / a temperature (decimal) / some tags (a list of texts)"""
    fields, display, specs = [], {}, {}
    parts = split_top(toks, ("COMMA", "AND"))
    parts = [p for k, p in enumerate(parts) if p or not (k and toks and k < len(parts) - 1)]   # ", and"
    for part in parts:
        spec = None
        if part and part[-1].kind == "RP" and any(t.kind == "LP" for t in part):   # "a temperature (decimal)"
            lp = max(k for k, t in enumerate(part) if t.kind == "LP")
            part, spec = part[:lp], part[lp + 1:-1]
        if len(part) > 1 and is_word(part[0], "some"):   # "some tags" is the field "tags"
            part = part[1:]
        if not part or any(t.kind != "WORD" for t in part):
            fail(f'"{show(part)}" can\'t be the name of a field: use plain words that are not part of the language.')
        key = "_".join(t.value for t in part)
        if key in fields:
            fail(f'A {name} already has a {" ".join(t.text for t in part)}.')
        fields.append(key)
        display[key] = " ".join(t.text for t in part)
        if spec is not None:
            specs[key] = spec
    return fields, display, specs


def parse_kind_decl(sentence, lx, kinds):
    """a book has a title... / a dog is a kind of animal [that has a breed]. Returns a new kind, or None
    when the sentence gives the fields of a kind already named with "is a kind of"."""
    def fail(msg):
        raise EngError(msg, sentence.line, sentence.file)
    toks = canonical(sentence.text, sentence.line, sentence.file, lx)
    if toks and is_word(toks[0], "every", "each"):
        toks = toks[1:]
    if len(toks) >= 3 and toks[0].kind == "WORD" and toks[1].kind == "IS" and \
            (is_word(toks[2], "either") or toks[2].kind == "ONEOF"):
        members, expect_name = [], True
        for t in toks[3:]:
            if expect_name and t.kind == "WORD":
                members.append(t.value)
                expect_name = False
            elif not expect_name and t.kind in ("COMMA", "AND", "OR"):
                expect_name = True
            else:
                fail("Write it like: a shape is either a circle or a square.")
        if expect_name or len(members) < 2:
            fail("Write it like: a shape is either a circle or a square.")
        name = toks[0].value
        if name in members:
            fail(f'A {name} can\'t be one of its own choices.')
        if len(set(members)) < len(members):
            fail(f'A {name} names the same kind twice.')
        if name in kinds.by_name:
            fail(f'"{name}" is already described above.')
        return KindInfo(name, toks[0].text, [], {}, line=sentence.line, file=sentence.file, members=members)
    parent = ""
    if len(toks) >= 4 and toks[0].kind == "WORD" and toks[1].kind == "IS" and is_word(toks[2], "kind") and \
            is_word(toks[3], "of"):
        if len(toks) < 5 or toks[4].kind != "WORD":
            fail("Write it like: a dog is a kind of animal.")
        parent, rest = toks[4].value, toks[5:]
        if parent == toks[0].value:
            fail(f'A {parent} can\'t be a kind of itself.')
        if rest and is_word(rest[0], "that", "which") and len(rest) > 1 and is_word(rest[1], "has", "have"):
            rest = rest[2:]
        elif rest and rest[0].kind == "AND" and len(rest) > 1 and is_word(rest[1], "has", "have"):
            rest = rest[2:]
        elif rest and is_word(rest[0], "with"):
            rest = rest[1:]
        elif rest:
            fail("Write it like: a dog is a kind of animal that has a breed and an owner.")
        field_toks = rest
    elif len(toks) >= 3 and toks[0].kind == "WORD" and is_word(toks[1], "has", "have"):
        field_toks = toks[2:]
    else:
        fail("Write it like: a book has a title, an author and a year.")
    name = toks[0].value
    fields, display, specs = field_list(field_toks, name, fail) if field_toks else ([], {}, {})
    old = kinds.by_name.get(name)
    if old is not None:
        if not parent and old.parent and not old.own:     # "a dog has a breed" after "a dog is a kind of animal"
            old.fields, old.own, old.field_display, old.field_specs = fields, list(fields), display, specs
            kinds.register(old)
            return None
        fail(f'"{name}" is already described above.')
    return KindInfo(name, toks[0].text, fields, display, line=sentence.line, file=sentence.file, field_specs=specs,
                    parent=parent, own=list(fields))


def resolve_inheritance(kinds):
    """A kind of another kind starts with all of its fields. "a kind of thing" has no parent."""
    done = set()
    for u in list(kinds.by_name.values()):          # "a shape is either a circle or a square"
        for m in u.members:
            k = kinds.by_name.get(m)
            if k is None:
                raise EngError(f'I don\'t know the kind "{m}". Describe it first, for example: a {m} has a name.',
                               u.line, u.file)
            if k.parent and k.parent != u.name:
                raise EngError(f'A {m} is already a kind of {k.parent}, so it can\'t also be one of the choices of '
                               f'a {u.name}.', u.line, u.file)
            k.parent = u.name
    for k in list(kinds.by_name.values()):
        u = kinds.by_name.get(k.parent)
        if u is not None and u.members and k.name not in u.members:
            raise EngError(f'A {u.name} is either {english_choices(u.members)}, so a {k.name} can\'t be a kind of '
                           f'it. Add it to the choices instead.', k.line, k.file)

    def full(k, chain):
        if k.name in done:
            return
        if k.parent == "thing" and "thing" not in kinds.by_name:
            k.parent = ""
        if k.parent:
            p = kinds.by_name.get(k.parent)
            if p is None:
                raise EngError(f'I don\'t know the kind "{k.parent}". Describe it first, for example: '
                               f'a {k.parent} has a name. Or write "a {k.name} is a kind of thing".', k.line, k.file)
            if p.name in chain:
                raise EngError(f'A {k.name} can\'t be a kind of {p.name}: {p.name} is already a kind of {k.name}.',
                               k.line, k.file)
            full(p, chain | {k.name})
            for key in k.fields:
                if key in p.fields:
                    raise EngError(f'A {k.name} already has a {k.field_display[key]}, because every {p.name} has one.',
                                   k.line, k.file)
            k.fields = p.fields + k.fields
            k.field_display = {**p.field_display, **k.field_display}
            k.field_specs = {**p.field_specs, **k.field_specs}
        done.add(k.name)

    for k in list(kinds.by_name.values()):
        full(k, set())
    for k in kinds.by_name.values():
        kinds.register(k)


def spec_of(toks, kinds):
    """A written type: number, decimal, text, yes/no, a book, a list of books, a table of numbers."""
    toks = [t for t in toks if not is_word(t, "a", "an")]
    if not toks:
        return None
    t = toks[0]
    if len(toks) == 1 and t.kind.startswith("CUR_"):       # a price (dollars)
        return ("money", t.kind[4:])
    if len(toks) >= 3 and toks[-2].kind == "OR" and toks[-1].kind == "NOTHING":    # text or nothing
        inner = spec_of(toks[:-2], kinds)
        return inner and (inner if inner[0] == "kind" else ("maybe", inner))
    if t.kind == "LISTOF":
        inner = spec_of(toks[1:], kinds)
        return inner and ("list", inner)
    if is_word(t, "list") and len(toks) > 1 and is_word(toks[1], "of"):
        inner = spec_of(toks[2:], kinds)
        return inner and ("list", inner)
    if is_word(t, "table") and len(toks) > 1 and is_word(toks[1], "of"):
        inner = spec_of(toks[2:], kinds)
        return inner and ("table", inner)
    if len(toks) == 2 and is_word(t, "exact") and is_word(toks[1], "number", "numbers"):
        return ("ratio",)
    if len(toks) != 1 and not (len(toks) == 3 and toks[1].text == "/"):
        return None
    words = "".join(x.text.lower() for x in toks)
    if words in ("yes/no", "boolean", "truth"):
        return ("bool",)
    if len(toks) != 1:
        return None
    w = t.text.lower()
    if w in SPEC_WORDS:
        return SPEC_WORDS[w]
    name = w[:-1] if w.endswith("s") and w[:-1] in kinds.by_name else w
    if name in kinds.by_name:
        return ("kind", kinds.by_name[name])
    return None


def resolve_field_specs(kinds):
    """Turn the written field types into specs; a field named like a kind holds that kind."""
    for k in kinds.by_name.values():
        for key, raw in list(k.field_specs.items()):
            if isinstance(raw, tuple):
                continue
            spec = spec_of(raw, kinds)
            if spec is None and len(raw) > 1 and is_word(raw[0], "required"):
                spec = spec_of(raw[1:], kinds)
                if spec is not None:
                    k.required_fields.add(key)
            if spec is None:
                raise EngError(f'I don\'t know the type "{show(raw)}". Use number, decimal, text, yes/no, '
                               f'the name of a kind, or "a list of ..." and "a table of ...".', k.line, k.file)
            k.field_specs[key] = spec
        if k.name == "moment" and k.line == 0:      # the time's own fields are numbers, even with a kind "day"
            continue
        for key in k.fields:
            if key not in k.field_specs and key in kinds.by_name:
                k.field_specs[key] = ("kind", kinds.by_name[key])


# ───────────── function headers ─────────────

def header_split(text, line, file):
    """Raw tokens of a "to ..." sentence: header words and the inline body (after the first comma)."""
    raw = tokenize(text, line, file)
    cut = next((i for i, t in enumerate(raw) if t.kind == "COMMA"), None)
    return raw[1:cut] if cut is not None else raw[1:], (raw[cut + 1:] if cut is not None else None)


PART_JOINS = {"for", "of", "with", "about", "from", "in", "on", "to", "by"}


def scoped_command(pattern):
    # Keep the qualifier in the pattern for family grouping and diagnostics.
    return (len(pattern) >= 4 and pattern[0][:2] == ("lit", "LP")
            and pattern[1][:2] == ("lit", "WORD") and pattern[2][:2] == ("lit", "RP")
            and pattern[3][:2] == ("lit", "WORD"))


def parse_header(sentence, lx, number, kinds=None, app=False):
    words, _ = header_split(sentence.text, sentence.line, sentence.file)

    def fail(msg):
        raise EngError(msg, sentence.line, sentence.file)

    params, parts, k = [], [], 0
    part = app and bool(words) and words[0].kind == "WORD" and words[0].value == "show"
    if part:        # to show a shard tile for a shard: the words after "show" name the part, its values come after
        from .app import PIECES
        k = 2 if len(words) > 1 and words[1].kind == "WORD" and words[1].value in ("a", "an", "the") else 1
        name = []
        while k < len(words) and words[k].kind == "WORD" and words[k].value not in PARAM_INTRO | PARAM_SELF | PART_JOINS:
            name.append(words[k])
            k += 1
        if not name:
            fail("A part of your own has a name after show, for example: to show a shard tile for a shard.")
        two = " ".join(w.value for w in name[:2])
        own = two in ("progress ring", "decimal box", "password box", "bar chart", "line chart", "pie chart")
        if name[0].value in PIECES or own:
            what = two if own else name[0].value
            fail(f'A {what} is a part the language has. Give yours a name of its own, for example: '
                 f'to show a shard {what} for a shard.')
        parts = [words[0]] + name
    while k < len(words):
        w = words[k]
        if w.kind == "WORD" and w.value in PARAM_INTRO and k + 1 < len(words) and words[k + 1].kind == "WORD":
            name = words[k + 1]
        elif w.kind == "WORD" and w.value in PARAM_SELF:
            name = w
            k -= 1
        else:
            parts.append(w)
            k += 1
            continue
        if apply_lexicon([Tok("WORD", name.value, name.text)], lx)[0].kind != "WORD":
            fail(f'"{name.text}" is a word the language already uses. Pick another name for this value.')
        if name.value in params:
            fail(f'"{name.text}" is used twice in this definition. Give each value its own name.')
        parts.append(Tok("WORD", f"{PLACEHOLDER}{len(params)}", name.text))
        params.append(name.value)
        k += 2
    toks = apply_lexicon(normalize(parts, lx), lx)
    returns = False
    if toks and is_word(toks[0], *VALUE_MARKERS):
        toks, returns = toks[1:], True
    elif len(toks) > 1 and is_word(toks[0], "work") and is_word(toks[1], "out"):
        toks, returns = toks[2:], True
    pattern = []
    for t in toks:
        if t.kind == "WORD" and t.value.startswith(PLACEHOLDER):
            pattern.append(("param", params[int(t.value[len(PLACEHOLDER):])]))
        else:
            pattern.append(("lit", t.kind, t.value if t.kind in ("WORD", "NUM") else t.text))
    lits = [el for el in pattern if el[0] == "lit"]
    if not lits:
        fail("A definition needs at least one word besides its values, for example: to greet someone.")
    lead = pattern[0] if pattern[0][0] == "lit" else (pattern[1] if len(pattern) > 1 else None)
    scoped = not returns and scoped_command(pattern)
    if (lead is None or lead[0] != "lit" or lead[1] != "WORD") and not part and not scoped:
        what = lead[2] if lead and lead[0] == "lit" else "?"
        fail(f'This definition starts with "{what}", which is already part of the language. '
             'Start it with a word of your own, for example: to find the area of a width and a height.')
    if pattern[0][0] == "param" and not returns:
        fail("A command has to start with a word, for example: to greet someone.")
    name = "_".join(str(el[2]) for el in lits)
    name = "".join(ch if ch.isalnum() else "_" for ch in name) + f"_{number}"
    display = " ".join(w.text for w in words)
    sig = FuncSig(name, display, pattern, params, returns, sentence.line, sentence.file)
    sig.part = part
    if kinds is not None:
        sig.param_kinds = {p: kinds.by_name[p] for p in params if p in kinds.by_name}
    return sig


def bind_templates(funcs, lx, kinds):
    """Compile alternate headers only. Calls keep the original signature and its type checks."""
    modules = funcs.modules
    for url, s, alternate, target in modules.template_headers:
        def header(phrase):
            if not phrase.strip() or any(not (ch.isalpha() or ch == " ") for ch in phrase):
                raise EngError("Use only words and spaces in a command template.", s.line, s.file)
            return parse_header(Sentence("to " + phrase, s.line, s.file), lx, 0, kinds)

        alias, original = header(alternate), header(target)
        if alias.returns or original.returns or alias.params != original.params:
            raise EngError("A template must keep the command's parameters in order.", s.line, s.file)
        matches = [sig for sig in funcs.callable() if sig.file == s.file and sig.pattern == original.pattern
                   and not (sig.returns or sig.part or sig.dispatch)
                   and (sig.file not in modules.declarations or modules.declarations[sig.file].get(sig.pattern[0][2], (False, 0))[0])]
        if len(matches) != 1:
            raise EngError(f'Expected one command "{target}" in this package file.', s.line, s.file)
        shape = tuple(el if el[0] == "lit" else ("param",) for el in alias.pattern)
        for caller in modules.package_users[url]:
            bucket = modules.templates.setdefault(caller, {}).setdefault(alias.pattern[0][2], [])
            for other, _, _, source, line in bucket:
                if shape == other:
                    raise EngError(f'Conflicting template "{alternate}": {source}:{line} and {url}:{s.line}.',
                                   s.line, s.file)
            bucket.append((shape, alias, matches[0], url, s.line))


class Funcs:
    def __init__(self):
        self.modules = Modules()
        self.constants = {}
        self.constraints = {}  # function name -> (contract kind, operation, list items)
        self.contracts = {}  # implementation name -> (declaration, result type)
        self.sigs = []
        self.by_header = {}   # (file, line) -> sig

    def add(self, sig):
        self.sigs.append(sig)
        self.by_header[(sig.file, sig.line)] = sig

    def callable(self):
        """Versions of a family are called through the family's function; adjectives only after "is"."""
        return [s for s in self.sigs if not s.member_of and not s.adjective]

    def index(self):
        """Callable functions by the word they start with (or the first word after a value), in their order."""
        if getattr(self, "_index_of", None) != len(self.sigs):
            idx = {}
            for s in self.callable():
                if s.file in self.modules.declarations:
                    continue
                where = ("prefix" if s.pattern[0][0] == "lit" else "postfix") if s.returns else "command"
                el = s.pattern[1] if where == "postfix" else s.pattern[0]
                if el[0] != "lit":
                    continue
                key = (where, el[1], el[2] if el[1] in ("WORD", "NUM") else None)
                idx.setdefault(key, []).append(s)
                if where == "command" and scoped_command(s.pattern):
                    idx.setdefault((where, "WORD", s.pattern[3][2]), []).append(s)
            self._index, self._index_of = idx, len(self.sigs)
        return self._index

    def lookup(self, where, tok):
        return self.index().get((where, tok.kind, tok.value if tok.kind in ("WORD", "NUM") else None), [])

    def prefix(self, tok, file):
        global_sigs = self.lookup("prefix", tok)
        bound = self.modules.bindings.get(file, {}).get(tok.value)
        return global_sigs + [bound] if bound and bound.returns else global_sigs

    def postfix(self, tok):
        return self.lookup("postfix", tok)

    def commands(self, tok, file=None):
        sigs = self.lookup("command", tok)
        bound = self.modules.bindings.get(file, {}).get(tok.value) if tok.kind == "WORD" else None
        return sigs + [bound] if bound and not bound.returns else sigs

    def first_words(self, file):
        return ({s.pattern[0][2] for s in self.sigs if s.pattern[0][0] == "lit" and s.file not in self.modules.declarations}
                | set(self.modules.bindings.get(file, {})))


def is_web_rule(s):
    return isinstance(s.cond, Builtin) and s.cond.name == "web_is"


def english_choices(names):
    return ", ".join(f"a {n}" for n in names[:-1]) + f" or a {names[-1]}"


def check_contracts(sentences, funcs, kinds):
    """Check unary signatures against real versions before dispatch adds wrappers."""
    body, seen = [], set()
    for s in sentences:
        parts = s.text.lower().split()
        if parts[:1] != ["contract"] or parts[2:3] != ["requires"]:
            body.append(s)
            continue
        def fail(message):
            raise EngError(message, s.line, s.file)
        if s.header_colon or not (len(parts) == 4 or (len(parts) == 6 and parts[4] == "returning"
                                                      and parts[5] in ("number", "decimal", "text"))):
            fail("Write: contract shape requires area returning number. Or: contract shape requires describe.")
        root, verb = parts[1], parts[3]
        result = parts[5] if len(parts) == 6 else ""
        if root not in kinds.by_name:
            fail(f'There is no kind "{root}" for this contract.')
        if (root, verb, bool(result)) in seen:
            fail(f'Duplicate contract for "{verb}" on "{root}".')
        seen.add((root, verb, bool(result)))
        base = kinds.by_name[root]
        versions = set()
        for sig in funcs.sigs:
            if sig.returns != bool(result) or len(sig.params) != 1:
                continue
            receiver = sig.param_kinds.get(sig.params[0])
            if not receiver or not kinds.is_sub(receiver, base):
                continue
            expected = [verb, "of"] if result else [verb]
            if (sig.pattern[-1][0] != "param" or
                    [p[2] for p in sig.pattern[:-1] if p[0] == "lit"] != expected):
                continue
            versions.add(receiver.name)
            if result:
                if sig.name in funcs.contracts and funcs.contracts[sig.name][1] != result:
                    fail(f'Conflicting contracts for "{sig.display}".')
                funcs.contracts[sig.name] = (s.text, result)
        children = [k for k in kinds.by_name.values() if k is not base and kinds.is_sub(k, base)]
        for k in children or [base]:
            if not any(kinds.is_sub(k, kinds.by_name[name]) for name in versions):
                fail(f'Contract "{s.text}" needs a version for "{k.name}".')
    return check_constraints(body, funcs, seen)


def check_constraints(sentences, funcs, contracts):
    """Bind to a single untyped parameter, not to a similarly named overload."""
    body = []
    for s in sentences:
        parts = s.text.lower().split()
        if parts[:1] != ["constraint"] or parts[2:3] != ["requires"]:
            body.append(s)
            continue
        def fail(message):
            raise EngError(message, s.line, s.file)
        items = len(parts) == 9 and parts[6:8] == ["items", "of"]
        if s.header_colon or (len(parts) != 7 and not items) or parts[5] != "for":
            fail("Write: constraint combined requires shape area for items of figures.")
        name, root, verb, param = parts[1], parts[3], parts[4], parts[-1]
        if (root, verb, True) not in contracts:
            fail(f'There is no function contract for "{verb}" on "{root}".')
        matches = [sig for sig in funcs.sigs if sig.returns and sig.params == [param]
                   and not sig.param_kinds and sig.pattern[0] == ("lit", "WORD", name)]
        if len(matches) != 1:
            fail(f'Expected one function "{name}" with an untyped parameter "{param}".')
        key = matches[0].name
        if key in funcs.constraints:
            fail(f'Duplicate constraint for "{name}".')
        funcs.constraints[key] = (root, verb, items)
    return body


def make_families(funcs, kinds):
    """Definitions with the same words for different kinds ("to describe an animal", "to describe a dog") form a
    family. A call goes to one function that picks the version for the kind the value really has."""
    groups = {}
    for sig in funcs.sigs:
        if sig.file in funcs.modules.declarations:
            continue
        key = (sig.returns, tuple(("param",) if el[0] == "param" else el for el in sig.pattern))
        groups.setdefault(key, []).append(sig)
    for members in list(groups.values()):
        if len(members) < 2:
            continue
        pos = None
        for k in range(len(members[0].params)):
            ks = [m.param_kinds.get(m.params[k]) for m in members]
            if all(ks) and len({x.name for x in ks}) == len(ks):
                pos = k
                break
        if pos is None:
            continue
        at = [m.param_kinds[m.params[pos]] for m in members]
        root = kinds.common(at)
        if root is None:
            continue
        base = next((m for m, k in zip(members, at) if k.name == root.name), members[0])
        lits = [el for el in base.pattern if el[0] == "lit"]
        name = "".join(ch if ch.isalnum() else "_" for ch in "_".join(str(el[2]) for el in lits)) + \
            f"_{len(funcs.sigs)}"
        family = FuncSig(name, base.display, base.pattern, list(base.params), base.returns, base.line, base.file)
        family.part = base.part
        family.param_kinds = {base.params[pos]: root}
        for k, p in enumerate(base.params):
            if k != pos and all(m.param_kinds.get(m.params[k]) is base.param_kinds.get(p) for m in members) and \
                    p in base.param_kinds:
                family.param_kinds[p] = base.param_kinds[p]
        order = sorted(zip(members, at), key=lambda c: -kinds.depth(c[1]))
        if root.members and root.name not in {k.name for k in at}:     # every choice must have a version
            for choice in leaf_choices(kinds, root):
                if not any(kinds.is_sub(choice, k) for k in at):
                    raise EngError(f'There is no "{family_phrase(family, pos, choice)}", and a {root.name} can be a '
                                   f'{choice.name}. Write "to {family_phrase(family, pos, choice)}, ..." or one for '
                                   f'every {root.name}.', base.line, base.file)
        family.dispatch = (pos, order, root)
        family.adjective = base.adjective
        for m in members:
            m.member_of = name
        funcs.sigs.append(family)


def leaf_choices(kinds, union):
    """The kinds a value of a one-of kind can really be: its choices, and their choices in turn."""
    out = []
    for m in union.members:
        k = kinds.by_name[m]
        out += leaf_choices(kinds, k) if k.members else [k]
    return out


def family_phrase(fam, pos, root):
    """The family's first line with the deciding value named by the common kind: find the area of a shape."""
    words = fam.display.split()
    for k, w in enumerate(words):
        if w.lower() == fam.params[pos]:
            words[k] = root.name
            if k > 0 and words[k - 1].lower() in ("a", "an"):
                words[k - 1] = "an" if root.name[:1] in "aeiou" else "a"
            break
    return " ".join(words)


def fill_families(funcs):
    """The body of a family's function: try the most specific kinds first."""
    out = []
    for fam in [s for s in funcs.sigs if s.dispatch is not None]:
        pos, order, root = fam.dispatch

        def at(node):
            node.line, node.file = fam.line, fam.file
            return node

        def var(p):
            return Var(p, p, "local", fam.name)
        what = var(fam.params[pos])
        tail = [at(Fail([Text(f'"{family_phrase(fam, pos, root)}" has no version for the kind'),
                         Builtin("kind_name", [what]), Text(".")]))]
        for member, kind in reversed(order):
            args = [FromJson(var(p), ("kind", kind)) if k == pos else var(p) for k, p in enumerate(fam.params)]
            call = Call(member, args)
            step = at(Return(call)) if fam.returns else at(CallStmt(call))
            tail = [at(If(IsKind(var(fam.params[pos]), kind), [step], tail))]
        fam.body = tail
        out.append(FuncDef(fam))
    return out


# ───────────── the parser ─────────────

class Parser:
    def __init__(self, lx, funcs, kinds=None, strict=False):
        self.strict = strict
        self.lx = lx
        self.funcs = funcs
        self.kinds = kinds or Kinds()
        self.tables = set()     # names created as tables ("the price of x is ..."); "of" after them is a lookup
        self.globals = {}       # name -> display
        self.user_vars = {}     # their.x -> display
        self.func = None        # FuncSig while parsing a body
        self.locals = {}
        self.visible = 0        # a function body sees the globals made before it: the first this many
        self.global_place = {}  # global name -> the order it was made in
        self.last_var = None    # target of "it"
        self.line = 0
        self.file = ""
        self.memo = {}
        self.frames = []        # function values being read, innermost last
        self.sentence_toks = []  # the whole sentence being read
        self.file_ids = {}      # file -> number, for the names of function values
        self.arity = {}         # name -> how many values the function value in it takes
        self.multi = []         # names of several words, in the order they appeared
        self.multi_first = {}   # first word -> those names, in the same order
        self.app = None         # an app (it has screens): its name, theme and navigation bar
        self.raw_text = ""      # the sentence as written (an app tells a text box from a number box by it)
        self.adjectives = {}    # "even" -> the functions that decide it
        self.navigation = None

    def nav(self, node, toks):
        if self.navigation is not None and toks:
            node.navigation = self.authored_span(toks, self.navigation)
        return node

    def nav_call(self, sig, args, pattern, toks):
        if self.navigation is None:
            return Call(sig, args)
        count = next((i for i, el in enumerate(pattern) if el[0] != "lit"), len(pattern))
        return self.nav(Call(sig, args), toks[:count])

    def err(self, msg):
        raise EngError(msg, self.line, self.file)

    def at(self, node):
        node.line, node.file = self.line, self.file
        return node

    # ── names ──

    def scope_of(self, name, depth=None):
        depth = len(self.frames) if depth is None else depth
        if depth:
            if name in self.frames[depth - 1]["names"]:
                return "local"
            return "local" if self.scope_of(name, depth - 1) is not None else None
        if name.startswith(USER):
            return "user" if name in self.user_vars else None
        if self.func is not None:
            if name in self.locals:
                return "local"
            return "global" if self.global_place.get(name, self.visible) < self.visible else None
        return "global" if name in self.globals else None

    def make_var(self, name, depth=None):
        depth = len(self.frames) if depth is None else depth
        if depth:
            # inside a function value: its own names, or a name from outside that it copies
            fr = self.frames[depth - 1]
            if name in fr["names"]:
                return Var(name, fr["names"][name], "local", fr["name"])
            if name not in fr["caps"]:
                outer = self.make_var(name, depth - 1)
                fr["caps"][name] = (Var(name, outer.display, "local", fr["name"]), outer)
            return Var(name, fr["caps"][name][0].display, "local", fr["name"])
        scope = self.scope_of(name, 0)
        display = {"user": self.user_vars, "local": self.locals, "global": self.globals}[scope][name]
        return Var(name, display, scope, self.func.name if scope == "local" else "")

    def define(self, tok):
        name = tok.value
        if " " in name and name not in self.multi:
            self.multi.append(name)
            self.multi_first.setdefault(name.split(" ")[0], []).append(name)
        new = self.scope_of(name) is None
        if new:
            if self.frames:
                self.frames[-1]["names"][name] = tok.text
            elif name.startswith(USER):
                self.user_vars[name] = tok.text
            elif self.func is not None:
                self.locals[name] = tok.text
            else:
                self.global_place[name] = len(self.globals)
                self.globals[name] = tok.text
        self.last_var = name
        var = self.make_var(name)
        if self.navigation is not None and new:
            var.navigation_binding = True
        return var

    def enter_function(self, sig):
        self.func = sig
        self.locals = {p: p for p in sig.params}
        self.visible = len(self.globals)
        self.saved_last = self.last_var
        self.last_var = None

    def exit_function(self):
        if self.func is not None:
            self.func = None
            self.locals = {}
            self.last_var = self.saved_last

    # ── expressions ──

    def item_list(self, toks, i):
        """Values separated by commas, "and" or "or": one of "a", "b" and "c"."""
        items = []
        while True:
            got = self.primaries(toks, i)
            if not got:
                break
            e, i = max(got, key=lambda c: c[1])
            items.append(e)
            if i < len(toks) and toks[i].kind in ("COMMA", "AND", "OR"):
                i += 1
            else:
                break
        return items, i

    def atoms(self, toks, i):
        if i >= len(toks):
            return []
        t = toks[i]
        if nameable(t) and self.scope_of(t.value) is not None:
            return [(self.nav(self.make_var(t.value), toks[i:i + 1]), i + 1)] + self.word_atoms(toks, i)
        return self.word_atoms(toks, i)

    def word_atoms(self, toks, i):
        t = toks[i]
        k = t.kind
        if k in ("TRUE", "FALSE"):
            return [(BoolLit(k == "TRUE"), i + 1)]
        if is_word(t, USER + "time") and i + 1 < len(toks) and is_word(toks[i + 1], "zone"):
            return [(Builtin("visitor_zone", []), i + 2)]
        if is_word(t, "form") and i + 1 < len(toks) and is_word(toks[i + 1], "token") and self.scope_of("form token") is None:
            return [(Builtin("form_token", []), i + 2)]
        if is_word(t, "header") and i + 1 < len(toks) and toks[i + 1].kind == "STR":
            return [(Builtin("request_header", [Text(toks[i + 1].value)]), i + 2)]
        if is_word(t, "setting") and i + 1 < len(toks) and toks[i + 1].kind == "STR":
            name = toks[i + 1].value
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                self.err('A setting needs an environment variable name, like the setting "API_KEY".')
            return [(Builtin("setting", [Text(name)]), i + 2)]
        if k == "NUM":
            return [(Num(t.value), i + 1)]
        if k == "DEC":
            return [(Dec(t.value), i + 1)]
        if k == "MINUS" and t.sym and i + 1 < len(toks) and toks[i + 1].kind in ("NUM", "DEC"):
            n = toks[i + 1]
            return [((Num if n.kind == "NUM" else Dec)(-n.value), i + 2)]
        if k == "STR":
            return [(Text(t.value), i + 1)]
        if k == "NEWLINE":
            return [(Text("\n"), i + 1)]
        if k == "MSG":
            return [(Msg(), i + 1)]
        if k == "NAME":
            return [(Name(), i + 1)]
        if k == "MSGNUM":
            return [(MsgNum(), i + 1)]
        if k == "ARGS":
            return [(Builtin("arguments", []), i + 1)]
        if k == "EMPTYLIST":
            return [(ListLit([]), i + 1)]
        if k == "EMPTYMAP":
            return [(EmptyMap(), i + 1)]
        if k == "NOTHING":
            return [(Nothing(), i + 1)]
        if k == "ERROR":
            return [(ErrorText(), i + 1)]
        if k == "ERROR_KIND":
            return [(Builtin("error_kind", []), i + 1)]
        if k in NULLARY_BUILTINS:
            return [(Builtin(NULLARY_BUILTINS[k], []), i + 1)]
        if k == "PI":
            return [(Dec(3.141592653589793), i + 1)]
        if k == "RANDOM_DEC":
            res = []
            if i + 1 < len(toks) and toks[i + 1].kind == "FROM":
                for lo, j in self.exprs(toks, i + 2):
                    if j < len(toks) and toks[j].kind in ("TO", "AND"):
                        res += [(Builtin("random_float", [lo, hi]), m) for hi, m in self.tight(toks, j + 1)]
            if not res:
                self.err("Write it like: a random decimal from 0 to 1.")
            return res
        if k.startswith("JSON_") and k[5:].lower() in JSON_WANTS:    # the text at the path "user.name" in data
            res = []
            for x, j in self.exprs(toks, i + 1):
                if is_word(toks[j] if j < len(toks) else None, "in"):
                    res += [(Builtin("json_" + k[5:].lower(), [x, d]), m) for d, m in self.tight(toks, j + 1)]
            return res
        if k == "TIME_BETWEEN":     # the days between "2026-01-01" and "2026-12-01"
            res = []
            for x, j in self.exprs(toks, i + 1):
                if j < len(toks) and toks[j].kind == "AND":
                    res += [(Builtin(toks[i].value.split()[0] + "_between", [x, y]), m) for y, m in self.tight(toks, j + 1)]
            return res
        if k == "PATALL":           # every match of the pattern "[0-9]+" in line
            res = []
            for x, j in self.exprs(toks, i + 1):
                if is_word(toks[j] if j < len(toks) else None, "in"):
                    res += [(Builtin("pattern_all", [x, t_]), m) for t_, m in self.tight(toks, j + 1)]
            return res
        if k == "POSITION":
            res = []
            for x, j in self.exprs(toks, i + 1):
                if is_word(toks[j] if j < len(toks) else None, "in"):
                    res += [(Builtin("position", [x, t_]), m) for t_, m in self.tight(toks, j + 1)]
            return res
        if k in ("FUNC_TURNS", "FUNC_TAKES"):
            return self.function_value(toks, i)
        if k in ("CFUNC", "PYFUNC"):
            return self.foreign(toks, i)
        if k in UI_ONE:              # a heading saying "Notes"
            return [(Builtin(UI_ONE[k], [x]), j) for x, j in self.tight(toks, i + 1)]
        if k == "UI_LINK":           # a link saying "Home" to "/"
            return [(Builtin("ui_link", [x, u]), m) for x, j in self.tight(toks, i + 1)
                    if j < len(toks) and toks[j].kind == "TO" for u, m in self.tight(toks, j + 1)]
        if k in ("UI_PAGE", "UI_FORM"):   # a page titled "Notes" with ...: the rest of the sentence or brackets
            res = []
            for x, j in self.tight(toks, i + 1):
                if is_word(toks[j] if j < len(toks) else None, "with") and j + 1 < len(toks):
                    rest = toks[j + 1:]
                    res += [(Builtin("ui_page" if k == "UI_PAGE" else "ui_form", [x, b]), len(toks))
                            for b in unique(self.glued_full(rest))]
            return res
        if k == "LISTOF":
            items, j = self.item_list(toks, i + 1)
            return [(ListLit(items), j)] if items else []
        if k == "ONEOF":
            items, j = self.item_list(toks, i + 1)
            if not items:
                self.err('Write it like: one of "yes", "no" and "maybe", or: one of the guests.')
            return [(RandomItem(items[0]) if len(items) == 1 else OneOf(items), j)]
        if k == "RANDOM":
            ok = i + 1 < len(toks) and toks[i + 1].kind == "FROM"
            lo = self.atoms(toks, i + 2) if ok else []
            if lo and lo[0][1] < len(toks) and toks[lo[0][1]].kind in ("TO", "AND"):
                hi = self.atoms(toks, lo[0][1] + 1)
                if hi:
                    return [(Random(lo[0][0], hi[0][0]), hi[0][1])]
            self.err('Write it like: a random number from 1 to 6.')
        if k == "REM":
            res = []
            for a, j in self.exprs(toks, i + 1):
                if j < len(toks) and toks[j].kind == "DIV":
                    res += [(Bin("%", a, b), m) for b, m in self.tight(toks, j + 1)]
            if not res:
                self.err('Write it like: the remainder of n divided by 3.')
            return res
        if k in PREFIX_BUILTINS:
            name = PREFIX_BUILTINS[k]
            return [(x if name is None else Builtin(name, [x]), j) for x, j in self.tight(toks, i + 1)]
        if k == "IT":
            if self.last_var is None:
                self.err('I don\'t know what "it" means here. Nothing has been set yet.')
            return [(self.make_var(self.last_var), i + 1)]
        if k == "LP":
            depth = 0
            for j in range(i, len(toks)):
                depth += {"LP": 1, "RP": -1}.get(toks[j].kind, 0)
                if depth == 0:
                    inner = toks[i + 1:j]
                    res = [(e, j + 1) for e in self.expr_full(inner)]
                    items = split_top(inner, ("COMMA", "AND"))
                    if len(items) > 1 and all(items):
                        parsed = [unique(self.expr_full(it)) for it in items]
                        if all(len(p) == 1 for p in parsed):
                            res.append((ListLit([p[0] for p in parsed]), j + 1))
                    res += [(e, j + 1) for e in self.whole_values(inner)]
                    if any(t.kind == "CONCAT" for t in inner):    # ("w" and then n)
                        res += [(Concat(parts), j + 1) for parts, m in self.print_args(inner, 0)
                                if m == len(inner) and len(parts) > 1]
                    return res
            self.err("A bracket is opened but never closed.")
        if k != "WORD":
            return []

        res = [(self.nav_call(sig, args, sig.pattern, toks[i:j]), j)
               for sig in self.funcs.prefix(t, self.file) for args, j in self.match(sig.pattern[1:], toks, i + 1)]
        for name in self.multi_first.get(t.value, ()):     # names of several words: unit price
            words = name.split(" ")
            if all(i + k < len(toks) and toks[i + k].kind == "WORD" and toks[i + k].value == w
                   for k, w in enumerate(words)) and self.scope_of(name) is not None:
                res.append((self.nav(self.make_var(name), toks[i:i + len(words)]), i + len(words)))
        if t.value.startswith(USER):
            self.user_vars.setdefault(t.value, t.text)   # every user starts with zero / empty
        known = self.scope_of(t.value) is not None
        if known:
            res.append((self.nav(self.make_var(t.value), toks[i:i + 1]), i + 1))
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        # Keep ordinary words and existing definitions ahead of these opt-in phrases.
        if t.value == "unicode" and not res:
            for tail, op in ((("nfc", "of"), "unicode_nfc"), (("lowercase", "of"), "unicode_lower"),
                             (("uppercase", "of"), "unicode_upper"), (("grapheme", "count", "of"), "unicode_grapheme_count")):
                end = i + 1 + len(tail)
                if end <= len(toks) and all(is_word(tok, w) for tok, w in zip(toks[i + 1:end], tail)):
                    res += [(Builtin(op, [x]), j) for x, j in self.tight(toks, end)]
                    break
        if self.file == "accounts.eng" and not res:
            if t.value in ("linknonce", "accountlinkorigin"):
                return [(Builtin("link_nonce" if t.value == "linknonce" else "account_link_origin", []), i + 1)]
            if t.value in ("linkdigest", "linkstage"):
                return [(Builtin("link_digest" if t.value == "linkdigest" else "link_stage", [x]), j) for x, j in self.tight(toks, i + 1)]
        if t.value == "new" and nxt is not None and nxt.kind == "WORD" and nxt.value in self.kinds.by_name:
            res += self.new_object(self.kinds.by_name[nxt.value], toks, i + 2)
        elif t.value == "new" and is_word(nxt, "id"):
            # a new id / a new id like "ZK-": never the same twice, sorted by when it was made
            if is_word(toks[i + 2] if i + 2 < len(toks) else None, "like"):
                res += [(Builtin("new_id_like", [x]), j) for x, j in self.tight(toks, i + 3)]
            else:
                res.append((Builtin("new_id", []), i + 2))
        if t.value not in self.tables:
            for key, j in self.kinds.match_field(toks, i):
                if is_word(toks[j] if j < len(toks) else None, "of"):
                    res += [(self.nav(Field(o, key, " ".join(x.text for x in toks[i:j])), toks[i:j]), m)
                            for o, m in self.tight(toks, j + 1)]
        if "." in t.value and not t.value.startswith(USER):
            base, _, fld = t.value.partition(".")
            if self.scope_of(base) is not None and fld in self.kinds.fields:
                res.append((Field(self.make_var(base), fld, fld.replace("_", " ")), i + 1))
        if t.value in INDEX_WORDS:
            for n, j in self.exprs(toks, i + 1):
                if is_word(toks[j] if j < len(toks) else None, "of"):
                    res += [(Index(c, n), m) for c, m in self.tight(toks, j + 1)]
        elif t.value in SLICE_WORDS:
            for a, j in self.exprs(toks, i + 1):
                if j < len(toks) and toks[j].kind == "TO":
                    for b, m in self.exprs(toks, j + 1):
                        if is_word(toks[m] if m < len(toks) else None, "of"):
                            res += [(Slice(c, a, b), p) for c, p in self.tight(toks, m + 1)]
        elif t.value in ("first", "last") and nxt is not None and (is_word(nxt, *INDEX_WORDS, "one")) and \
                is_word(toks[i + 2] if i + 2 < len(toks) else None, "of"):
            idx = Num(1) if t.value == "first" else None
            res += [(Index(c, idx), m) for c, m in self.tight(toks, i + 3)]
        elif t.value == "file" and nxt is not None:
            res += [(Builtin("file_text", [p]), j) for p, j in self.tight(toks, i + 1)]
        elif t.value == "result" and not known and t.value not in self.tables and is_word(nxt, "of") and \
                not self.funcs.prefix(t, self.file):
            res += [(Await(x), j) for x, j in self.tight(toks, i + 2)]
        if known:
            return res
        if "." in t.value:
            if not res:
                self.err(f'I don\'t know "{t.text}" yet. Set it first, for example: set {t.text} to 0.')
            return res
        if any(isinstance(e, Call) for e, _ in res):
            return res
        # A longer reading may win. Diagnose only if this fallback survives.
        literal = Text(t.text)
        if self.strict:
            names = set(self.locals) | set(self.globals)
            visible = sorted(n for n in names if self.scope_of(n) is not None)
            close = difflib.get_close_matches(t.value, visible, n=1, cutoff=0.7)
            hint = f' Did you mean "{close[0]}"?' if close else ""
            literal.strict_error = f'Unknown name "{t.text}".{hint} For text, write "{t.text}".'
        return res + [(literal, i + 1)]

    def function_value(self, toks, i):
        """a function that turns x into x times 2 / a function that takes a and b and gives back a plus b"""
        turns = toks[i].kind == "FUNC_TURNS"
        params, j = [], i + 1
        while j < len(toks) and toks[j].kind == "WORD" and not (turns and is_word(toks[j], "into")):
            params.append(toks[j])
            j += 1
            if j < len(toks) and toks[j].kind in ("COMMA", "AND"):
                j += 2 if toks[j].kind == "COMMA" and j + 1 < len(toks) and toks[j + 1].kind == "AND" else 1
            else:
                break
        ends = j < len(toks) and (is_word(toks[j], "into") if turns else toks[j].kind == "GIVES_BACK")
        if not params or not ends:
            return []     # a piece of a longer sentence, or not a function value at all
        names = {}
        for t in params:
            if t.value in names:
                self.err(f'"{t.text}" is used twice in this function. Give each value its own name.')
            if "." in t.value:
                self.err(f'"{t.text}" can\'t be the name of a value the function takes. Use one plain word.')
            names[t.value] = t.text
        fid = self.file_ids.setdefault(self.file, len(self.file_ids))
        name = f"fn.{fid}.{self.line}.{toks[i].pos}"
        # The body is the rest of the sentence, or of the brackets the function value stands in.
        # It gets a list of its own: what is read there belongs to this function.
        body = toks[j + 1:]
        if not body:
            return []
        after = body[-1].pos + 1
        if after < len(self.sentence_toks) and self.sentence_toks[after].kind != "RP":
            return []
        frame = {"name": name, "names": dict(names), "caps": {}}
        saved = self.last_var
        self.frames.append(frame)
        try:
            cands = unique(self.value_cands(body))
        finally:
            self.frames.pop()
            self.last_var = saved
        return [(self.lambda_of(frame, list(names), e), len(toks)) for e in cands]

    @staticmethod
    def lambda_of(frame, params, e):
        """A function value from what was read in frame: it copies the outside names its body uses."""
        used = []
        for x in walk_expr(e):
            if isinstance(x, Var) and x.func == frame["name"] and x.name in frame["caps"] and x.name not in used:
                used.append(x.name)
        return Lambda(frame["name"], params, e, [frame["caps"][n] for n in used])

    def in_frame(self, name, tok, toks, read):
        """Read toks as the body of a function value of one value, tok: what is worked out for each item."""
        frame = {"name": name, "names": {tok.value: tok.text}, "caps": {}}
        saved = self.last_var
        self.frames.append(frame)
        try:
            cands = unique(read(list(toks)))
        finally:
            self.frames.pop()
            self.last_var = saved
        return [self.lambda_of(frame, [tok.value], e) for e in cands]

    def parallel_values(self, toks):
        """E for every x in L [where C], at the same time / every x in L where C, at the same time"""
        fid = self.file_ids.setdefault(self.file, len(self.file_ids))
        name = f"fn.{fid}.{self.line}.{toks[-1].pos}"
        body = strip_commas(toks[:-1])
        n = len(body)
        where = top_positions(body, ("WHERE",))
        res = []
        if n > 5 and is_word(body[0], "every", "each") and body[1].kind == "WORD" and is_word(body[2], "in") and where:
            items = self.expr_full(body[3:where[0]])
            if items:
                keeps = self.in_frame(name + ".k", body[1], body[where[0] + 1:], self.conds)
                res += [Parallel(it, None, k) for it in items for k in keeps]
        fe = top_positions(body, ("FOREACH",))
        if fe and fe[0] > 0 and fe[0] + 3 < n and body[fe[0] + 1].kind == "WORD" and is_word(body[fe[0] + 2], "in"):
            p = fe[0]
            end = next((w for w in where if w > p), n)
            items = self.expr_full(body[p + 3:end])
            if items:
                values = self.in_frame(name, body[p + 1], body[:p], self.glued_full)
                keeps = self.in_frame(name + ".k", body[p + 1], body[end + 1:], self.conds) if end < n else [None]
                res += [Parallel(it, v, k) for it in items for v in values for k in keeps]
        return res

    def background_values(self, toks):
        """E, in the background: a function value of no values that a thread works out."""
        fid = self.file_ids.setdefault(self.file, len(self.file_ids))
        name = f"fn.{fid}.{self.line}.{toks[-1].pos}"
        body = strip_commas(toks[:-1])
        if not body:
            return []
        frame = {"name": name, "names": {}, "caps": {}}
        saved = self.last_var
        self.frames.append(frame)
        try:
            cands = unique(self.value_cands(list(body)))
        finally:
            self.frames.pop()
            self.last_var = saved
        return [Background(self.lambda_of(frame, [], e)) for e in cands]

    def glued_full(self, toks):
        """A value, or several glued with "and then"."""
        return [parts[0] if len(parts) == 1 else Concat(parts) for parts, j in self.print_args(toks, 0) if j == len(toks)]

    def foreign(self, toks, i):
        """the C function "cbrt" from "m" taking a decimal and giving back a decimal
        the Python function "statistics.median" taking a list of decimals and giving back a decimal"""
        lang = "C" if toks[i].kind == "CFUNC" else "Python"
        j = i + 1
        if j >= len(toks) or toks[j].kind != "STR":
            return []      # a piece of a longer sentence
        symbol, library = toks[j].value, ""
        j += 1
        if lang == "C" and j + 1 < len(toks) and toks[j].kind == "FROM" and toks[j + 1].kind == "STR":
            library = toks[j + 1].value
            j += 2
        if j >= len(toks) or not is_word(toks[j], "taking"):
            return []
        back = next((k for k in range(j + 1, len(toks)) if toks[k].kind == "GIVES_BACK"), None)
        if back is None or back + 1 >= len(toks):
            return []
        params = []
        for part in split_top(toks[j + 1:back], ("COMMA", "AND")):
            if not part:
                continue
            spec = spec_of(part, self.kinds)
            if spec is None:
                self.err(f'I don\'t know the type "{show(part)}". Use number, decimal, text, yes/no, the name of '
                         f'a kind, or "a list of ...".')
            params.append(spec)
        ret = spec_of(toks[back + 1:], self.kinds)
        if ret is None:
            self.err(f'I don\'t know the type "{show(toks[back + 1:])}". Use number, decimal, text, yes/no, the '
                     f'name of a kind, or "a list of ...".')
        if lang == "C" and any(p[0] not in ("int", "float", "text", "bool") for p in params + [ret]):
            self.err("A C function can only take and give back numbers, decimals, text and yes/no values.")
        if not params:
            return []
        if not all(ch.isalnum() or ch in "._" for ch in symbol) or not symbol or \
                not all(ch.isalnum() or ch in "._-+" for ch in library):
            self.err(f'"{symbol}" is not the name of a function: use letters, digits, "_" and ".".')
        fid = self.file_ids.setdefault(self.file, len(self.file_ids))
        name = f"ffi.{fid}.{self.line}.{toks[i].pos}"
        return [(Foreign(name, lang, symbol, library, params, ret), len(toks))]

    def apply_args(self, toks, i, count=None):
        """The values after "applied to": a, a and b, a, b and c ... The last one is read tightly."""
        res = []
        if count is None or count == 1:
            res += [([a], j) for a, j in self.tight(toks, i)]
        if count is None or count > 1:
            for a, j in self.exprs(toks, i):
                if j < len(toks) and toks[j].kind in ("COMMA", "AND"):
                    nxt = j + 2 if toks[j].kind == "COMMA" and j + 1 < len(toks) and toks[j + 1].kind == "AND" else j + 1
                    res += [([a] + more, m) for more, m in self.apply_args(toks, nxt, None if count is None else count - 1)]
        return res

    def may_be_table(self, name):
        """ "X of Y" is an entry of table X if X was made a table, or if no field or function uses that word."""
        if name in self.tables:
            return True
        return name not in self.kinds.fields and name not in self.funcs.first_words(self.file)

    def type_spec(self, toks, i):
        """What JSON text turns into: a book, a list of books, a table of numbers, a list of texts..."""
        if i >= len(toks):
            return []
        t = toks[i]
        if t.kind == "LISTOF":
            return [(("list", s), j) for s, j in self.type_spec(toks, i + 1)]
        if is_word(t, "table") and is_word(toks[i + 1] if i + 1 < len(toks) else None, "of"):
            return [(("table", s), j) for s, j in self.type_spec(toks, i + 2)]
        if t.kind == "WORD":
            if t.value in SPEC_WORDS:
                return [(SPEC_WORDS[t.value], i + 1)]
            name = t.value[:-1] if t.value.endswith("s") and t.value[:-1] in self.kinds.by_name else t.value
            if name in self.kinds.by_name:
                return [(("kind", self.kinds.by_name[name]), i + 1)]
        return []

    def new_object(self, kind, toks, i):
        """a new book [with title "Dune", author "Frank Herbert" and year 1965]"""
        res = [(New(kind, []), i)]
        if not is_word(toks[i] if i < len(toks) else None, "with"):
            return res

        def inits(j, done):
            out = []
            for key, k in self.kinds.match_field(toks, j):
                if key not in kind.fields or key in dict(done):
                    continue
                for e, m in self.exprs(toks, k):
                    now = done + [(key, e)]
                    out.append((New(kind, now), m))
                    if m < len(toks) and toks[m].kind in ("COMMA", "AND"):
                        nxt = m + 2 if toks[m].kind == "COMMA" and m + 1 < len(toks) and toks[m + 1].kind == "AND" \
                            else m + 1     # "..., and year 1965"
                        out += inits(nxt, now)
            return out
        return res + inits(i + 1, [])

    def postfixes(self, a, toks, j):
        if j >= len(toks):
            return []
        t = toks[j]
        k = t.kind
        if isinstance(a, Lambda) and k != "APPLY":   # endings after a function value belong to its body
            return []
        if k.startswith("CUR_"):                    # 5 dollars, 19.99 euros
            cur = self.lx.currencies[k[4:]]
            return [(ToMoney(a, k[4:], cur["name"], cur["digits"]), j + 1)]
        if k in POSTFIX_BUILTINS:
            return [(Builtin(POSTFIX_BUILTINS[k], [a]), j + 1)]
        if k == "JOINED_TOGETHER":
            return [(Builtin("join", [a, Text("")]), j + 1)]
        if k == "ASHTML":
            return [(Builtin("html", [a]), j + 1)]
        if k == "FILLED":
            return [(Builtin("fill", [a, m]), p) for m, p in self.tight(toks, j + 1)]
        if k == "ASJSON":
            return [(Builtin("to_json", [a]), j + 1)]
        if k in ("PADDED", "PADDED_LEFT"):
            name = "pad" if k == "PADDED" else "pad_left"
            return [(Builtin(name, [a, w]), m) for w, m in self.tight(toks, j + 1)]
        if is_word(t, "as"):
            return [(FromJson(a, spec), m) for spec, m in self.type_spec(toks, j + 1)]
        if is_word(t, "repeated"):
            return [(Builtin("repeat_text", [a, n]), m + 1) for n, m in self.exprs(toks, j + 1)
                    if m < len(toks) and toks[m].kind == "TIMES"]
        if k == "JOINED":
            return [(Builtin("join", [a, s]), m) for s, m in self.primaries(toks, j + 1)]
        if k == "DEFAULTING":                       # the phone of ana defaulting to "none"
            return [(Builtin("or_else", [a, s]), m) for s, m in self.primaries(toks, j + 1)]
        if k in ("TIME_AFTER", "TIME_BEFORE"):     # 3 days after "2026-12-01"
            name = t.value.split()[0].rstrip("s") + "s_" + t.value.split()[1]
            return [(Builtin(name, [d, a]), m) for d, m in self.tight(toks, j + 1)]
        if k in DATE_POSTFIX:                       # x in the time zone "Europe/Lisbon", x written in the format "DD.MM.YYYY"
            return [(Builtin(DATE_POSTFIX[k], [a, s]), m) for s, m in self.primaries(toks, j + 1)]
        if is_word(t, "in") and j + 2 < len(toks) and is_word(toks[j + 1], USER + "time") and is_word(toks[j + 2], "zone"):
            return [(Builtin("in_zone", [a, Builtin("visitor_zone", [])]), j + 3)]
        if k == "SPLIT":
            return [(Builtin("split", [a, s]), m) for s, m in self.primaries(toks, j + 1)]
        if k == "APPLY":
            count = self.arity.get((a.scope, a.func, a.name)) if isinstance(a, Var) else None
            return [(Apply(a, args), m) for args, m in self.apply_args(toks, j + 1, count)]
        res = []
        if is_word(t, "with") and j + 1 < len(toks) and toks[j + 1].kind == "PATALL":
            for x, m in self.exprs(toks, j + 2):     # line with every match of the pattern "x" replaced by "y"
                if m < len(toks) and toks[m].kind == "REPLACED":
                    res += [(Builtin("pattern_replace", [a, x, y]), p) for y, p in self.primaries(toks, m + 1)]
        elif is_word(t, "with"):
            for x, m in self.exprs(toks, j + 1):
                if m < len(toks) and toks[m].kind == "REPLACED":
                    res += [(Builtin("replace", [a, x, y]), p) for y, p in self.primaries(toks, m + 1)]
                if is_word(toks[m] if m < len(toks) else None, "decimals", "decimal"):
                    res.append((Builtin("decimals", [a, x]), m + 1))
        for sig in self.funcs.postfix(t):
            res += [(self.nav_call(sig, args, sig.pattern[1:], toks[j:m]), m) for args, m in self.match(sig.pattern[1:], toks, j, [a])]
        return res

    def tight(self, toks, i):
        """The value right after "of": an atom, plus table lookups. Endings like "rounded" or
        "joined with" belong to the whole phrase, not to this value."""
        key = ("t", id(toks), i)
        hit = self.memo.get(key)
        if hit is not None and hit[0] is toks:
            return hit[1]
        res = []
        todo = list(self.atoms(toks, i))
        while todo:
            a, j = todo.pop(0)
            res.append((a, j))
            if isinstance(a, Var) and j < len(toks) and is_word(toks[j], "of") and self.may_be_table(a.name):
                todo += [(Lookup(a, key_), m) for key_, m in self.tight(toks, j + 1)]
        self.memo[key] = (toks, res)
        return res

    def primaries(self, toks, i):
        key = ("p", id(toks), i)
        hit = self.memo.get(key)
        if hit is not None and hit[0] is toks:
            return hit[1]
        res = []
        todo = list(self.tight(toks, i))
        while todo:
            a, j = todo.pop(0)
            res.append((a, j))
            todo += self.postfixes(a, toks, j)
        self.memo[key] = (toks, res)
        return res

    def match(self, pattern, toks, i, args=None, tight_last=True):
        args = args or []
        if not pattern:
            return [(args, i)]
        el = pattern[0]
        if el[0] == "lit":
            if i < len(toks) and lit_match(el, toks[i]):
                return self.match(pattern[1:], toks, i + 1, args, tight_last)
            return []
        cands = self.tight(toks, i) if len(pattern) == 1 and tight_last else self.exprs(toks, i)
        res = []
        for e, j in cands:
            res += self.match(pattern[1:], toks, j, args + [e], tight_last)
        return res

    def seqs(self, toks, i):
        """All operand/operator chains starting at i: (operands, operators, end)."""
        res = []
        for a, j in self.primaries(toks, i):
            res.append(([a], [], j))
            if j < len(toks) and toks[j].kind in BINOPS:
                op, prec = BINOPS[toks[j].kind]
                for more, ops, k in self.seqs(toks, j + 1):
                    res.append(([a] + more, [(op, prec, toks[j].sym)] + ops, k))
        return res

    @staticmethod
    def trees(operands, ops):
        """All bracketings allowed by the precedence rules.

        Symbols (+ * /) follow school maths. Word operators of the same strength read
        left to right ("to the power of" reads right to left). Spoken English has no
        precedence between "plus" and "times", so "1 plus 2 times 3" keeps both
        bracketings and becomes an ambiguity error.
        """
        memo = {}

        def constrained(a, b):
            return a[1] or b[2] or a[0] == b[1]

        def build(i, j):
            if (i, j) in memo:
                return memo[(i, j)]
            if i == j:
                return [(operands[i], None)]
            res = []
            for k in range(i, j):
                op = ops[k]
                right_assoc = op[1] == 3
                for l, lt in build(i, k):
                    if isinstance(l, (New, Lambda)):    # a new thing or a function is never a number
                        continue
                    if lt and constrained(lt, op) and (lt[0] <= op[1] if right_assoc else lt[0] < op[1]):
                        continue
                    for r, rt in build(k + 1, j):
                        if isinstance(r, (New, Lambda)):
                            continue
                        if rt and constrained(rt, op) and (rt[0] < op[1] if right_assoc else rt[0] <= op[1]):
                            continue
                        res.append((Bin(op[0], l, r), (op[1], op[2])))
            memo[(i, j)] = res
            return res

        return [t for t, _ in build(0, len(operands) - 1)]

    def exprs(self, toks, i):
        key = ("e", id(toks), i)
        hit = self.memo.get(key)
        if hit is not None and hit[0] is toks:
            return hit[1]
        res = [(t, j) for operands, ops, j in self.seqs(toks, i) for t in self.trees(operands, ops)]
        self.memo[key] = (toks, res)
        return res

    def expr_full(self, toks):
        return [e for e, j in self.exprs(toks, 0) if j == len(toks)]

    # "the count of x" is a table named count ("add 1 to the count of word"); without one, it means something else
    COUNT_HINTS = {"count": "To count the items of a list, write: the number of items in {0}.",
                   "total": "To add up a list, write: the sum of {0}."}

    def hint(self, toks):
        """A way to write it, for words people use that the language reads otherwise."""
        joined = self.joined_in_fields(toks)
        if joined:
            return joined
        typo = self.misspelled(toks)
        if typo:
            return typo
        for i, t in enumerate(toks[:-2]):
            if t.kind == "WORD" and t.value in self.COUNT_HINTS and is_word(toks[i + 1], "of") and \
                    toks[i + 2].kind == "WORD" and t.value not in self.tables and t.value not in self.lx.protected \
                    and self.scope_of(t.value) is None:
                return " " + self.COUNT_HINTS[t.value].format(toks[i + 2].text)
        return ""

    def misspelled(self, toks):
        """A kind or a field written almost like one the program has: "a new shrd", "with zon", "the zon of"."""
        def close(word, pool):
            got = difflib.get_close_matches(word, sorted(pool), n=1, cutoff=0.7)
            return got[0] if got else None
        for i, t in enumerate(toks[:-1]):
            nxt = toks[i + 1]
            if is_word(t, "new") and nxt.kind == "WORD" and nxt.value not in self.kinds.by_name and \
                    nxt.value != "id":
                c = close(nxt.value, self.kinds.by_name)
                if c:
                    return f' There is no kind "{nxt.text}". Did you mean "{c}"?'
            if is_word(t, "new") and nxt.kind == "WORD" and nxt.value in self.kinds.by_name and \
                    is_word(toks[i + 2] if i + 2 < len(toks) else None, "with"):
                kind = self.kinds.by_name[nxt.value]
                start = i + 3
                for k in [p for p in top_positions(toks, ("COMMA", "AND", "TO")) if p >= start] + [len(toks)]:
                    if start < len(toks) and toks[start].kind == "WORD" and not self.kinds.match_field(toks, start):
                        c = close(toks[start].value, [f for f in kind.fields if "_" not in f])
                        if c:
                            return (f' A {kind.display} has no "{toks[start].text}". '
                                    f'Did you mean "{kind.field_display.get(c, c)}"?')
                    if k == len(toks) or toks[k].kind == "TO":
                        break
                    start = k + 1
            if t.kind == "WORD" and is_word(nxt, "of") and not self.kinds.fields_first.get(t.value) and \
                    t.value not in self.tables and self.scope_of(t.value) is None:
                c = close(t.value, [f for f in self.kinds.fields if "_" not in f])
                if c:
                    return f' There is no field "{t.text}". Did you mean "{self.kinds.display_of(c)}"?'
        return ""

    def joined_in_fields(self, toks):
        """'a new envelope with traceId "ZK-" and then n, tenant t': "and then" there joins everything before it,
        the new envelope included, so text for one field needs brackets."""
        tops = top_positions(toks, ("COMMA", "AND", "CONCAT"))
        for i, t in enumerate(toks[:-2]):
            if not (is_word(t, "new") and toks[i + 1].kind == "WORD" and toks[i + 1].value in self.kinds.by_name
                    and is_word(toks[i + 2], "with") and i in top_positions(toks, ("WORD",))):
                continue
            joins = [c for c in tops if c > i + 2 and toks[c].kind == "CONCAT"]
            if not joins:
                continue
            c = joins[0]
            start = max([i + 2] + [k for k in tops if i + 2 < k < c and toks[k].kind in ("COMMA", "AND")]) + 1
            names = self.kinds.match_field(toks, start)
            if not names or names[0][1] >= c:
                continue
            j = names[0][1]
            field = " ".join(x.text for x in toks[start:j])
            return (f' "and then" joins everything before it, the new {toks[i + 1].text} too. To join text for the '
                    f'{field}, put brackets around it: {field} ({show(toks[j:c])} and then ...).')
        return ""

    def choose(self, cands, what, toks, render=english, key=str):
        cands = unique(cands, key)
        if not cands:
            self.err(f'I couldn\'t understand {what}: "{show(toks)}".{self.hint(toks)}')
        if len(cands) > 1:
            raise AmbiguityError(ambiguity_text([render(c) for c in cands]), self.line, self.file)
        return cands[0]

    def one_expr(self, toks, what="this"):
        return self.choose(self.expr_full(toks), what, toks)

    # ── conditions ──

    def conds(self, toks):
        return unique(self.cond_or(toks))

    def cond_or(self, toks):
        res = list(self.cond_and(toks))
        for k in top_positions(toks, ("OR",)):
            for l in self.cond_and(toks[:k]):
                for r in self.cond_or(toks[k + 1:]):
                    res.append(Logic("or", [l] + (r.args if isinstance(r, Logic) and r.op == "or" else [r])))
        return res

    def cond_and(self, toks):
        res = list(self.cond_atom(toks))
        for k in top_positions(toks, ("AND",)):
            for l in self.cond_atom(toks[:k]):
                for r in self.cond_and(toks[k + 1:]):
                    res.append(Logic("and", [l] + (r.args if isinstance(r, Logic) and r.op == "and" else [r])))
        return res

    def cond_atom(self, toks):
        if not toks:
            return []
        if toks[0].kind == "NOT":
            return [Logic("not", [c]) for c in self.cond_atom(toks[1:])]
        res = []
        last = toks[-1].kind
        if last in ("KNOWN", "UNKNOWN"):
            for e in self.expr_full(toks[:-1]):
                if isinstance(e, Lookup):
                    known = Builtin("known", [e.table, e.key])
                    res.append(known if last == "KNOWN" else Logic("not", [known]))
        if last in ("ISNUMBER", "ISNOTNUMBER"):
            for e in self.expr_full(toks[:-1]):
                test = Builtin("is_number", [e])
                res.append(test if last == "ISNUMBER" else Logic("not", [test]))
        if last in ("ISNOTHING", "ISSOMETHING"):
            res += [Cmp("==" if last == "ISNOTHING" else "!=", e, Nothing()) for e in self.expr_full(toks[:-1])]
        if last == "EXISTS" and is_word(toks[0], "file"):
            res += [Builtin("file_exists", [p]) for p in self.expr_full(toks[1:-1])]
        cmps = top_positions(toks, CMPOPS)
        for k in cmps:
            # "pet is a dog": the articles are gone, so a kind's name after "is" checks the kind
            last_word = k == len(toks) - 2 and toks[k].kind in ("IS", "NE") and toks[-1].kind == "WORD"
            kind = self.kinds.by_name.get(toks[-1].value) if last_word else None
            adjs = self.adjectives.get(toks[-1].value, []) if last_word else []    # "n is even"
            # "their shards are empty": a text, list or table of length 0, unless the program says what empty is
            empty = last_word and toks[-1].value == "empty" and kind is None and not adjs
            for l in self.expr_full(toks[:k]):
                tests = ([IsKind(l, kind)] if kind is not None else []) + [Call(sig, [l]) for sig in adjs]
                tests += [Cmp("==", Builtin("length", [l]), Num(0))] if empty else []
                res += [test if toks[k].kind == "IS" else Logic("not", [test]) for test in tests]
                res += [Cmp(CMPOPS[toks[k].kind], l, r) for r in self.expr_full(toks[k + 1:])
                        if not (tests and isinstance(r, Text))]
        if not cmps and last not in ("KNOWN", "UNKNOWN", "ISNUMBER", "ISNOTNUMBER", "EXISTS", "ISNOTHING",
                                     "ISSOMETHING"):
            res += self.expr_full(toks)    # a yes/no value on its own: "if ready"
        return res

    def one_cond(self, toks):
        cands = self.conds(toks)
        if not cands:
            self.err(self.hint(toks).strip() and f'I couldn\'t understand the condition "{show(toks)}".{self.hint(toks)}'
                     or f'I couldn\'t understand the condition "{show(toks)}". '
                     'Try something like: if the score is more than 50.')
        if len(cands) > 1:
            raise AmbiguityError(ambiguity_text([english(c) for c in cands]), self.line, self.file)
        return cands[0]

    def schedule(self, toks):
        """every 5 minutes, … / every day at 03:00, … / at 03:00 every day, … / every monday at 09:00, …"""
        how = ("Write it like: every 5 minutes, … or: every day at 03:00, … or: every monday at 09:00, … "
               "(times are UTC).")
        cut = next((i for i, t in enumerate(toks) if t.kind == "COMMA"), len(toks))
        head, at = toks[:cut], ""
        if is_word(head[0], "at"):
            at, head = head[1].value, head[2:]
        elif len(head) > 2 and is_word(head[-2], "at"):
            if head[-1].kind != "STR":
                self.err(how)
            at, head = head[-1].value, head[:-2]
        if at and not re.fullmatch(r"\d\d:\d\d(:\d\d)?", at):
            self.err(f'"{at}" is not a time of day. {how}')
        words = head[1:]
        n = 1
        if words and words[0].kind == "NUM":
            n, words = words[0].value, words[1:]
            if n < 1:
                self.err(f"Every {n} … is not a schedule: the number must be at least 1. {how}")
        unit = words[0].value.lower() if len(words) == 1 and words[0].kind == "WORD" else None
        if unit is not None and unit.endswith("s") and unit[:-1] in PERIODS:
            unit = unit[:-1]
        if unit not in PERIODS and unit not in WEEKDAYS or (unit in WEEKDAYS and n != 1):
            self.err(how)
        if at and unit not in WEEKDAYS and unit != "day":
            self.err(f"A time of day goes with every day or a day of the week, not every {unit}. {how}")
        cond = Builtin("every", [Num(n), Text(unit), Text(at)])
        if cut == len(toks):
            return self.at(Handler(cond))
        return self.at(Handler(cond, [self.sentence(strip_commas(toks[cut + 1:]))]))

    def message_cond(self, toks):
        """What a "when someone sends ..." rule waits for."""
        kinds = [t.kind for t in toks]
        if kinds in (["ANYTHING"], ["MSG"]):
            return Truth()
        if kinds == ["WORD"] and toks[0].value == "number":
            return IsNum()
        if toks and toks[0].kind in ("ANYTHING", "MSG"):
            toks = toks[1:]
        if toks and toks[0].kind in ("CONTAINS", "STARTS"):
            op = CMPOPS[toks[0].kind]
            texts, j = self.item_list(toks, 1)
            if j == len(toks) and texts and all(isinstance(x, Text) for x in texts):
                tests = [Cmp(op, Msg(), x) for x in texts]
                return tests[0] if len(tests) == 1 else Logic("or", tests)
        elif toks and toks[0].kind == "STR":
            texts, j = self.item_list(toks, 0)
            if j == len(toks) and all(isinstance(x, Text) for x in texts):
                tests = [Cmp("~=", Msg(), x) for x in texts]
                return tests[0] if len(tests) == 1 else Logic("or", tests)
        self.err('I don\'t understand which messages this rule is for. For example: '
                 'when someone sends "/start", when someone sends a number, '
                 'when someone sends a message that contains "price", when someone sends anything else.')

    # ── values and targets ──

    def print_args(self, toks, i):
        res = []
        for e, j in self.exprs(toks, i):
            res.append(([e], j))
            if j < len(toks) and toks[j].kind == "CONCAT":
                res += [([e] + more, k) for more, k in self.print_args(toks, j + 1)]
                # the last part may be a whole phrase: ... and then the title of b for every b in books
                res += [([e, w], len(toks)) for w in self.whole_values(toks[j + 1:])]
        return res

    BEST = {"largest": True, "highest": True, "biggest": True, "most": True,
            "smallest": False, "lowest": False, "least": False}

    def whole_values(self, toks):
        """Expressions that take a whole phrase: every X in L where ..., E for every X in L,
        X in L with the largest K."""
        if toks and toks[-1].kind == "PARALLEL":
            return self.parallel_values(toks)
        if toks and toks[-1].kind == "BACKGROUND":
            return self.background_values(toks)
        res = []
        n = len(toks)
        if (n >= 8 and is_word(toks[0], "binary") and is_word(toks[1], "integer", "decimal")
                and is_word(toks[3], "at") and toks[6].kind == "WORD" and toks[7].kind == "STR"
                and "\0" not in toks[7].value
                and self.scope_of(toks[6].value) is not None):
            read = n == 8 and toks[5].kind == "FROM"
            write = n >= 10 and is_word(toks[5], "in") and is_word(toks[8], "with")
            if read or write:
                kind = "int" if is_word(toks[1], "integer") else "float"
                name = "buffer_" + ("read_" if read else "write_") + kind
                for width in self.expr_full(toks[2:3]):
                    for i in self.expr_full(toks[4:5]):
                        args = [self.make_var(toks[6].value), width, i, Text(toks[7].value)]
                        res += [Builtin(name, args)] if read else [Builtin(name, args + [v]) for v in self.expr_full(toks[9:])]

        if (n >= 3 and os.environ.get("PLAIN_EXPERIMENTAL_SOCKETS") == "1"
                and is_word(toks[0], "socket")):
            op = toks[1].value
            arity = {"listen": 1, "connect": 2, "accept": 2, "udp": 1, "port": 1,
                     "peer": 1, "close": 1, "send": 3, "datagram": 4, "receive": 3}.get(op)
            if arity:
                chunks = split_top(toks[2:], ("COMMA",))
                if len(chunks) != arity:
                    self.err(f"Socket {op} needs {arity} arguments.")
                return [Builtin("sock_" + op, [self.one_expr(chunk, "the socket argument") for chunk in chunks])]

        if (n >= 11 and is_word(toks[0], "c") and is_word(toks[1], "packet")
                and toks[2].kind == "STR" and toks[3].kind == "FROM" and toks[4].kind == "STR"
                and is_word(toks[5], "with")):
            symbol, library = toks[2].value, toks[4].value
            if (not re.fullmatch(r"plain_packet_[A-Za-z0-9_]+", symbol)
                    or symbol.endswith("_release") or not re.fullmatch(r"[A-Za-z0-9_]+", library)):
                self.err("A C packet needs a plain_packet_ function name and a simple library name.")
            for args, end in self.apply_args(toks, 6, 3):
                if end == n:
                    tag, scale, data = args
                    res.append(Builtin("c_packet", [data, tag, scale, Text(symbol), Text(library)]))
        # Contextual phrases: byte, bytes and buffer remain ordinary names.
        if n >= 5 and all(is_word(t, w) for t, w in zip(toks, ("byte", "buffer", "of", "size"))):
            res += [Builtin("buffer_new", [size]) for size in self.expr_full(toks[4:])]
        if (n in (4, 6) and is_word(toks[-2], "of") and toks[-1].kind == "WORD"
                and self.scope_of(toks[-1].value) is not None):
            if n == 4 and is_word(toks[0], "byte"):
                res += [Builtin("buffer_get", [self.make_var(toks[-1].value), i]) for i in self.expr_full(toks[1:2])]
            if n == 6 and is_word(toks[0], "bytes") and toks[2].kind == "TO":
                res += [Builtin("buffer_slice", [self.make_var(toks[-1].value), a, b])
                        for a in self.expr_full(toks[1:2]) for b in self.expr_full(toks[3:4])]
        where = [p for p in top_positions(toks, ("WHERE",))]
        # every book in the books where the year of book is more than 1960
        if n > 5 and is_word(toks[0], "every", "each") and toks[1].kind == "WORD" and is_word(toks[2], "in") and where:
            w = where[0]
            items = self.expr_full(toks[3:w])
            if items:
                var = self.define(toks[1])
                res += [Comprehension(var, it, None, c) for it in items for c in self.conds(toks[w + 1:])]
        # the title of book for every book in the books [where ...]
        fe = top_positions(toks, ("FOREACH",))
        if fe and fe[0] > 0 and fe[0] + 3 < n and toks[fe[0] + 1].kind == "WORD" and is_word(toks[fe[0] + 2], "in"):
            p = fe[0]
            end = next((w for w in where if w > p), n)
            items = self.expr_full(toks[p + 3:end])
            if items:
                var = self.define(toks[p + 1])
                conds = self.conds(toks[end + 1:]) if end < n else [None]
                res += [Comprehension(var, it, e, c) for it in items for e in self.expr_full(toks[:p]) for c in conds]
        # the book in the books with the largest year
        if n > 5 and toks[0].kind == "WORD" and is_word(toks[1], "in"):
            for p in range(3, n - 2):
                if is_word(toks[p], "with") and toks[p + 1].kind == "WORD" and toks[p + 1].value in self.BEST:
                    items = self.expr_full(toks[2:p])
                    if items:
                        var = self.define(toks[0])
                        res += [BestBy(var, it, k, self.BEST[toks[p + 1].value]) for it in items
                                for k in self.key_of(var, toks[p + 2:])]
        return res

    def key_of(self, var, toks):
        """A sort key: a field name ("by year") or an expression about the item ("by the length of each")."""
        fields = [k for k, j in self.kinds.match_field(toks, 0) if j == len(toks)]
        if fields:
            return [Field(var, fields[0], " ".join(t.text for t in toks))]
        return self.expr_full(toks)

    def value_cands(self, toks):
        cands = [parts[0] if len(parts) == 1 else Concat(parts)
                 for parts, j in self.print_args(toks, 0) if j == len(toks)]
        cands += self.whole_values(toks)
        items = split_top(toks, ("COMMA", "AND"))
        if len(items) > 1 and all(items):
            parsed = [unique(self.expr_full(it)) for it in items]
            if all(len(p) == 1 for p in parsed):
                cands.append(ListLit([p[0] for p in parsed]))
        if top_positions(toks, CMPOPS) or toks[-1].kind in ("KNOWN", "UNKNOWN", "ISNUMBER", "ISNOTNUMBER",
                                                           "EXISTS", "ISNOTHING", "ISSOMETHING"):
            cands += [c for c in self.conds(toks) if not isinstance(c, (Num, Dec, Text, Var))]
        return cands

    def value(self, toks):
        if not toks:
            self.err("Something is missing after the name: what should it be?")
        return self.choose(self.value_cands(toks), "the value", toks)

    def targets(self, toks):
        """What can be set: a name, item N of a list, or an entry of a table."""
        res = []
        if len(toks) == 1 and toks[0].kind == "WORD" and "." in toks[0].value and \
                not toks[0].value.startswith(USER) and self.scope_of(toks[0].value.partition(".")[0]) is not None \
                and toks[0].value.partition(".")[2] in self.kinds.fields:
            base, _, fld = toks[0].value.partition(".")
            return [("field", Field(self.make_var(base), fld, fld.replace("_", " ")))]
        if len(toks) > 1 and all(t.kind == "WORD" and "." not in t.value and t.value not in ("of", "in", "with")
                                 for t in toks) and \
                toks[0].value not in INDEX_WORDS | SLICE_WORDS | {"first", "last", "file", "new", "every", "each"}:
            res.append(("var", Tok("WORD", " ".join(t.value for t in toks), " ".join(t.text for t in toks))))
        if len(toks) == 1 and nameable(toks[0]):
            res.append(("var", Tok("WORD", toks[0].value, toks[0].text)))
        if len(toks) == 1 and toks[0].kind in ("WORD", "IT"):
            t = toks[0]
            if t.kind == "IT":
                if self.last_var is None:
                    self.err('I don\'t know what "it" means here. Nothing has been set yet.')
                t = Tok("WORD", self.last_var, self.make_var(self.last_var).display)
            res.append(("var", t))
        if toks and toks[0].kind == "WORD" and len(toks) > 2 and is_word(toks[1], "of") and \
                toks[0].value not in INDEX_WORDS | {"first", "last", "file"} and self.may_be_table(toks[0].value):
            res += [("key", toks[0], key) for key in self.expr_full(toks[2:])]
        if toks and toks[0].kind == "WORD" and self.kinds.match_field(toks, 0):
            res += [("field", e) for e in self.expr_full(toks) if isinstance(e, Field)]
        if toks and is_word(toks[0], *INDEX_WORDS, "first", "last"):
            res += [("index", e) for e in self.expr_full(toks) if isinstance(e, Index)]
        return res

    def make_target(self, target, value_stmt):
        """Turn a chosen target into statements; a new table is created on first use."""
        if target[0] == "var":
            return value_stmt(self.define(target[1]))
        if target[0] in ("index", "field"):
            return value_stmt(target[1])
        tok, key = target[1], target[2]
        self.tables.add(tok.value)
        if self.scope_of(tok.value) is None:
            # a new table: every name starts out empty, so the first entry just goes in
            return value_stmt(Lookup(self.define(tok), key))
        return value_stmt(Lookup(self.make_var(tok.value), key))

    # ── statements ──

    @staticmethod
    def authored_span(toks, origins):
        offsets, physical = origins
        start = offsets[toks[0].pos][0]
        end = offsets[toks[-1].pos][1]
        first, last = physical[start], physical[end - 1]
        return (first, (last[0], last[1] + 1)) if first is not None and last is not None else None

    def authored_if(self, node, condition_toks, origins):
        if isinstance(node, If) and origins is not None:
            span = self.authored_span(condition_toks, origins)
            if span is not None:
                node.authored_if = span
        return self.at(node)

    def sentence(self, toks, origins=None, *, legacy_origins=True):
        """Parse one sentence. Returns a statement, a block header, End or ElseMark."""
        self.memo = {}
        if not toks:
            return None
        if self.app is not None:     # in an app, "their name" is what a visitor typed, not a bot user's name
            toks = [Tok("WORD", USER + "name", t.text, pos=t.pos) if t.kind == "NAME" and t.value == "their name"
                    else t for t in toks]
        k = toks[0].kind
        if k == "END" and len(toks) == 1:
            return End()
        if len(toks) >= 3 and is_word(toks[0], "app", "site") and is_word(toks[1], "uses") and is_word(toks[2], "https"):
            if len(toks) != 9 or not is_word(toks[3], "with") or not is_word(toks[4], "certificate") or \
                    toks[5].kind != "STR" or toks[6].kind != "AND" or not is_word(toks[7], "key") or toks[8].kind != "STR":
                self.err('Write it like: the app uses HTTPS with the certificate "cert.pem" and the key "key.pem".')
            return self.at(Eval(Builtin("https", [Text(toks[5].value), Text(toks[8].value)])))
        if self.app is not None:                 # an app: screens, taps, parts and the app as a whole
            got = app_sentence(self, toks)
            if got == "done":
                return None
            if got is not None:
                return got
            if k == "PRINT" and re.match(r"\s*show\s+(a|an)\s", self.raw_text, re.IGNORECASE) and \
                    re.match(r"\s*show\b", self.raw_text, re.IGNORECASE):
                what = re.match(r'\s*show\s+(a|an)\s+([^"]*?)\s*(?:"|\.?\s*$)', self.raw_text, re.IGNORECASE)
                self.err(f"I don't know how to show {what.group(1).lower()} {what.group(2).lower()}. "
                         f"The parts of a screen are: {PIECE_LIST}." if what and what.group(2) else
                         f"I don't know how to show that. The parts of a screen are: {PIECE_LIST}.")
        if k == "WORD" and len(toks) > 1 and (toks[0].value == "every" or (
                toks[0].value == "at" and toks[1].kind == "STR" and re.fullmatch(r"\d\d:\d\d(:\d\d)?", toks[1].value)
                and len(toks) > 2 and is_word(toks[2], "every"))):
            return self.schedule(toks)
        if k in ("ON_OPEN", "ON_POST"):           # when someone opens "/notes"
            commas = top_positions(toks, ("COMMA",))
            end = commas[0] if commas else len(toks)
            if end < 2 or toks[1].kind != "STR" or not toks[1].value.startswith("/") or \
                    (end > 2 and (k != "ON_POST" or not is_word(toks[2], "verifying"))):
                self.err('Write it like: when someone opens "/notes", or: when someone posts to "/notes/add".')
            cond = Builtin("web_is", [Text("GET" if k == "ON_OPEN" else "POST"), Text(toks[1].value)])
            if end > 2:
                if end < 8 or \
                        not is_word(toks[3], "signature") or not is_word(toks[4], "in") or \
                        toks[5].kind != "STR" or not re.fullmatch(r"[A-Za-z0-9-]+", toks[5].value) or \
                        not is_word(toks[6], "with"):
                    self.err('Write a signed POST like: when someone posts to "/hooks" verifying the signature in "X-Signature" with key.')
                cond.args.extend([Text(toks[5].value), self.one_expr(toks[7:end], "the signature key")])
            if not commas:
                return self.at(Handler(cond))
            return self.at(Handler(cond, [self.sentence(strip_commas(toks[end + 1:]))]))
        if k == "ON_MESSAGE":
            cut = next((i for i, t in enumerate(toks)
                        if t.kind == "COMMA" and not (i + 1 < len(toks) and toks[i + 1].kind == "STR")), None)
            cond = self.message_cond(toks[1:cut])
            if cut is None:
                return self.at(Handler(cond))
            return self.at(Handler(cond, [self.sentence(strip_commas(toks[cut + 1:]))]))
        if k == "OTHERWISE":
            rest = strip_commas(toks[1:])
            # Record the physical child, not the wrapper or legacy points.
            return ElseMark(self.sentence(rest, origins, legacy_origins=False) if rest else None)
        if k == "TRY" and len(toks) == 1:
            node = self.at(Try())
            if origins is not None:
                span = self.authored_span(toks, origins)
                if span is not None:
                    node.authored_try = span
            return node
        if k == "TRY_TO":
            pos = next((i for i, t in enumerate(toks) if t.kind == "ON_ERROR"), None)
            body = toks[1:pos] if pos is not None else toks[1:]
            while body and body[-1].kind in ("COMMA", "AND"):
                body = body[:-1]
            # Only the existing authored statement roles of the physical
            # child sentences; the inline wrapper and legacy points stay out.
            handler = [self.sentence(strip_commas(toks[pos + 1:]), origins,
                                     legacy_origins=False)] if pos is not None else None
            return self.at(Try([self.sentence(strip_commas(body), origins, legacy_origins=False)], handler))
        if k == "ON_ERROR":
            rest = strip_commas(toks[1:])
            if len(rest) == 3 and is_word(rest[1], "as") and rest[2].kind == "WORD" and "." not in rest[2].value:
                kind = self.kinds.by_name.get(rest[0].value)
                if kind is None:
                    self.err("A typed error handler needs a declared kind.")
                binding = Assign(self.define(rest[2]), Builtin("catch_record", [Text(kind.name)]))
                return ErrorMark(self.at(binding))
            return ErrorMark(self.sentence(rest, origins, legacy_origins=False) if rest else None)
        if k == "FAIL":
            if len(toks) >= 4 and toks[1].kind == "STR" and is_word(toks[2], "carrying"):
                value = self.one_expr(toks[3:], "the error payload")
                return self.at(Eval(Builtin("raise_record", [Text(toks[1].value), value])))
            authored_toks = toks
            kind = ""
            if len(toks) > 3 and is_word(toks[-2], "as") and toks[-1].kind == "STR":    # fail with "..." as "payment"
                kind, toks = toks[-1].value, toks[:-2]
            parts = self.choose([ps for ps, j in self.print_args(toks, 1) if j == len(toks)], "the error message",
                                toks[1:], key=lambda ps: ", ".join(map(str, ps)))
            node = self.at(Fail(parts, kind))
            if origins is not None:
                span = self.authored_span(authored_toks, origins)
                if span is not None:
                    node.authored_fail = span
            return node
        if k in ("IF", "WHILE"):
            cut = next(iter(top_positions(toks, ("COMMA", "THEN"))), None)
            cond = self.one_cond(toks[1:cut])
            body = [] if cut is None else [self.sentence(strip_commas(toks[cut + 1:]), origins,
                                                         legacy_origins=legacy_origins)]
            if k == "IF":
                return self.authored_if(If(cond, body), toks[:cut], origins if legacy_origins else None)
            node = self.at(While(cond, body))
            if origins is not None:
                span = self.authored_span(toks[:cut], origins)
                if span is not None:
                    node.authored_while = span
            return node
        if k == "FOREACH":
            node = self.for_each(toks, origins)
            if origins is not None and isinstance(node, (ForEach, ForRange)):
                cut = next(iter(top_positions(toks, ("COMMA",))), len(toks))
                span = self.authored_span(toks[:cut], origins)
                if span is not None:
                    if isinstance(node, ForRange):
                        node.authored_for_range = span
                    else:
                        node.authored_for_each = span
            return node
        guard = next((i for i, t in enumerate(toks) if t.kind == "IF" and i > 0), None)
        if guard is not None:
            body = self.sentence(strip_commas(toks[:guard]), origins, legacy_origins=legacy_origins)
            return self.authored_if(If(self.one_cond(toks[guard + 1:]), [body]), toks[guard:],
                                    origins if legacy_origins else None)
        if k == "REPEAT":
            node = self.repeat(toks, origins)
            if origins is not None and isinstance(node, Repeat):
                times = next(i for i, tok in enumerate(toks) if tok.kind == "TIMES")
                span = self.authored_span(toks[:times + 1], origins)
                if span is not None:
                    node.authored_repeat = span
            elif origins is not None and isinstance(node, While) and toks[1].kind == "UNTIL":
                cut = next(iter(top_positions(toks, ("COMMA",))), len(toks))
                span = self.authored_span(toks[:cut], origins)
                if span is not None:
                    node.authored_until = span
            return node
        if k == "KEEP":
            stop = next((i for i, t in enumerate(toks) if t.kind in ("UNTIL", "WHILE")), None)
            if stop is None:
                self.err('Say when to stop, for example: keep doubling x until it is more than 100.')
            body = self.simple(strip_commas(toks[1:stop]), origins)
            cond = self.one_cond(toks[stop + 1:])
            if toks[stop].kind == "UNTIL":
                cond = Logic("not", [cond])
            return self.at(While(cond, [body]))
        if k in ("BREAK", "CONTINUE", "EXIT") and len(toks) == 1:
            node = self.at({"BREAK": Break, "CONTINUE": Continue, "EXIT": Exit}[k]())
            if origins is not None and isinstance(node, (Break, Continue)):
                span = self.authored_span(toks, origins)
                if span is not None:
                    setattr(node, "authored_break" if isinstance(node, Break) else "authored_continue", span)
            return node
        if k == "RETURN":
            node = self.at(Return(self.value(toks[1:]) if len(toks) > 1 else None))
            if origins is not None and legacy_origins:
                span = self.authored_span(toks, origins)
                if span is not None:
                    node.authored_return = span
            return node
        node = self.simple(toks, origins)
        if origins is not None:
            kind = None
            if k == "PRINT" and isinstance(node, Print):
                kind = "print"
            elif k == "PRINT" and isinstance(node, WriteFile) and not node.append:
                kind = "write_file"
            elif k == "ADD" and isinstance(node, WriteFile) and node.append:
                kind = "append_file"
            elif isinstance(node, CopyFile) and is_word(toks[0], "copy") and is_word(toks[1], "file"):
                kind = "copy_file"
            elif (k == "READ" and len(toks) > 1 and is_word(toks[1], "file")
                  and isinstance(node, Assign) and isinstance(node.expr, Builtin)
                  and node.expr.name == "file_text"):
                kind = "read_file"
            # Only an explicit SET whose chosen target is a record field.
            # Implicit IS, arithmetic updates, indices and table keys are distinct.
            elif k == "SET" and isinstance(node, Assign) and isinstance(node.target, Field):
                kind = "set_field"
            # Numeric updates and special SET forms may also produce Assign.
            elif (k == "SET" and len(toks) >= 4 and toks[1].kind == "WORD"
                  and toks[2].kind == "TO" and isinstance(node, Assign)):
                kind = "assign"
            elif k == "REMOVE" and isinstance(node, DeleteFile):
                kind = "delete_file"
            elif k == "REMOVE" and isinstance(node, (RemoveAt, RemoveKey, RemoveValue)):
                kind = "remove"
            elif k == "SORT" and isinstance(node, Sort):
                kind = "sort"
            elif k == "REVERSE" and isinstance(node, Reverse):
                kind = "reverse"
            elif (k == "DOUBLE" and len(toks) == 2 and isinstance(node, Assign)
                  and isinstance(node.target, Var) and isinstance(node.expr, Bin)
                  and node.expr.op == "*" and isinstance(node.expr.right, Num) and node.expr.right.value == 2):
                kind = "double"
            elif (k == "HALVE" and len(toks) == 2 and toks[1].kind == "WORD"
                  and isinstance(node, Assign) and isinstance(node.target, Var)
                  and isinstance(node.expr, Bin) and node.expr.op == "/"
                  and isinstance(node.expr.right, Num) and node.expr.right.value == 2):
                kind = "halve"
            elif (k == "WAIT" and isinstance(node, Eval) and isinstance(node.expr, Builtin)
                  and node.expr.name == "wait"):
                kind = "wait"
            elif (len(toks) >= 3 and is_word(toks[0], "cancel") and is_word(toks[1], "pending")
                  and isinstance(node, Eval) and isinstance(node.expr, Builtin)
                  and node.expr.name == "cancel_pending"):
                kind = "cancel_pending"
            elif isinstance(node, CallStmt):
                # Command matching selected a whole statement, not a value call.
                kind = "call"
            elif k == "ADD" and isinstance(node, AddTo):
                # Typed coverage distinguishes list and scalar numeric AddTo.
                kind = "add_candidate"
            if kind is not None:
                span = self.authored_span(toks, origins)
                if span is not None:
                    setattr(node, f"authored_{kind}", span)
        return node

    def repeat(self, toks, origins=None):
        if len(toks) == 4 and is_word(toks[1], "as") and toks[2].kind == "NUM" and toks[2].value == 1 and \
                is_word(toks[3], "change", "changes"):
            # do the following as one change: if anything in it fails, every change it made is undone
            return self.at(Try([], [self.at(Eval(Builtin("as_one_undo", [])))]))
        stop = next((i for i, t in enumerate(toks) if t.kind in ("UNTIL", "WHILE")), None)
        if stop is not None and stop == 1:
            cut = next(iter(top_positions(toks, ("COMMA",))), None)
            cond = self.one_cond(toks[2:cut])
            if toks[1].kind == "UNTIL":
                cond = Logic("not", [cond])
            rest = strip_commas(toks[cut + 1:]) if cut is not None else []
            # Only the explicit UNTIL form carries the original body offsets.
            # REPEAT WHILE and legacy IF/RETURN sites keep their old shape.
            body_origins = origins if toks[1].kind == "UNTIL" else None
            return self.at(While(cond, [self.sentence(rest, body_origins, legacy_origins=False)] if rest else []))
        t = next((i for i, t in enumerate(toks) if t.kind == "TIMES"), None)
        if t is None:
            self.err('Say how many times, for example: repeat 3 times, or: do the following until x is 10.')
        count = self.one_expr(toks[1:t], "how many times to repeat")
        rest = strip_commas(toks[t + 1:])
        # These body tokens retain offsets into the original physical sentence.
        # Statement preview can use them; don't add legacy IF or RETURN rows.
        return self.at(Repeat(count, [self.sentence(rest, origins, legacy_origins=False)] if rest else []))

    def for_each(self, toks, origins=None):
        if any(t.kind == "PARALLEL" for t in toks):
            self.err("Only a value can be worked out at the same time, not a group of commands. Write it like: "
                     "set pages to the page at link for every link in links, at the same time.")
        cut = next(iter(top_positions(toks, ("COMMA",))), None)
        head = toks[:cut] if cut is not None else toks
        if len(head) > 1 and nameable(head[1]):
            head = [head[0], Tok("WORD", head[1].value, head[1].text)] + list(head[2:])
        if len(head) < 4 or head[1].kind != "WORD":
            self.err('Write it like: for every guest in the guests, or: for every n from 1 to 10.')
        if is_word(head[2], "in"):
            src = head[3:]
            if top_positions(src, ("WHERE",)):      # for every s in shards where ...: the ones that are
                src = [Tok("WORD", "every", "every")] + list(head[1:])
            items = self.choose(self.expr_full(src) + self.whole_values(src), "what to go through", src)
            node = ForEach(None, items)
        elif head[2].kind == "FROM":
            to = top_positions(head, ("TO",))
            if not to:
                self.err('Write it like: for every n from 1 to 10.')
            said_down = is_word(head[to[0] - 1], "down")
            start = self.one_expr(head[3:to[0] - said_down], "where to start")
            end = self.one_expr(head[to[0] + 1:], "where to stop")
            written = isinstance(start, Num) and isinstance(end, Num) and start.value > end.value
            node = ForRange(None, start, end, down=said_down or written)
        else:
            self.err('Write it like: for every guest in the guests, or: for every n from 1 to 10.')
        node.var = self.define(head[1])
        self.at(node)
        if cut is not None:
            # Both selected FOR forms retain the physical suffix. Only
            # statement points are added here, not legacy IF or RETURN sites.
            node.body = [self.sentence(strip_commas(toks[cut + 1:]), origins, legacy_origins=False)]
        return node

    def http_options(self, toks):
        commas = top_positions(toks, ("COMMA",))
        cut = next((i for i in commas if i + 1 < len(toks) and (
            is_word(toks[i + 1], "waiting", "trying") or
            (i + 2 < len(toks) and is_word(toks[i + 1], "with") and is_word(toks[i + 2], "header")))), None)
        if cut is None:
            return toks, []
        timeout, attempts = None, None
        header = []
        for clause in split_top(toks[cut + 1:], ("COMMA",)):
            if (len(clause) == 5 and all(is_word(clause[i], word) for i, word in enumerate(("waiting", "at", "most")))
                    and clause[3].kind == "NUM" and is_word(clause[4], "second", "seconds")):
                if timeout is not None or not 1 <= clause[3].value <= 60:
                    self.err("Write one request time limit from 1 to 60 seconds, like waiting at most 5 seconds.")
                timeout = clause[3].value
            elif len(clause) == 3 and is_word(clause[0], "trying") and clause[1].kind == "NUM" and clause[2].kind == "TIMES":
                if attempts is not None or not 1 <= clause[1].value <= 5:
                    self.err("Write one number of attempts from 1 to 5, like trying 3 times.")
                attempts = clause[1].value
            elif len(clause) >= 6 and is_word(clause[0], "with") and is_word(clause[1], "header") and \
                    clause[2].kind == "STR" and clause[3].kind == "SET" and clause[4].kind == "TO":
                name = clause[2].value
                if header or not re.fullmatch(r"[A-Za-z0-9-]+", name) or name.lower() in (
                        "host", "content-length", "transfer-encoding", "connection", "proxy-authorization", "content-type"):
                    self.err("Write one custom request header with a name like Authorization or X-Api-Key.")
                header = [Text(name), self.one_expr(clause[5:], "the header value")]
            else:
                self.err("Write request options like: waiting at most 5 seconds, trying 3 times.")
        return toks[:cut], [Num(timeout or 60), Num(attempts or 1)] + header

    def simple(self, toks, origins=None):
        k = toks[0].kind
        n = len(toks)
        if n >= 4 and is_word(toks[2], "redis") and (
                (k, toks[1].kind) in (("READ", "FROM"), ("REMOVE", "FROM")) or
                (k == "PRINT" and toks[0].value == "write" and toks[1].kind == "TO")):
            read = k == "READ"
            end = n - 2 if read else n
            expected = 5 if k == "PRINT" else 3
            if (end < 5 or toks[3].kind != "LP" or toks[end - 1].kind != "RP"
                    or (read and (not is_word(toks[-2], "into") or toks[-1].kind != "WORD"))):
                self.err("Use a parenthesized Redis argument list; read from Redis also needs into NAME.")
            parts = split_top(toks[4:end - 1], ("COMMA",))
            if len(parts) not in (expected, expected + 1) or not all(parts):
                self.err("Redis needs endpoint, key, timeout; writing also needs value and TTL before timeout. Password is optional and last.")
            args = [self.one_expr(part, "the Redis argument") for part in parts]
            if len(args) == expected:
                args.append(Text(""))
            call = Builtin({"READ": "redis_get", "PRINT": "redis_set", "REMOVE": "redis_delete"}[k], args)
            return self.at(Assign(self.define(toks[-1]), call) if read else Eval(call))
        if k == "PRINT":
            return self.print_stmt(toks)
        if k == "REPLY":
            if n == 3 and is_word(toks[1], "status") and toks[2].kind == "NUM":
                if not 200 <= toks[2].value <= 599 or toks[2].value == 303:
                    self.err('Write it like: reply with status 202. Use a status from 200 to 599, and use go to for 303.')
                return self.at(Eval(Builtin("web_status", [Num(toks[2].value)])))
            return self.reply_stmt(toks)
        if k == "SET":
            if (n >= 7 and toks[1].kind == "LP" and is_word(toks[2], "copy", "snapshot") and toks[3].kind == "RP"
                    and toks[4].kind == "WORD" and toks[5].kind == "TO"):
                name = toks[4].value
                if "." in name or name.startswith(USER) or self.scope_of(name) is not None:
                    self.err("A copy needs a new name.")
                snapshot = is_word(toks[2], "snapshot")
                if snapshot and self.func:
                    self.err("Declare a snapshot at the top level.")
                source = self.value(toks[6:])
                op = "graph_snapshot" if snapshot else "graph_copy"
                return self.at(Assign(self.define(toks[4]), Builtin(op, [source])))
            if (n >= 7 and toks[1].kind == "LP" and is_word(toks[2], "constant") and toks[3].kind == "RP"
                    and toks[4].kind == "WORD" and toks[5].kind == "TO"):
                name = toks[4].value
                if self.func or "." in name or name.startswith(USER) or self.scope_of(name) is not None:
                    self.err("A constant needs a new top-level name.")
                stmt = self.set_stmt(toks[4:], "TO")
                self.funcs.constants[name] = stmt
                return stmt
            return self.set_stmt(toks[1:], "TO")
        if k == "ADD":
            return self.add_stmt(toks)
        if k == "SUB" and n >= 4:
            cands = []
            for pos in top_positions(toks, ("FROM",)):
                for target in self.targets(toks[pos + 1:]):
                    for e in self.expr_full(toks[1:pos]):
                        cands.append((target, e))
            target, e = self.choose(cands, "what to subtract from what", toks,
                                    key=lambda c: f"{describe(c[0])}|{c[1]}",
                                    render=lambda c: f"subtract {english(c[1])} from {describe(c[0])}")
            return self.numeric_update(target, "-", e)
        if k in ("INC", "DEC") and n >= 2:
            by = top_positions(toks, ("BY",))
            target_toks = toks[1:by[-1]] if by else toks[1:]
            e = self.one_expr(toks[by[-1] + 1:], "the amount") if by else Num(1)
            target = self.choose(self.targets(target_toks), "what to change", target_toks, key=describe,
                                 render=describe)
            return self.numeric_update(target, "+" if k == "INC" else "-", e)
        if k in ("DOUBLE", "HALVE") and n >= 2:
            target = self.choose(self.targets(toks[1:]), "what to change", toks[1:], key=describe, render=describe)
            return self.numeric_update(target, "*" if k == "DOUBLE" else "/", Num(2))
        if n >= 12 and is_word(toks[0], "copy") and is_word(toks[1], "file") and is_word(toks[-1], "bytes"):
            def phrase(i, *words):
                return i + len(words) <= n and all(is_word(toks[i+j], w) for j, w in enumerate(words))
            to = [i for i in top_positions(toks, ("TO",)) if phrase(i+1, "new", "file")]
            blocks = [i for i in range(n) if phrase(i, "in", "blocks", "of")]
            limits = [i for i in range(n-2) if phrase(i, "bytes", "up") and toks[i+2].kind == "TO"]
            if to and blocks:
                if len(to) != 1 or len(blocks) != 1 or len(limits) > 1:
                    self.err("Use one source, destination, block size and optional limit.")
                a, b, end = to[0], blocks[0], limits[0] if limits else n-1
                if a <= 2 or b <= a+3 or end <= b+3 or (limits and end+3 >= n-1):
                    self.err("Missing file name or byte count.")
                args = [self.one_expr(toks[2:a], "the file name"),
                        self.one_expr(toks[a+3:b], "the file name"),
                        self.one_expr(toks[b+3:end], "the block size")]
                if limits:
                    args.append(self.one_expr(toks[end+3:-1], "the byte limit"))
                return self.at(CopyFile(args))
        if k == "REMOVE":
            return self.remove_stmt(toks)
        if k == "REVERSE":
            return self.at(Reverse(self.one_expr(toks[1:], "the list")))
        if k == "SORT":
            rest, descending = toks[1:], False
            if rest and rest[-1].kind in ("DESCENDING", "ASCENDING"):
                descending = rest[-1].kind == "DESCENDING"
                rest = rest[:-1]
            by = top_positions(rest, ("BY",))
            if not by:
                return self.at(Sort(self.one_expr(rest, "the list"), descending=descending))
            items = self.one_expr(rest[:by[0]], "the list")
            each = self.define(Tok("WORD", "each", "each"))
            key = self.choose(self.key_of(each, rest[by[0] + 1:]), "what to sort by", rest[by[0] + 1:])
            return self.at(Sort(items, each, key, descending))
        if k == "ASK":
            pos = top_positions(toks, ("ANSWER_AS",))
            if not pos or pos[-1] != n - 2 or toks[-1].kind != "WORD":
                self.err('Write it like: ask "How old are you?" and remember the answer as age.')
            prompt = self.choose([p[0] if len(p) == 1 else Concat(p) for p, j in self.print_args(toks, 1)
                                  if j == pos[-1]], "the question", toks[1:pos[-1]])
            return self.at(Ask(prompt, self.define(toks[-1])))
        if k == "SEND" and n >= 3 and is_word(toks[1], "email") and toks[2].kind == "TO" and \
                any(is_word(t, "subject") or t.kind == "PRINT" and t.value == "saying" for t in toks[3:]):
            say = [i for i in top_positions(toks, ("PRINT",)) if toks[i].value == "saying"]
            with_subject = [i for i in range(3, n - 1) if is_word(toks[i], "with") and is_word(toks[i + 1], "subject")]
            if not say or not with_subject or not 3 < with_subject[0] < say[-1] - 2 < n - 2:
                self.err('Write it like: send an email to person with the subject "Hello" saying "Welcome".')
            cut, end = with_subject[0], say[-1]
            args = [self.one_expr(toks[a:b], what) for a, b, what in
                    [(3, cut, "the email address"), (cut + 2, end, "the email subject"), (end + 1, n, "the email body")]]
            return self.at(Eval(Builtin("email", args)))
        if k in ("FETCH", "SEND"):
            toks, options = self.http_options(toks)
            n = len(toks)
        if k == "FETCH":
            if n < 4 or not is_word(toks[-2], "into", "as") or toks[-1].kind != "WORD":
                self.err('Write it like: fetch "https://example.com/data.json" into page.')
            url = self.one_expr(toks[1:-2], "the address")
            name = "fetch_header" if len(options) == 4 else "fetch_with" if options else "fetch"
            return self.at(Assign(self.define(toks[-1]), Builtin(name, [url] + options)))
        if k == "SEND":
            ask = top_positions(toks, ("ANSWER_AS",))
            end = ask[-1] if ask else n
            to = top_positions(toks[:end], ("TO",))
            if not to:
                self.err('Write it like: send the order to "https://example.com/orders" and remember the reply as r.')
            body = self.one_expr(toks[1:to[-1]], "what to send")
            url = self.one_expr(toks[to[-1] + 1:end], "the address")
            name = "post_header" if len(options) == 4 else "post_with" if options else "post"
            post = Builtin(name, [body, url] + options)
            if ask:
                if ask[-1] != n - 2 or toks[-1].kind != "WORD":
                    self.err('Write it like: send data to "https://..." and remember the reply as reply.')
                return self.at(Assign(self.define(toks[-1]), post))
            return self.at(Eval(post))
        if k == "WAIT":
            if n >= 3 and is_word(toks[1], "for"):
                return self.at(Eval(Await(self.one_expr(toks[2:], "the background work to wait for"))))
            if n >= 3 and is_word(toks[-1], "second", "seconds", "millisecond", "milliseconds"):
                ms = 1 if toks[-1].value.startswith("milli") else 1000
                return self.at(Eval(Builtin("wait", [self.one_expr(toks[1:-1], "how long to wait"), Num(ms)])))
            self.err("Write it like: wait 2 seconds, or: wait 300 milliseconds.")
        if k == "RUN" and n > 1 and is_word(toks[1], "page"):
            return self.page_stmt(toks)
        if k == "RUN" and n > 1 and is_word(toks[1], "query"):
            return self.query_stmt(toks)
        if n == 3 and is_word(toks[0], "start") and is_word(toks[1], "new") and is_word(toks[2], "visit"):
            return self.at(Eval(Builtin("new_visit", [])))      # the visitor's values move to a new cookie
        if k == "REDIRECT":
            return self.at(Eval(Builtin("redirect", [self.one_expr(toks[1:], "where to go")])))
        if k == "SERVE_FILES":          # serve the files in the folder "public"
            return self.at(Eval(Builtin("serve_files", [self.one_expr(toks[1:], "the folder")])))
        if k == "RUN":
            ask = top_positions(toks, ("ANSWER_AS",))
            if ask:
                if ask[-1] != n - 2 or toks[-1].kind != "WORD":
                    self.err('Write it like: run "ls -l" and remember the output as listing.')
                cmd = self.one_expr(toks[1:ask[-1]], "the command")
                return self.at(Assign(self.define(toks[-1]), Builtin("run_output", [cmd])))
            return self.at(Eval(Builtin("run", [self.one_expr(toks[1:], "the command")])))
        if k == "READ":
            if n < 4 or not is_word(toks[-2], "into", "as") or toks[-1].kind != "WORD":
                self.err('Write it like: read the file "notes.txt" into notes.')
            e = self.one_expr(toks[1:-2], "what to read")
            return self.at(Assign(self.define(toks[-1]), e))
        if k == "PERSIST":
            return self.at(Persist(self.one_expr(toks[1:], "the file name")))
        if k == "USE":
            self.err('"use" only works at the start of a line, outside of any group.')
        if k in ("WORD", "IT") and n > 2:
            stmt = self.try_is(toks)
            if stmt is not None:
                return stmt
        calls = []
        if k in ("WORD", "LP"):
            for sig in self.funcs.commands(toks[0], self.file):
                pattern = sig.pattern[3:] if k == "WORD" and scoped_command(sig.pattern) else sig.pattern
                calls += [CallStmt(self.nav_call(sig, args, pattern, toks)) for args, j in self.match(pattern, toks, 0, None, False)
                          if j == n]
        if k == "WORD":
            for _, alias, sig, _, _ in self.funcs.modules.templates.get(self.file, {}).get(toks[0].value, ()):
                calls += [CallStmt(self.nav_call(sig, args, alias.pattern, toks)) for args, j in self.match(alias.pattern, toks, 0, None, False)
                          if j == n]
        if len(calls) > 1:
            defs = {c.call.func.name: c.call.func for c in calls}.values()
            scopes = {s.pattern[1][2] if scoped_command(s.pattern) else None for s in defs}
            if len(scopes) > 1:
                headers = sorted(f"  to {s.display} (line {s.line})" for s in defs)
                raise AmbiguityError("Specify a namespace. This command matches:\n" + "\n".join(headers),
                                     self.line, self.file)
        if calls:
            return self.at(self.choose(calls, "this command", toks, render=english_stmt, key=stmt_key))
        if n >= 3 and is_word(toks[0], "cancel") and is_word(toks[1], "pending"):
            job = self.one_expr(toks[2:], "the background work to cancel")
            return self.at(Eval(Builtin("cancel_pending", [job])))
        if k == "WORD" and self.funcs.commands(toks[0], self.file):
            forms = "; ".join(f'"{sig.display}"' for sig in self.funcs.commands(toks[0], self.file))
            self.err(f'This doesn\'t match the command {forms}. Words in a command\'s first line are typed '
                     f'exactly as written; a value you pass in is introduced there with "a" or "some".')
        if k == "WORD":
            pool = self.lx.single_forms + sorted(self.funcs.first_words(self.file))
            close = difflib.get_close_matches(toks[0].value, pool, n=1, cutoff=0.7)
            hint = f' Did you mean "{close[0]}"?' if close else ""
            error = EngError(f'I don\'t know the word "{toks[0].text}".{hint}', self.line, self.file)
            if origins is not None:
                span = self.authored_span(toks[:1], origins)
                if span is not None and span[0][0] == span[1][0]:
                    error.token_span = span
            raise error
        self.err(f'I couldn\'t understand this sentence: "{show(toks)}".{self.hint(toks)}')

    def page_stmt(self, toks):
        from .db_page import statements
        how = ('Write it like: run the page "orders" on "orders.db" by "priority" ascending '
               'with "status", wanted[, priority, id] and remember the rows as rows.')
        if (len(toks)<14 or [toks[i].kind for i in (2,4,6,9,10,-2,-1)]!=
                ["STR","STR","STR","STR","COMMA","ANSWER_AS","WORD"]
                or not is_word(toks[3],"on") or toks[5].kind!="BY"
                or not is_word(toks[7],"ascending","descending") or not is_word(toks[8],"with")):
            self.err(how)
        table,db,sort,where=[toks[i].value for i in (2,4,6,9)]
        if (any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}",x) for x in (table,sort,where))
                or not db or "\0" in db or db==":memory:" or db.lower().startswith(("file:", "postgres://", "postgresql://"))):
            self.err("A page needs simple literal table and column names and a database pathname.")
        parts=split_top(toks[11:-2],("COMMA",))
        if len(parts) not in (1,3) or not all(parts):
            self.err(how)
        first,later=statements(table,sort,where,"ASC" if toks[7].value=="ascending" else "DESC",len(parts)==3)
        values=[self.one_expr(p,"a page filter or cursor value") for p in parts]
        return self.at(Assign(self.define(toks[-1]), Builtin("db_page",
                       [Text(db),Text(table),Text(first),Text(later)]+values)))

    def query_stmt(self, toks):
        """run the query "select ..." on "app.db" [with a, b and c] [and remember the rows as rows]"""
        how = ('Write it like: run the query "select * from notes where id = ?" on "app.db" with id '
               'and remember the rows as rows.')
        n = len(toks)
        ask = top_positions(toks, ("ANSWER_AS",))
        end = ask[-1] if ask else n
        if ask and (ask[-1] != n - 2 or toks[-1].kind != "WORD"):
            self.err(how)
        on = [p for p in range(2, end) if is_word(toks[p], "on")]
        if not on:
            self.err(how)
        on = on[-1]
        with_ = next((p for p in range(on + 1, end) if is_word(toks[p], "with")), end)
        sql = self.one_expr(toks[2:on], "the query")
        db = self.one_expr(toks[on + 1:with_], "the database")
        values = [self.one_expr(part, "a value for the query") for part in split_top(toks[with_ + 1:end],
                                                                                     ("COMMA", "AND")) if part] \
            if with_ < end else []
        q = Builtin("db_query", [db, sql] + values)
        if ask:
            return self.at(Assign(self.define(toks[-1]), q))
        return self.at(Eval(q))

    def set_stmt(self, toks, sep):
        cands = []
        for pos in top_positions(toks, (sep,)):
            for target in self.targets(toks[:pos]):
                if pos + 1 < len(toks):
                    cands += [(target, v) for v in unique(self.value_cands(toks[pos + 1:]))]
        if (not cands and sep == "TO" and len(toks) >= 6 and is_word(toks[0], "byte")
                and is_word(toks[2], "of") and toks[3].kind == "WORD" and toks[4].kind == "TO"
                and self.scope_of(toks[3].value) is not None):
            index = self.value(toks[1:2])
            value = self.value(toks[5:])
            var = self.make_var(toks[3].value)
            return self.at(Assign(var, Builtin("buffer_set", [var, index, value])))
        if not cands:
            if sep == "TO":
                head = toks[:top_positions(toks, ("TO",))[0]] if top_positions(toks, ("TO",)) else toks
                if not head:
                    self.err('Something is missing before "to". Remember that "a", "an" and "the" are left out of '
                             'every sentence, so they can\'t be names. Write it like: set age to 18.')
                if len(head) == 1 and head[0].kind not in ("WORD", "IT"):
                    self.err(f'"{head[0].text}" is a word the language already uses, so it can\'t be a name. '
                             f'Pick another name for this value.')
                if len(head) + 1 == len(toks) and toks[-1].kind == "TO":
                    raw = self.raw_text.rstrip()
                    where = f" (character {len(raw) + 1} of this sentence)" if raw.lower().endswith(" to") else ""
                    self.err(f'Expected a value after "to"{where}. Write it like: set age to 18.')
                self.err(self.hint(toks).strip() or 'Write it like: set age to 18.')
            return None
        target, v = self.choose(cands, "this", toks, key=lambda c: f"{describe(c[0])}|{c[1]}",
                                render=lambda c: f"set {describe(c[0])} to {english(c[1])}")
        if target[0] == "var" and isinstance(v, EmptyMap):
            self.tables.add(target[1].value)
        stmt = self.make_target(target, lambda t: self.at(Assign(t, v)))
        if isinstance(v, Lambda) and isinstance(stmt.target, Var):    # "f applied to a and b" takes that many
            t = stmt.target
            self.arity[(t.scope, t.func, t.name)] = len(v.params)
        return stmt

    def try_is(self, toks):
        if not top_positions(toks, ("IS",)):
            return None
        return self.set_stmt(toks, "IS")

    def numeric_update(self, target, op, e):
        """increase / decrease / double / halve: names and table entries start at zero."""
        def build(t):
            current = Lookup(t.table, t.key, or_zero=True) if isinstance(t, Lookup) else t
            return self.at(Assign(t, Bin(op, current, e)))
        if target[0] == "var":
            var = self.define(target[1])
            return self.at(Assign(var, Bin(op, self.make_var(var.name), e)))
        return self.make_target(target, build)

    def add_stmt(self, toks):
        n = len(toks)
        cands = []
        for pos in top_positions(toks, ("TO",)):
            values = self.expr_full(toks[1:pos])
            if any(t.kind == "CONCAT" for t in toks[1:pos]):     # add "w" and then n to words
                values += [Concat(parts) for parts, m in self.print_args(toks[1:pos], 0)
                           if m == pos - 1 and len(parts) > 1]
            rest = toks[pos + 1:]
            if rest and is_word(rest[0], "file"):
                for p in self.expr_full(rest[1:]):
                    cands += [("file", p, v) for v in values]
            for target in self.targets(rest):
                cands += [("add", target, v) for v in values]
        if not cands:
            self.err(self.hint(toks).strip() or 'Write it like: add 5 to the score, or: add "Eve" to the guests.')
        kind, a, v = self.choose(cands, "what to add to what", toks,
                                 key=lambda c: f"{c[0]}|{describe(c[1]) if c[0] == 'add' else c[1]}|{c[2]}",
                                 render=lambda c: f"add {english(c[2])} to "
                                                  f"{describe(c[1]) if c[0] == 'add' else 'the file ' + english(c[1])}")
        if kind == "file":
            return self.at(WriteFile(a, [v], True))
        if a[0] == "var":
            create = self.scope_of(a[1].value) is None
            return self.at(AddTo(self.define(a[1]), v, create))
        return self.make_target(a, lambda t: self.at(AddTo(t, v)))

    def remove_stmt(self, toks):
        rest = toks[1:]
        if rest and is_word(rest[0], "file"):
            return self.at(DeleteFile(self.one_expr(rest[1:], "the file name")))
        cands = []
        for pos in top_positions(rest, ("FROM",)):
            what, src = rest[:pos], rest[pos + 1:]
            for items in self.expr_full(src):
                if what and is_word(what[0], *INDEX_WORDS):
                    cands += [RemoveAt(items, i) for i in self.expr_full(what[1:])]
                cands += [RemoveValue(items, v) for v in self.expr_full(what)]
        cands += [RemoveKey(e.table, e.key) for e in self.expr_full(rest) if isinstance(e, Lookup)]
        stmt = self.choose(cands, "what to remove", toks, key=stmt_key, render=stmt_key)
        return self.at(stmt)

    def print_stmt(self, toks):
        n = len(toks)
        to_file = [p for p in top_positions(toks, ("TO",)) if p + 1 < n and is_word(toks[p + 1], "file")]
        if to_file:
            p = to_file[-1]
            parts = self.choose([ps for ps, j in self.print_args(toks, 1) if j == p], "what to write", toks[1:p],
                                key=lambda ps: ", ".join(map(str, ps)))
            return self.at(WriteFile(self.one_expr(toks[p + 2:], "the file name"), parts, False))
        cands = []
        for parts, j in self.print_args(toks, 1):
            if j == n:
                cands.append(self.at(Print(parts)))
            else:
                for cnt, k in self.exprs(toks, j):
                    if k == n - 1 and toks[k].kind == "TIMES":
                        cands.append(self.at(Repeat(cnt, [self.at(Print(parts))])))
        cands += [self.at(Print([w])) for w in self.whole_values(toks[1:])]
        # Only a previously unreadable print sentence can use the short count form.
        if (not cands and n == 6 and is_word(toks[1], "how") and is_word(toks[2], "many")
                and toks[3].kind == "WORD" and toks[4].kind == "IS" and toks[4].value == "are"
                and toks[5].kind == "WORD" and self.scope_of(toks[3].value) is not None):
            items = self.make_var(toks[3].value)
            for sig in self.adjectives.get(toks[5].value, []):
                # Dots cannot occur in source names. Do not change what "it" denotes.
                func = self.func.name if self.func is not None else ""
                var = Var("count." + toks[3].value, "item", "local" if func else "global", func)
                filtered = Comprehension(var, items, None, Call(sig, [var]))
                cands.append(self.at(Print([Builtin("length", [filtered])])))
        if not cands:
            self.err(f'I couldn\'t understand what to {toks[0].value}: "{show(toks)}". ' +
                     (self.hint(toks).strip() or 'Put text with several words in quotes.'))
        return self.choose(cands, "this", toks, render=english_stmt, key=stmt_key)

    def reply_stmt(self, toks):
        b = next((i for i, t in enumerate(toks) if t.kind == "BUTTONS"), len(toks))
        buttons = []
        if b < len(toks):
            buttons, j = self.item_list(toks, b + 1)
            if not buttons or j != len(toks):
                self.err('Write buttons like this: reply "Pick one" with buttons "yes", "no" and "maybe".')
        parts = self.choose([ps for ps, j in self.print_args(toks[:b], 1) if j == b] +
                            [[w] for w in self.whole_values(toks[1:b])], "what to reply", toks[:b],
                            key=lambda ps: ", ".join(map(str, ps)),
                            render=lambda ps: "reply " + " and then ".join(english(p) for p in ps))
        return self.at(Reply(parts, buttons))


# ───────────── blocks and files ─────────────

def open_if(body):
    """The If that a following "otherwise" belongs to, following else-if chains."""
    node = body[-1] if body else None
    while isinstance(node, If) and node.else_ is not None and len(node.else_) == 1 \
            and isinstance(node.else_[0], If):
        node = node.else_[0]
    return node if isinstance(node, If) and node.else_ is None else None


def is_header(node):
    """A statement whose body follows on the next lines."""
    if isinstance(node, If):
        return not node.then
    return isinstance(node, (Repeat, While, ForEach, ForRange, Handler, Try)) and not node.body


def header_frame(node, single_line):
    body = node.then if isinstance(node, If) else node.body
    kind = "then" if isinstance(node, If) else ("try" if isinstance(node, Try) else "block")
    return [kind, body, single_line, node]


def starts_with_word(text, *words):
    first = text.strip().split(None, 1)
    return bool(first) and first[0].lower() in words


def use_target(s, lx):
    """use "helpers.eng": the file it names, or None for another sentence."""
    if not starts_with_word(s.text, "use"):
        return None
    toks = canonical(s.text, s.line, s.file, lx)
    form = directive(toks)
    if form:
        return toks[1].value if form[0] == "only" else None
    if len(toks) in (3, 5) and toks[0].kind == "USE" and is_word(toks[1], "package") and toks[2].kind == "STR" and \
            (len(toks) == 3 or (is_word(toks[3], "version") and toks[4].kind == "STR")):
        from .packages import package_target
        return package_target(toks[2].value, toks[4].value if len(toks) == 5 else "", s.line, s.file)
    if len(toks) != 2 or toks[0].kind != "USE" or toks[1].kind != "STR":
        raise EngError('Write it like: use "helpers.eng", or: use the package "geometry" version "1.2".', s.line, s.file)
    return toks[1].value


ACCOUNTS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime", "accounts.eng")
# what a password is checked against when the email has no account: the same work, so the time tells nothing
UNKNOWN_HASH = ("pbkdf2-sha256$600000$143635bfb56787484c896cab2a11f0ca$"
                "d5f5ed249b68f4f53fbdcc4dd30eaa01eca425c753905f84797ee54c7b74cbe3")


def accounts_source(text):
    """the app has accounts (with the roles "admin" and "member"): the screens and taps it adds, as Plain sentences
    (runtime/accounts.eng); None for another sentence."""
    if not re.match(r'\s*the\s+app\s+has\s+accounts\b', text, re.IGNORECASE):
        return None
    head = re.split(r'\bin\s+(?:the|a|an)\s+database\b', text, maxsplit=1, flags=re.IGNORECASE)[0]
    roles = re.findall(r'"((?:[^"\\]|\\.)*)"', head) or ["member"]
    linked = re.match(r'\s*the\s+app\s+has\s+accounts\s+with\s+email\s+links\b', text, re.IGNORECASE)
    template = os.path.join(os.path.dirname(ACCOUNTS_FILE), "account_email_links.eng") if linked else ACCOUNTS_FILE
    with open(template, encoding="utf-8") as f:
        src = f.read()
    return src.replace("{first role}", roles[0]).replace("{role}", roles[-1]).replace("{unknown}", UNKNOWN_HASH)


def load_sentences(src, file, seen, lx, main=None, url=None, modules=None, *, authored_through=None, mock=None, named_entry=False):
    """All sentences of a file, with "use" lines replaced by the used file's sentences.
    main: the program's own file (packages live next to it); url: where this file was downloaded from."""
    from .packages import cached, is_address, joined, open_package, locked_address
    from .app_tests import split_tests
    main = main or file
    modules = modules or Modules()
    if modules.navigation_sources is not None:
        modules.navigation_sources[file] = src
    if modules.record_sources or os.environ.get("PLAIN_OBJECT_CACHE"):
        import hashlib
        modules.cache_sources.append((file, url, lx.edition, hashlib.sha256(src.encode()).hexdigest()))
    out = []
    if authored_through is None:
        sentences = split_sentences(src, file)
    else:
        sentences = []
        for sentence, mapping in split_sentences_with_origins(src, file):
            if all(point is None or point[0] <= authored_through for point in mapping):
                sentence._physical_origins = mapping
            sentences.append(sentence)
    for s in split_tests(sentences)[0]:
        form = directive(canonical(s.text, s.line, s.file, lx)) if starts_with_word(s.text, "use") else None
        if form and form[0] == "template":
            if not url:
                raise EngError("Command templates require a locked package.", s.line, s.file)
            modules.template_headers.append((url, s, form[1], form[2]))
            continue
        if form and form[0] != "only":
            if url and not named_entry:
                raise EngError("Explicit modules require local files or locked named package entries.", s.line, s.file)
            if named_entry:
                modules.named_entries.add(s.file)
            modules.declare(s, form)
            continue
        target = use_target(s, lx)
        if target is None:
            out.append(s)
            added = accounts_source(s.text)
            if added is not None and "accounts.eng" not in seen:
                seen.add("accounts.eng")
                out += split_sentences(added, "accounts.eng")
            continue
        if form and (url or is_address(target) or target.startswith("package:")):
            raise EngError("Selective imports require local files.", s.line, s.file)
        named = target.startswith("package:")
        if named:
            target = locked_address(os.path.dirname(os.path.abspath(main)), main, target, s.line, s.file)
        if is_address(target) or url:
            address = target if is_address(target) else joined(url, target)
            modules.package_users.setdefault(address, {})[s.file] = None
            root = os.path.dirname(os.path.abspath(main))
            path = cached(root, address)
            key = os.path.abspath(path)
            if named:
                modules.edges.append((s, key, None))
            if address in seen:
                if not named and path in modules.declarations:
                    raise EngError("Explicit modules require local files or locked named package entries.", s.line, s.file)
                continue
            seen.add(address)
            path, used = open_package(root, main, address, s.line, s.file)
            out += load_sentences(used, path, seen, lx, main, address, modules, named_entry=named)
            continue
        path = os.path.join(os.path.dirname(file), target) if file else target
        key = os.path.abspath(path)
        modules.edges.append((s, key, form))
        if key in seen:
            continue
        seen.add(key)
        if mock is not None and target == mock[0]:
            mock[2] = True
            used = mock[1]
            for row in split_sentences(used, path):
                if use_target(row, lx) is not None:
                    raise EngError("Mock replacement modules cannot import dependencies.", row.line, path)
        else:
            try:
                overlay = getattr(modules, "navigation_docs", None)
                if overlay is not None and key in overlay and os.path.isfile(path):
                    used = overlay[key]
                else:
                    with open(path, encoding="utf-8") as f:
                        used = f.read()
            except OSError:
                raise EngError(f'I can\'t find the file "{target}".', s.line, s.file)
        limit = used.count("\n") + 1 if authored_through is not None else None
        out += load_sentences(used, path, seen, lx, main, modules=modules, authored_through=limit)
    return out


MAX_ERRORS = 20
GROUP_STARTS = ("if", "while", "for", "repeat", "try", "when", "until")


def opens_group(text):
    """Whether a sentence would open a group (no comma or colon outside quotes), judged by its words only."""
    words = [w.lower() for w in text.split()]
    layout = words[:2] == ["side", "by"] or (len(words) >= 3 and words[0] == "in" and words[2].startswith("column"))
    marked = [w for w in re.sub(r'"(?:[^"\\]|\\.)*"', ' "q" ', text).lower().split() if w not in ("the", "a", "an")]
    layout = layout or marked[:3] in (["in", '"q"', "tab"], ["in", "section", '"q"'], ["in", "dialog", '"q"'])
    if not words or (words[0] not in GROUP_STARTS and not layout):
        return False
    outside = re.sub(r'"(?:[^"\\]|\\.)*"', "", text)
    return "," not in outside and ":" not in outside


def parse_program(src, file="", lx=None, as_written=False, strict=False, *, authored_through=None, test_mock=None, _record_sources=False, _navigation=False, _navigation_docs=None):
    """The sentences read into a tree. as_written keeps an app's screens and taps as they are written (for fmt)
    instead of turning them into the rules of a site."""
    lx = lx or Lexicon()
    if _navigation:
        authored_through = src.count("\n") + 1
    # Field words are derived from this program, not an earlier check.
    lx.protected.clear()
    modules = Modules()
    modules.record_sources = _record_sources
    if _navigation:
        modules.navigation_sources = {}
        modules.navigation_docs = _navigation_docs
    mock = [*test_mock, False] if test_mock is not None else None
    sentences = load_sentences(src, file, {os.path.abspath(file)} if file else set(), lx, modules=modules,
                               authored_through=authored_through, mock=mock)
    if mock is not None and not mock[2]:
        raise EngError(f'Mock target "{mock[0]}" must be a direct local import not already loaded.', 0, file)
    kinds = Kinds()
    for s in sentences:
        if is_kind_decl(s.text):
            k = parse_kind_decl(s, lx, kinds)
            if k is not None:
                kinds.add(k)
    if "moment" not in kinds.by_name:   # what "the current time" gives
        kinds.add(KindInfo("moment", "moment", list(MOMENT_FIELDS), {f: f for f in MOMENT_FIELDS}))
    if any(any(a.kind == "PRINT" and a.value == "show" and is_word(b, "file") and is_word(c, "box")
               for a, b, c in zip(toks, toks[1:], toks[2:]))
           for toks in (canonical(s.text, s.line, s.file, lx) for s in sentences if "file" in s.text.lower())):
        fields = {"name": ("text",), "size": ("int",), "kind": ("text",), "address": ("text",)}
        kinds.add(KindInfo("__plain_upload", "uploaded file", list(fields), {f: f for f in fields}, field_specs=fields))
    resolve_inheritance(kinds)
    resolve_field_specs(kinds)
    lx.protected = {w for words in kinds.fields.values() for w in words}
    funcs = Funcs()
    app = any(is_screen_header(s.text) for s in sentences)
    for s in sentences:
        if starts_with_word(s.text, "to"):
            funcs.add(parse_header(s, lx, len(funcs.sigs), kinds, app))
    for s in sentences:
        if is_adjective_decl(s.text) and not is_kind_decl(s.text):
            funcs.add(adjective_header(s, lx, len(funcs.sigs), kinds))
    modules.bind(funcs.sigs)
    funcs.modules = modules
    sentences = check_contracts(sentences, funcs, kinds)
    make_families(funcs, kinds)
    bind_templates(funcs, lx, kinds)
    p = Parser(lx, funcs, kinds, strict)
    if any(is_screen_header(s.text) for s in sentences):
        p.app = new_app()
    for sig in funcs.sigs:
        if sig.adjective and not sig.member_of:
            p.adjectives.setdefault(sig.pattern[2][2], []).append(sig)
    root = []
    stack = []  # frames: [kind, list, single_line, node]

    def current():
        return stack[-1][1] if stack else root

    def close_all():
        stack.clear()
        p.exit_function()

    def add(stmt):
        if isinstance(stmt, Seq):
            current().extend(stmt.stmts)
        else:
            current().append(stmt)
        while stack and stack[-1][2] and stack[-1][1]:
            pop()   # a same-line body ("repeat 5 times: say hi") holds one sentence

    def pop():
        frame = stack.pop()
        if frame[0] == "function":
            p.exit_function()

    errors = []
    for item in sentences:
        try:
            p.line, p.file = item.line, item.file
            p.navigation = None
            if is_kind_decl(item.text):
                close_all()
                continue
            if (item.file, item.line) in funcs.by_header and funcs.by_header[(item.file, item.line)].adjective:
                close_all()
                sig = funcs.by_header[(item.file, item.line)]
                root.append(FuncDef(sig))
                p.enter_function(sig)
                p.last_var = sig.params[0]          # "it" is the thing being described
                toks = canonical(item.text, item.line, item.file, lx)
                cut = next(k for k, t in enumerate(toks) if t.kind == "IF")
                p.memo = {}
                p.sentence_toks = toks
                sig.body.append(p.at(Return(p.one_cond(toks[cut + 1:]))))
                p.exit_function()
                continue
            if starts_with_word(item.text, "to"):
                close_all()
                sig = funcs.by_header[(item.file, item.line)]
                root.append(FuncDef(sig))
                p.enter_function(sig)
                _, body = header_split(item.text, item.line, item.file)
                if body:
                    p.memo = {}
                    p.sentence_toks = apply_lexicon(normalize(body, lx), lx)
                    origins = None
                    physical = getattr(item, "_physical_origins", None)
                    if physical is not None and all(pos is None or pos[0] == item.line for pos in physical):
                        try:
                            mapped = canonical_with_offsets(item.text, item.line, item.file, lx, after_comma=True)
                        except EngError:
                            mapped = None
                        # Coverage provenance must not change ordinary parsing.
                        if mapped is not None and [token for token, _ in mapped] == p.sentence_toks:
                            origins = ([span for _, span in mapped], physical)
                    p.navigation = origins if _navigation else None
                    node = p.sentence(p.sentence_toks, origins if not _navigation else None, legacy_origins=False)
                    sig.body.append(node)
                    if is_header(node):
                        stack.append(["function", sig.body, False, None])
                        stack.append(header_frame(node, item.header_colon))
                    else:
                        p.exit_function()
                else:
                    stack.append(["function", sig.body, item.header_colon, None])
                continue
            origins = None
            physical = getattr(item, "_physical_origins", None)
            if physical is not None:
                mapped = canonical_with_offsets(item.text, item.line, item.file, lx)
                toks = [token for token, _ in mapped]
                origins = ([span for _, span in mapped], physical)
            else:
                toks = canonical(item.text, item.line, item.file, lx)
            if toks and toks[0].kind in ("ON_MESSAGE", "ON_OPEN", "ON_POST"):
                close_all()
            p.sentence_toks = toks
            p.raw_text = item.text
            p.navigation = origins if _navigation else None
            node = p.sentence(toks, origins if not _navigation else None)
            if node is None:
                continue
            if isinstance(node, Handler) and isinstance(node.cond, Builtin) and \
                    node.cond.name in ("app_screen", "app_tap", "app_start"):
                close_all()
            if isinstance(node, End):
                if not stack:
                    raise EngError('"That\'s all" closes a group, but no group is open here.', item.line, item.file)
                pop()
                continue
            if isinstance(node, ElseMark):
                prev = open_if(current())
                if prev is None and stack and stack[-1][0] == "then":
                    pop()   # "otherwise" ends the block of a multi-line "if"
                    prev = open_if(current())
                if prev is None:
                    raise EngError('"Otherwise" needs an "if" sentence right before it.', item.line, item.file)
                prev.else_ = []
                if node.stmt is None:
                    stack.append(["else", prev.else_, item.header_colon, prev])
                else:
                    prev.else_.append(node.stmt)
                    if is_header(node.stmt):     # "otherwise, if X" with a block below
                        stack.append(header_frame(node.stmt, item.header_colon))
                continue
            if isinstance(node, ErrorMark):
                if stack and stack[-1][0] == "try":
                    pop()   # "if something goes wrong" ends the block of "try the following"
                prev = current()[-1] if current() else None
                if not isinstance(prev, Try) or prev.handler is not None:
                    raise EngError('"If something goes wrong" needs "try the following" right before it.' +
                                   (' A change made as one goes on failing after it is undone: to do something when '
                                    'it fails, put it inside "try the following".' if is_as_one(prev) else ''),
                                   item.line, item.file)
                prev.handler = []
                if isinstance(node.stmt, Assign) and isinstance(node.stmt.expr, Builtin) and node.stmt.expr.name == "catch_record":
                    prev.handler.append(node.stmt)
                    stack.append(["handler", prev.handler, item.header_colon, prev])
                elif node.stmt is None:
                    stack.append(["handler", prev.handler, item.header_colon, prev])
                else:
                    prev.handler.append(node.stmt)
                    if is_header(node.stmt):
                        stack.append(header_frame(node.stmt, item.header_colon))
                continue
            if isinstance(node, Persist) and stack:
                raise EngError('"Remember everything in" must stand on its own, outside of any group.',
                               item.line, item.file)
            add(node)
            target = node.stmts[-1] if isinstance(node, Seq) else node
            if is_header(target):
                stack.append(header_frame(target, item.header_colon))
        except EngError as err:      # go on, to find the other problems too
            errors.append(err)
            if len(errors) == MAX_ERRORS:
                break
            if starts_with_word(item.text, "to"):
                close_all()
            elif opens_group(item.text):
                stack.append(["broken", [], False, None])   # so its "that's all" still closes something
    if errors:
        first = errors[0]
        first.more = errors[1:]
        raise first

    close_all()
    if p.app is not None:
        if as_written:
            return root, p.funcs
        root = lower_app(root, p)
    for rule in root:
        if not as_written and isinstance(rule, Handler) and is_web_rule(rule) and rule.cond.args[0].value == "POST":
            # A generated REST handler validates its session header and writes its
            # own JSON error; never use the form-token fallback on that route.
            if len(rule.cond.args) == 3 and isinstance(rule.cond.args[2], Text) and rule.cond.args[2].value == "rest-header-token":
                continue
            signed = len(rule.cond.args) == 4
            condition = Builtin("web_signature", rule.cond.args[2:]) if signed else Builtin("web_csrf", [])
            rule.cond.args = rule.cond.args[:2]
            problem = "Invalid request signature." if signed else "The form token is missing or invalid."
            denied = [Eval(Builtin("web_status", [Num(403)])), Reply([Text(problem)])]
            guard = If(condition, rule.body, denied)
            for st in [guard] + denied:
                st.line, st.file = rule.line, rule.file
            rule.body = [guard]
    jobs = [s for s in root if is_job(s)]
    tls = [s for s in walk_stmts(root) if isinstance(s, Eval) and isinstance(s.expr, Builtin) and s.expr.name == "https"]
    for s in tls:
        if not any(s is top for top in root) or s is not tls[0]:
            raise EngError("Write the HTTPS certificate and key once, outside screens, rules and commands.", s.line, s.file)
    inside = [s for s in walk_stmts(root) if is_job(s) and not any(s is t for t in root)]
    if inside:
        raise EngError("Work on a schedule is written on its own, not inside another group: start the sentence "
                       "\"every …\" at the left, outside rules, screens and commands.", inside[0].line, inside[0].file)
    rules = [s for s in root if isinstance(s, Handler) and not is_job(s)]
    web = [s for s in rules if is_web_rule(s)]
    if jobs and not web:
        raise EngError('Work on a schedule needs a site or an app, a program that keeps running: add a rule like '
                       'when someone opens "/", or a screen.', jobs[0].line, jobs[0].file)
    if web and len(web) != len(rules):
        raise EngError("A program can be a site or a bot, not both: use either \"when someone opens ...\" or "
                       "\"when someone sends ...\".", web[0].line, web[0].file)
    serving = [s for s in root if isinstance(s, Eval) and isinstance(s.expr, Builtin) and s.expr.name == "serve_files"]
    if serving and not web:
        raise EngError('"Serve the files in the folder" works in a site: add a rule like when someone opens "/".',
                       serving[0].line, serving[0].file)
    root += fill_families(funcs)
    funcs.kinds = kinds
    funcs.currencies = lx.currencies
    return root, funcs


def assignment_fields(src, file, line, character):
    """Typed record fields at the physical cursor; never inspect code after the statement."""
    import re
    from .syntax import split_sentences_with_origins
    from .types import check, Con, words

    rows = src.split("\n")
    if not 0 <= line < len(rows) or character < 0:
        return None
    try:
        units = rows[line].encode("utf-16-le")
        if 2 * character > len(units):
            return None
        head = units[:2 * character].decode("utf-16-le")
        tail = units[2 * character:].decode("utf-16-le")
        # Read using the same quote-aware splitter as the parser. A period inside
        # a string is not a physical sentence boundary.
        sentences = split_sentences_with_origins(head, file)
        if not sentences or not sentences[-1][1] or sentences[-1][1][0] is None:
            return None
        _, column = sentences[-1][1][0]
        before, candidate = head[:column - 1], head[column - 1:]
        field = re.fullmatch(r"set the ([a-z]+(?: [a-z]+)* ?|)", candidate, re.ASCII | re.IGNORECASE)
        receiver = re.match(r" of ([a-z][a-z0-9_]*) to(?=[ .]|$)", tail, re.ASCII | re.IGNORECASE)
        if not field or not receiver:
            return None
        start = len(head[:column - 1 + field.start(1)].encode("utf-16-le")) // 2
    except (EngError, UnicodeError):
        return None
    try:
        probe = "\n".join(rows[:line] + [before + "say " + receiver[1] + "."])
        prog, funcs = parse_program(probe, file)
        types = check(prog, funcs)
    except (EngError, UnicodeError, RecursionError):
        return start, []
    statements = [s for s in walk_stmts(prog) if isinstance(s, Print) and s.file == file
                  and s.line == line + 1]
    statement = statements[-1] if statements else None
    if statement is None or len(statement.parts) != 1 or not isinstance(statement.parts[0], Var):
        return start, []
    ty = types.of(statement.parts[0])
    if not isinstance(ty, Con) or not ty.name.startswith("Kind:"):
        return start, []
    kind = types.kinds.by_name.get(ty.name[5:])
    if kind is None or kind.members:
        return start, []
    prefix = field[1].lower()
    fields = [(kind.field_display[key], words(ty))
              for key, ty in types.kind_fields(kind) if kind.field_display[key].isascii()
              and kind.field_display[key].lower().startswith(prefix)]
    return start, fields


def assignment_values(src, file, line, character):
    """Exact-type names after 'set ... to'. Position is zero-based LSP UTF-16.
    None means use ordinary completion; an empty match is still a typed result.
    """
    from .types import check, Con, words

    def same(a, b):
        return (isinstance(a, Con) and isinstance(b, Con) and a.name == b.name
                and len(a.args) == len(b.args) and all(same(x, y) for x, y in zip(a.args, b.args)))

    rows = src.split("\n")
    if not 0 <= line < len(rows) or character < 0:
        return None
    field_target = False
    try:
        head = rows[line].encode("utf-16-le")[:2 * character].decode("utf-16-le")
        toks = canonical(head, line + 1, file, Lexicon())
        if len(toks) < 3 or toks[0].kind != "SET" or toks[-1].kind != "TO":
            return None
        # A field target that fails on this line is not a newly declared name.
        field_target = (len(toks) >= 5 and toks[-3].kind == "WORD" and toks[-3].value == "of"
                        and toks[-2].kind == "WORD" and all(t.kind == "WORD" for t in toks[1:-3]))
        # Read the target back into itself. Only check the prefix, never run it.
        probe = "\n".join(rows[:line] + [head + " " + show(toks[1:-1]) + "."])
        prog, funcs = parse_program(probe, file)
        types = check(prog, funcs)
    except EngError as error:
        return [] if field_target and error.file == file and error.line == line + 1 else None
    except (UnicodeError, RecursionError):
        return None
    stmt = next((s for s in walk_stmts(prog) if isinstance(s, Assign)
                 and s.line == line + 1 and s.file == file), None)
    if stmt is None or not isinstance(stmt.expr, (Field, Var, Lookup)):
        return None
    expected = types.of(stmt.expr)
    owner = next((s.sig.name for s in prog if isinstance(s, FuncDef)
                  and any(t is stmt for t in walk_stmts(s.sig.body))), None)
    visible = {n: t for n, _, t in types.variables("global") if not n.startswith(USER)}
    if owner:
        visible.update((n, t) for n, f, t in types.variables("local") if f == owner)
    return [(n.replace(".", "'s "), words(t)) for n, t in visible.items() if same(expected, t)]
