"""Stateless fragment negotiation after the normal authenticated screen has rendered."""
import hmac
import json
import re

START = '<div data-plain-fragment="'
END = '</div><!--plain-fragment-end-->'
TYPE = "application/vnd.plain.fragments+json"
DIGEST_KEY = b"plain-live-fragment-v1"


def digest(s):
    return hmac.digest(DIGEST_KEY, s.encode("utf-8"), "sha256").hex()


def render(html, header, nonce):
    # Scope to generated screens, and bound digest and payload work.
    if len(html) > 1024 * 1024 or len(html.encode("utf-8")) > 1024 * 1024 or not html.startswith("<!DOCTYPE html>"):
        return html, False
    fragment_ids, changes, shell = [], [], []
    cursor = 0
    while (start := html.find(START, cursor)) >= 0:
        pos = start + len(START)
        name_end = html.find('">', pos, pos + 26)
        if name_end < 0:
            return html, False
        name = html[pos:name_end]
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,23}", name) or name in fragment_ids or len(fragment_ids) == 8:
            return html, False
        stop = html.find(END, name_end + 2)
        if stop < 0 or START in html[name_end + 2:stop]:
            return html, False
        value = html[name_end + 2:stop]
        if len(value.encode("utf-8")) > 16384:
            return html, False
        shell.append(html[cursor:name_end + 2])
        shell.append(END)
        changes.append((name, digest(value), value))
        fragment_ids.append(name)
        cursor = stop + len(END)
    shell.append(html[cursor:])
    if not changes:
        return html, False
    head = re.search(r'(</head><body class="[^"]*" data-live=")([0-9]+)(">)', shell[0])
    if not head:
        return html, False
    live = head[2]
    shell[0] = shell[0][:head.start(2)] + shell[0][head.end(2):]
    snapshot = digest("".join(shell).replace(f' nonce="{nonce}"', ' nonce=""'))
    manifest = snapshot + "".join(f";{name}={checksum}" for name, checksum, _ in changes)
    if isinstance(header, str) and len(header) <= 800:
        known = header.split(";")
        if known[0] == snapshot and len(known) == len(changes) + 1 and all(
                key.startswith(name + "=") and re.fullmatch("[a-f0-9]{64}", key[len(name) + 1:])
                for key, (name, _, _) in zip(known[1:], changes)):
            sent = [{"id": name, "hash": checksum, "html": value}
                    for key, (name, checksum, value) in zip(known[1:], changes) if key != name + "=" + checksum]
            return json.dumps({"version": live, "manifest": manifest, "changes": sent},
                              ensure_ascii=False, separators=(",", ":")), True
    i = html.rfind("</body>")
    if i < 0:
        return html, False
    return html[:i] + f'<template data-plain-manifest="{manifest}"></template>' + html[i:], False
