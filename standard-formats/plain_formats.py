"""Structural XML, YAML and TOML through Plain's portable Python function ABI."""
import json
import math
import re
import tomllib
from xml.parsers import expat
from xml.sax.saxutils import escape, quoteattr

MAX_BYTES = 1_000_000
MAX_DEPTH = 64
MAX_NODES = 50_000


class FormatError(ValueError):
    pass


def fail(path, line, column, message):
    # The Plain bridge preserves the final error line. Keep names and details on that line.
    message = " ".join(message.splitlines())
    raise FormatError(f"{json.dumps(path)}:{max(1, line)}:{max(1, column)}: {message}")


def bounded(path, source):
    if len(source.encode("utf-8")) > MAX_BYTES:
        fail(path, 1, 1, "document exceeds the 1 MB limit")


def xml_read(path, source):
    p = expat.ParserCreate()
    p.ordered_attributes = True
    stack, roots = [], []
    count = 0

    def no_dtd(*_):
        fail(path, p.CurrentLineNumber, p.CurrentColumnNumber + 1, "XML document types are not supported")

    def enter(name, values):
        nonlocal count
        count += 1
        if len(stack) >= MAX_DEPTH or count > MAX_NODES:
            fail(path, p.CurrentLineNumber, p.CurrentColumnNumber + 1, "XML structure exceeds the limit")
        node = {"name": name, "attributes": dict(zip(values[::2], values[1::2])), "children": []}
        (stack[-1]["children"] if stack else roots).append(node)
        stack.append(node)

    def text(s):
        if stack:
            children = stack[-1]["children"]
            if children and isinstance(children[-1], str):
                children[-1] += s
            else:
                children.append(s)

    p.StartDoctypeDeclHandler = no_dtd
    p.StartElementHandler = enter
    p.EndElementHandler = lambda _: stack.pop()
    p.CharacterDataHandler = text
    try:
        p.Parse(source, True)
    except expat.ExpatError as e:
        fail(path, e.lineno, e.offset + 1, expat.ErrorString(e.code))
    return roots[0]


def pairs(items):
    result = {}
    for k, v in items:
        if k in result:
            raise ValueError("duplicate key")
        result[k] = v
    return result


def structure(path, value, max_depth=MAX_DEPTH, max_nodes=MAX_NODES):
    pending = [(value, 1)]
    count = 0
    while pending:
        v, depth = pending.pop()
        count += 1
        if count > max_nodes or depth > max_depth:
            fail(path, 1, 1, "structure exceeds the limit")
        if isinstance(v, dict) and all(isinstance(k, str) for k in v):
            if any(any("\ud800" <= c <= "\udfff" for c in k) for k in v):
                fail(path, 1, 1, "keys must contain only Unicode scalar values")
            pending.extend((x, depth + 1) for x in v.values())
        elif isinstance(v, list):
            pending.extend((x, depth + 1) for x in v)
        elif type(v) is str and any("\ud800" <= c <= "\udfff" for c in v):
            fail(path, 1, 1, "text must contain only Unicode scalar values")
        elif type(v) is int and not -(2**63) <= v < 2**63:
            fail(path, 1, 1, "whole number is outside the Plain range")
        elif type(v) is float and not math.isfinite(v):
            fail(path, 1, 1, "decimal must be finite")
        elif v is not None and type(v) not in (str, bool, int, float):
            fail(path, 1, 1, "value has no supported Plain representation")
    return value


def yaml_read(path, source):
    import yaml
    from yaml import tokens

    class Loader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            out = {}
            for k, v in node.value:
                key = self.construct_object(k, deep=deep)
                if not isinstance(key, str) or key in out:
                    fail(path, k.start_mark.line + 1, k.start_mark.column + 1, "expected a unique text key")
                out[key] = self.construct_object(v, deep=deep)
            return out

    level = 0
    last_token = None
    try:
        for n, t in enumerate(yaml.scan(source), 1):
            last_token = t
            if isinstance(t, (tokens.AliasToken, tokens.AnchorToken, tokens.TagToken)):
                fail(path, t.start_mark.line + 1, t.start_mark.column + 1, "YAML tags, anchors and aliases are not supported")
            if isinstance(t, (tokens.BlockMappingStartToken, tokens.BlockSequenceStartToken,
                              tokens.FlowMappingStartToken, tokens.FlowSequenceStartToken)):
                level += 1
            elif isinstance(t, (tokens.BlockEndToken, tokens.FlowMappingEndToken, tokens.FlowSequenceEndToken)):
                level -= 1
            if n > MAX_NODES * 4 or level > MAX_DEPTH:
                fail(path, t.start_mark.line + 1, t.start_mark.column + 1, "YAML structure exceeds the limit")
        return yaml.load(source, Loader=Loader)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None) or getattr(e, "context_mark", None)
        fail(path, mark.line + 1 if mark else 1, mark.column + 1 if mark else 1, getattr(e, "problem", None) or "invalid YAML")
    except (OverflowError, RecursionError, ValueError) as e:
        if isinstance(e, FormatError):
            raise
        mark = last_token.start_mark if last_token else None
        fail(path, mark.line + 1 if mark else 1, mark.column + 1 if mark else 1, "unsupported YAML scalar or structure")


