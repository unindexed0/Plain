"""A single type contract feeds OpenAPI and request validation."""
import hmac
import json
import re
from urllib.parse import unquote_to_bytes

from .rest_api import MAX_BYTES, DECODER, members, reply, WS

NAME = r"[A-Za-z_][A-Za-z0-9_]*"
PART = rf"(?:[A-Za-z0-9_-]+|\{{{NAME}\}})"
TYPE = {("int",): "integer", ("text",): "string", ("bool",): "boolean"}


def contract(kinds, path, path_kind, query_kind, body_kind):
    def bad(reason):
        raise ValueError(reason)
    if not re.fullmatch(rf"/api(?:/{PART})+", path):
        bad("A checked API path uses /api/ and literal parts or whole {field} parts.")
    path_names = re.findall(r"\{(" + NAME + r")\}", path)
    values = []
    wire_names = set()
    for loc, kind_name in (("path", path_kind), ("query", query_kind), ("body", body_kind)):
        if not kind_name and loc != "body":
            continue
        kind = kinds.by_name.get(kind_name)
        if not kind or kind.parent or kind.members or not kind.fields:
            bad("A checked request needs a plain, nonempty kind for each declared part.")
        for key in kind.fields:
            name = kind.field_display[key].replace(" ", "_")
            spec = kind.field_specs.get(key)
            typ = TYPE.get(spec[:1]) if spec else None
            if not re.fullmatch(NAME, name) or not typ:
                bad("Checked fields need identifier names and an explicit number, text or yes/no type.")
            if loc != "body":
                if name in wire_names:
                    bad("Checked path and query fields must have distinct names.")
                wire_names.add(name)
            values.append([loc, name, typ])
    fields = [name for loc, name, _ in values if loc == "path"]
    if len(path_names) != len(set(path_names)) or set(fields) != set(path_names):
        bad("The checked path kind must name each path placeholder exactly once.")
    if len(values) > 128:
        bad("A checked request can have at most 128 fields.")
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def operation(access, encoded):
    parameters = [{"name": "X-Plain-CSRF", "in": "header", "required": True, "schema": {"type": "string"}}]
    properties = {}
    for loc, name, kind in json.loads(encoded):
        schema = {"type": kind}
        if kind == "integer":
            schema.update(format="int64", minimum=-999999999999999999, maximum=999999999999999999,
                          **{"x-plain-integer-token": True})
        if loc == "body":
            properties[name] = schema
        else:
            parameters.append({"name": name, "in": loc, "required": True, "schema": schema})
    err = {"type": "object", "properties": {"error": {"type": "string"},
                "in": {"type": "string", "enum": ["path", "query", "body"]}, "field": {"type": "string"}},
           "required": ["error"]}
    def problem(desc):
        return {"description": desc, "content": {"application/json": {"schema": err}}}
    return {"responses": {"default": {"description": "The authored handler's response."},
            "400": problem("Invalid request input."), "403": problem("Forbidden."),
            "413": problem("The JSON object is too large."), "415": problem("Expected application/json.")},
            "x-plain-access": access, "parameters": parameters,
            "requestBody": {"required": True, "content": {"application/json": {"schema":
                {"type": "object", "properties": properties, "required": list(properties),
                 "additionalProperties": False}}}}}


def decode(value, plus=False):
    if not value.isascii() or re.search(r"%(?![0-9A-Fa-f]{2})", value):
        raise ValueError("invalid URL encoding")
    result = unquote_to_bytes(value.replace("+", " ") if plus else value).decode("utf-8")
    if "\0" in result:
        raise ValueError("NUL in URL")
    return result


def fits(token, typ, body):
    if typ == "integer":
        return len(token.lstrip("-")) <= 18 and re.fullmatch(r"-?(?:0|[1-9][0-9]*)", token)
    if typ == "boolean":
        return token in ("true", "false")
    return token.startswith('"') if body else True


def validate(ctx, encoded, pattern, token):
    def invalid(loc, name):
        reply(ctx, 400, json.dumps({"error": "Invalid request field", "in": loc, "field": name},
                                  ensure_ascii=False, separators=(",", ":")))
        return ""
    supplied = ctx["headers"].get_all("X-Plain-CSRF", [])
    media = ctx["headers"].get_all("Content-Type", [])
    if len(supplied) != 1 or not hmac.compare_digest(supplied[0].strip().encode(), token.encode()):
        reply(ctx, 403, '{"error":"Forbidden"}')
        return ""
    if len(media) != 1 or media[0].split(";", 1)[0].strip().lower() != "application/json":
        reply(ctx, 415, '{"error":"Expected application/json"}')
        return ""
    if len(ctx["body"]) > MAX_BYTES:
        reply(ctx, 413, '{"error":"JSON object too large"}')
        return ""
    try:
        slots = members(ctx["body"].decode("utf-8"))
        contents = {name: pair[pair.index(":", DECODER.raw_decode(pair)[1])+1:].lstrip(WS)
                    for name, pair in slots.items()}
    except (ValueError, RecursionError):
        reply(ctx, 400, '{"error":"Expected a valid JSON object"}')
        return ""
    fields = json.loads(encoded)
    expected = {loc: {k for where, k, _ in fields if where == loc} for loc in ("path", "query", "body")}
    try:
        placed = {}
        for component, value in zip(pattern.strip("/").split("/"), ctx["path"].strip("/").split("/")):
            if component.startswith("{"):
                name = component[1:-1]
                try:
                    placed[name] = decode(value)
                except ValueError:
                    return invalid("path", name)
        query = {}
        for param in ctx["query"].split("&"):
            if not param:
                continue
            k, eq, v = param.partition("=")
            name = decode(k, True)
            if name not in expected["query"] or name in query or not eq:
                return invalid("query", name)
            try:
                query[name] = decode(v, True)
            except ValueError:
                return invalid("query", name)
    except ValueError:
        return invalid("query", "")
    for name in contents:
        if name not in expected["body"]:
            return invalid("body", name)
    received = {"path": placed, "query": query, "body": contents}
    for loc, name, typ in fields:
        v = received[loc].get(name)
        if v is None or not fits(v, typ, loc == "body"):
            return invalid(loc, name)
    ctx["form"] = placed | query
    return "ok"
