"""Run an isolated, loopback-only Plain development app with source hot reload."""
import argparse
from dataclasses import dataclass
from hashlib import file_digest
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import secrets
import signal
import selectors
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engc import compile_file
from plainc.core import Builtin, Handler, Persist, Text, is_job, stmt_exprs, walk_expr, walk_stmts
from plainc.errors import EngError
from plainc.parser import Lexicon, split_sentences, use_target

DEV = "/__plain_dev/"
MAX_BODY = 16 * 1024 * 1024
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
       "trailer", "transfer-encoding", "upgrade", "content-length"}
CLIENT = b"""(() => {
    const initial = document.currentScript.dataset.plainGeneration;
    let checking = false;
    setInterval(async () => {
        if (checking) return;
        checking = true;
        try {
            const response = await fetch("/__plain_dev/generation", {cache: "no-store"});
            if (response.ok && (await response.text()) !== initial) location.reload();
        } catch {} finally {
            checking = false;
        }
    }, 350);
})();"""


class ReloadError(ValueError):
    pass


def log(message):
    print(message, file=sys.stderr, flush=True)


def sources(project):
    """Files in this trusted worktree, not generated files, DBs, or credentials."""
    snapshot = {}
    for path in sorted(project.rglob("*.eng")):
        name = path.relative_to(project)
        if any(piece.startswith(".") for piece in name.parts):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(project):
            raise ReloadError(f"Refusing symlinked source {name}.")
        snapshot[name] = path.read_bytes()
    return snapshot


def local_imports(snapshot, entry):
    lx, pending, seen = Lexicon(), [entry], set()
    while pending:
        file = pending.pop()
        if file in seen:
            continue
        seen.add(file)
        raw = snapshot.get(file)
        if raw is None:
            # Let the compiler produce its normal diagnostic for missing local files.
            continue
        for sentence in split_sentences(raw.decode("utf-8"), str(file)):
            target = use_target(sentence, lx)
            if target is None:
                continue
            path = Path(target)
            if path.is_absolute() or ":" in target or path.suffix != ".eng":
                raise ReloadError("Development reload accepts only local .eng imports.")
            combined = Path(os.path.normpath(file.parent / path))
            if combined.parts[0] == "..":
                raise ReloadError("Imports must stay in the project directory.")
            pending.append(combined)


def assets(source, target):
    if not source.exists():
        return
    if source.is_symlink() or any(p.is_symlink() for p in source.rglob("*")):
        raise ReloadError("The public asset directory must not contain symlinks.")
    shutil.copytree(source, target)


def basename(text, extensions):
    if (not isinstance(text, Text) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}", text.value)
            or Path(text.value).suffix not in extensions):
        raise ReloadError("Use local basename paths for remembered JSON and kept SQLite databases.")
    return text.value


def contract(entry):
    p = compile_file(str(entry))
    state = {}
    if not any(isinstance(s, Handler) and isinstance(s.cond, Builtin)
               and s.cond.name == "web_is" for s in p.prog):
        raise ReloadError("The entry must be a local HTTP app.")
    for st in walk_stmts(p.prog):
        if isinstance(st, Persist):
            state[basename(st.path, {".json"})] = "json"
        if is_job(st):
            raise ReloadError("Scheduled work is outside the development reload contract.")
        for expr in stmt_exprs(st):
            for node in walk_expr(expr):
                if not isinstance(node, Builtin):
                    continue
                if node.name in ("db_rows", "db_keep"):
                    state[basename(node.args[0], {".db", ".sqlite", ".sqlite3"})] = "sqlite"
                if node.name in ("db_query", "db_shared_begin", "web_tls", "websocket_room", "web_origin"):
                    raise ReloadError(f"{node.name} is outside the development reload contract.")
    if "json" not in state.values():
        raise ReloadError('Use "remember everything" with a local JSON file to preserve visitor sessions.')
    schema = tuple(sorted((scope, n, repr(t)) for scope in ("global", "user")
                          for n, _, t in p.types.variables(scope)))
    kinds = tuple(sorted((kind.name, kind.parent, tuple((field, repr(t)) for field, t in p.types.kind_fields(kind)))
                         for kind in p.types.kinds.by_name.values()))
    return state, (schema, kinds)


def fingerprint(directory, state):
    parts = []
    for name, kind in sorted(state.items()):
        for suffix in (("", "-wal", "-journal") if kind == "sqlite" else ("",)):
            file = directory / (name + suffix)
            if file.is_symlink():
                raise ReloadError("State files must not be symlinks.")
            if file.exists():
                with file.open("rb") as stream:
                    parts.append(file_digest(stream, "sha256").digest())
            else:
                parts.append(None)
    return tuple(parts)


