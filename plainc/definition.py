"""Definition links resolve checked expressions, never a search for a matching name."""

import os
from pathlib import Path

from .core import Assign, Call, Field, FuncDef, Var, stmt_exprs, walk_expr, walk_stmts
from .errors import EngError
from .parser import parse_program
from .syntax import split_sentences_with_origins, tokenize_with_offsets
from .types import check


def position(src, point):
    line, col = point
    text = src.split("\n")[line - 1]
    return line - 1, len(text[:col - 1].encode("utf-16-le")) // 2


def as_range(src, span):
    return {side: {"line": line, "character": col}
            for side, (line, col) in zip(("start", "end"), (position(src, pt) for pt in span))}


def span(points, lo, hi):
    a, b = points[lo], points[hi - 1]
    return (a, (b[0], b[1] + 1)) if a and b else None


def same_var(a, b):
    return (a.scope, a.func, a.name) == (b.scope, b.func, b.name)


def destination(expr, statements, kinds):
    if isinstance(expr, Call):
        sig = expr.func
        if sig.dispatch:
            return None
        while sig.origin:
            sig = sig.origin
        return sig.file, sig.line, "header", ""
    if isinstance(expr, Field):
        kind = getattr(expr, "kind", None)
        while kind and expr.field not in kind.own:
            kind = kinds.by_name.get(kind.parent)
        return (kind.file, kind.line, "field", expr.field.replace("_", " ")) if kind else None
    if isinstance(expr, Var):
        sig = next((s.sig for s in statements if isinstance(s, FuncDef) and s.sig.name == expr.func), None)
        if expr.scope != "local":
            sig = None
        if sig and expr.name in sig.params:
            return sig.file, sig.line, "parameter", expr.name
        for s in statements:
            if (isinstance(s, Assign) and isinstance(s.target, Var)
                    and getattr(s.target, "navigation_binding", False) and same_var(expr, s.target)):
                return s.file, s.line, "assignment", expr.name
    return None


def locate(src, file, line, role, name):
    found = []
    for sentence, points in split_sentences_with_origins(src, file):
        if sentence.line != line:
            continue
        raw = tokenize_with_offsets(sentence.text, line, file)
        words = [t.text.lower() for t, _ in raw]
        if not words:
            continue
        cut = next((i for i, (t, _) in enumerate(raw) if t.kind == "COMMA"), len(raw))
        if role in ("header", "parameter"):
            if words[0] != "to" or cut <= 1:
                continue
            head_span = span(points, raw[0][1][0], raw[cut - 1][1][1])
            if role == "header":
                sel = span(points, raw[1][1][0], raw[cut - 1][1][1])
                if sel and head_span:
                    found.append((head_span, sel))
                continue
            lo, hi = 1, cut
        elif role == "assignment":
            if words[0] not in ("set", "let"):
                continue
            lo = 2 if words[1:2] == ["the"] else 1
            hi = next((i for i in range(lo, len(words)) if words[i] in ("to", "be")), lo)
            if words[lo:hi] != name.split():
                continue
            head_span = span(points, raw[0][1][0], raw[-1][1][1])
        else:
            lo = next((i + 1 for i, w in enumerate(words) if w in ("has", "have", "with")), len(words))
            hi = len(words)
            head_span = span(points, raw[0][1][0], raw[-1][1][1])
        parts = name.split()
        for i in range(lo, hi - len(parts) + 1):
            if words[i:i + len(parts)] != parts or any(t.kind != "WORD" for t, _ in raw[i:i + len(parts)]):
                continue
            if role == "field":
                # Only a declared field label, never a word inside a field's type.
                prev = words[i - 1]
                if prev in ("a", "an", "the", "some") and i >= lo + 1:
                    prev = words[i - 2]
                if prev not in ("has", "have", "with", ",", "and"):
                    continue
                if i + len(parts) < hi and words[i + len(parts)] not in ("(", ",", "and"):
                    continue
            sel = span(points, raw[i][1][0], raw[i + len(parts) - 1][1][1])
            if head_span and sel:
                found.append((head_span, sel))
    return found[0] if len(found) == 1 else None


