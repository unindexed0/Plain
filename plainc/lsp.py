"""engc.py lsp: a small Language Server for editors (stdio, Content-Length framing).

It checks the program on every change and shows the problem at its line; hovering over a sentence shows
how the compiler read it (as in "engc.py explain")."""

import json
import os
import sys
from urllib.parse import urlparse

from .errors import EngError

# completion kinds of the Language Server Protocol
FUNCTION, CLASS, VARIABLE, KEYWORD = 3, 7, 6, 14


def phrases():
    """Every phrase of the language, once (lexicon.json)."""
    from .syntax import HERE
    with open(os.path.join(HERE, "lexicon.json"), encoding="utf-8") as f:
        words = json.load(f)["words"]
    return sorted({p for forms in words.values() for p in forms})


def read_message(inp):
    length = None
    while True:
        line = inp.readline()
        if not line:
            return None
        line = line.decode("ascii", "replace").strip()
        if not line:
            break
        name, _, value = line.partition(":")
        if name.lower() == "content-length":
            length = int(value)
    if length is None:
        return None
    return json.loads(inp.read(length).decode("utf-8"))


def write_message(out, msg):
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    out.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    out.flush()


def path_of(uri):
    u = urlparse(uri)
    if u.scheme != "file":
        return uri
    from urllib.request import url2pathname
    return url2pathname(u.path)


