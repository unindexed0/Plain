"""Bounded raw JSON objects for session resources, matching runtime/rest_api.h."""

import hmac
import json

MAX_BYTES = 65536
MAX_FIELDS = 128
MAX_DEPTH = 32
WS = " \t\r\n"


class Pairs(list):
    pass


def no_constant(_):
    raise ValueError("non-JSON constant")


DECODER = json.JSONDecoder(object_pairs_hook=Pairs, parse_constant=no_constant,
                           parse_int=str, parse_float=str)


def verify(value, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError("nested value")
    if isinstance(value, Pairs):
        for key, child in value:
            verify(key)
            verify(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            verify(child, depth + 1)
    elif isinstance(value, str):
        if "\0" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ValueError("unsupported string")


def members(text):
    value = DECODER.decode(text.strip(WS))
    if not isinstance(value, Pairs) or len(value) > MAX_FIELDS:
        raise ValueError("expected object")
    verify(value)
    fields = {}
    i = len(text) - len(text.lstrip(WS)) + 1
    for key, unused in value:
        i += len(text[i:]) - len(text[i:].lstrip(WS))
        start = i
        _, i = DECODER.raw_decode(text, i)
        colon = text.index(":", i)
        i = colon + 1
        i += len(text[i:]) - len(text[i:].lstrip(WS))
        _, i = DECODER.raw_decode(text, i)
        if key in fields:
            raise ValueError("duplicate name")
        fields[key] = text[start:i]
        while i < len(text) and text[i] in WS:
            i += 1
        i += 1
    return fields


def reply(ctx, status, body, **headers):
    ctx["status"] = status
    ctx["json_reply"] = True
    ctx["rest_headers"] = list(headers.items())
    if body is not None:
        ctx["reply"].append(body)


def resource(ctx, current, address, token):
    current = current or ""
    method = ctx["method"]
    absent = '{"error":"Not found"}'
    forbidden = '{"error":"Forbidden"}'
    if method == "GET":
        reply(ctx, 200 if current else 404, current or absent)
    elif method not in ("POST", "PUT", "PATCH", "DELETE"):
        reply(ctx, 405, '{"error":"Method not allowed"}', Allow="GET, POST, PUT, PATCH, DELETE")
    else:
        supplied = ctx["headers"].get_all("X-Plain-CSRF", [])
        media = ctx["headers"].get_all("Content-Type", [])
        if len(supplied) != 1 or not hmac.compare_digest(supplied[0].strip().encode(), token.encode()):
            reply(ctx, 403, forbidden)
        elif method == "POST" and current:
            reply(ctx, 409, '{"error":"Already exists"}')
        elif method != "POST" and not current:
            reply(ctx, 404, absent)
        elif method == "DELETE":
            reply(ctx, 204, None)
            return ""
        elif len(media) != 1 or media[0].split(";", 1)[0].strip().lower() != "application/json":
            reply(ctx, 415, '{"error":"Expected application/json"}')
        elif len(ctx["body"]) > MAX_BYTES:
            reply(ctx, 413, '{"error":"JSON object too large"}')
        else:
            try:
                text = ctx["body"].decode("utf-8")
                patch = members(text)
            except (ValueError, RecursionError):
                reply(ctx, 400, '{"error":"Expected a valid JSON object"}')
                return current
            if method == "PATCH":
                old = members(current)
                joined = {key: pair for key, pair in old.items() if key not in patch}
                joined.update(patch)
                text = "{" + ",".join(joined.values()) + "}"
                if len(joined) > MAX_FIELDS or len(text.encode()) > MAX_BYTES:
                    reply(ctx, 413, '{"error":"JSON object too large"}')
                    return current
            reply(ctx, 201 if method == "POST" else 200, text, **({"Location": address} if method == "POST" else {}))
            return text
    return current
