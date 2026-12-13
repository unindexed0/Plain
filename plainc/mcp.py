"""engc.py mcp: a Model Context Protocol server (stdio, one JSON message per line) for AI agents.

Tools: plain_check (is the program right, and how was each sentence read), plain_explain, plain_run
and plain_guide (how to write Plain). Programs run in their own process with a time limit."""

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION = "2026.1"

SOURCE = {"type": "string", "description": "The Plain program (English sentences)."}
PATH = {"type": "string", "description": "Or: the path of a .eng file on disk (its folder is used for files "
                                         "and \"use\")."}

TOOLS = [
    {"name": "plain_check",
     "description": "Check a Plain program without running it. Gives the first problem (file, line, message; "
                    "ambiguous sentences list every reading) or, when there is none, each sentence as the "
                    "compiler read it, with brackets showing what goes with what. Use it after every change.",
     "inputSchema": {"type": "object", "properties": {"source": SOURCE, "path": PATH}}},
    {"name": "plain_explain",
     "description": "Show how the compiler read each sentence of a Plain program, line by line, with brackets.",
     "inputSchema": {"type": "object", "properties": {"source": SOURCE, "path": PATH}}},
    {"name": "plain_run",
     "description": "Run a Plain program and give back what it printed, its errors and its exit code.",
     "inputSchema": {"type": "object", "properties": {
         "source": SOURCE, "path": PATH,
         "input": {"type": "string", "description": "Text the program reads with \"ask\"."},
         "arguments": {"type": "array", "items": {"type": "string"}, "description": "The program's arguments."},
         "seconds": {"type": "number", "description": "Time limit, 10 by default."}}}},
    {"name": "plain_guide",
     "description": "How to write Plain: the rules, the sentences and the common mistakes (AGENTS.md).",
     "inputSchema": {"type": "object", "properties": {}}},
]


def engc(args, inp="", cwd=None, seconds=30):
    return subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), *args], input=inp, capture_output=True,
                          text=True, cwd=cwd, timeout=seconds)


def with_program(args, work):
    """Run work(path, folder) on the program: a file on disk, or the source in a temporary folder."""
    if args.get("path"):
        path = os.path.abspath(args["path"])
        return work(path, os.path.dirname(path))
    if "source" not in args:
        raise ValueError('Give the program as "source" (its text) or "path" (a .eng file).')
    with tempfile.TemporaryDirectory(prefix="plain-mcp-") as d:
        path = os.path.join(d, "program.eng")
        with open(path, "w", encoding="utf-8") as f:
            f.write(args["source"])
        return work(path, d)


def call_tool(name, args):
    """(text, is_error)"""
    if name == "plain_guide":
        with open(os.path.join(ROOT, "AGENTS.md"), encoding="utf-8") as f:
            return f.read(), False

    def check(path, folder):
        p = engc(["check", path, "--json"], cwd=folder)
        result = json.loads(p.stdout)
        if not result["ok"]:
            where = f"{result['file']}, line {result['line']}" if result["line"] else result["file"]
            return f"Problem in {where}:\n{result['message']}", True
        if name == "plain_check":
            e = engc(["explain", path], cwd=folder)
            return f"No problems found. This is how each sentence was read:\n{e.stdout}", False
        return None

    def explain(path, folder):
        bad = check(path, folder)
        if bad:
            return bad
        return engc(["explain", path], cwd=folder).stdout, False

    def run(path, folder):
        seconds = float(args.get("seconds") or 10)
        try:
            p = engc(["run", path, *args.get("arguments", [])], args.get("input", ""), folder, seconds)
        except subprocess.TimeoutExpired:
            return f"The program was stopped after {seconds:g} seconds.", True
        out = f"exit code: {p.returncode}\n--- output ---\n{p.stdout}"
        if p.stderr:
            out += f"--- errors ---\n{p.stderr}"
        return out, p.returncode != 0

    work = {"plain_check": check, "plain_explain": explain, "plain_run": run}.get(name)
    if work is None:
        raise ValueError(f"There is no tool called {name}.")
    return with_program(args, work)


def answer(msg):
    """The reply to one JSON-RPC message, or None for a notification."""
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "plain", "version": VERSION},
                  "instructions": "Plain is a programming language written as plain English sentences. Call "
                                  "plain_guide once to learn it, then plain_check after every change."}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = msg.get("params") or {}
        try:
            text, bad = call_tool(params.get("name"), params.get("arguments") or {})
        except (ValueError, OSError) as e:
            text, bad = str(e), True
        result = {"content": [{"type": "text", "text": text}], "isError": bad}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(inp=sys.stdin, out=sys.stdout):
    for line in inp:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            reply = answer(msg)
        if reply is not None:
            out.write(json.dumps(reply, ensure_ascii=False) + "\n")
            out.flush()
