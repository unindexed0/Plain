#!/usr/bin/env python3
"""engc: compiler for Plain, a programming language written as plain English.

Usage:
    engc.py migration-preview FILE [--rename TABLE OLD NEW] inspect managed SQLite changes
    engc.py migration-rename FILE TABLE OLD NEW  apply one managed column rename
    engc.py migrate-edition FILE --from 2026 --to 2027 [--write NEW_DIRECTORY]
    engc.py --edition 2026|2027 COMMAND FILE   check, run, build, ir, core or explain
    engc.py profile FILE [ARGS...]   native Linux CPU estimates (partial, main thread only)
    engc.py profile --physical FILE [ARGS...]  preview native Linux CPU stacks
    engc.py run   FILE [ARGS...]      run the program right away
    engc.py build FILE [-o OUT] [--profile debug|release | --target wasm|windows]
                                      compile to a native executable (LLVM + clang), or to WebAssembly
    engc.py check|build FILE --incremental  preview cached checking/building on Linux
    engc.py ir    FILE                print the LLVM IR       (alias: --emit-llvm)
    engc.py core  FILE                print the Core IR       (alias: --dump-core)
    engc.py explain FILE              show how each sentence was read, with brackets
    engc.py fmt   FILE [--check]      lay the program out the one standard way (the words stay)
    engc.py check FILE [--strict] [--all-type-errors] [--json]       only check the program
    engc.py test  [FILE|DIR]        run app or function tests with fresh state for each case
    engc.py test  FILE --fixtures JSON  run one test file with isolated fixtures
    engc.py test  FILE --update-snapshot NAME  refresh one named screen snapshot
    engc.py test  FILE --source-coverage-preview  preview authored branches and statements in screenless tests
    engc.py test  FILE --statement-coverage-preview  preview authored statements in screenless tests
    engc.py test  FILE --return-coverage-preview  preview authored returns in screenless tests
    engc.py test  FILE --app-coverage         preview local app branch coverage (Linux)
    engc.py get   FILE                download the packages FILE uses; write plain.lock
    engc.py get   --locked FILE       restore a clean cache from plain.lock on GNU/Linux
    engc.py docs PACKAGE X.Y.Z       print versioned package API documentation
    engc.py search WORD               find packages in the registry
    engc.py audit FILE --advisories LOCAL.json [--json]   audit locked named packages offline
    engc.py publish FILE --name N --version V --url U
                                      the registry entry for a file you have put online
    engc.py queue --state DIR COMMAND  manage a local durable queue preview
    engc.py debug FILE [ARGS...]      run sentence by sentence: breakpoints, stepping, names
    engc.py dap                       local stdio Debug Adapter Protocol
    engc.py mcp                       serve the tools to AI agents (Model Context Protocol, stdio)
    engc.py lsp                       serve editors (Language Server Protocol, stdio)

Telegram bots (programs with "when someone sends ...") read the token from the
TELEGRAM_BOT_TOKEN environment variable.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from plainc import interpreter  # noqa: E402
from plainc.core import dump_program, is_bot  # noqa: E402
from plainc.errors import AmbiguityError, EngError  # noqa: E402
from plainc.parser import parse_program  # noqa: E402
from plainc.types import check  # noqa: E402


class Program:
    def __init__(self, prog, funcs, types, file):
        self.prog, self.funcs, self.types, self.file = prog, funcs, types, file

    @property
    def is_bot(self):
        return is_bot(self.prog)


def compile_source(src, file="", lx=None, *, strict=False, authored_through=None, test_mock=None, all_type_errors=False):
    prog, funcs = parse_program(src, file, lx, strict=strict, authored_through=authored_through, test_mock=test_mock)
    try:
        types = check(prog, funcs)
    except EngError as error:
        if all_type_errors and authored_through is None and test_mock is None:
            from plainc.type_errors import recover
            recover(src, file, lx, strict, error)
        raise
    if strict:
        from plainc.presence import check_presence
        check_presence(prog)
    return Program(prog, funcs, types, file)


def compile_file(path, lx=None, *, strict=False, all_type_errors=False):
    with open(path, encoding="utf-8") as f:
        return compile_source(f.read(), path, lx, strict=strict, all_type_errors=all_type_errors)


def run(program, argv=(), out=sys.stdout, inp=sys.stdin):
    interpreter.run(program.prog, program.types, argv, out, inp)


def emit_llvm(program):
    from plainc import llvm
    return llvm.emit(program.prog, program.funcs, program.types, program.file)


def build(program, output, target=None, profile=None, *, cache_cli=False, _partition_cache=False):
    from plainc import llvm
    llvm.build(program.prog, program.funcs, program.types, program.file, output, target, profile, cache_cli=cache_cli, _partition_cache=_partition_cache)


ALIASES = {"--emit-llvm": "ir", "--dump-core": "core"}


def format_program(src, program):
    """The program laid out the standard way; its Core IR must stay the same."""
    from plainc.fmt import layout
    from plainc.syntax import HERE as LEXICON_DIR
    # the layout comes from the sentences as read, before checking (which leaves out generic functions never used)
    parsed, _ = parse_program(src, program.file, as_written=True)
    text = layout(src, parsed, program.file, os.path.join(LEXICON_DIR, "lexicon.json"))
    if dump_program(compile_source(text, program.file).prog) != dump_program(program.prog):
        raise EngError("fmt would change what the program means, so it changed nothing. Please report this.")
    return text


def check_report(path, error=None):
    """The result of checking, as one line of JSON (compiler-rs prints the same)."""
    import json
    name = os.path.basename(path)
    if error is None:
        return json.dumps({"ok": True, "file": name}, ensure_ascii=False)
    def one(e):
        item = {"file": os.path.basename(e.file or path), "line": e.line or 0, "message": e.message,
                "ambiguous": isinstance(e, AmbiguityError)}
        if e.range is not None:
            item["range"] = e.range
        return item
    out = {"ok": False, **one(error)}
    if error.more:
        out["errors"] = [one(e) for e in [error] + error.more]
    return json.dumps(out, ensure_ascii=False)


def main(argv):
    if argv[:1] == ["migrate-edition"]:
        from plainc.edition_migration import main as migration
        return migration(argv[1:])
    if argv[:1] == ["_edition-migration"] and len(argv) >= 2:
        from plainc.edition_migration import main as migration
        return migration(argv[2:], [argv[1]])
    if argv[:1] == ["audit"]:
        from plainc.audit import cli
        return cli(argv[1:])
    if argv[:1] == ["docs"]:
        from plainc.package_docs import main as docs
        return docs(argv[1:])
    if argv[:1] == ["queue"]:
        from plainc.durable_queue_preview import main as queue
        return queue(argv[1:])
    if argv == ["dap"]:
        import subprocess
        return subprocess.run([sys.executable, os.path.abspath(__file__), "_dap-worker"]).returncode
    if argv == ["_dap-worker"]:
        from plainc.dap import worker
        return worker()
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    lx = None
    if argv[:1] == ["--edition"]:
        if len(argv) < 2 or argv[1] not in ("2026", "2027"):
            print("Expected --edition 2026 or --edition 2027.", file=sys.stderr)
            return 2
        if len(argv) < 3 or argv[2] not in ("check", "run", "build", "ir", "core", "explain"):
            print("Use --edition before check, run, build, ir, core or explain.", file=sys.stderr)
            return 2
        if argv[1] == "2027":
            from plainc.syntax import HERE, Lexicon
            lx = Lexicon(os.path.join(HERE, "editions", "2027.json"))
        argv = argv[2:]
    if "--edition" in (argv[:2] if argv[:1] in (["run"], ["debug"], ["profile"]) else argv):
        print("Write --edition before the command.", file=sys.stderr)
        return 2
    physical_profile = argv[:2] == ["profile", "--physical"]
    if physical_profile:
        if len(argv) < 3:
            print("Write: profile --physical FILE [ARG ...].", file=sys.stderr)
            return 2
        argv = [argv[0], *argv[2:]]
    profile = None
    options = argv[:2] if argv[:1] in (["run"], ["debug"], ["profile"]) else argv
    selectors = [i for i, a in enumerate(options) if a == "--profile" or a.startswith("--profile=")]
    if selectors:
        i = selectors[0]
        if (argv[0] != "build" or len(selectors) != 1 or i < 2 or argv[i] != "--profile"
                or argv[i - 1] == "-o" or i + 1 >= len(argv) or argv[i + 1] not in ("debug", "release")):
            print("Write: build FILE --profile debug or build FILE --profile release.", file=sys.stderr)
            return 2
        if "--target" in argv or sys.platform == "win32":
            print("Profiles need a native build on a non-Windows host.", file=sys.stderr)
            return 2
        profile = argv[i + 1]
    strict = argv[:1] == ["check"] and "--strict" in argv
    if strict:
        argv = [a for a in argv if a != "--strict"]
    if argv[:1] == ["mcp"]:
        from plainc import mcp
        mcp.serve()
        return 0
    if argv[:1] == ["lsp"]:
        from plainc import lsp
        lsp.serve()
        return 0
    if argv == ["test"]:
        argv.append(".")
    if argv[:1] == ["get"] and "--locked" in argv[1:]:
        from pathlib import Path
        from plainc import locked_restore
        from plainc.syntax import Lexicon
        operands = [a for a in argv[1:] if a != "--locked"]
        if as_json or argv.count("--locked") != 1 or len(operands) != 1 or operands[0].startswith("-"):
            print(locked_restore.USAGE, file=sys.stderr)
            return 2
        try:
            n = locked_restore.restore(Path(operands[0]), locked_restore.download, Lexicon())
        except EngError as error:
            print(error.report(os.path.basename(operands[0])), file=sys.stderr)
            return 1
        except (OSError, ValueError) as error:
            print(str(error), file=sys.stderr)
            return 1
        print(f"restored {n} package{'' if n == 1 else 's'}; kept plain.lock")
        return 0
    if len(argv) < 2:
        print(__doc__.strip())
        return 2
    cmd, path = ALIASES.get(argv[0], argv[0]), argv[1]
    oidc = os.environ.get("PLAIN_EXPERIMENTAL_OIDC", "0")
    if oidc not in ("0", "1"):
        print("PLAIN_EXPERIMENTAL_OIDC must be 0 or 1.", file=sys.stderr)
        return 2
    if oidc == "1" and (cmd not in ("ir", "build") or
                        any(flag in argv[2:] for flag in ("--incremental", "--target"))):
        print("The OIDC preview uses native ir or build without --incremental or --target.", file=sys.stderr)
        return 2
    incremental = cmd in ("check", "build") and "--incremental" in argv[2:]
    all_type_errors = cmd == "check" and "--all-type-errors" in argv[2:]
    if all_type_errors and (incremental or argv.count("--all-type-errors") != 1):
        print("Use --all-type-errors once, after FILE, without --incremental.", file=sys.stderr)
        return 2
    cache_root = None
    if incremental:
        i = argv.index("--incremental")
        if argv.count("--incremental") != 1 or argv[i - 1] in ("-o", "--target"):
            print("Use --incremental once, after FILE.", file=sys.stderr)
            return 2
        argv.pop(i)
        if os.environ.get("PLAIN_EXPERIMENTAL_HTTP") == "1":
            print("--incremental cannot be combined with the HTTP preview.", file=sys.stderr)
            return 2
        if os.environ.get("PLAIN_EXPERIMENTAL_PARALLEL_DEBUG", "0") not in ("", "0"):
            print("--incremental cannot be combined with the parallel-debug preview.", file=sys.stderr)
            return 2
        if "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS" in os.environ:
            print("--incremental cannot be combined with the task-deadline preview.", file=sys.stderr)
            return 2
        if any(os.environ.get(k, "0") not in ("", "0") for k in (
                "PLAIN_EXPERIMENTAL_SCALAR_STEPS", "PLAIN_EXPERIMENTAL_NESTED_CANCEL",
                "PLAIN_EXPERIMENTAL_CHANNELS")):
            print("--incremental cannot be combined with scalar, nested-cancel or channel preview modes.", file=sys.stderr)
            return 2
        if (lx is None and not strict and profile is None and "--target" not in argv
                and not any(os.environ.get(k) for k in ("PLAIN_EXPERIMENTAL_SCALAR_STEPS",
                    "PLAIN_EXPERIMENTAL_NESTED_CANCEL", "PLAIN_EXPERIMENTAL_TIMER", "PLAIN_LIST_PROFILE_LINE"))):
            from plainc.object_cache import private_root
            try:
                cache_root = private_root()
            except (OSError, RuntimeError):
                pass

    def compile_requested():
        if cache_root is None:
            if incremental:
                print("incremental check: stock fallback", file=sys.stderr)
            return compile_file(path, lx, strict=strict, all_type_errors=all_type_errors)
        from plainc.closed_check import durable_check
        with open(path, encoding="utf-8") as source:
            prog, funcs = parse_program(source.read(), path, _record_sources=True)
        types, checked, reused = durable_check(prog, funcs, cache_root)
        if checked or reused:
            print(f"incremental check: checked {checked}, reused {reused}", file=sys.stderr)
        else:
            print("incremental check: stock fallback", file=sys.stderr)
        program = Program(prog, funcs, types, path)
        program.incremental = bool(checked or reused)
        return program

    if cmd in ("search", "publish"):
        from plainc import packages
        try:
            if cmd == "search":
                lines = packages.search(path, packages.download)
                print("\n".join(lines) if lines else f'No packages match "{path}".')
            elif "--upload-local" in argv[2:]:
                from plainc.publish_local import publish
                print(publish(path, argv[2:], compile_source))
            else:
                opt = lambda k: argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else ""
                print(packages.publish(path, opt("--name"), opt("--version"), opt("--url")))
        except EngError as e:
            print(e.report(os.path.basename(path)), file=sys.stderr)
            return 1
        except FileNotFoundError:
            print(f"I can't find the file {path}.", file=sys.stderr)
            return 1
        return 0
    if cmd == "get":
        from plainc import packages
        from plainc.syntax import Lexicon
        try:
            n = packages.get(path, packages.download, Lexicon())
        except EngError as e:
            print(e.report(os.path.basename(path)), file=sys.stderr)
            return 1
        except FileNotFoundError:
            print(f"I can't find the file {path}.", file=sys.stderr)
            return 1
        print(f"got {n} package{'' if n == 1 else 's'}; wrote plain.lock")
        return 0
    if cmd in ("ir","build") and os.environ.get("PLAIN_EXPERIMENTAL_CHANNELS") == "1" and "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS" in os.environ:
        print(EngError("Task deadline and channel previews cannot be combined.",0,path).report(os.path.basename(path)),file=sys.stderr)
        return 1
    if os.environ.get("PLAIN_EXPERIMENTAL_CHANNELS") == "1" and os.path.isfile(path):
        from plainc.channel_preview import cli, MARKER
        try:
            with open(path, encoding="utf-8") as source:
                if source.readline().rstrip("\r\n") == MARKER:
                    source.seek(0)
                    return cli(source.read(), path, cmd, argv[2:], as_json, profile)
        except EngError as e:
            print(check_report(path, e) if cmd == "check" and as_json else e.report(os.path.basename(path)),
                  file=sys.stdout if cmd == "check" and as_json else sys.stderr)
            return 1
    if cmd == "check" and as_json:
        try:
            compile_requested()
            print(check_report(path))
            return 0
        except EngError as e:
            print(check_report(path, e))
        except FileNotFoundError:
            print(check_report(path, EngError(f"I can't find the file {path}.", 0, path)))
        return 1
    try:
        if cmd in ("migration-preview","migration-rename"):
            import json
            import sqlite3
            from plainc.db_migrations import manifest, print_preview
            from plainc.db_renames import rename
            apply = cmd == "migration-rename"
            names = argv[2:] if apply else argv[3:] if argv[2:3] == ["--rename"] else None
            if as_json or (names is None and len(argv) != 2) or (names is not None and len(names) != 3):
                raise EngError("Use migration-preview FILE [--rename TABLE OLD NEW] or migration-rename FILE TABLE OLD NEW.",0,path)
            try:
                specs = manifest(compile_file(path))
                if names is None:
                    print_preview(specs)
                else:
                    print(json.dumps(rename(specs,*names,apply=apply),ensure_ascii=False,separators=(",",":")))
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise EngError(f"Migration {'rename' if apply else 'preview'}: {exc}.", 0, path) from None
            return 0
        if cmd == "test":
            if "--mixed-fixtures-preview" in argv[2:]:
                if len(argv) != 4 or argv[2] != "--mixed-fixtures-preview":
                    raise EngError("Use --mixed-fixtures-preview alone with its JSON manifest.", 0, path)
                from plainc.mixed_preview import run as run_mixed_preview
                return run_mixed_preview(path, argv[3])
            from plainc.app_tests import run_tests
            if os.path.isdir(path):
                if argv[2:]:
                    option = next((flag for flag in argv[2:]
                                   if flag in ("--update-snapshot", "--property", "--mock", "--app-coverage", "--return-coverage-preview", "--statement-coverage-preview", "--source-coverage-preview")), "--fixtures")
                    raise EngError(f"Project test accepts no file options. Use {option} with one file.", 0, path)
                from plainc.test_discovery import run_project
                return run_project(path, compile_source)
            preview = next((flag for flag in argv[2:]
                            if flag in ("--return-coverage-preview", "--statement-coverage-preview", "--source-coverage-preview")), None)
            if preview is not None:
                if argv[2:] != [preview] or os.environ.get("PLAIN_UNIT_COVERAGE"):
                    raise EngError(f"Use {preview} by itself with one screenless test file "
                                   "and PLAIN_UNIT_COVERAGE unset.", 0, path)
                from plainc.return_coverage_preview import run_preview
                with open(path, encoding="utf-8") as f:
                    return run_preview(f.read(), path, compile_source, statements=preview != "--return-coverage-preview",
                                       branches=preview == "--source-coverage-preview")
            if "--app-coverage" in argv[2:] and argv[2:] != ["--app-coverage"]:
                raise EngError("Use --app-coverage by itself with one app test file.", 0, path)
            if argv[2:] == ["--app-coverage"]:
                import json
                if not sys.platform.startswith("linux") or os.environ.get("PLAIN_UNIT_COVERAGE"):
                    raise EngError("App coverage requires Linux with PLAIN_UNIT_COVERAGE unset.", 0, path)
                cases = []

                def record(name, points):
                    if points is not None:
                        points = [dict(file=file, span=list(span), arm=arm, hit=hit)
                                  for (file, span, arm), hit in sorted(points.items())]
                    cases.append(dict(name=name, points=points))

                with open(path, encoding="utf-8") as f:
                    status = run_tests(f.read(), path, compile_source, app_trace=record)
                complete = all(case["points"] is not None for case in cases)
                print(json.dumps(dict(format="plain-app-branches-preview", complete=complete,
                                      cases=cases)), file=sys.stderr)
                return status or int(not complete)
            if argv[2:3] == ["--property"]:
                from plainc.properties import run_property
                return run_property(path, argv[3:], compile_source)
            if argv[2:3] == ["--mock"]:
                if os.environ.get("PLAIN_UNIT_COVERAGE"):
                    raise EngError("Unset PLAIN_UNIT_COVERAGE before using --mock.", 0, path)
                from plainc.test_mocks import parse
                with open(path, encoding="utf-8") as f:
                    return run_tests(f.read(), path, compile_source, mocks=parse(argv[3:], path))
            from plainc.fixtures import parse as parse_fixtures
            with open(path, encoding="utf-8") as f:
                flags = argv[2:]
                update = None
                if len(flags) >= 2 and flags[-2] == "--update-snapshot":
                    update = flags[-1]
                    flags = flags[:-2]
                return run_tests(f.read(), path, compile_source, parse_fixtures(flags, path), update)
        program = compile_requested()
        if cmd == "run":
            run(program, argv[2:])
        elif cmd == "profile":
            import subprocess
            import tempfile
            with tempfile.TemporaryDirectory(prefix="plain-cpu-") as d:
                exe = os.path.join(d, "program")
                build(program, exe, profile="cpu-physical" if physical_profile else "cpu")
                return subprocess.run([exe, *argv[2:]]).returncode
        elif cmd == "debug":
            preview = os.environ.get("PLAIN_EXPERIMENTAL_PARALLEL_DEBUG", "0")
            if preview not in ("0", "1"):
                raise EngError("PLAIN_EXPERIMENTAL_PARALLEL_DEBUG must be 0 or 1.", 0, path)
            if preview == "1":
                task_flags = ("PLAIN_EXPERIMENTAL_SCALAR_STEPS", "PLAIN_EXPERIMENTAL_TIMER",
                              "PLAIN_EXPERIMENTAL_CHANNELS", "PLAIN_EXPERIMENTAL_NESTED_CANCEL")
                if (any(os.environ.get(flag, "0") != "0" for flag in task_flags)
                        or "PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS" in os.environ
                        or os.environ.get("PLAIN_EXPERIMENTAL_HTTP") == "1"
                        or any(os.environ.get(flag) for flag in ("PLAIN_LIST_PROFILE_LINE", "PLAIN_UNIT_COVERAGE"))):
                    raise EngError("Parallel debugging preview does not combine with other task or instrumentation previews.", 0, path)
                import shutil
                import subprocess
                if not sys.platform.startswith("linux") or not (native := shutil.which("plain")):
                    raise EngError("Parallel debugging needs the matching native Linux plain on PATH.", 0, path)
                return subprocess.run([native, "debug", path, *argv[2:]]).returncode
            from plainc.debug import debug
            return debug(program, argv[2:])
        elif cmd == "core":
            print(dump_program(program.prog))
        elif cmd == "fmt":
            with open(path, encoding="utf-8") as f:
                src = f.read()
            text = format_program(src, program)
            if text == src:
                print(f"{os.path.basename(path)} is already formatted.")
            elif "--check" in argv:
                print(f"{os.path.basename(path)} is not formatted.")
                return 1
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                print(f"formatted {os.path.basename(path)}")
        elif cmd == "check":
            print(f"{os.path.basename(path)}: no problems found.")
        elif cmd == "explain":
            from plainc.explain import explain
            print(explain(program.prog, program.types, program.file))
        elif cmd == "ir":
            print(emit_llvm(program), end="")
        elif cmd == "build":
            target = argv[argv.index("--target") + 1] if "--target" in argv else None
            if target not in (None, "wasm", "windows"):
                print(f"I can build for this computer, wasm or windows, not for {target}.", file=sys.stderr)
                return 2
            default = os.path.splitext(path)[0] + {None: "", "wasm": ".wasm", "windows": ".exe"}[target]
            if profile:
                default += "." + profile
            out = argv[argv.index("-o") + 1] if "-o" in argv else default
            build(program, out, target, profile, cache_cli=True,
                  _partition_cache=getattr(program, "incremental", False))
            print(f"built {out}")
        else:
            print(f"unknown command {cmd}\n\n{__doc__.strip()}")
            return 2
    except EngError as e:
        sys.stdout.flush()
        print(e.report(os.path.basename(path)), file=sys.stderr)
        return 1
    except FileNotFoundError:
        print(f"I can't find the file {path}.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
