"""The language's site, with a playground: python3 tools/playground.py [--port 8000]

It serves site/ (the pages), the guide and the reference made from AGENTS.md and SPEC.md, and one service:
POST /api/compile with {"source": "...", "action": "check" | "explain" | "build"}. The server only checks and
compiles. A program is built for WebAssembly and runs in the visitor's browser (site/runner.js), in a worker that
can't reach the page, the network or any file, so nothing a visitor writes runs on the server.

Limits: programs of at most 100,000 letters, no "use" of other files, at most 2 compilations at a time, 60 seconds
each. The compiler is plain (compiler-rs) when it is built, else engc.py. Building needs clang and wasi-libc."""

import base64
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, "site")
PLAIN = os.path.join(ROOT, "compiler-rs", "target", "release", "plain")
ZONEINFO = "/usr/share/zoneinfo"
MAX_SOURCE = 100000
SLOTS = threading.BoundedSemaphore(2)
EXAMPLES = ["hello_plain", "fizzbuzz", "library", "kinds", "functions", "money", "exact", "patterns", "dates",
            "anyjson", "choices", "errors", "parallel", "quiz"]
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml",
         ".json": "application/json", ".png": "image/png"}


def compiler():
    if os.path.exists(PLAIN):
        return [PLAIN]
    return [sys.executable, os.path.join(ROOT, "engc.py")]


def refuse(source):
    """Why the playground won't compile this program, or None."""
    if len(source) > MAX_SOURCE:
        return f"A program in the playground can have at most {MAX_SOURCE} letters."
    for k, line in enumerate(source.split("\n"), 1):
        if re.match(r"\s*use\b", line, re.IGNORECASE):
            return f"Line {k}: the playground runs one file on its own, so it can't use other files or packages."
    return None


def compile_source(source, action):
    why = refuse(source)
    if why:
        return {"ok": False, "file": "program.eng", "line": 0, "message": why, "ambiguous": False}
    folder = tempfile.mkdtemp(prefix="plain-playground-")
    try:
        path = os.path.join(folder, "program.eng")
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
        run = lambda *args: subprocess.run([*compiler(), *args], cwd=folder, capture_output=True, text=True,
                                           timeout=60)
        with SLOTS:
            checked = json.loads(run("check", path, "--json").stdout or '{"ok": false, "message": "The check failed."}')
            if not checked.get("ok") or action == "check":
                return checked
            if action == "explain":
                done = run("explain", path)
                return {"ok": done.returncode == 0, "explain": done.stdout, "message": done.stderr.strip()}
            out = os.path.join(folder, "program.wasm")
            done = run("build", path, "-o", out, "--target", "wasm")
            if done.returncode != 0 or not os.path.exists(out):
                message = done.stderr.strip() or "The program could not be built."
                return {"ok": False, "file": "program.eng", "line": 0, "message": message.split(":\n", 1)[-1],
                        "ambiguous": False}
            with open(out, "rb") as f:
                return {"ok": True, "wasm": base64.b64encode(f.read()).decode("ascii")}
    except subprocess.TimeoutExpired:
        return {"ok": False, "file": "program.eng", "line": 0, "message": "Compiling took too long.", "ambiguous": False}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ── the guide and the reference as pages: a small Markdown reader for what these two files use ──

def inline(text):
    parts = re.split(r"(`[^`]*`)", text)
    out = []
    for p in parts:
        if p.startswith("`") and p.endswith("`") and len(p) > 1:
            out.append(f"<code>{html.escape(p[1:-1])}</code>")
        else:
            p = html.escape(p)
            p = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", p)
            p = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", lambda m: f'<a href="{link(m.group(2))}">{m.group(1)}</a>', p)
            out.append(p)
    return "".join(out)


def link(target):
    return {"SPEC.md": "/spec", "AGENTS.md": "/guide", "README.md": "/"}.get(target, target)


def markdown(text):
    out, lines, i = [], text.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            lang = line[3:].strip()
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            code = html.escape("\n".join(lines[i + 1:j]))
            source = "\n".join(lines[i + 1:j])
            # sites and apps answer visitors, which a program in the browser can't do, so they have no "Try it"
            runs_here = not re.search(r'(?im)^\s*(when someone (opens|posts|taps|presses|clicks)\b|on (the )?"[^"]*" screen)',
                                      source)
            if lang == "plain" and runs_here:
                out.append(f'<div class="code"><pre>{code}</pre><button class="try">Try it</button></div>')
            elif lang == "plain":
                out.append(f'<div class="code"><pre>{code}</pre></div>')
            else:
                out.append(f"<pre>{code}</pre>")
            i = j + 1
        elif m := re.match(r"(#{1,4}) (.*)", line):
            n, title = len(m.group(1)), m.group(2)
            anchor = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
            out.append(f'<h{n} id="{anchor}">{inline(title)}</h{n}>')
            i += 1
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in re.split(r"(?<!\\)\|", lines[i].strip())[1:-1]]
                if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            head, body = rows[0], rows[1:]
            out.append("<table><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr>" +
                       "".join("<tr>" + "".join(f"<td>{inline(c.replace(chr(92) + '|', '|'))}</td>" for c in r) + "</tr>"
                               for r in body) + "</table>")
        elif re.match(r"\s*(- |\d+\. )", line):
            ordered = bool(re.match(r"\s*\d+\. ", line))
            items = []
            while i < len(lines) and (re.match(r"\s*(- |\d+\. )", lines[i]) or
                                      (lines[i].startswith("  ") and lines[i].strip() and items)):
                if re.match(r"\s*(- |\d+\. )", lines[i]):
                    items.append(re.sub(r"\s*(- |\d+\. )", "", lines[i], count=1))
                else:
                    items[-1] += " " + lines[i].strip()
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{inline(x)}</li>" for x in items) + f"</{tag}>")
        elif line.strip():
            para = []
            while i < len(lines) and lines[i].strip() and not re.match(r"(#|```|\||\s*- |\s*\d+\. )", lines[i]):
                para.append(lines[i])
                i += 1
            out.append(f"<p>{inline(' '.join(para))}</p>")
        else:
            i += 1
    return "\n".join(out)


