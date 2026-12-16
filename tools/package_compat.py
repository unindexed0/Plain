"""Compare two standalone Plain modules and known local callers; no registry access."""
import argparse
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

# Support both python tools/package_compat.py and python -m tools.package_compat.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engc import compile_file
from plainc.core import Call, FuncDef, dump_program, stmt_exprs, walk_expr, walk_stmts
from plainc.errors import EngError
from plainc.modules import directive
from plainc.parser import Lexicon, canonical, split_sentences, use_target
from plainc.types import words


class InputError(ValueError):
    pass


KEYWORD_NAMES = {}
for phrase, token in Lexicon().phrases.items():
    KEYWORD_NAMES.setdefault(token, " ".join(phrase))


def imports(source, name):
    lexicon = Lexicon()
    targets = []
    for sentence in split_sentences(source, name):
        initial = sentence.text.split(None, 1)
        if not initial or initial[0].lower() != "use":
            continue
        form = directive(canonical(sentence.text, sentence.line, sentence.file, lexicon))
        if form and form[0] == "template":
            raise InputError("Locked-package command templates are not supported in this local check.")
        target = use_target(sentence, lexicon)
        if target is not None:
            targets.append(target)
    return targets


def signature(sig):
    sig = sig.origin or sig
    # Ignore the spelling of formal parameters and compiler-local symbol IDs,
    # but keep each literal, slot position, and written receiver kind.
    words_ = []
    for element in sig.pattern:
        if element[0] == "lit":
            # The parser matches keyword tokens by kind, not synonym spelling.
            kind, value = element[1:]
            words_.append(str(value) if kind in ("WORD", "NUM") else KEYWORD_NAMES.get(kind, f"[{kind}]"))
        else:
            key = element[1]
            words_.append(f"<{sig.param_kinds[key].name}>" if key in sig.param_kinds else "<value>")
    kind = "function" if sig.returns else "command"
    return f"{kind}: {' '.join(map(str, words_))}"


def public_api(program):
    if any(sig.dispatch or sig.member_of or sig.adjective or sig.part for sig in program.funcs.sigs):
        raise InputError("Use ordinary local commands and functions, not families, adjectives or app parts.")
    module = program.file
    funcs = program.funcs
    declared = funcs.modules.declarations.get(module)
    if declared is not None:
        bound = funcs.modules.bindings[module]
        return [signature(bound[name]) for name, (public, _) in declared.items() if public]
    return [signature(sig) for sig in funcs.callable() if sig.file == module]


@dataclass(frozen=True)
class Result:
    status: int
    stdout: str
    stderr: str


class Paired:
    def __init__(self, rust):
        self.commands = ([sys.executable, str(ROOT / "engc.py")], [str(rust.resolve())])
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("PLAIN_")}
        self.env.update(LC_ALL="C", TZ="UTC")

    def call(self, command, file):
        results = []
        for cli in self.commands:
            p = subprocess.run([*cli, "--edition", "2026", command, file.name],
                               cwd=file.parent, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                               encoding="utf-8", errors="replace", timeout=20)
            results.append(Result(p.returncode, p.stdout, p.stderr))
        if results[0] != results[1]:
            evidence = json.dumps(dict(python=asdict(results[0]), rust=asdict(results[1])),
                                  ensure_ascii=False, indent=2)
            raise InputError(f"Compiler parity failed for {file.name} ({command}).\n{evidence}")
        return results[0]


def describe_client(program, file, explanation):
    # Ignore imported definitions, including differing implementation text.
    body = [s for s in program.prog if getattr(s, "file", "") == str(file)
            or isinstance(s, FuncDef) and s.sig.file == str(file)]
    statements = list(walk_stmts(body))
    all_calls = [e for s in statements for top in stmt_exprs(s)
                 for e in walk_expr(top) if isinstance(e, Call)]
    calls = []
    renamed = {s.sig: (s.sig.name, signature(s.sig)) for s in statements if isinstance(s, FuncDef)}
    for call in all_calls:
        target = call.func
        resolved = signature(target)
        param_types = program.types.params.get(target.name, ())
        returns = program.types.ret.get(target.name)
        calls.append(dict(target=resolved, arguments=[words(t) for t in param_types],
                          result=words(returns) if returns is not None else None))
        renamed.setdefault(target, (target.name, resolved))
    # Compare caller Core with stable public call identities in place of
    # compiler-generated instantiation numbers. The compiler objects are local.
    for sig, (_, resolved) in renamed.items():
        sig.name = resolved
    try:
        canonical_core = dump_program(body)
    finally:
        for sig, (original, _) in renamed.items():
            sig.name = original
    lines = explanation.splitlines()
    marker = file.name + ":"
    start = lines.index(marker) + 1 if marker in lines else len(lines)
    stop = next((i for i in range(start, len(lines))
                 if lines[i] and not lines[i][0].isspace()), len(lines))
    return dict(core=canonical_core, calls=calls, reading="\n".join(lines[start:stop]))


