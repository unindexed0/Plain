"""Versioned documentation for explicitly exported registry prefix functions."""
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from . import packages
from .errors import EngError
from .parser import Lexicon, parse_program, split_sentences, use_target
from .types import check, words


def notes(source, line):
    comments, examples = [], []
    for row in reversed(source.splitlines()[:line - 1]):
        match = re.fullmatch(r"(?:#|Note:)\s*(.*)", row.strip(), re.I)
        if match is None:
            break
        detail = match[1]
        if detail.startswith("Example:"):
            examples.append(detail[8:].strip())
        else:
            comments.append(detail)
    return comments[::-1], examples[::-1]


def generate(name, version):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Use: plain docs PACKAGE X.Y.Z.")
    with TemporaryDirectory(prefix="plain-package-docs-") as directory:
        path = Path(directory) / "example.eng"
        entry = f'use the package "{name}" version "{version}".\n'
        path.write_text(entry, encoding="utf-8")
        packages.get(str(path), packages.download, Lexicon())
        lock = json.loads((path.parent / "plain.lock").read_text(encoding="utf-8"))
        selected = lock["names"][name]
        if selected["version"] != version:
            raise ValueError(f'The registry did not select exactly "{version}" for "{name}".')
        address = selected["url"]
        module = packages.cached(directory, address)
        data = Path(module).read_bytes()
        source = data.decode("utf-8")
        if lock["packages"][address] != packages.sha256(data):
            raise ValueError("The package bytes differ from plain.lock.")
        program, funcs = parse_program(entry, str(path))
        declarations = funcs.modules.declarations.get(module, {})
        if not declarations:
            raise ValueError("Documentation requires a named package entry with explicit exports.")
        types = check(program, funcs)
        result = []
        for public, (visible, _) in sorted(declarations.items()):
            if not visible:
                continue
            sig = funcs.modules.bindings[module][public]
            comments, samples = notes(source, sig.line)
            checked_examples = []
            for sample in samples:
                if not sample:
                    raise ValueError(f'Empty Example for "{public}".')
                lx = Lexicon()
                if any(use_target(sentence, lx) is not None for sentence in split_sentences(sample, str(path))):
                    raise ValueError(f'Example for "{public}" must not import another file.')
                example = entry + sample + "\n"
                # The same pinned resolver and checker as a normal CLI check. This does not run examples.
                try:
                    check(*parse_program(example, str(path)))
                except EngError as err:
                    raise ValueError(f'Example for "{public}": {err.message}') from err
                checked_examples.append(example)
            generic = "inferred at the call site"
            params = types.params.get(sig.name)
            result.append({
                "name": public,
                "call": " ".join("<" + p[1] + ">" if p[0] == "param" else str(p[2]) for p in sig.pattern),
                "parameters": [{"name": p, "type": words(params[i]) if params is not None else generic}
                               for i, p in enumerate(sig.params)],
                "result": (words(types.ret[sig.name]) if sig.name in types.ret else generic)
                if sig.returns else "no value (command)",
                "comments": comments,
                "examples": checked_examples,
            })
        return {"schema": 1, "package": name, "version": version, "url": address,
                "sha256": packages.sha256(data), "lock": lock, "functions": result}


def main(args):
    import sys
    try:
        if len(args) != 2:
            raise ValueError("Use: plain docs PACKAGE X.Y.Z.")
        print(json.dumps(generate(*args), ensure_ascii=False, indent=2))
    except EngError as err:
        print("Package documentation: " + err.message, file=sys.stderr)
        return 1
    except (OSError, ValueError) as err:
        print(f"Package documentation: {err}", file=sys.stderr)
        return 1
    return 0
