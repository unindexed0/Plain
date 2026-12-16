"""Opt-in, file-local bindings for named prefix functions. No file or network I/O."""
import os

from .errors import EngError


def directive(toks):
    """Only recognize forms that were previously invalid use statements."""
    if not toks or toks[0].kind != "USE":
        return None
    if (len(toks) == 5 and toks[1].kind == toks[3].kind == "WORD" and toks[1].value == "template"
            and toks[2].kind == toks[4].kind == "STR" and toks[3].value == "for"):
        return ("template", toks[2].value, toks[4].value)
    if len(toks) == 3 and toks[1].kind == toks[2].kind == "WORD" and toks[1].value in ("export", "private"):
        return (toks[1].value, toks[2].value, "")
    if (len(toks) in (4, 6) and toks[1].kind == "STR" and all(t.kind == "WORD" for t in toks[2:])
            and toks[2].value == "only" and (len(toks) == 4 or toks[4].value == "as")):
        return ("only", toks[3].value, toks[-1].value)
    return None


class Modules:
    def __init__(self):
        self.cache_sources = []
        self.record_sources = False
        self.navigation_sources = None
        self.declarations = {}
        self.named_entries = set()
        self.edges = []
        self.bindings = {}
        self.package_users = {}
        self.template_headers = []
        self.templates = {}

    def declare(self, s, form):
        kind, name, _ = form
        entries = self.declarations.setdefault(s.file, {})
        if name in entries:
            raise EngError(f'Duplicate visibility for "{name}".', s.line, s.file)
        entries[name] = (kind == "export", s.line)

    def bind(self, sigs):
        if not self.declarations and not any(form for _, _, form in self.edges):
            return
        # Module-local names and imported aliases point to the original signature.
        # No clones of bodies, no rewriting of strings or identifiers.
        local = {file: {} for file in self.declarations}
        for sig in sigs:
            if sig.file not in local:
                continue
            if (sig.adjective or sig.pattern[0][:2] != ("lit", "WORD")
                    or not sig.returns and (sig.file not in self.named_entries or sig.part or sig.dispatch or sig.member_of)):
                raise EngError("Explicit modules support only prefix functions.", sig.line, sig.file)
            name = sig.pattern[0][2]
            if name in local[sig.file]:
                raise EngError(f'Module function "{name}" needs a unique first word.', sig.line, sig.file)
            local[sig.file][name] = sig
        exported = {}
        for file, entries in self.declarations.items():
            public = {}
            for name, (visible, line) in entries.items():
                if name not in local[file]:
                    raise EngError(f'No function starts with "{name}" in this file.', line, file)
                if visible:
                    public[name] = local[file][name]
            exported[os.path.abspath(file)] = public
        self.bindings = local
        for s, target, form in self.edges:
            public = exported.get(target, {})
            if form:
                _, name, alias = form
                if name not in public:
                    raise EngError(f'This file does not export "{name}".', s.line, s.file)
                public = {alias: public[name]}
            for alias, sig in public.items():
                names = self.bindings.setdefault(s.file, {})
                if alias in names and names[alias] is not sig:
                    raise EngError(f'More than one function is bound to "{alias}".', s.line, s.file)
                names[alias] = sig
