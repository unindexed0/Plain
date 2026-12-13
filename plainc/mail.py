"""Email delivery and the development outbox, mirrored by runtime/net.c."""

import base64
import os
import re
import smtplib
import ssl
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .errors import EngError


def mailbox(value):
    if value.count("@") != 1 or len(value) > 254:
        return False
    local, domain = value.split("@")
    return (0 < len(local) <= 64 and
            re.fullmatch(r"[A-Za-z0-9_%+-]+(?:\.[A-Za-z0-9_%+-]+)*", local) and
            all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in domain.split(".")))


def message(sender, recipient, subject, body):
    subject_bytes = subject.encode("utf-8")
    if len(subject_bytes) > 180 or any(ch < 32 or ch == 127 for ch in subject_bytes):
        raise EngError("An email subject must have at most 180 bytes and no control characters.", kind="email")
    data = body.encode("utf-8")
    if len(data) > 1_000_000:
        raise EngError("An email body must have at most 1 MB.", kind="email")
    words = []
    while subject_bytes:
        n = min(42, len(subject_bytes))
        while n < len(subject_bytes) and subject_bytes[n] & 0xc0 == 0x80:
            n -= 1
        words.append(b"=?UTF-8?B?" + base64.b64encode(subject_bytes[:n]) + b"?=")
        subject_bytes = subject_bytes[n:]
    return (f"From: {sender}\r\nTo: {recipient}\r\nSubject: ".encode("ascii") + b"\r\n ".join(words) +
            b"\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=UTF-8\r\n"
            b"Content-Transfer-Encoding: base64\r\n\r\n" + base64.encodebytes(data).replace(b"\n", b"\r\n"))


def send(recipient, subject, body):
    if not mailbox(recipient):
        raise EngError("The email recipient must be one valid address.", kind="email")
    sender = os.environ.get("SMTP_FROM") or "plain@localhost"
    if not mailbox(sender):
        raise EngError("SMTP_FROM must be one valid email address.", kind="email")
    data = message(sender, recipient, subject, body)
    config = os.environ.get("SMTP_URL")
    if not config:
        from .interpreter import new_id
        folder = Path(".plain-outbox")
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            path = folder / (new_id("") + ".eml")
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
                try:
                    f.write(data)
                    f.flush()
                except OSError:
                    path.unlink()
                    raise
        except OSError:
            raise EngError("The program couldn't write the email to the outbox.", kind="email") from None
        print("Email written to .plain-outbox.", file=sys.stderr, flush=True)
        return
    try:
        url = urlsplit(config)
        if url.scheme not in ("smtp", "smtps") or not url.hostname:
            raise ValueError()
        host = url.hostname
        tls = ssl.create_default_context()
        if url.scheme == "smtps":
            client = smtplib.SMTP_SSL(host, url.port or 465, timeout=30, context=tls)
        else:
            client = smtplib.SMTP(host, url.port or 25, timeout=30)
        with client:
            if url.scheme == "smtp" and host not in ("localhost", "127.0.0.1"):
                client.starttls(context=tls)
            if url.username is not None:
                if url.scheme == "smtp" and host in ("localhost", "127.0.0.1"):
                    client.starttls(context=tls)
                client.login(unquote(url.username), unquote(url.password or ""))
            client.sendmail(sender, [recipient], data)
    except (OSError, smtplib.SMTPException, ValueError):
        raise EngError("The program couldn't deliver the email. Check SMTP_URL and the mail server.", kind="email") from None
