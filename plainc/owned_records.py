"""Owner-bound text records for generated app routes."""
import html
import hmac
import json
import re
from urllib.parse import parse_qsl
from .rest_api import MAX_BYTES, Pairs, members, reply, verify

ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
MAX_ROWS = 4096
VALUE_BYTES = 4096


def run(ctx, rows, api, key, owner, edit, email, required, role, csrf):
    path, method = ctx["path"], ctx["method"]
    ui = "/owned" + api[4:]
    is_api = path == api or path.startswith(api + "/")
    base = api if is_api else ui
    tail = path[len(base):]
    listing = tail == "" or tail == "/"
    ident = tail[1:].removesuffix("/") if tail.startswith("/") else ""
    if not email or (required and role != required):
        reply(ctx, 403, '{"error":"Forbidden"}')
        return rows
    if len(rows) > MAX_ROWS:
        reply(ctx, 500, '{"error":"Invalid record collection"}')
        return rows
    # Validate identity globally before looking at ownership: duplicates never select a row.
    records = {}
    for row in rows:
        ident_value = row.fields.get(key, "")
        if not ID.fullmatch(ident_value) or ident_value in records:
            reply(ctx, 500, '{"error":"Invalid record collection"}')
            return rows
        records[ident_value] = row
    if listing and method == "GET":
        visible = [(i, row) for i, row in records.items() if row.fields.get(owner) == email]
        if is_api:
            reply(ctx, 200, "[" + ", ".join(encode(row) for _,row in visible) + "]")
        else:
            ctx["reply"].append('<h1>Your records</h1><ul>' + "".join(
                f'<li><a href="{ui}/{i}">{i}</a></li>' for i,_ in visible) + '</ul>')
        return rows
    if listing:
        reply(ctx, 405, '{"error":"Method not allowed"}', Allow="GET")
        return rows
    if not ID.fullmatch(ident) or ident not in records or records[ident].fields.get(owner) != email:
        reply(ctx, 404, '{"error":"Not found"}')
        return rows
    row = records[ident]
    if method == "GET":
        if is_api:
            reply(ctx, 200, encode(row))
        else:
            fields = "".join("<dt>" + html.escape(k) + "</dt><dd>" + html.escape(v) + "</dd>"
                             for k,v in row.fields.items())
            action = ui + "/" + ident
            ctx["reply"].append(f'<h1>{ident}</h1><dl>{fields}</dl><form method="post" action="{action}">'
                                f'<input type="hidden" name="_csrf" value="{csrf}">'
                                f'<label>{html.escape(edit)} <input name="value" value="{html.escape(row.fields[edit],quote=True)}"></label>'
                                '<button>Save</button></form>')
        return rows
    if method != ("PATCH" if is_api else "POST"):
        reply(ctx, 405, '{"error":"Method not allowed"}', Allow="GET, PATCH" if is_api else "GET, POST")
        return rows
    supplied = ctx["headers"].get_all("X-Plain-CSRF", []) if is_api else [ctx["submitted_token"]]
    if len(supplied) != 1 or not hmac.compare_digest(supplied[0].strip().encode(), csrf.encode()):
        reply(ctx, 403, '{"error":"Forbidden"}')
        return rows
    if is_api:
        media = ctx["headers"].get_all("Content-Type", [])
        if len(media) != 1 or media[0].split(";",1)[0].strip().lower() != "application/json":
            reply(ctx, 415, '{"error":"Expected application/json"}')
            return rows
        if len(ctx["body"]) > MAX_BYTES:
            reply(ctx, 413, '{"error":"JSON object too large"}')
            return rows
        try:
            data = ctx["body"].decode("utf-8")
            fields = members(data)
            if set(fields) != {edit}:
                raise ValueError
            obj = json.loads(data, object_pairs_hook=Pairs)
            value = obj[0][1]
            if type(value) is not str:
                raise ValueError
            verify(value)
        except (ValueError, RecursionError):
            reply(ctx, 400, '{"error":"Only the editable text field may be written"}')
            return rows
    else:
        # Only a submitted body value can change the record. Query strings cannot supply updates.
        try:
            pairs = parse_qsl(ctx["body"].decode("utf-8"), strict_parsing=True,
                              keep_blank_values=True, errors="strict", max_num_fields=2)
            fields = dict(pairs)
            if len(pairs) != 2 or set(fields) != {"_csrf","value"}:
                raise ValueError
            value = fields["value"]
        except ValueError:
            reply(ctx, 400, '{"error":"Only the editable text field may be written"}')
            return rows
    if "\0" in value or len(value.encode()) > VALUE_BYTES:
        reply(ctx, 400, '{"error":"Only the editable text field may be written"}')
        return rows
    row.fields[edit] = value
    if is_api:
        reply(ctx, 200, encode(row))
    else:
        ctx["redirect"] = ui + "/" + ident
    return rows


def encode(row):
    return json.dumps(row.fields, ensure_ascii=False, separators=(", ", ": "))
