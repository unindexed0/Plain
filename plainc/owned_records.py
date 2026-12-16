"""Owner-bound text records for generated app routes."""
import hashlib
import html
import hmac
import json
import os
import re
from urllib.parse import parse_qsl
from .workspace_cache import DurableError, access, settings
from .rest_api import MAX_BYTES, Pairs, members, reply, verify

ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
MAX_ROWS = 4096
VALUE_BYTES = 4096


def run(ctx, rows, api, key, owner, edit, email, required, role, csrf, tenant='', active='', can_edit=True, form_token=None, durable=None):
    form_token = csrf if form_token is None else form_token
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
    if len(rows) > (64 if durable is not None else MAX_ROWS):
        reply(ctx, 500, '{"error":"Invalid record collection"}')
        return rows
    # Validate identity globally before looking at ownership: duplicates never select a row.
    records = {}
    for row in rows:
        if tenant and row.fields[tenant] != active:
            continue
        ident_value = row.fields.get(key, "")
        if not ID.fullmatch(ident_value) or ident_value in records:
            reply(ctx, 500, '{"error":"Invalid record collection"}')
            return rows
        records[ident_value] = row
    def live(row):
        if durable is None:
            return row
        from copy import copy
        copy_row = copy(row)
        copy_row.fields = dict(row.fields)
        copy_row.fields[edit] = access(durable,api,active,email,row.fields[key],row.fields[edit])
        return copy_row
    if listing and method == "GET":
        visible = [(i, row) for i, row in records.items() if row.fields.get(owner) == email]
        if is_api:
            reply(ctx, 200, "[" + ", ".join(encode(live(row)) for _,row in visible) + "]")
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
        row = live(row)
        if is_api:
            reply(ctx, 200, encode(row))
        else:
            fields = "".join("<dt>" + html.escape(k) + "</dt><dd>" + html.escape(v) + "</dd>"
                             for k,v in row.fields.items())
            if not can_edit:
                ctx["reply"].append(f"<h1>{ident}</h1><dl>{fields}</dl>")
                return rows
            action = ui + "/" + ident
            ctx["reply"].append(f'<h1>{ident}</h1><dl>{fields}</dl><form method="post" action="{action}">'
                                f'<input type="hidden" name="_csrf" value="{form_token}">'
                                f'<label>{html.escape(edit)} <input name="value" value="{html.escape(row.fields[edit],quote=True)}"></label>'
                                '<button>Save</button></form>')
        return rows
    if method != ("PATCH" if is_api else "POST"):
        reply(ctx, 405, '{"error":"Method not allowed"}', Allow="GET, PATCH" if is_api else "GET, POST")
        return rows
    supplied = ctx["headers"].get_all("X-Plain-CSRF", []) if is_api else [ctx["submitted_token"]]
    if len(supplied) != 1 or not hmac.compare_digest(supplied[0].strip().encode(), (csrf if is_api else form_token).encode()):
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
    if durable is not None:
        from copy import copy
        value = access(durable,api,active,email,row.fields[key],row.fields[edit],value)
        cloned = copy(row)
        cloned.fields = dict(row.fields)
        row = cloned
    row.fields[edit] = value
    if is_api:
        reply(ctx, 200, encode(row))
    else:
        ctx["redirect"] = ui + "/" + ident
    return rows


def encode(row):
    return json.dumps(row.fields, ensure_ascii=False, separators=(", ", ": "))


def memberships(source, roles=None):
    """Only a bounded, static deployment membership table; never request input."""
    if len(source) > 16384:
        raise ValueError
    result, credentials = {}, set()
    for record in source.split(";"):
        parts = record.split(",")
        if len(parts) != 4:
            raise ValueError
        email, tenant, role, credential = parts
        if (not re.fullmatch(r"[a-z0-9_.+\-]{1,64}@[a-z0-9.\-]{1,128}", email)
                or not ID.fullmatch(tenant) or not ID.fullmatch(role)
                or roles is not None and role not in roles or (email,tenant) in result
                or not re.fullmatch(r"PLAIN_WORKSPACE_TOKEN_[A-Z0-9_]{1,48}", credential)
                or credential in credentials):
            raise ValueError
        credentials.add(credential)
        result[email,tenant] = role, credential
    if len(result) > 128:
        raise ValueError
    return result


_WORKSPACE_CLIENT = "(()=>{const node=document.currentScript, stream=new EventSource(node.dataset.events); let closed=false; const close=()=>{closed=true;stream.close();}; addEventListener('pagehide',close,{once:true}); stream.addEventListener('workspace',event=>{if(!closed&&event.lastEventId!==node.dataset.version){close();location.reload();}});})();"


def visible_version(rows, tenant, current, owner, email, epoch, durable=None, api=None, key=None, edit=None):
    visible = [row for row in rows if row.fields[tenant]==current and row.fields[owner]==email]
    if durable is None:
        snapshot = "\n".join(encode(row) for row in visible)
    else:
        if len(rows)>64:
            raise DurableError
        from copy import copy
        texts=[]
        for row in visible:
            copy_row=copy(row)
            copy_row.fields=dict(row.fields)
            copy_row.fields[edit]=access(durable,api,current,email,row.fields[key],row.fields[edit])
            texts.append(encode(copy_row))
        snapshot="\n".join(texts)
    return hmac.digest(epoch.encode(),snapshot.encode(),hashlib.sha256).hex()


