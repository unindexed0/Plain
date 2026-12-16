"""Conservative independent type diagnostics from fresh, disjoint inference scopes."""
from .core import Assign, Bin, BoolLit, Cmp, Concat, Dec, ListLit, Logic, Nothing, Num, Print, Text, Truth, Var
from .errors import EngError
from .parser import parse_program
from .syntax import split_sentences_with_origins
from .types import check

MAX_SOURCE = 64 * 1024
MAX_STATEMENTS = 128
MAX_PROBES = 8


def variables(e, out):
    if isinstance(e, Var):
        if e.scope != "global":
            return False
        out.add(e.name)
        return True
    if isinstance(e, (Text, Num, Dec, BoolLit, Nothing, Truth)):
        return True
    if isinstance(e, (Bin, Cmp)):
        return variables(e.left, out) and variables(e.right, out)
    if isinstance(e, Concat):
        return all(variables(x, out) for x in e.parts)
    if isinstance(e, ListLit):
        return all(variables(x, out) for x in e.items)
    if isinstance(e, Logic):
        return all(variables(x, out) for x in e.args)
    return False


def component_names(stmt):
    names = set()
    if isinstance(stmt, Assign):
        if isinstance(stmt.target, Var) and variables(stmt.target, names) and variables(stmt.expr, names):
            return names
    elif isinstance(stmt, Print) and all(variables(x, names) for x in stmt.parts):
        return names
    return None


def groups(program):
    groups = []
    for i, stmt in enumerate(program):
        names = component_names(stmt)
        if names is None:
            return []
        selected, rest = [i], []
        for old, indices in groups:
            if names & old:
                selected += indices
                names |= old
            else:
                rest.append((old, indices))
        rest.append((names, sorted(selected)))
        groups = rest
    return sorted((indices for _, indices in groups), key=lambda g: g[0])


def range_at(mapping, lines):
    first = next((p for p in mapping if p), None)
    last = next((p for p in reversed(mapping) if p), None)
    if not first or not last:
        return None

    def position(point, extra):
        line, scalar = point
        return {"line": line - 1, "character": len(lines[line - 1][:scalar - 1 + extra].encode("utf-16-le")) // 2}
    return {"start": position(first, 0), "end": position(last, 1)}


def recover(src, file, lx, strict, first):
    """Mutate the reported error only; never resume shared or failed inference."""
    if first.more or not first.line or first.file != file or len(src) > MAX_SOURCE or len(src.encode()) > MAX_SOURCE:
        return
    try:
        physical = split_sentences_with_origins(src, file)
        if not 1 <= len(physical) <= MAX_STATEMENTS:
            return
        program, funcs = parse_program(src, file, lx, strict=strict)
        if (funcs.sigs or funcs.constants or funcs.modules.edges or len(program) != len(physical)
                or any(s.file != file or s.line != row.line for s, (row, _) in zip(program, physical))):
            return
        components = groups(program)
        # Always probe components that contain a statement on the original failing line first.
        ordered = sorted(components, key=lambda group: (not any(physical[i][0].line == first.line for i in group), group[0]))
        lines = src.split("\n")
        found = []
        for indices in ordered[:MAX_PROBES]:
            fresh, defs = parse_program(src, file, lx, strict=strict)
            trial = [fresh[i] for i in indices]
            # Disambiguate multiple sentences on one physical line. Change locations only in this scratch tree.
            for index, stmt in zip(indices, trial):
                stmt.line = index + 1
            try:
                check(trial, defs)
            except EngError as err:
                index = (err.line or 0) - 1
                if index not in indices or err.file != file or err.more:
                    continue
                row, mapping = physical[index]
                err.line, err.range = row.line, range_at(mapping, lines)
                found.append((index, err))
        found.sort(key=lambda item: item[0])
        primary = next((err for _, err in found if err.message == first.message and err.line == first.line), None)
        if primary is not None:
            first.range = primary.range
            first.more = [err for _, err in found if err is not primary]
    except (EngError, RecursionError, UnicodeError):
        # Incomplete source or an unsupported scope keeps the ordinary diagnostic.
        return
