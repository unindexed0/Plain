"""plain fmt: one layout for every program. compiler-rs/src/fmt.rs does exactly the same.

The words stay as they are: synonyms are part of how a program reads. What changes is the layout:
two spaces of indentation for each level of the program's real structure, a long sentence's next
lines one level deeper, comments with the sentence after them, no spaces at the ends of lines and
at most one empty line in a row. The result must give the same Core IR, or nothing is written."""

import json

from .core import FuncDef, If


def first_words(line, contractions):
    words = line.strip().lower().replace(",", " ").replace(".", " ").replace(":", " ").split()
    out = []
    for w in words:
        out += contractions.get(w, w).split()
    return out


def starts_with(words, forms):
    return any(words[:len(f)] == f for f in forms)


def depths(prog, file, chained):
    """line -> the smallest depth of a sentence that starts there (in this file).
    chained(line): the line starts with "otherwise", so an "if" there continues a chain."""
    found, links = {}, set()

    def put(line, d, f):
        if line and (f or file) == file:
            found[line] = min(found.get(line, d), d)

    def walk(body, d):
        for s in body:
            if isinstance(s, FuncDef):
                put(s.sig.line, d, s.sig.file)
                walk(s.sig.body, d + 1)
                continue
            put(s.line, d, s.file)
            for attr in ("body", "then", "else_", "handler"):
                sub = getattr(s, attr, None)
                if isinstance(sub, list):
                    link = (attr == "else_" and len(sub) == 1 and isinstance(sub[0], If) and sub[0].line != s.line
                            and chained(sub[0].line))
                    if link:
                        links.add(sub[0].line)
                    walk(sub, d if link else d + 1)
    walk(prog, 0)
    return found, links


def layout(src, prog, file, lx_path):
    with open(lx_path, encoding="utf-8") as f:
        data = json.load(f)
    words_of = lambda kw: sorted((f.split() for f in data["words"][kw]), key=len, reverse=True)
    ends, elses, errors = words_of("END"), words_of("OTHERWISE"), words_of("ON_ERROR")
    contractions = data["contractions"]
    from .syntax import continues, is_comment, normalize_quotes, split_sentences
    from .app_tests import split_tests

    raw = [l.replace("\t", "    ").rstrip() for l in normalize_quotes(src).split("\n")]
    found, links = depths(prog, file, lambda n: 0 < n <= len(raw) and starts_with(first_words(raw[n - 1], contractions), elses))
    for case in split_tests(split_sentences(src, file))[1]:
        for step in case.steps:
            found[step.line] = 1
        found[case.line] = 0
        if case.end:
            found[case.end] = 0
    stmt_lines = sorted(found)
    depth = {}
    last_code, last_depth, start_depth = None, 0, 0
    for n, text in enumerate(raw, 1):
        if not text.strip() or is_comment(text):
            continue
        low = text.strip().lower()
        if last_code is not None and (continues(last_code) or low.startswith(("and then ", "followed by "))):
            depth[n] = start_depth + 1
            last_code = last_code + " " + text.strip()
            continue
        w = first_words(text, contractions)
        marks = starts_with(w, elses) or starts_with(w, errors)
        if n in found:
            d = found[n] - (1 if marks and n not in links else 0)
        elif w in ends:
            d = last_depth - 1
        elif marks:
            later = [found[k] for k in stmt_lines if k > n]
            d = (later[0] if later else last_depth) - 1
        else:
            d = 0
        d = max(d, 0)
        depth[n] = start_depth = last_depth = d
        last_code = text.strip()
    entries = []                    # line numbers; None for one empty line
    for n, text in enumerate(raw, 1):
        if text.strip():
            entries.append(n)
        elif entries and entries[-1] is not None:
            entries.append(None)
    while entries and entries[-1] is None:
        entries.pop()
    out = []
    for k, n in enumerate(entries):
        if n is None:
            out.append("")
            continue
        d = depth.get(n)
        if d is None:               # a comment: it goes with the sentence after it
            d = next((depth[m] for m in entries[k + 1:] if m is not None and m in depth), 0)
        out.append("  " * d + raw[n - 1].strip())
    return "\n".join(out) + "\n"
