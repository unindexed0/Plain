"""Compile OpenAPI documentation from the types of an app's JSON replies."""

import json

from .core import Builtin, stmt_exprs, walk_expr, walk_stmts
from .errors import EngError


def api_schemas(prog, types):
    versions = dict.fromkeys(
        e.args[0].value
        for st in walk_stmts(prog) for expr in stmt_exprs(st) for e in walk_expr(expr)
        if isinstance(e, Builtin) and e.name == "api_schema" and e.args)
    return openapi(prog, types), {v: openapi(prog, types, v) for v in versions}

def openapi(prog, types, version=None):
    prefix = f"/api/{version}"

    def included(path):
        return version is None or path == prefix or path.startswith(prefix + "/")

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

    def resource(access):
        obj = {"type": "object", "additionalProperties": True}
        err = {"type": "object", "properties": {"error": {"type": "string"}}, "required": ["error"]}
        descriptions = {
            "400": "Invalid JSON object.", "403": "Forbidden.", "404": "The resource is missing.",
            "409": "The resource already exists.", "413": "The JSON object is too large.", "415": "Expected application/json.",
        }
        matrix = {
            "get": ("200", ["404"] if access == "session" else ["403", "404"]),
            "post": ("201", ["400", "403", "409", "413", "415"]),
            "put": ("200", ["400", "403", "404", "413", "415"]),
            "patch": ("200", ["400", "403", "404", "413", "415"]),
            "delete": ("204", ["403", "404"]),
        }
        ops = {}
        for method, (code, errors) in matrix.items():
            good = {"description": "Deleted."} if code == "204" else response("Created." if code == "201" else "The resource.", obj)
            if code == "201":
                good["headers"] = {"Location": {"schema": {"type": "string"}}}
            op = {"responses": {code: good, **{e: response(descriptions[e], err) for e in errors}}, "x-plain-access": access}
            if method != "get":
                op["parameters"] = [{"name": "X-Plain-CSRF", "in": "header", "required": True, "schema": {"type": "string"}}]
            if method in ("post", "put", "patch"):
                op["requestBody"] = {"required": True, "content": {media: {"schema": obj}}}
            ops[method] = op
        return ops

    def owned(paths, address, edit, workspace=False):
        obj = {"type":"object", "additionalProperties":{"type":"string"}}
        err = {"type":"object", "properties":{"error":{"type":"string"}}, "required":["error"]}
        errors = {"400":"Only the editable text field may be written.", "403":"Forbidden.",
                  "404":"Record not found.", "409":"Workspace changed.", "413":"JSON object too large.", "415":"Expected application/json.",
                  "503":"The configured workspace database is unavailable."}
        def operation(description, shape, codes):
            return {"responses":{"200":response(description,shape), **{c:response(errors[c],err) for c in codes}},
                    "x-plain-access":"workspace-record-owner" if workspace else "record-owner"}
        key = {"name":"id","in":"path","required":True,"schema":{"type":"string"}}
        token = {"name":"X-Plain-CSRF","in":"header","required":True,"schema":{"type":"string"}}
        view = operation("Your record.",obj,("403","404"))
        view["parameters"]=[key]
        change = operation("The updated record.",obj,("400","403","404","413","415"))
        change["parameters"]=[key,token]
        if workspace:
            change["parameters"].append({"name":"X-Plain-Workspace","in":"header","required":True,"schema":{"type":"string"}})
            change["responses"]["503"]=response(errors["503"],err)
            change["responses"]["409"]=response(errors["409"],err)
        change["requestBody"]={"required":True,"content":{media:{"schema":{"type":"object",
            "properties":{edit:{"type":"string"}},"required":[edit],"additionalProperties":False}}}}
        paths[address]={"get":operation("Your records.",{"type":"array","items":obj},("403",))}
        paths[address+"/{id}"]={"get":view,"patch":change}
        if workspace:
            for op in (paths[address]["get"],view):
                op["responses"]["503"]=response(errors["503"],err)
            access = {"x-plain-access":"authenticated workspace membership"}
            state = {"type":"object","properties":{k:{"type":"string"} for k in ("active","epoch","role")}}
            form = {"required":True,"content":{"application/x-www-form-urlencoded":{"schema":{"type":"object",
                    "properties":{"value":{"type":"string"},"proof":{"type":"string","format":"password"},
                                  "_csrf":{"type":"string"}},"required":["value","proof","_csrf"]}}}}
            paths["/workspace"]={
                "get":{**access,"responses":{"200":response("The active workspace.",state),"403":response(errors["403"],err)}},
                "post":{**access,"requestBody":form,"responses":{"200":response("The selected workspace.",state),
                    **{c:response(t,err) for c,t in (("400","Invalid workspace form."),("403",errors["403"]),("415","Expected form data."))}}}}
            paths["/workspace/events/{epoch}"]={"get":{**access,
                "parameters":[{"name":"epoch","in":"path","required":True,"schema":{"type":"string"}}],
                "responses":{"200":{"description":"Current workspace change notification.",
                             "content":{"text/event-stream":{"schema":{"type":"string"}}}},
                             **{c:response(errors[c],err) for c in ("403","409","503")}}}}

    paths = {}
    checked = {}
    for st in walk_stmts(prog):
        for expr in stmt_exprs(st):
            for e in walk_expr(expr):
                if not isinstance(e, Builtin):
                    continue
                if e.name in ("api_owned","api_workspace"):
                    address, edit = e.args
                    if included(address.value) and address.value not in paths:
                        owned(paths, address.value, edit.value, e.name == "api_workspace")
                    continue
                if e.name == "api_typed":
                    from .typed_request import operation
                    encoded, address, access = e.args
                    checked[address.value] = operation(access.value, encoded.value)
                    continue
                if e.name == "api_resource":
                    address, access = e.args
                    if included(address.value) and address.value not in paths:
                        paths[address.value] = resource(access.value)
                    continue
                if e.name != "api_data":
                    continue
                value, path = e.args
                if not included(path.value):
                    continue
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
    for address, op in checked.items():
        paths.setdefault(address, {})["post"] = op
    if version is not None:
        paths = {path: op for path, op in paths.items() if included(path)}
    return json.dumps({"openapi": "3.1.0", "info": {"title": "Plain app API", "version": version or "1"},
                       "paths": paths, "components": {"schemas": components}},
                      ensure_ascii=False, separators=(",", ":"))
