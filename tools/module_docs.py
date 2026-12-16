"""Offline documentation preview for a standalone explicit local module."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from plainc.errors import EngError
from plainc.parser import Lexicon, parse_program, split_sentences, use_target
from plainc.types import check, words


def annotations(lines, line):
    notes, examples = [], []
    for raw in reversed(lines[:line - 1]):
        match = re.fullmatch(r"(?:#|Note:)\s*(.*)", raw.strip(), re.I)
        if not match:
            break
        value = match[1]
        if value.startswith("Example:"):
            examples.append(value[8:].strip())
        else:
            notes.append(value)
    return notes[::-1], examples[::-1]


def standalone(source, filename):
    lexicon = Lexicon()
    for sentence in split_sentences(source, filename):
        if use_target(sentence, lexicon) is not None:
            raise ValueError("Imports are not supported in documentation inputs.")


def generate(path, version):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected a numeric X.Y.Z version.")
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.eng", path.name):
        raise ValueError("Use a simple module filename.")
    data = path.read_bytes()
    source = data.decode("utf-8")
    standalone(source, str(path))
    program, funcs = parse_program(source, str(path))
    declarations = funcs.modules.declarations.get(str(path))
    if not declarations or funcs.modules.edges:
        raise ValueError("Expected a standalone module with explicit visibility.")
    types = check(program, funcs)
    entries = []
    with TemporaryDirectory() as folder:
        target = Path(folder) / path.name
        target.write_bytes(data)
        caller = str(Path(folder) / "docs.example.eng")
        for name, (public, _) in sorted(declarations.items()):
            if not public:
                continue
            sig = funcs.modules.bindings[str(path)][name]
            if sig.name not in types.ret:
                raise ValueError(f"No concrete signature for {name}.")
            notes, samples = annotations(source.splitlines(), sig.line)
            examples = []
            for sample in samples:
                if not sample:
                    raise ValueError(f"Empty example for {name}.")
                standalone(sample, caller)
                code = f'use "{path.name}" only {name}.\n{sample}\n'
                check(*parse_program(code, caller))
                examples.append(code)
            phrase = " ".join("<" + p[1] + ">" if p[0] == "param" else str(p[2])
                              for p in sig.pattern)
            entries.append(dict(name=name, call=phrase, comments=notes, examples=examples,
                                parameters=dict(zip(sig.params, map(words, types.params[sig.name]))),
                                result=words(types.ret[sig.name])))
    return dict(module=path.name, version=version, sha256=hashlib.sha256(data).hexdigest(),
                functions=entries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    try:
        print(json.dumps(generate(args.module, args.version), indent=2, ensure_ascii=False))
    except (EngError, OSError, ValueError) as error:
        parser.error(str(error))
