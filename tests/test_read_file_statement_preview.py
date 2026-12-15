"""Direct READ FILE points, actual case-local I/O, and bounded failure behavior."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Assign, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find stored of a number
  say "α" to file "out.txt". read the file "out.txt" into content.
  if the number is 2
    try the following
      read the file "missing.txt" into unused.
    if something goes wrong
      set content to "caught".
    that's all.
  that's all.
  give back content.
that's all.
'''
MAIN = 'use "local.eng".\ntest "Read": expect stored of 1 to be "α\\n".\n'
SECOND = 'test "Caught": expect stored of 2 to be "caught".\n'
NATIVE = Path(os.getenv("PLAIN_READ_FILE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class ReadFilePreview(unittest.TestCase):
    def test_authored_scope_and_clone(self):
        source = MODULE + '''say stored of 1.
set indirect to the file "out.txt".
read "plain" into input.
fetch "http://127.0.0.1:9/" into page.
read the file "generated.txt" into tail.
'''
        def spans(prog):
            return {node.authored_read_file for node in walk_stmts(prog)
                    if isinstance(node, Assign) and hasattr(node, "authored_read_file")}
        ordinary = engc.compile_source(source, "local.eng")
        self.assertEqual(spans(ordinary.prog), set())
        traced = engc.compile_source(source, "local.eng", authored_through=MODULE.count("\n") + 4)
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))
        expected = {((2, 30), (2, 66)), ((5, 7), (5, 46))}
        self.assertEqual(spans(traced.prog), expected)
        self.assertEqual(spans(clone_body(traced.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(*flags, code=0):
                result = subprocess.run([*compiler, "test", "main.eng", *flags],
                                        cwd=root, env=env, capture_output=True, text=True, timeout=25)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                self.assertFalse((root / "out.txt").exists())
                return result

            def point(span, tag, hit):
                branch = tag in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": tag}, hit=hit)

            for extra, caught in (("", False), (SECOND, True)):
                (root / "main.eng").write_text(MAIN + extra, encoding="utf-8")
                self.assertIn("PASS Read", run().stdout)
                first = [point([2, 3, 2, 28], "write_file", True),
                         point([2, 30, 2, 66], "read_file", True)]
                branches = [point([3, 3, 3, 21], "else", True), point([3, 3, 3, 21], "then", caught)]
                tail = [point([4, 5, 4, 22], "try", caught), point([5, 7, 5, 46], "read_file", caught), point([7, 7, 7, 30], "assign", caught)]
                returns = [point([10, 3, 10, 20], "return", True)]
                for mode, rows in [("statement", first + tail + returns),
                                   ("source", first + branches + tail + returns), ("return", returns)]:
                    report = json.loads(run(f"--{mode}-coverage-preview").stderr)
                    self.assertEqual(report, dict(version=2, format=f"plain-{mode}-coverage-preview",
                                                  complete=True, points=rows))

            (root / "main.eng").write_text(
                'read the file "absent.txt" into unused.\ntest "Unreached": expect 1 to be 1.\n', encoding="utf-8")
            for mode in ("statement", "source"):
                report = json.loads(run(f"--{mode}-coverage-preview", code=1).stderr)
                self.assertEqual(report, dict(version=2, format=f"plain-{mode}-coverage-preview",
                                              complete=False, points=[]))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_READ_FILE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
