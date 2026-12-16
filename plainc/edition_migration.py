"""Narrow, source-only migration for the 2026 -> 2027 reserved-name change."""

import argparse
import difflib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from .errors import EngError
from .parser import use_target
from .syntax import Lexicon, split_sentences_with_origins, tokenize_with_offsets

NAMES = {"true": "plaintruthflag", "false": "plainfalseflag"}
LIMIT = 256 * 1024


class Manual(ValueError):
    pass


def sources(main):
    """Take a bounded snapshot of local source imports, without following symlinks."""
    root = main.parent
    files, spans, counts, existing = {}, {}, dict.fromkeys(NAMES, 0), set()
    pending = [Path(main.name)]
    lx = Lexicon()
    while pending:
        rel = pending.pop()
        if rel in files:
            continue
        path = root / rel
        if (len(files) >= 64 or any((root / Path(*rel.parts[:i])).is_symlink()
                                   for i in range(1, len(rel.parts) + 1)) or not path.is_file()):
            raise Manual(f"{rel.as_posix()}: only a bounded local source tree without symlinks can be migrated.")
        with path.open("rb") as reader:
            data = reader.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise Manual(f"{rel.as_posix()}: source exceeds the migration size limit.")
        text = data.decode("utf-8")
        files[rel] = (text, path.stat().st_mode & 0o777)
        spans[rel] = []
        starts, offset = [], 0
        for line in text.split("\n"):
            starts.append(offset)
            offset += len(line) + 1
        for sentence, origins in split_sentences_with_origins(text, rel.as_posix()):
            raw = tokenize_with_offsets(sentence.text, sentence.line, sentence.file)
            words = [tok.text.lower() if tok.kind == "WORD" else "" for tok, _ in raw]
            existing.update(words)
            target = use_target(sentence, lx)
            if target is not None:
                item = Path(target)
                if (item.is_absolute() or ".." in item.parts or "\\" in target or ":" in target
                        or not item.parts or item.suffix != ".eng"):
                    raise Manual(f"{rel.as_posix()}:{sentence.line}: package, absolute, or parent-directory import requires review.")
                pending.append(rel.parent / item)
                # Quoted path is not a reference.
                continue
            for i, word in enumerate(words):
                if word not in NAMES:
                    continue
                head = words[:i]
                assignment = head in (["set"], ["set", "the"]) and words[i + 1:i + 2] == ["to"]
                read = head in (["say"], ["say", "the"]) and i + 1 == len(words)
                lo, hi = raw[i][1]
                point = origins[lo]
                end = origins[hi - 1]
                where = f"{rel.as_posix()}:{point[0] if point else sentence.line}"
                if (not (assignment or read) or not point or not end or point[0] != end[0]
                        or end[1] - point[1] + 1 != hi - lo):
                    raise Manual(f'{where}: "{word}" is not an unambiguous supported assignment or read; rename it manually.')
                start = starts[point[0] - 1] + point[1] - 1
                if text[start:start + hi - lo].lower() != word:
                    raise Manual(f"{where}: source position could not be verified.")
                counts[word] += int(assignment)
                spans[rel].append((start, start + hi - lo, word, where))
    converted, renames = {}, {}
    for rel, (text, mode) in files.items():
        for start, end, word, where in sorted(spans[rel], reverse=True):
            replacement = NAMES[word]
            if counts[word] != 1 or replacement in existing:
                raise Manual(f'{where}: "{word}" needs one binding and an unused replacement name; choose the rename manually.')
            authored = text[start:end]
            spelling = replacement.upper() if authored.isupper() else replacement.capitalize() if authored.istitle() else replacement
            text = text[:start] + spelling + text[end:]
            renames[word] = (replacement, where)
        converted[rel] = (text, mode)
    return files, converted, renames


def write_tree(root, files):
    for rel, (text, mode) in files.items():
        out = root / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(text.encode("utf-8"))
        out.chmod(mode)


def compiler_ir(compiler, edition, main, cwd):
    run = subprocess.run(compiler + ["--edition", edition, "ir", main.name],
                         cwd=cwd, capture_output=True, timeout=30)
    if run.returncode:
        detail = run.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise Manual(f"Edition {edition} did not compile: {' '.join(detail[:3])}")
    return run.stdout


def verify(project, converted, renames, compiler, main):
    with tempfile.TemporaryDirectory(prefix="plain-edition-") as staging:
        root = Path(staging)
        write_tree(root, project)
        old = compiler_ir(compiler, "2026", main, root)
        write_tree(root, converted)
        new = compiler_ir(compiler, "2027", main, root)
    for word, (replacement, where) in renames.items():
        pattern = re.compile(rb"(?m)^([ \t]+[^\n]*)")
        symbol = re.compile(rb"(?<![\w.$])%m\." + word.encode() + rb"(?![\w.$])")
        if not any(symbol.search(m[0]) for m in pattern.finditer(old)):
            raise Manual(f'{where}: "{word}" did not resolve to a provable main-program binding.')
        old = pattern.sub(lambda m: symbol.sub(b"%m." + replacement.encode(), m[0]), old)
    if old != new:
        raise Manual("The compiler output changed beyond the supported identifier rename; review the project manually.")


def publish(destination, files):
    # Do not replace an existing folder or file. Reserve the new directory before writing.
    if destination.exists() or destination.is_symlink():
        if (not destination.is_symlink() and destination.is_dir()
                and {p.relative_to(destination) for p in destination.rglob("*") if not p.is_dir() or p.is_symlink()} == set(files)
                and all(not any((destination / Path(*rel.parts[:i])).is_symlink()
                                for i in range(1, len(rel.parts) + 1))
                        and (destination / rel).is_file() and (destination / rel).read_bytes() == text.encode("utf-8")
                        for rel, (text, _) in files.items())):
            return False
        raise Manual("The output location already exists and is not an identical migration; nothing was written.")
    destination.mkdir(mode=0o700)
    try:
        write_tree(destination, files)
    except OSError:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return True


def main(argv, compiler=None):
    cli = argparse.ArgumentParser(prog="plain migrate-edition")
    cli.add_argument("main", type=Path)
    cli.add_argument("--from", dest="old", required=True, choices=["2026"])
    cli.add_argument("--to", dest="new", required=True, choices=["2027"])
    cli.add_argument("--write", type=Path, metavar="NEW_DIRECTORY")
    args = cli.parse_args(argv)
    try:
        main_file = args.main.absolute()
        if main_file.suffix != ".eng":
            raise Manual("Choose a saved .eng entry file.")
        if compiler is None:
            compiler = [sys.executable, str(Path(__file__).resolve().parents[1] / "engc.py")]
        old, new, renames = sources(main_file)
        verify(old, new, renames, compiler, main_file)
        for file in sorted(old):
            before, after = old[file][0], new[file][0]
            if before != after:
                for row in difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                                 f"2026/{file.as_posix()}", f"2027/{file.as_posix()}"):
                    sys.stdout.write(row if row.endswith("\n") else row + "\n\\ No newline at end of file\n")
        if not renames:
            print("No source changes necessary.")
        if args.write:
            if publish(args.write, new):
                print("Wrote the verified 2027 source tree; originals are unchanged.")
            else:
                print("Output already matches; no files written.")
        else:
            print("Preview only; no files written.")
        return 0
    except (Manual, EngError, OSError, UnicodeError, subprocess.TimeoutExpired) as err:
        print(f"Manual review: {getattr(err, 'message', str(err))}", file=sys.stderr)
        return 1