class Server:
    def __init__(self, out):
        self.out = out
        self.docs = {}
        self.versions = {}
        self.definition_links = False
        self.reference_root = None

    def compile(self, uri, *, all_type_errors=False):
        import engc
        return engc.compile_source(self.docs[uri], path_of(uri), all_type_errors=all_type_errors)

    def quickfix(self, uri, selection):
        """Only edit an unambiguous sentence head that fixes the current document."""
        import engc
        from .syntax import split_sentences
        path = path_of(uri)
        try:
            self.compile(uri)
            return []
        except EngError as error:
            if error.more or not error.line or (error.file and os.path.abspath(error.file) != os.path.abspath(path)):
                return []
            line = error.line - 1
            parts = error.message.split('"')
        if len(parts) != 5 or parts[::2] != ["I don't know the word ", ". Did you mean ", "?"]:
            return []
        old, new = parts[1], parts[3]
        if not all(word.isascii() and word.isalpha() for word in (old, new)):
            return []
        lines = self.docs[uri].split("\n")
        if line >= len(lines):
            return []
        raw = lines[line]
        heads = [s.text for s in split_sentences(raw) if s.text.split()[0] == old]
        if len(heads) != 1 or raw.count(heads[0]) != 1:
            return []
        i = raw.index(heads[0])
        start = len(raw[:i].encode("utf-16-le")) // 2
        end = start + len(old)
        lo, hi = selection.get("start", {}), selection.get("end", {})
        if ((line, end) < (lo.get("line", 0), lo.get("character", 0)) or
                (line, start) > (hi.get("line", line), hi.get("character", end))):
            return []
        lines[line] = raw[:i] + new + raw[i + len(old):]
        engc.compile_source("\n".join(lines), path)
        edit = {"range": {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}},
                "newText": new}
        return [{"title": f'Replace "{old}" with "{new}"', "kind": "quickfix", "edit": {"changes": {uri: [edit]}}}]

    def field_fix(self, uri, selection):
        """Offer a versioned edit only for one uniquely located field-read suggestion."""
        import engc
        import re
        version = self.versions.get(uri)
        if type(version) is not int or not 1 <= version <= 2147483647:
            return []
        path = path_of(uri)
        try:
            self.compile(uri)
            return []
        except EngError as error:
            if error.more or not error.line or (error.file and os.path.abspath(error.file) != os.path.abspath(path)):
                return []
            hint = re.search(r' There is no field "([A-Za-z]+)"\. Did you mean "([A-Za-z]+)"\?$', error.message)
            if not hint:
                return []
            line = error.line - 1
            old, new = hint.groups()
        lines = self.docs[uri].split("\n")
        if line >= len(lines):
            return []
        raw = lines[line]
        matches = list(re.finditer(r"(?<!\w)" + re.escape(old) + r"(?!\w)", raw))
        if len(matches) != 1:
            return []
        i, j = matches[0].span()
        if not re.match(r"[ \t]+[Oo][Ff](?!\w)", raw[j:]):
            return []
        start, end = (len(raw[:pos].encode("utf-16-le")) // 2 for pos in (i, j))
        lo, hi = selection.get("start", {}), selection.get("end", {})
        if ((line, end) < (lo.get("line", 0), lo.get("character", 0)) or
                (line, start) > (hi.get("line", line), hi.get("character", end))):
            return []
        lines[line] = raw[:i] + new + raw[j:]
        engc.compile_source("\n".join(lines), path)
        return [{"title": f'Replace field "{old}" with "{new}"', "kind": "quickfix", "edit": {
            "documentChanges": [{"textDocument": {"uri": uri, "version": version}, "edits": [{
                "range": {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}},
                "newText": new}]}]}}]

    def diagnose(self, uri):
        import engc
        found = []
        try:
            self.compile(uri, all_type_errors=True)
        except EngError as first:
            if first.range is None:
                try:
                    engc.compile_source(self.docs[uri], path_of(uri), authored_through=len(self.docs[uri].split("\n")))
                except EngError as authored:
                    original = [first] + first.more
                    annotated = [authored] + authored.more
                    if [(e.message, e.file) for e in original] == [(e.message, e.file) for e in annotated]:
                        for error, known in zip(original, annotated):
                            error.token_span = known.token_span
                except RecursionError:
                    pass
            lines = self.docs[uri].split("\n")
            for e in [first] + first.more:     # every problem found, each on its line
                if e.file and os.path.abspath(e.file) != os.path.abspath(path_of(uri)):
                    where = f"{os.path.basename(e.file)}, line {e.line}: " if e.line else f"{os.path.basename(e.file)}: "
                    line, msg = 0, where + e.message
                else:
                    line, msg = max((e.line or 1) - 1, 0), e.message
                end = len(lines[line].rstrip("\r").encode("utf-16-le")) // 2 if line < len(lines) else 0
                start = 0
                if e.token_span is not None and (not e.file or os.path.abspath(e.file) == os.path.abspath(path_of(uri))):
                    (source_line, lo), (_, hi) = e.token_span
                    if 1 <= source_line <= len(lines):
                        raw = lines[source_line - 1].rstrip("\r")
                        if 1 <= lo < hi <= len(raw) + 1:
                            line = source_line - 1
                            start = len(raw[:lo - 1].encode("utf-16-le")) // 2
                            end = len(raw[:hi - 1].encode("utf-16-le")) // 2
                exact = e.range if not e.file or os.path.abspath(e.file) == os.path.abspath(path_of(uri)) else None
                span = exact if exact is not None else {
                    "start": {"line": line, "character": start}, "end": {"line": line, "character": end}}
                found.append({"range": span,
                              "severity": 1, "source": "plain", "message": msg})
        except RecursionError:
            pass
        self.notify("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": found})

    def hover(self, uri, line):
        from .explain import explain
        try:
            program = self.compile(uri)
        except EngError:
            return None
        rows, here = [], True
        for r in explain(program.prog, program.types, program.file).split("\n"):
            if " | " not in r:
                here = r[:-1] == os.path.basename(program.file)      # the heading of a file
            elif here and r.split(" | ", 1)[0].strip() == str(line + 1):
                rows.append(r.split(" | ", 1)[1])
        if not rows:
            return None
        return {"contents": {"kind": "markdown", "value": "Read as:\n```\n" + "\n".join(rows) + "\n```"}}

    def complete(self, uri, position=None):
        """Names of this program first (its own words), then the language's phrases."""
        from .parser import assignment_fields, assignment_values
        if position:
            line, end = position["line"], position["character"]
            match = assignment_fields(self.docs[uri], path_of(uri), line, end)
            if match is not None:
                start, fields = match
                replace = {"start": {"line": line, "character": start},
                           "end": {"line": line, "character": end}}
                return [{"label": label, "kind": 5, "detail": detail,
                         "textEdit": {"range": replace, "newText": label}}
                        for label, detail in fields]
            names = assignment_values(self.docs[uri], path_of(uri), position["line"], position["character"])
            if names is not None:
                return [{"label": name, "kind": VARIABLE, "detail": detail} for name, detail in names]
        import re
        items, seen = [], set()

        def add(label, kind, detail):
            if label and label not in seen:
                seen.add(label)
                items.append({"label": label, "kind": kind, "detail": detail})
        try:
            program = self.compile(uri)
            for name, _, t in program.types.variables("global"):
                if not name.startswith("their."):
                    add(name.replace(".", "'s "), VARIABLE, "a name")
            for name, _, t in program.types.variables("user"):
                add("their " + name[len("their."):], VARIABLE, "memory of each visitor")
            for s in program.funcs.sigs if hasattr(program.funcs, "sigs") else []:
                add(s.display, FUNCTION, "your command or function")
            for k in (program.types.kinds.by_name.values() if program.types.kinds else []):
                if k.line:
                    add(k.name, CLASS, "your kind")
        except EngError:
            for m in re.finditer(r"(?im)^\s*(?:set|let)\s+(?:the\s+)?([a-z][\w' ]*?)\s+(?:to|be)\b", self.docs[uri]):
                add(m.group(1), VARIABLE, "a name")
            for m in re.finditer(r"(?im)^\s*to\s+(.+?)\s*[,:]?\s*$", self.docs[uri]):
                add(m.group(1).split(",")[0], FUNCTION, "your command or function")
        for p in phrases():
            add(p, KEYWORD, "Plain")
        return items

    def notify(self, method, params):
        write_message(self.out, {"jsonrpc": "2.0", "method": method, "params": params})

    def handle(self, msg):
        method, params, mid = msg.get("method"), msg.get("params") or {}, msg.get("id")
        result = None
        if method == "initialize":
            root = params.get("rootUri")
            self.reference_root = os.path.abspath(path_of(root)) if isinstance(root, str) and root.startswith("file:///") else None
            client = params.get("capabilities", {}).get("textDocument", {}).get("definition", {})
            self.definition_links = client.get("linkSupport") is True
            result = {"capabilities": {"positionEncoding": "utf-16", "textDocumentSync": 1, "codeActionProvider": True, "hoverProvider": True, "definitionProvider": True, "referencesProvider": True, "renameProvider": True, "completionProvider": {}},
                      "serverInfo": {"name": "plain"}}
        elif method in ("textDocument/didOpen", "textDocument/didChange"):
            doc = params["textDocument"]
            text = doc["text"] if method == "textDocument/didOpen" else params["contentChanges"][-1]["text"]
            self.docs[doc["uri"]] = text
            self.versions[doc["uri"]] = doc.get("version")
            self.diagnose(doc["uri"])
        elif method == "textDocument/didClose":
            uri = params["textDocument"]["uri"]
            self.docs.pop(uri, None)
            self.versions.pop(uri, None)
            self.notify("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": []})
        elif method == "textDocument/codeAction":
            uri = params["textDocument"]["uri"]
            result = []
            if uri in self.docs and "quickfix" in params.get("context", {}).get("only", ["quickfix"]):
                try:
                    result = self.quickfix(uri, params.get("range", {})) or self.field_fix(uri, params.get("range", {}))
                except (EngError, RecursionError):
                    pass
                try:
                    from .auto_imports import suggestions
                    docs = {os.path.abspath(path_of(key)): value for key, value in self.docs.items() if key != uri}
                    result += suggestions(self.docs[uri], path_of(uri), uri, params.get("range", {}),
                                          self.versions.get(uri), docs)
                except (EngError, RecursionError):
                    pass
        elif method == "textDocument/completion":
            uri = params["textDocument"]["uri"]
            if uri in self.docs:
                result = {"isIncomplete": False, "items": self.complete(uri, params.get("position"))}
        elif method == "textDocument/rename":
            from .rename import rename
            try:
                uri = params["textDocument"]["uri"]
                if not self.reference_root or uri not in self.docs:
                    raise EngError("Rename refused: open a checked project source file first.")
                pos = params["position"]
                docs = {os.path.abspath(path_of(u)): src for u, src in self.docs.items() if u.startswith("file:///")}
                result = rename(self.reference_root, path_of(uri), (pos["line"], pos["character"]),
                                params.get("newName"), docs, path_of)
            except (EngError, OSError, UnicodeError, KeyError, TypeError, RecursionError) as exc:
                message = exc.message if isinstance(exc, EngError) else "Rename refused: could not check the workspace."
                write_message(self.out, {"jsonrpc": "2.0", "id": mid, "error": {"code": -32803, "message": message}})
                return True
        elif method == "textDocument/references":
            from .definition import references
            uri = params["textDocument"]["uri"]
            pos = params["position"]
            docs = {os.path.abspath(path_of(u)): src for u, src in self.docs.items() if u.startswith("file:///")}
            result = references(self.reference_root, path_of(uri), (pos["line"], pos["character"]), docs,
                                params.get("context", {}).get("includeDeclaration", False)) if self.reference_root and uri in self.docs else []
        elif method == "textDocument/definition":
            from .definition import definition
            uri = params["textDocument"]["uri"]
            pos = params["position"]
            if uri in self.docs and uri.startswith("file://"):
                docs = {os.path.abspath(path_of(u)): src for u, src in self.docs.items() if u.startswith("file://")}
                result = definition(self.docs[uri], path_of(uri), (pos["line"], pos["character"]),
                                    self.definition_links, docs)
        elif method == "textDocument/hover":
            uri = params["textDocument"]["uri"]
            if uri in self.docs:
                result = self.hover(uri, params["position"]["line"])
        elif method == "exit":
            return False
        if mid is not None and method is not None:
            write_message(self.out, {"jsonrpc": "2.0", "id": mid, "result": result})
        return True


def serve(inp=None, out=None):
    inp = inp or sys.stdin.buffer
    server = Server(out or sys.stdout.buffer)
    while True:
        msg = read_message(inp)
        if msg is None or not server.handle(msg):
            return
