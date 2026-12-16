"""Opt-in editor fixes for one unresolved call, without downloading or writing."""

import os
from pathlib import Path
import re

from .definition import definition
from .errors import EngError
from .modules import directive
from .packages import cached, check_address, is_address, open_package, read_lock
from .parser import parse_program
from .syntax import Lexicon, canonical, split_sentences
from .types import check

ORIGIN = {"line": 0, "character": 0}
LIMIT = 64
SIZE = 256 * 1024


def exported(text, path, word, lx):
    return any(directive(canonical(s.text, s.line, s.file, lx)) == ("export", word, "")
               for s in split_sentences(text, str(path)) if s.text.lower().startswith("use "))


def suggestions(src, file, uri, selection, version, docs):
    if type(version) is not int or version <= 0 or not uri.startswith("file:///") or not file.endswith(".eng") or len(src.encode()) > SIZE:
        return []
    try:
        line, col = (selection["start"][key] for key in ("line", "character"))
        if type(line) is not int or type(col) is not int or min(line, col) < 0:
            return []
        raw = src.split("\n")[line]
        prefix = raw.encode("utf-16-le")[:2 * col].decode("utf-16-le")
        cursor = len(prefix)
        match = next((m for m in re.finditer(r"[A-Za-z][A-Za-z0-9_]*", raw)
                      if m.start() <= cursor < m.end()), None)
    except (KeyError, TypeError, IndexError, UnicodeError):
        return []
    if match is None:
        return []
    try:
        check(*parse_program(src, file))
        return []
    except EngError as e:
        if e.line != line + 1 or (e.file and os.path.abspath(e.file) != os.path.abspath(file)):
            return []
    except (OSError, UnicodeError, RecursionError):
        return []
    word = match[0].lower()
    root = Path(file).parent
    lx = Lexicon()
    candidates = []
    for path in sorted(root.glob("*.eng")):
        if path.name == Path(file).name or not re.fullmatch(r"[A-Za-z0-9_-]+\.eng", path.name):
            continue
        try:
            if not path.is_file() or path.is_symlink() or path.stat().st_size > SIZE:
                continue
            candidates.append((path, 'use "' + path.name + f'" only {word}.', path.name, None))
            if len(candidates) >= LIMIT:
                break
        except OSError:
            continue
    for name, entry in sorted(read_lock(root, "names").items())[:LIMIT]:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or not isinstance(entry, dict):
            continue
        v, url = entry.get("version"), entry.get("url")
        if not isinstance(v, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", v) or not isinstance(url, str) or "://" not in url:
            continue
        try:
            if not is_address(url):
                continue
            check_address(url, 0, file)
            path = Path(cached(root, url))
            if not path.resolve().is_relative_to(root.resolve() / "plain-packages"):
                continue
            if not path.is_file() or path.is_symlink() or path.stat().st_size > SIZE:
                continue
            _, text = open_package(root, file, url, 0, file)
            candidates.append((path, f'use the package "{name}" version "{v}".', f"{name} {v} (installed package)", text))
        except (EngError, OSError, UnicodeError):
            continue
    actions = []
    for path, statement, label, loaded in candidates:
        try:
            text = loaded if loaded is not None else path.read_text(encoding="utf-8")
            if not exported(text, path, word, lx):
                continue
            insert = statement + ("\r\n" if "\r\n" in src else "\n")
            resolved = definition(insert + src, file, (line + 1, col), False, docs)
            if not resolved or resolved[0]["uri"] != path.absolute().as_uri():
                continue
        except (EngError, OSError, UnicodeError, RecursionError):
            continue
        actions.append({"title": f"Import {word} from {label}", "kind": "quickfix",
                        "edit": {"documentChanges": [{"textDocument": {"uri": uri, "version": version},
                            "edits": [{"range": {"start": ORIGIN, "end": ORIGIN}, "newText": insert}]}]}})
    return actions