def transfer(old, new, state):
    for name, kind in state.items():
        origin, target = old / name, new / name
        for suffix in ("", "-wal", "-shm", "-journal"):
            (new / (name + suffix)).unlink(missing_ok=True)
        if not origin.exists():
            continue
        if origin.is_symlink():
            raise ReloadError("State files must not be symlinks.")
        if kind == "json":
            shutil.copyfile(origin, target)
        else:
            connection = sqlite3.connect(origin.resolve().as_uri() + "?mode=ro", uri=True)
            copy = sqlite3.connect(target)
            try:
                connection.backup(copy)
            finally:
                copy.close()
                connection.close()


@dataclass
class Generation:
    serial: int
    directory: Path
    process: subprocess.Popen
    port: int
    state: dict
    schema: tuple

    def close(self):
        stop(self.process)


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    if process.stderr:
        process.stderr.close()


class Supervisor:
    def __init__(self, entry, scratch, mode, rust, ready):
        self.project = entry.parent
        self.entry = Path(entry.name)
        self.scratch = scratch
        self.mode = mode
        self.rust = rust
        self.ready = ready
        self.active = None
        self.gate = Lock()
        self.shutdown = Event()
        self.serial = 0
        self.env = dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="2147483647",
                        PLAIN_DEV_CSRF_KEY=secrets.token_hex(32), PLAIN_LOG_LEVEL="off")

    @staticmethod
    def drain_errors(stream):
        for line in stream:
            log(line.rstrip())

    def listen(self, command, directory, state, schema):
        process = subprocess.Popen(command, cwd=directory, env=self.env, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                if not selector.select(timeout=12):
                    raise ReloadError("Candidate did not start its loopback listener.")
                line = process.stderr.readline().strip()
            match = re.fullmatch(r"The site is running at http://localhost:([0-9]+)", line)
            if not match:
                raise ReloadError("Candidate listener was not HTTP loopback: " + line)
            port = int(match[1])
            Thread(target=self.drain_errors, args=(process.stderr,), daemon=True).start()
            log(f"Probing development generation {self.serial}.")
            with_backend = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                with_backend.request("GET", self.ready)
                response = with_backend.getresponse()
                data = response.read(MAX_BODY + 1)
                if response.status != 200:
                    raise ReloadError(f"Candidate readiness returned HTTP {response.status}.")
                if len(data) > MAX_BODY or process.poll() is not None:
                    raise ReloadError("Candidate did not complete a bounded readiness response.")
            finally:
                with_backend.close()
            return Generation(self.serial, directory, process, port, state, schema)
        except BaseException:
            stop(process)
            raise

    def replace(self, snapshot):
        self.serial += 1
        directory = self.scratch / f"generation-{self.serial}"
        candidate = None
        prior = self.active
        try:
            local_imports(snapshot, self.entry)
            for name, data in snapshot.items():
                file = directory / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(data)
            assets(self.project / "public", directory / "public")
            source = directory / self.entry
            state, schema = contract(source)
            if prior and (state != prior.state or schema != prior.schema):
                raise ReloadError("Candidate changed the persisted state schema; running version retained.")
            python = [sys.executable, str(ROOT / "engc.py")]
            if self.mode == "interpreter":
                command, verify = [*python, "run", source], [*python, "check", source]
            else:
                driver = python if self.mode == "python-native" else [str(self.rust)]
                executable = directory / ".development-app"
                command, verify = [executable], [*driver, "build", source, "-o", executable]
            proof = subprocess.run(verify, cwd=directory, env=self.env, text=True, capture_output=True, timeout=60)
            if proof.returncode:
                raise ReloadError(proof.stderr.strip() or "Candidate build failed.")
            for attempt in range(4):
                with self.gate:
                    previous_dir = prior.directory if prior else self.project
                    mark = fingerprint(previous_dir, state)
                    transfer(previous_dir, directory, state)
                candidate = self.listen(command, directory, state, schema)
                if self.shutdown.is_set() or sources(self.project) != snapshot:
                    raise ReloadError("Candidate superseded by a newer source snapshot.")
                with self.gate:
                    if candidate.process.poll() is not None:
                        raise ReloadError("Candidate exited before handoff.")
                    if fingerprint(previous_dir, state) == mark:
                        self.active = candidate
                        break
                candidate.close()
                candidate = None
                log("Development state moved during candidate readiness; retrying handoff.")
            else:
                raise ReloadError("Active state changed throughout readiness; edit again to retry.")
        finally:
            if self.active is not candidate or candidate is None:
                if candidate:
                    candidate.close()
                shutil.rmtree(directory, ignore_errors=True)
        if prior:
            prior.close()
            shutil.rmtree(prior.directory, ignore_errors=True)
        log(f"Development generation {self.active.serial} ready.")

    def watch(self, prior):
        while not self.shutdown.wait(.25):
            try:
                current = sources(self.project)
                if current != prior:
                    prior = current
                    self.replace(current)
            except (OSError, ValueError, EngError, sqlite3.Error, subprocess.TimeoutExpired,
                    http.client.HTTPException) as error:
                detail = str(error)
                if isinstance(error, EngError) and error.file:
                    detail = f"{Path(error.file).name}, line {error.line}: {detail}"
                log(f"Reload rejected: {detail} Last good version remains available.")


def filtered(headers):
    removed = HOP | {s.strip().lower() for k, val in headers if k.lower() == "connection" for s in val.split(",")}
    return [(k, v) for k, v in headers if k.lower() not in removed]


class Proxy(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        dev = self.server.development
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return self.send_error(400, "Use the printed loopback origin.")
        target = urlsplit(self.path)
        if target.scheme or target.netloc or not self.path.startswith("/"):
            return self.send_error(400)
        if self.command == "GET" and target.path in (DEV + "generation", DEV + "client.js"):
            script = target.path.endswith(".js")
            body = CLIENT if script else str(dev.active.serial).encode("ascii")
            return self.write_response(200, [("Content-Type", "text/javascript" if script else "text/plain"),
                                             ("Cache-Control", "no-store")], body)
        if target.path.startswith(DEV) or self.headers.get("Transfer-Encoding"):
            return self.send_error(400)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= MAX_BODY:
                return self.send_error(413)
            incoming = self.rfile.read(length) if length else None
        except (ValueError, OSError):
            return self.send_error(400)
        if self.command == "GET" and target.path == "/events":
            # Events are read-only and must not pin the state handoff gate.
            generation = dev.active
            conn = None
            try:
                conn, response = self.request_backend(generation, incoming)
                headers = filtered(response.getheaders())
                self.send_response(response.status)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while dev.active is generation:
                    chunk = response.read1(8192)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException):
                pass
            finally:
                if conn:
                    conn.close()
            return
        try:
            with dev.gate:
                generation = dev.active
                conn, response = self.request_backend(generation, incoming)
                try:
                    status, headers, body = response.status, filtered(response.getheaders()), response.read(MAX_BODY + 1)
                finally:
                    conn.close()
            if len(body) > MAX_BODY:
                return self.send_error(502, "Development response is too large.")
            if not status in range(300, 400) and any(k.lower() == "content-type" and v.startswith("text/html") for k, v in headers):
                if b"</head>" in body:
                    marker = f'<script defer src="{DEV}client.js" data-plain-generation="{generation.serial}"></script>'.encode()
                    body = body.replace(b"</head>", marker + b"</head>", 1)
            return self.write_response(status, headers, body)
        except (OSError, http.client.HTTPException):
            try:
                self.send_error(502, "Development backend unavailable.")
            except OSError:
                pass

    def request_backend(self, generation, incoming):
        conn = http.client.HTTPConnection("127.0.0.1", generation.port, timeout=15)
        headers = dict(filtered(self.headers.items()))
        headers.pop("Accept-Encoding", None)
        try:
            conn.request(self.command, self.path, incoming, headers)
            return conn, conn.getresponse()
        except BaseException:
            conn.close()
            raise

    def write_response(self, status, headers, body):
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("--mode", choices=["interpreter", "python-native", "rust-native"], default="interpreter")
    parser.add_argument("--rust", type=Path, default=ROOT / "compiler-rs/target/release/plain")
    parser.add_argument("--port", type=int, default=0, help="Loopback development port; 0 selects a free port.")
    parser.add_argument("--ready", default="/ready", help="Auth-free, read-only GET path returning 200.")
    args = parser.parse_args()
    if not re.fullmatch(r"/[a-zA-Z0-9_/-]+", args.ready) or args.ready.startswith(("//", DEV)):
        parser.error("Choose a local readiness path.")
    try:
        with TemporaryDirectory(prefix="plain-dev-") as temp:
            dev = Supervisor(args.app.resolve(), Path(temp), args.mode, args.rust.resolve(), args.ready)
            snapshot = sources(dev.project)
            dev.replace(snapshot)
            worker = Thread(target=dev.watch, args=(snapshot,), daemon=True)
            try:
                with ThreadingHTTPServer(("127.0.0.1", args.port), Proxy) as proxy:
                    proxy.development = dev
                    signal.signal(signal.SIGTERM, signal.default_int_handler)
                    print(f"Plain development server: http://127.0.0.1:{proxy.server_port}", flush=True)
                    worker.start()
                    proxy.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                dev.shutdown.set()
                if worker.ident is not None:
                    worker.join()
                if dev.active:
                    dev.active.close()
    except (OSError, ValueError, EngError, sqlite3.Error, subprocess.TimeoutExpired, http.client.HTTPException) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