def inspect_client(pair, path, observe):
    checked = pair.call("check", path)
    if checked.status:
        return dict(check=asdict(checked))
    actual_core = pair.call("core", path)
    explanation = pair.call("explain", path)
    if actual_core.status or explanation.status:
        raise InputError(f"The compiler could not describe {path.name} after checking it.")
    p = compile_file(str(path))
    if actual_core.stdout != dump_program(p.prog) + "\n":
        raise InputError(f"Could not reproduce compiler-resolved Core for {path.name}.")
    result = describe_client(p, path, explanation.stdout)
    if not result["core"]:
        raise InputError(f"{path.name}: expected at least one caller sentence.")
    if observe:
        result["run"] = asdict(pair.call("run", path))
    return result


def compare(old, new, clients, rust, observe=False):
    pair = Paired(rust)
    modules = {label: path.read_bytes() for label, path in (("old", old), ("new", new))}
    for label, data in modules.items():
        if imports(data.decode("utf-8"), label):
            raise InputError(f"{label}: compatibility modules must be standalone.")
    fixtures = [p.read_bytes() for p in clients]
    for path, data in zip(clients, fixtures):
        targets = imports(data.decode("utf-8"), path.name)
        if not targets or any(t != "package.eng" for t in targets):
            raise InputError(f'{path.name}: import only the staged "package.eng" module.')
    records = {}
    with TemporaryDirectory() as temp:
        for label, data in modules.items():
            folder = Path(temp) / label
            folder.mkdir()
            module = folder / "package.eng"
            module.write_bytes(data)
            checked = pair.call("check", module)
            if checked.status:
                raise InputError(f"{label} module does not check: {checked.stderr}")
            api = public_api(compile_file(str(module)))
            if len(api) != len(set(api)):
                raise InputError(f"{label}: cannot identify a unique public call signature.")
            probes = []
            for n, fixture in enumerate(fixtures, 1):
                case = folder / f"case-{n}"
                case.mkdir()
                (case / "package.eng").write_bytes(data)
                path = case / f"client-{n}.eng"
                path.write_bytes(fixture)
                probes.append(inspect_client(pair, path, observe))
            records[label] = (set(api), probes)
    before, old_probes = records["old"]
    after, new_probes = records["new"]
    witnesses = []
    for path, fixture, prior, current in zip(clients, fixtures, old_probes, new_probes):
        if "check" in prior:
            raise InputError(f"Baseline client {path.name} does not check: {prior['check']['stderr']}")
        if observe and prior["run"]["status"]:
            raise InputError(f"Baseline client {path.name} does not run: {prior['run']['stderr']}")
        if "check" in current:
            outcome = "no_longer_checks"
        elif any(prior[key] != current[key] for key in ("core", "calls")):
            outcome = "changed_reading_or_types"
        elif observe and prior["run"] != current["run"]:
            outcome = "changed_observation"
        else:
            outcome = "unchanged"
        witnesses.append(dict(client=path.name, source_sha256=sha256(fixture).hexdigest(),
                              outcome=outcome, before=prior, after=current))
    removed = sorted(before - after)
    return dict(compatible=not removed and all(w["outcome"] == "unchanged" for w in witnesses),
                mode="trusted run observations" if observe else "compile-only observations",
                module_sha256={name: sha256(data).hexdigest() for name, data in modules.items()},
                public=dict(old=sorted(before), new=sorted(after)), removed=removed,
                added=sorted(after - before), clients=witnesses)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("old", type=Path)
    cli.add_argument("new", type=Path)
    cli.add_argument("client", nargs="+", type=Path)
    cli.add_argument("--rust", type=Path, required=True)
    cli.add_argument("--observe", action="store_true",
                     help="Also run these trusted inputs; this is not a sandbox.")
    args = cli.parse_args()
    try:
        result = compare(args.old, args.new, args.client, args.rust, args.observe)
    except (EngError, OSError, UnicodeError, InputError, subprocess.TimeoutExpired) as error:
        cli.exit(2, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["compatible"] else 1


if __name__ == "__main__":
    sys.exit(main())