def toml_read(path, source):
    try:
        return tomllib.loads(source)
    except tomllib.TOMLDecodeError as e:
        m = re.search(r" \(at line (\d+), column (\d+)\)$", str(e))
        if m:
            fail(path, int(m[1]), int(m[2]), str(e)[:m.start()])
        tail = source.rsplit("\n", 1)[-1]
        fail(path, source.count("\n") + 1, len(tail) + 1, "invalid TOML at end of document")
    except RecursionError:
        fail(path, 1, 1, "TOML structure exceeds the limit")


def read_document(fmt, path, source):
    bounded(path, source)
    if fmt == "xml":
        value = xml_read(path, source)
        return json.dumps(value, ensure_ascii=False)
    reader = {"yaml": yaml_read, "toml": toml_read}.get(fmt)
    if not reader:
        fail(path, 1, 1, "expected xml, yaml or toml")
    return json.dumps(structure(path, reader(path, source)), ensure_ascii=False)


def xml_write(path, node):
    parts = []
    initial = ":A-Z_a-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u02ff\u0370-\u037d\u037f-\u1fff\u200c-\u200d\u2070-\u218f\u2c00-\u2fef\u3001-\ud7ff\uf900-\ufdcf\ufdf0-\ufffd\U00010000-\U000effff"
    name_pattern = re.compile(f"[{initial}][{initial}0-9.\u00b7\u0300-\u036f\u203f-\u2040-]*\\Z")

    def legal(s):
        return isinstance(s, str) and name_pattern.fullmatch(s)

    def emit(n, depth):
        if depth > MAX_DEPTH or type(n) is not dict or set(n) != {"name", "attributes", "children"} or not legal(n["name"]):
            fail(path, 1, 1, "expected an XML element with name, attributes and children")
        attrs, children = n["attributes"], n["children"]
        if type(attrs) is not dict or type(children) is not list or not all(legal(k) and isinstance(v, str) for k, v in attrs.items()):
            fail(path, 1, 1, "expected XML attribute texts and a list of children")
        name = n["name"]
        parts.append("<" + name + "".join(" " + k + "=" + quoteattr(v) for k, v in attrs.items()) + ">")
        for child in children:
            if isinstance(child, str):
                parts.append(escape(child, {"\r": "&#13;"}))
            else:
                emit(child, depth + 1)
        parts.append("</" + name + ">")
    emit(node, 1)
    return "".join(parts) + "\n"


def toml_write(path, value):
    def quoted(s):
        # TOML permits JSON escapes for these Unicode strings; keep non-ASCII literal.
        return json.dumps(s, ensure_ascii=False).replace("\x7f", "\\u007f")

    def emit(x):
        if x is None:
            fail(path, 1, 1, "TOML has no null value")
        if isinstance(x, str):
            return quoted(x)
        if isinstance(x, list):
            return "[" + ", ".join(map(emit, x)) + "]"
        if isinstance(x, dict):
            return "{" + ", ".join(quoted(k) + " = " + emit(v) for k, v in x.items()) + "}"
        return json.dumps(x)
    if type(value) is not dict:
        fail(path, 1, 1, "TOML needs a top-level table")
    return "".join(quoted(k) + " = " + emit(v) + "\n" for k, v in value.items())


def write_document(fmt, path, canonical):
    bounded(path, canonical)
    if fmt not in ("xml", "yaml", "toml"):
        fail(path, 1, 1, "expected xml, yaml or toml")
    try:
        value = json.loads(canonical, object_pairs_hook=pairs)
    except json.JSONDecodeError as e:
        fail(path, e.lineno, e.colno, e.msg)
    except (ValueError, RecursionError):
        fail(path, 1, 1, "invalid structural JSON")
    if fmt == "xml":
        structure(path, value, MAX_DEPTH * 2 + 2, MAX_NODES * 5)
        result = xml_write(path, value)
    elif fmt == "toml":
        structure(path, value)
        result = toml_write(path, value)
    else:
        structure(path, value)
        import yaml
        result = yaml.safe_dump(value, allow_unicode=True, sort_keys=False)
    roundtrip = json.loads(read_document(fmt, path, result))
    if roundtrip != value:
        fail(path, 1, 1, "structure cannot be written without a change")
    return result


def parse_request(args):
    return read_document(*args)


def write_request(args):
    return write_document(*args)
