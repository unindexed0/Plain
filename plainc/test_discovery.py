"""Find local Plain source files for a whole-project test run."""
import os
from pathlib import Path

from .packages import FOLDER

SKIP_DIRS = {FOLDER, "__pycache__", "node_modules", "target"}


def project_sources(root):
    """Return candidate sources once, ordered by their project-relative paths.

    Test recognition and per-file reporting belong to the runner. Do not
    traverse directories or files reached through symlinks.
    """
    root = Path(root)
    sources = []

    def on_error(error):
        raise error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=on_error):
        parent = Path(directory)
        dirs[:] = [
            name for name in dirs
            if not name.startswith(".") and name not in SKIP_DIRS
            and not (parent / name).is_symlink()
        ]
        for name in files:
            path = parent / name
            if name.endswith(".eng") and not path.is_symlink() and path.is_file():
                sources.append(path)
    return sorted(sources, key=lambda path: path.relative_to(root).as_posix())


def run_project(root, compile_source):
    import sys
    from .app_tests import run_tests, test_header
    from .errors import EngError
    from .syntax import split_sentences

    try:
        sources = project_sources(root)
    except OSError as error:
        print(f"I couldn't search {root}: {error}.", file=sys.stderr)
        return 1

    ran = failed = 0
    for file in sources:
        label = file.relative_to(Path(root)).as_posix()
        path = str(file)
        announced = False
        try:
            source = file.read_text(encoding="utf-8")
            if not any(test_header(sentence) for sentence in split_sentences(source, path)):
                continue
            print(f"Testing {label}", flush=True)
            announced = True
            ran += 1
            failed += int(run_tests(source, path, compile_source) != 0)
        except (EngError, OSError, UnicodeError) as error:
            if not announced:
                print(f"Testing {label}", flush=True)
                ran += 1
            print(error.report(label) if isinstance(error, EngError) else str(error), file=sys.stderr)
            failed += 1
    if not ran:
        print("No tests found.")
    else:
        print(f"{ran} test files, {ran - failed} passed, {failed} failed.")
    return int(failed != 0)
