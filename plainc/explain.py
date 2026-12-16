"""plain explain: how the compiler read each sentence, written back in one plain way.

Brackets show what goes with what: "say (price times 3) and then ((price times 0.15) rounded)".
compiler-rs/src/explain.rs prints exactly the same."""

from .core import (job_words, AddTo, Ask, Assign, Await, Break, Builtin, CallStmt, Continue, CopyFile, DeleteFile, Eval, Exit, Fail, ForEach,
                   ForRange, FuncDef, Handler, If, Persist, Print, RemoveAt, RemoveKey, RemoveValue, Repeat, Reply,
                   Return, Reverse, Sort, Text, Truth, Try, While, WriteFile, english, is_as_one)
import os

from .types import words


def parts(xs):
    return " and then ".join(english(x, len(xs) == 1) for x in xs)


def handler_head(cond):
    if isinstance(cond, Truth):
        return "when someone sends anything:"
    if isinstance(cond, Builtin) and cond.name == "every":
        return job_words(cond) + ":"
    if isinstance(cond, Builtin) and cond.name == "web_is" and all(isinstance(a, Text) for a in cond.args):
        method = cond.args[0].value
        if len(cond.args) == 3 and cond.args[2].value == "rest-header-token":
            how = "uses another method at" if method == "*" else f"sends {method} to"
        else:
            how = "opens" if method == "GET" else "posts to"
        return f"when someone {how} {english(cond.args[1])}:"
    return f"when someone sends a message where {english(cond)}:"


def describe(s):
    """(the sentence, [(heading, nested statements)])"""
    if isinstance(s, Assign) and isinstance(s.expr, Builtin) and s.expr.name == "catch_record":
        return f"catch {s.expr.args[0].value} as {english(s.target)}, otherwise propagate the error.", []
    if isinstance(s, Assign):
        return f"set {english(s.target)} to {english(s.expr)}.", []
    if isinstance(s, AddTo):
        return f"add {english(s.expr)} to {english(s.target)}.", []
    if isinstance(s, Print):
        return f"say {parts(s.parts)}.", []
    if isinstance(s, WriteFile):
        return f"{'add' if s.append else 'write'} {parts(s.parts)} to the file {english(s.path)}.", []
    if isinstance(s, Reply):
        b = f" with the buttons {', '.join(english(x) for x in s.buttons)}" if s.buttons else ""
        return f"reply {parts(s.parts)}{b}.", []
    if isinstance(s, Repeat):
        return f"repeat {english(s.count)} times:", [("", s.body)]
    if isinstance(s, While):
        return f"while {english(s.cond)}:", [("", s.body)]
    if isinstance(s, ForEach):
        return f"for every {english(s.var)} in {english(s.items)}:", [("", s.body)]
    if isinstance(s, ForRange):
        down = "down " if s.down else ""
        return f"for every {english(s.var)} from {english(s.start)} {down}to {english(s.end)}:", [("", s.body)]
    if isinstance(s, If):
        return f"if {english(s.cond)}:", [("", s.then)] + ([("otherwise:", s.else_)] if s.else_ is not None else [])
    if isinstance(s, Break):
        return "stop the loop.", []
    if isinstance(s, Continue):
        return "go on to the next one.", []
    if isinstance(s, Exit):
        return "stop the program.", []
    if isinstance(s, Return):
        return (f"give back {english(s.expr)}." if s.expr is not None else "stop here."), []
    if isinstance(s, RemoveValue):
        return f"remove {english(s.value)} from {english(s.items)}.", []
    if isinstance(s, RemoveAt):
        return f"remove item {english(s.index)} from {english(s.items)}.", []
    if isinstance(s, RemoveKey):
        return f"remove {english(s.key)} from {english(s.table)}.", []
    if isinstance(s, CopyFile):
        a, b, size, *limit = map(english, s.args)
        suffix = f" up to {limit[0]} bytes" if limit else ""
        return f"copy file {a} to new file {b} in blocks of {size} bytes{suffix}.", []
    if isinstance(s, DeleteFile):
        return f"delete the file {english(s.path)}.", []
    if isinstance(s, Sort):
        by = f" by {english(s.key)} for every {english(s.var)}" if s.key is not None else ""
        return f"sort {english(s.items)}{by}{' from largest to smallest' if s.descending else ''}.", []
    if isinstance(s, Eval) and isinstance(s.expr, Builtin) and s.expr.name == "cancel_pending":
        return f"cancel pending {english(s.expr.args[0])}.", []
    if isinstance(s, Eval) and isinstance(s.expr, Await):
        return f"wait for {english(s.expr.job)}.", []
    if isinstance(s, Eval) and isinstance(s.expr, Builtin) and s.expr.name == "raise_record":
        msg, payload = s.expr.args
        return f"fail with {english(msg)} carrying {english(payload)}.", []
    if isinstance(s, Eval):
        run = "run " if isinstance(s.expr, Builtin) and s.expr.name == "db_query" else ""
        return f"{run}{english(s.expr)}.", []
    if is_as_one(s):
        return "as one change:", [("", s.body)]
    if isinstance(s, Try):
        if s.handler is None:
            return "try, and if that fails, go on:", [("", s.body)]
        return "try:", [("", s.body), ("if that fails:", s.handler)]
    if isinstance(s, Fail):
        return f"fail with {parts(s.parts)}{f' as {chr(34)}{s.kind}{chr(34)}' if s.kind else ''}.", []
    if isinstance(s, Reverse):
        return f"reverse {english(s.items)}.", []
    if isinstance(s, Ask):
        return f"ask {english(s.prompt)} and remember the answer as {english(s.target)}.", []
    if isinstance(s, CallStmt):
        return f"{english(s.call)}.", []
    if isinstance(s, Persist):
        return f"keep the memory in the file {english(s.path)}.", []
    if isinstance(s, Handler):
        return handler_head(s.cond), [("", s.body)]
    return str(s), []


