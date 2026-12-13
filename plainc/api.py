"""Compile OpenAPI documentation from the types of an app's JSON replies."""

import json

from .core import Builtin, stmt_exprs, walk_expr, walk_stmts
from .errors import EngError


def openapi(prog, types):
    components = {}
    media = "application/json"

    def schema(t):
        name = t.name
        if name.startswith("Kind:"):
            kind = name[5:]
            if kind not in components:
                components[kind] = {}
                info = types.kinds.by_name[kind]
                properties = {info.field_display[f].replace(" ", "_"): schema(ft)
                              for f, ft in types.kind_fields(info)}
                components[kind].update(type="object", properties=properties, required=list(properties))
            return {"anyOf": [{"$ref": "#/components/schemas/" + kind}, {"type": "null"}]}
        if name == "List":
            return {"type": "array", "items": schema(t.args[0])}
        if name == "Map":
            return {"type": "object", "additionalProperties": schema(t.args[1])}
        if name == "Maybe":
            return {"anyOf": [schema(t.args[0]), {"type": "null"}]}
        kind = {"Int": "integer", "Text": "string", "Bool": "boolean",
                "Float": "number", "Ratio": "number"}.get(name)
        return {"type": "number" if name.startswith("Money:") else kind or "null"}

    def response(description, content):
        return {"description": description, "content": {media: {"schema": content}}}

    paths = {}
    for st in walk_stmts(prog):
        for expr in stmt_exprs(st):
            for e in walk_expr(expr):
                if not isinstance(e, Builtin) or e.name != "api_data":
                    continue
                value, path = e.args
                t = types.of(value)
                while t.name == "Maybe":
                    t = t.args[0]
                if t.name in ("Function", "Job", "Nothing"):
                    raise EngError("An app API answers with data, like text, a list or a thing.", st.line, st.file)
                success = schema(t)
                if t.name.startswith("Kind:"):
                    success = success["anyOf"][0]
                responses = {"200": response("The app's data.", success)}
                if types.of(value).name == "Maybe" or t.name.startswith("Kind:"):
                    responses["404"] = response("The value is missing.", {"type": "object",
                                                "properties": {"error": {"type": "string"}}, "required": ["error"]})
                paths[path.value] = {"get": {"responses": responses}}
    return json.dumps({"openapi": "3.1.0", "info": {"title": "Plain app API", "version": "1"},
                       "paths": paths, "components": {"schemas": components}},
                      ensure_ascii=False, separators=(",", ":"))
