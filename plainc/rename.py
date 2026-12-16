"""Fail-closed rename of one project-local prefix function."""
import os
from pathlib import Path
import re

from .definition import project_paths, references
from .errors import EngError
from .parser import parse_program
from .syntax import split_sentences, tokenize_with_offsets
from .types import check


def rename(root, file, cursor, name, documents, path_of):
    def refused(reason):
        raise EngError("Rename refused: " + reason)
    if not isinstance(name, str) or not re.fullmatch(r"[a-z]{1,40}", name):
        refused("use one lowercase ASCII word for the new prefix.")
    root = Path(root)
    paths = project_paths(root)
    if paths is None:
        refused("the project exceeds the checked workspace limits.")
    documents = dict(documents)
    from collections import Counter
    words = Counter()
    for p in paths:
        if p.resolve() != p or p.stat().st_size > 1024 * 1024:
            refused("the entire project must consist of readable local source files.")
        entry = str(p)
        if entry not in documents:
            with p.open(encoding="utf-8", newline="") as f:
                documents[entry] = f.read()
        if len(documents[entry].encode("utf-8")) > 1024 * 1024:
            refused("the entire project must consist of readable local source files.")
        for sentence in split_sentences(documents[entry], entry):
            tokens = [t for t, _ in tokenize_with_offsets(sentence.text, sentence.line, entry)]
            if tokens and tokens[0].kind == "WORD" and tokens[0].value.lower() == "use":
                if (len(tokens) != 2 or tokens[1].kind != "STR"
                        or not (p.parent / tokens[1].value).resolve().is_relative_to(root)
                        or not (p.parent / tokens[1].value).is_file()):
                    refused("selective aliases, packages and imports outside this project are not supported.")
            words.update(t.value.lower() for t in tokens if t.kind == "WORD")
            if any(t.kind == "WORD" and t.value.lower() == name for t in tokens):
                refused("the new word already occurs in project code.")
    def verify(sources):
        try:
            for p in paths:
                pr, fs = parse_program(sources[str(p)], str(p), _navigation=True, _navigation_docs=sources)
                check(pr, fs)
        except (EngError, RecursionError):
            refused("the project would no longer check, or already has an error.")
    verify(documents)
    hits = references(str(root), file, cursor, documents, True, rename=True)
    if len(hits) < 2:
        refused("select a checked prefix function with a project reference.")
    old = None
    candidate_at = None
    edits = {}
    for hit in sorted(hits, key=lambda h: not h["declaration"]):
        uri = hit["uri"]
        path = os.path.abspath(path_of(uri))
        at = hit["range"]["start"]
        line, col = at["line"], at["character"]
        raw = documents[path].split("\n")[line]
        byte = raw.encode("utf-16-le")
        head = byte[:col * 2].decode("utf-16-le")
        tail = byte[col * 2:].decode("utf-16-le")
        match = re.match(r"(?i)find[ \t]+(?:the[ \t]+)?([a-z]+)\b" if hit["declaration"] else r"([A-Za-z]+)\b", tail)
        if not match:
            refused("this function does not have an editable, unaliased prefix.")
        word = match[1].lower()
        if hit["declaration"]:
            old = word
            candidate_at = (path, line, col + match.start(1))
        if old != word:
            refused("the call uses an alternate spelling or alias.")
        start = col + match.start(1)
        end = col + match.end(1)
        edits.setdefault(uri, []).append((line, start, end))
    if words[old] != len(hits):
        refused("the old word has other uses that cannot be renamed safely.")
    changed = dict(documents)
    for uri, spans in edits.items():
        path = path_of(uri)
        lines = changed[path].split("\n")
        for line, lo, hi in sorted(spans, reverse=True):
            raw = lines[line].encode("utf-16-le")
            lines[line] = (raw[:2*lo] + name.encode("utf-16-le") + raw[2*hi:]).decode("utf-16-le")
        changed[path] = "\n".join(lines)
    verify(changed)
    path, line, col = candidate_at
    if len(references(str(root), path, (line, col), changed, True, rename=True)) != len(hits):
        refused("the new phrase would change how references resolve.")
    return {"changes": {uri: [{"range": {"start": {"line": n, "character": a},
                                          "end": {"line": n, "character": b}}, "newText": name}
                              for n, a, b in sorted(v)] for uri, v in edits.items()}}