def definition(src, file, cursor, links, documents=None):
    try:
        prog, funcs = parse_program(src, file, _navigation=True)
        sources = funcs.modules.navigation_sources
        if documents is not None and any(
                os.path.abspath(path) in documents
                and documents[os.path.abspath(path)].replace("\r\n", "\n") != loaded.replace("\r\n", "\n")
                for path, loaded in sources.items()):
            return None  # An unsaved import is not what the compiler resolved.
        types = check(prog, funcs)
        statements = list(walk_stmts(prog))
        found = []
        for s in statements:
            if getattr(s, "file", "") != file:
                continue
            for e in (e for top in stmt_exprs(s) for e in walk_expr(top)):
                authored = getattr(e, "navigation", None)
                if authored is None:
                    continue
                lo, hi = (position(src, pt) for pt in authored)
                if lo <= cursor < hi:
                    target = destination(e, statements, types.kinds)
                    if target and target not in [v[0] for v in found]:
                        found.append((target, authored))
        if len(found) != 1:
            return None
        (target, line, role, name), origin = found[0]
        if not line or not target:
            return None
        target_src = sources.get(target)
        if target_src is None:
            return None
        bounds = locate(target_src, target, line, role, name)
        if not bounds:
            return None
        extent, selection = (as_range(target_src, r) for r in bounds)
        uri = Path(os.path.abspath(target)).as_uri()
        if not links:
            return [{"uri": uri, "range": selection}]
        return [{"originSelectionRange": as_range(src, origin), "targetUri": uri,
                 "targetRange": extent, "targetSelectionRange": selection}]
    except (EngError, OSError, UnicodeError, RecursionError, IndexError):
        return None


def project_paths(root):
    paths = []
    for visited, (folder, dirs, files) in enumerate(os.walk(root), 1):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ("target", "plain-packages", "node_modules"))
        if visited > 512 or len(paths) > 256:
            return None
        paths.extend(Path(folder) / n for n in sorted(files) if n.endswith(".eng"))
    if len(paths) > 256:
        return None
    return paths


def references(root, file, cursor, documents, include_declaration, rename=False):
    """Rebuild a bounded checked snapshot per request; never return stale disk results."""
    root = Path(root)
    file = os.path.abspath(file)
    if not root.is_dir() or root.resolve() != root or not Path(file).is_relative_to(root):
        return []
    paths = project_paths(root)
    if paths is None:
        return []
    uses, declarations, selected = [], {}, set()
    for path in paths:
        try:
            if path.resolve() != path or path.stat().st_size > 1024 * 1024:
                continue
            entry = str(path)
            src = documents[entry] if entry in documents else path.read_text(encoding="utf-8")
            if len(src.encode("utf-8")) > 1024 * 1024:
                continue
            prog, funcs = parse_program(src, entry, _navigation=True, _navigation_docs=documents)
            sources = funcs.modules.navigation_sources
            types = check(prog, funcs)
            statements = list(walk_stmts(prog))
            for s in statements:
                if getattr(s, "file", "") != entry:
                    continue
                for e in (e for top in stmt_exprs(s) for e in walk_expr(top)):
                    origin = getattr(e, "navigation", None)
                    target = destination(e, statements, types.kinds) if origin else None
                    if not target or not target[1] or target[0] not in sources:
                        continue
                    dest, line, role, name = target
                    bounds = locate(sources[dest], dest, line, role, name)
                    if not bounds:
                        continue
                    identity = (os.path.abspath(dest), bounds[1], role)
                    if not Path(identity[0]).is_relative_to(root):
                        continue
                    declarations[identity] = sources[dest]
                    uses.append((identity, entry, src, origin))
                    if entry == file and position(src, origin[0]) <= cursor < position(src, origin[1]):
                        selected.add(identity)
        except (EngError, OSError, UnicodeError, RecursionError, IndexError):
            continue
    selected |= {key for key, src in declarations.items() if key[0] == file
                 and position(src, key[1][0]) <= cursor < position(src, key[1][1])}
    if len(selected) != 1:
        return []
    key = selected.pop()
    if rename and key[2] != "header":
        return []
    hits = {(path, span): src for identity, path, src, span in uses if identity == key}
    if include_declaration:
        hits[(key[0], key[1])] = declarations[key]
    return [dict({"uri": Path(path).as_uri(), "range": as_range(hits[path, span], span)},
                 **({"declaration": (path, span) == (key[0], key[1])} if rename else {}))
            for path, span in sorted(hits)]
