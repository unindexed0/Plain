"""Local stdio DAP for the reference sentence debugger. Never listens on a socket."""

import io
import json
import os
from pathlib import Path
import sys
import threading

from .core import FuncDef, Handler, walk_stmts
from .errors import EngError
from .interpreter import ExitSignal, Interpreter
from .values import fmt

MAX_HEADER = 4096
MAX_MESSAGE = 1_048_576
MAX_BREAKS = 1024
MAX_FRAMES = 64
MAX_VARIABLES = 128
MAX_VALUE = 384


class ProtocolError(Exception):
    pass


def read_message(stream):
    """Read one bounded, UTF-8 JSON request with DAP's Content-Length framing."""
    remaining, size = MAX_HEADER, None
    while True:
        line = stream.readline(remaining + 1)
        if not line and remaining == MAX_HEADER:
            return None
        remaining -= len(line)
        if not line.endswith(b"\r\n") or remaining < 0:
            raise ProtocolError("Invalid DAP header.")
        if line == b"\r\n":
            break
        key, sep, value = line[:-2].partition(b":")
        if not sep or not key.isascii():
            raise ProtocolError("Invalid DAP header.")
        if key.lower() == b"content-length":
            value = value.strip(b" \t")
            if size is not None or len(value) > 7 or not value.isdigit():
                raise ProtocolError("Invalid DAP Content-Length.")
            size = int(value)
    if size is None or not 0 < size <= MAX_MESSAGE:
        raise ProtocolError("Invalid DAP Content-Length.")
    data = stream.read(size)
    if len(data) != size:
        raise ProtocolError("Truncated DAP request.")
    try:
        request = json.loads(data.decode("utf-8"), parse_constant=reject_constant, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise ProtocolError("Invalid DAP JSON.") from None
    if (not isinstance(request, dict) or request.get("type") != "request"
            or type(request.get("seq")) is not int or not 0 < request["seq"] <= 2_147_483_647
            or not isinstance(request.get("command"), str) or not 0 < len(request["command"]) <= 64):
        raise ProtocolError("Invalid DAP request.")
    return request


def reject_constant(_):
    raise ValueError("Expected JSON value.")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


class Wire:
    def __init__(self, out):
        self.out = out
        self.lock = threading.Lock()
        self.seq = 0
        self.closed = False

    def send(self, message):
        with self.lock:
            if self.closed:
                return
            self.seq += 1
            raw = json.dumps({"seq": self.seq, **message}, separators=(",", ":")).encode()
            try:
                self.out.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
                self.out.flush()
            except BrokenPipeError:
                self.closed = True

    def event(self, name, body=None):
        self.send({"type": "event", "event": name, "body": body or {}})

    def respond(self, request, body=None, error=None):
        result = {"type": "response", "request_seq": request["seq"], "command": request["command"], "success": error is None}
        if error is None:
            result["body"] = body or {}
        else:
            result["message"] = error
        self.send(result)


class Output:
    def __init__(self, wire):
        self.wire = wire

    def write(self, text):
        for start in range(0, len(text), 8192):
            self.wire.event("output", {"category": "stdout", "output": text[start:start + 8192]})
        return len(text)

    def flush(self):
        pass


def bounded(text, limit=MAX_VALUE):
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def preview(value, kind):
    """Use the debugger's scalar spelling; do not recurse into arbitrary graphs."""
    if isinstance(value, str):
        return bounded(value)
    if value is None or kind.name in {"Int", "Float", "Bool", "Money", "Date"}:
        try:
            return bounded(fmt(value, kind))
        except (ValueError, OverflowError, TypeError):
            pass
    if isinstance(value, (list, tuple)):
        return f"{kind.name} ({len(value)} items)"
    if isinstance(value, dict):
        return f"{kind.name} ({len(value)} entries)"
    return f"<{kind.name}>"


def variables(values, types):
    result = []
    for name, kind in types:
        if name not in values:
            continue
        result.append({"name": bounded(name), "value": preview(values[name], kind),
                       "type": kind.name, "variablesReference": 0})
        if len(result) == MAX_VARIABLES:
            break
    return result


class Session:
    def __init__(self, wire):
        self.wire = wire
        self.cv = threading.Condition()
        self.phase = "new"
        self.program = None
        self.it = None
        self.breakpoints = {}
        self.lines = {}
        self.mode = "continue"
        self.depth = 0
        self.ids = 0
        self.stop = None
        self.failure = None
        self.exception = None
        self.break_uncaught = True
        self.cwd = os.getcwd()

    def ident(self):
        self.ids += 1
        return self.ids

    def source_path(self, path):
        return os.path.normcase(os.path.abspath(os.path.join(self.cwd, path)))

    def snapshot(self, file, line):
        it = self.it
        current_file, current_line = self.source_path(file or self.program.file), max(1, line)
        frames, scopes, refs = [], {}, {}

        def add(display, src, lineno, rows):
            handle = self.ident()
            frame = {"id": handle, "name": bounded(display), "line": max(1, lineno), "column": 1,
                     "source": {"name": os.path.basename(src), "path": src}}
            frames.append(frame)
            items = []
            if rows is not None:
                loc = self.ident()
                refs[loc] = rows
                items.append({"name": "Locals", "presentationHint": "locals", "variablesReference": loc, "expensive": False})
            items.append({"name": "Globals", "variablesReference": shared, "expensive": False})
            scopes[handle] = items

        shared = self.ident()
        refs[shared] = variables(it.globals, ((n, t) for n, _, t in self.program.types.variables("global")))
        for (display, call_line, name), (caller_file, frame) in list(zip(it.calls, it.debug_sites))[-(MAX_FRAMES - 1):][::-1]:
            rows = variables(frame, it.local_types.get(name, {}).items())
            add(display, current_file, current_line, rows)
            current_file, current_line = self.source_path(caller_file or self.program.file), call_line
        if len(it.calls) < MAX_FRAMES:
            add("<program>", current_file, current_line, None)
        return frames, scopes, refs

    def park(self, reason, snapshot, exception=None):
        self.phase, self.stop, self.exception = "stopped", snapshot, exception
        detail = {"reason": reason, "threadId": 1, "allThreadsStopped": True}
        if exception is not None:
            detail["description"] = exception["description"]
            detail["text"] = exception["description"]
        self.wire.event("stopped", detail)
        while self.phase == "stopped":
            self.cv.wait()
        if self.phase == "closed":
            raise ExitSignal()

    def at(self, sentence, depth):
        """The same pre-sentence hook as plain's interactive reference debugger."""
        line = getattr(sentence, "line", 0)
        file = getattr(sentence, "file", "") or self.program.file
        with self.cv:
            if self.phase == "closed":
                raise ExitSignal()
            self.failure = None   # execution advancing means any previous error was caught
            if not line:
                return
            reason = None
            if self.mode == "entry":
                reason = "entry"
            elif line in self.breakpoints.get(self.source_path(file), ()):
                reason = "breakpoint"
            elif self.mode == "stepIn" or (self.mode == "next" and depth <= self.depth) or (self.mode == "stepOut" and depth < self.depth):
                reason = "step"
            if reason:
                self.park(reason, self.snapshot(file, line))

    def record_error(self, error):
        # Save the deepest authored stack before normal unwinding. Only an uncaught
        # error reaching run() produces a DAP stop.
        if self.failure is None or self.failure[0] is not error:
            with self.cv:
                self.failure = (error, self.snapshot(error.file or self.it.file, error.line or self.it.line))

    def run(self, args):
        code = 0
        try:
            self.it = Interpreter(self.program.prog, self.program.types, args, Output(self.wire), io.StringIO())
            self.it.debug_sites = []
            self.it.debugger = self
            self.it.run()
        except EngError as error:
            code = 1
            description = bounded(error.report(os.path.basename(self.program.file)), 4096)
            self.wire.event("output", {"category": "stderr", "output": description + "\n"})
            with self.cv:
                if self.phase != "closed" and self.break_uncaught:
                    saved = self.failure
                    snapshot = saved[1] if saved is not None and saved[0] is error else self.snapshot(error.file, error.line or 1)
                    try:
                        self.park("exception", snapshot, {"exceptionId": bounded(error.kind), "description": description,
                                                          "breakMode": "unhandled"})
                    except ExitSignal:
                        pass
        except Exception as error:
            code = 1
            self.wire.event("output", {"category": "stderr", "output": bounded(str(error), 4096) + "\n"})
        finally:
            with self.cv:
                if self.phase != "closed":
                    self.phase, self.stop = "exited", None
                    self.wire.event("exited", {"exitCode": code})
                    self.wire.event("terminated")

    def launch(self, args):
        from engc import compile_file
        if self.phase != "initialized":
            raise ProtocolError("Initialize before launching one program.")
        requested = args.get("program")
        cwd = args.get("cwd")
        argv = args.get("args", [])
        first = args.get("stopOnEntry", False)
        if (not isinstance(requested, str) or not requested or "\0" in requested
                or cwd is not None and (not isinstance(cwd, str) or "\0" in cwd)
                or not isinstance(argv, list) or len(argv) > 128
                or any(not isinstance(a, str) or "\0" in a for a in argv) or type(first) is not bool):
            raise ProtocolError("Launch requires a local .eng program and optional cwd, string args and stopOnEntry.")
        directory = Path(cwd).resolve(strict=True) if cwd else Path.cwd()
        path = (directory / requested).resolve(strict=True)
        if path.suffix != ".eng" or not path.is_file():
            raise ProtocolError("Launch requires a local .eng program.")
        program = compile_file(str(path))
        if any(isinstance(s, Handler) for s in program.prog):
            raise ProtocolError("DAP supports command-line programs, not apps, bots or scheduled handlers.")
        self.cwd = str(directory if cwd else path.parent)
        os.chdir(self.cwd)
        self.program = program
        for stmt in walk_stmts(program.prog):
            line = getattr(stmt, "line", 0)
            if line > 0 and not isinstance(stmt, FuncDef):
                src = self.source_path(getattr(stmt, "file", "") or program.file)
                self.lines.setdefault(src, set()).add(line)
        self.launch_args = argv
        self.mode = "entry" if first else "continue"
        self.phase = "ready"

    def breakpoints_for(self, args):
        src = args.get("source")
        requests = args.get("breakpoints", [])
        if not self.program:
            raise ProtocolError("Launch a program before setting breakpoints.")
        if (not isinstance(src, dict) or not isinstance(src.get("path"), str)
                or not isinstance(requests, list) or len(requests) > MAX_BREAKS or any(not isinstance(r, dict) for r in requests)):
            raise ProtocolError("Set breakpoints requires a source path and a bounded breakpoint list.")
        path = self.source_path(src["path"])
        found, output = set(), []
        for row in requests:
            line = row.get("line")
            verified = type(line) is int and line in self.lines.get(path, ()) and not any(
                k in row for k in ("condition", "hitCondition", "logMessage"))
            result = {"verified": verified}
            if type(line) is int:
                result["line"] = line
            if verified:
                found.add(line)
            else:
                result["message"] = "No unconditional executable breakpoint at this source line."
            output.append(result)
        if found:
            self.breakpoints[path] = found
        else:
            self.breakpoints.pop(path, None)
        return {"breakpoints": output}

    def dispatch(self, request, args):
        command = request["command"]
        respond = lambda body=None: self.wire.respond(request, body)
        if command == "initialize":
            if self.phase != "new":
                raise ProtocolError("The adapter was already initialized.")
            if (args.get("linesStartAt1", True) is not True or args.get("columnsStartAt1", True) is not True
                    or args.get("pathFormat", "path") != "path"):
                raise ProtocolError("DAP uses one-based positions and filesystem paths.")
            self.phase = "initialized"
            respond({"supportsConfigurationDoneRequest": True, "supportsExceptionInfoRequest": True,
                     "supportsTerminateRequest": True,
                     "exceptionBreakpointFilters": [{"filter": "uncaught", "label": "Uncaught errors", "default": True}]})
        elif command == "launch":
            self.launch(args)
            respond()
            self.wire.event("initialized")
        elif command == "setBreakpoints":
            respond(self.breakpoints_for(args))
        elif command == "setExceptionBreakpoints":
            filters = args.get("filters", [])
            if not isinstance(filters, list) or any(value != "uncaught" for value in filters):
                raise ProtocolError("Only the uncaught exception filter is supported.")
            self.break_uncaught = "uncaught" in filters
            respond()
        elif command == "configurationDone":
            if self.phase != "ready":
                raise ProtocolError("Launch before configurationDone.")
            self.phase = "running"
            respond()
            threading.Thread(target=self.run, args=(self.launch_args,), daemon=True).start()
        elif command == "threads":
            respond({"threads": [{"id": 1, "name": "Plain program"}] if self.phase in {"ready", "running", "stopped"} else []})
        elif command in ("disconnect", "terminate"):
            active = self.phase in {"ready", "running", "stopped"}
            self.phase, self.stop = "closed", None
            respond()
            if command == "terminate" and active:
                self.wire.event("terminated")
            self.cv.notify_all()
        elif command in ("stackTrace", "scopes", "variables", "exceptionInfo", "continue", "next", "stepIn", "stepOut"):
            if self.phase != "stopped" or args.get("threadId", 1) != 1:
                raise ProtocolError("The Plain program is not stopped in thread 1.")
            frames, scopes, refs = self.stop
            if command == "stackTrace":
                start, level = args.get("startFrame", 0), args.get("levels", 0)
                if type(start) is not int or start < 0 or type(level) is not int or level < 0:
                    raise ProtocolError("Invalid stack page.")
                respond({"stackFrames": frames[start:start + level] if level else frames[start:], "totalFrames": len(frames)})
            elif command in ("scopes", "variables"):
                field, table = ("frameId", scopes) if command == "scopes" else ("variablesReference", refs)
                ident = args.get(field)
                if type(ident) is not int or ident not in table:
                    raise ProtocolError("The reference is not available at this stop.")
                respond({command: table[ident]})
            elif command == "exceptionInfo":
                if self.exception is None:
                    raise ProtocolError("The program did not stop on an exception.")
                respond(self.exception)
            else:
                if self.exception is not None and command != "continue":
                    raise ProtocolError("Continue to finish after an uncaught error.")
                self.mode, self.depth = command, len(self.it.calls)
                self.phase, self.stop, self.exception = "running", None, None
                respond({"allThreadsContinued": True} if command == "continue" else None)
                self.wire.event("continued", {"threadId": 1, "allThreadsContinued": True})
                self.cv.notify_all()
        else:
            raise ProtocolError("Unsupported DAP request.")

    def serve(self, source):
        try:
            while self.phase != "closed":
                request = read_message(source)
                if request is None:
                    break
                with self.cv:
                    try:
                        args = request.get("arguments", {})
                        if not isinstance(args, dict):
                            raise ProtocolError("DAP arguments must be a JSON object.")
                        self.dispatch(request, args)
                    except (ProtocolError, OSError, ValueError, EngError) as error:
                        self.wire.respond(request, error=bounded(str(error), 4096))
        except ProtocolError as error:
            print(error, file=sys.stderr)
            return 2
        finally:
            with self.cv:
                self.phase = "closed"
                self.cv.notify_all()
        return 0


def worker():
    # Keep the protocol descriptors private, even from subprocesses the authored
    # program starts. Its standard descriptors are not the adapter's descriptors.
    with os.fdopen(os.dup(sys.stdin.fileno()), "rb") as source, os.fdopen(os.dup(sys.stdout.fileno()), "wb") as sink:
        with open(os.devnull, "rb") as empty:
            os.dup2(empty.fileno(), sys.stdin.fileno())
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        return Session(Wire(sink)).serve(source)