def document(title, body_html):
    with open(os.path.join(SITE, "page.html"), encoding="utf-8") as f:
        page = f.read()
    return page.replace("{{title}}", html.escape(title)).replace("{{body}}", body_html)


def markdown_page(name, title):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return document(title, markdown(f.read()))


def examples():
    out = []
    for name in EXAMPLES:
        path = os.path.join(ROOT, "examples", name + ".eng")
        inp = os.path.join(ROOT, "examples", name + ".input")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                source = f.read()
            given = open(inp, encoding="utf-8").read() if os.path.exists(inp) else ""
            out.append({"name": name, "source": source, "input": given})
    return out


OFFLINE_FILES = {"index.html", "offline.css", "offline-assets.js", "page.js"}
class Handler(BaseHTTPRequestHandler):
    def send(self, status, body, kind="application/json"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        offline = getattr(self.server, "plain_offline_assets", None)
        if path == "/offline" or path.startswith("/offline/"):
            if not offline:
                return self.send(404, "Offline console is not mounted.", "text/plain")
            if path == "/offline":
                self.send_response(308)
                self.send_header("Location", "/offline/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            name = path.removeprefix("/offline/") or "index.html"
            if name not in OFFLINE_FILES:
                return self.send(404, "No such offline asset.", "text/plain")
            try:
                with open(os.path.join(offline, name), "rb") as f:
                    data = f.read()
            except OSError:
                return self.send(404, "Offline asset missing.", "text/plain")
            return self.send(200, data, TYPES[os.path.splitext(name)[1]])
        if path in ("/docs", "/docs/"):
            self.send_response(302)
            self.send_header("Location", "/docs/index.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path.startswith("/docs/") and not os.path.isfile(os.path.join(SITE, "docs", "index.html")):
            return self.send(404, document("Versioned documentation not built",
                             "<h1>Versioned documentation not built</h1><p>Build the pinned local documentation first.</p>"),
                             TYPES[".html"])
        if path == "/guide":
            return self.send(200, markdown_page("AGENTS.md", "The guide"), TYPES[".html"])
        if path == "/spec":
            return self.send(200, markdown_page("SPEC.md", "The reference"), TYPES[".html"])
        if path == "/api/examples":
            return self.send(200, json.dumps(examples()))
        if path.startswith("/zoneinfo/"):     # time zones for programs running in the browser
            name = path[len("/zoneinfo/"):]
            full = os.path.normpath(os.path.join(ZONEINFO, name))
            if re.fullmatch(r"[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*", name) and full.startswith(ZONEINFO + os.sep) \
                    and os.path.isfile(full):
                with open(full, "rb") as f:
                    return self.send(200, f.read(), "application/octet-stream")
            return self.send(404, "", "text/plain")
        name = "index.html" if path == "/" else path.lstrip("/")
        if name == "playground":
            name = "playground.html"
        full = os.path.normpath(os.path.join(SITE, name))
        if not full.startswith(SITE + os.sep) or not os.path.isfile(full) or name == "page.html":
            return self.send(404, document("Not found", "<h1>There is no such page.</h1>"), TYPES[".html"])
        with open(full, "rb") as f:
            suffix = os.path.splitext(full)[1]
            kind = ("text/plain; charset=utf-8" if path.startswith("/docs/") and suffix in (".eng", ".md")
                    else TYPES.get(suffix, "application/octet-stream"))
            self.send(200, f.read(), kind)

    def do_POST(self):
        if self.path != "/api/compile":
            return self.send(404, '{"ok": false, "message": "No such service."}')
        n = int(self.headers.get("Content-Length") or 0)
        if n > 4 * MAX_SOURCE:
            return self.send(413, '{"ok": false, "message": "The program is too long."}')
        try:
            ask = json.loads(self.rfile.read(n).decode("utf-8"))
            source, action = str(ask["source"]), ask.get("action", "build")
        except (ValueError, KeyError, UnicodeDecodeError):
            return self.send(400, '{"ok": false, "message": "Send {\\"source\\": ..., \\"action\\": ...}."}')
        if action not in ("check", "explain", "build"):
            return self.send(400, '{"ok": false, "message": "The action is check, explain or build."}')
        self.send(200, json.dumps(compile_source(source, action), ensure_ascii=False))

    def log_message(self, fmt, *args):
        pass


def main(argv):
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else 8000
    server = ThreadingHTTPServer(("127.0.0.1" if "--local" in argv else "0.0.0.0", port), Handler)
    if "--offline-assets" in argv:
        index = argv.index("--offline-assets") + 1
        if index == len(argv):
            raise SystemExit("--offline-assets needs the static output directory")
        folder = os.path.abspath(argv[index])
        if not all(os.path.isfile(os.path.join(folder, name)) for name in OFFLINE_FILES):
            raise SystemExit("Build the offline assets with tools/build_offline_playground.py first.")
        server.plain_offline_assets = folder
        print(f"Offline console: http://localhost:{server.server_port}/offline/", flush=True)
    print(f"Plain's site: http://localhost:{port}/  (compiler: {' '.join(compiler())})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