def workspace(ctx, args, csrf, set_active):
    try:
        return _workspace(ctx,args,csrf,set_active)
    except DurableError:
        ctx["reply"].clear()
        reply(ctx,503,'{"error":"Workspace database unavailable"}')
        return args[0]


def _workspace(ctx, args, csrf, set_active):
    import secrets
    rows, api, key, owner, edit, email, required, _, tenant, source, active = args
    all_members = memberships(source)
    memberships_ = {name:grant for (who,name),grant in all_members.items() if who == email}
    path, method = ctx["path"],ctx["method"]
    if not email:
        reply(ctx,403,'{"error":"Forbidden"}')
        return rows
    current, bound, epoch = (active.split(":") + ["","",""])[:3]
    if bound != csrf or current not in memberships_:
        current, epoch = "", ""
    if path.rstrip("/") == "/workspace":
        browser = ctx["headers"].get("Accept","").startswith("text/html")
        if method == "POST":
            if ctx["headers"].get("Content-Type","").split(";",1)[0].strip().lower() != "application/x-www-form-urlencoded":
                reply(ctx,415,'{"error":"Expected form data"}')
                return rows
            try:
                pairs = parse_qsl(ctx["body"].decode("utf-8"), strict_parsing=True,
                                  keep_blank_values=True, errors="strict", max_num_fields=3)
                data = dict(pairs)
                if len(pairs)!=3 or set(data)!={"_csrf","value","proof"}:
                    raise ValueError
            except ValueError:
                reply(ctx,400,'{"error":"Expected a workspace form"}')
                return rows
            grant = memberships_.get(data["value"])
            secret = os.getenv(grant[1], "") if grant else ""
            if (not hmac.compare_digest(data["_csrf"].encode(),csrf.encode())
                    or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}",secret)
                    or not hmac.compare_digest(data["proof"].encode(),secret.encode())
                    or sum(hmac.compare_digest(os.getenv(entry[1],"").encode(),secret.encode())
                           for entry in all_members.values()) != 1):
                reply(ctx,403,'{"error":"Forbidden"}')
                return rows
            current, epoch = data["value"], secrets.token_hex(16)
            set_active(f"{current}:{csrf}:{epoch}")
            if browser:
                ctx["redirect"] = "/owned" + api[4:]
                return rows
        elif method != "GET":
            reply(ctx,405,'{"error":"Method not allowed"}',Allow="GET, POST")
            return rows
        view = {"active":current,"epoch":epoch,"role":memberships_[current][0] if current else "",
                "workspaces":[current] if current else []}
        if browser:
            current_text = f"<p>Active workspace: {current}</p>" if current else ""
            ctx["reply"].append('<h1>Workspaces</h1>' + current_text + '<form method="post" action="/workspace">'
                                f'<input type="hidden" name="_csrf" value="{csrf}">'
                                '<label>Workspace <input name="value"></label>'
                                '<label>Invitation <input name="proof" type="password"></label><button>Switch</button></form>')
        else:
            reply(ctx,200,json.dumps(view,separators=(",",":")))
        return rows
    if not current:
        reply(ctx,403,'{"error":"Select a workspace"}')
        return rows
    if path.startswith("/workspace/events/"):
        if method != "GET":
            reply(ctx,405,'{"error":"Method not allowed"}',Allow="GET")
        elif path.removesuffix("/") != "/workspace/events/" + epoch:
            reply(ctx,409,'{"error":"Workspace changed"}')
        else:
            if len(rows) > MAX_ROWS:
                reply(ctx,500,'{"error":"Invalid record collection"}')
                return rows
            change = visible_version(rows,tenant,current,owner,email,epoch,settings(),api,key,edit)
            body = "retry: 1000\n"
            if ctx["headers"].get("Last-Event-ID","") != change:
                body += f"id: {change}\nevent: workspace\ndata: changed\n"
            ctx["reply"].append(body+"\n")
            ctx["workspace_sse"] = True
        return rows
    can_edit = memberships_[current][0] == required
    if method in ("POST","PATCH") and not can_edit:
        reply(ctx,403,'{"error":"Forbidden"}')
        return rows
    if method == "PATCH":
        binding = ctx["headers"].get_all("X-Plain-Workspace",[])
        if binding != [epoch]:
            reply(ctx,409,'{"error":"Workspace changed"}')
            return rows
    token = hmac.digest(csrf.encode(),epoch.encode(),hashlib.sha256).hex()
    durable = settings()
    result = run(ctx, rows, api, key, owner, edit, email, "", "", csrf,
                 tenant,current,can_edit,token,durable)
    if method=="GET" and path.startswith("/owned/") and not ctx.get("json_reply"):
        version = visible_version(rows,tenant,current,owner,email,epoch,durable,api,key,edit)
        ctx["reply"].append(f'<p>Active workspace: {current}. <a href="/workspace">Switch workspace</a></p>'
                            f'<script nonce="{ctx["nonce"]}" data-events="/workspace/events/{epoch}" '
                            f'data-version="{version}">{_WORKSPACE_CLIENT}</script>')
    return result