def lines_of(stmts, depth, out):
    for s in stmts:
        head, subs = describe(s)
        out.append((s.line, "  " * depth + head))
        for label, body in subs:
            if label:
                out.append((s.line, "  " * depth + label))
            lines_of(body, depth + 1, out)


def readings(prog, types, file):
    """Each sentence as the compiler read it, in the order of the source, with its line."""
    items = []          # (file, line, order, lines)
    order = 0
    for k in (types.kinds.by_name.values() if types.kinds else []):
        if k.line == 0 or (not k.fields and not k.parent):
            continue          # kinds of the standard library
        fields = ", ".join(f"{k.field_display.get(f, f)} ({words(t)})" for f, t in types.kind_fields(k))
        parent = f", a kind of {k.parent}" if k.parent else ""
        items.append((k.file or file, k.line, order, [(k.line, f"the kind {k.name}{parent}: {fields or 'no fields'}.")]))
        order += 1
    seen = set()
    for s in prog:
        out = []
        if isinstance(s, FuncDef):
            sig = s.sig
            key = (sig.file, sig.line)
            made = sig.dispatch is not None or (sig.origin is not None and sig.origin.dispatch is not None)
            if made or key in seen:
                continue          # made by the compiler: a family's function, or a copy for other types
            seen.add(key)
            out.append((sig.line, f"to {sig.display}:"))
            lines_of(sig.body, 1, out)
            items.append((sig.file or file, sig.line, order, out))
        else:
            lines_of([s], 0, out)
            items.append((s.file or file, s.line, order, out))
        order += 1
    files = []
    for f, *_ in items:
        if f not in files:
            files.append(f)
    items.sort(key=lambda it: (files.index(it[0]) if it[0] != file else -1, it[1], it[2]))
    return items, len(files)


def explain(prog, types, file):
    items, file_count = readings(prog, types, file)
    text, last = [], None
    for f, _, _, out in items:
        if f != last and file_count > 1:
            text.append(f"{os.path.basename(f)}:")
            last = f
        text += [f"{line:4} | {words_}" for line, words_ in out]
    if types.settings:
        text.append("Settings required: " + ", ".join(types.settings) + ".")
    return "\n".join(text)
