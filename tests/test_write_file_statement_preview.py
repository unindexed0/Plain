"""Direct file overwrite coverage with real worker I/O in isolated working directories."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import WriteFile, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find stored of a number
  say "α" to file "out.txt". say "β" to file "out.txt" if the number is 2.
  add "!" to file "out.txt".
  read the file "out.txt" into content.
  give back content.
that's all.
'''
MAIN = 'use "local.eng".\ntest "First": expect stored of 1 to be "α\\n!\\n".\n'
SECOND = 'test "Second": expect stored of 2 to be "β\\n!\\n".\n'
NATIVE = Path(os.getenv("PLAIN_WRITE_FILE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class WriteFilePreview(unittest.TestCase):
    def test_authored_scope_and_clone(self):
        source = MODULE + 'say stored of 1.\nsay "generated" to file "generated.txt".\n'
        def spans(prog):
            return {node.authored_write_file for node in walk_stmts(prog)
                    if isinstance(node, WriteFile) and hasattr(node, "authored_write_file")}
        self.assertEqual(spans(engc.compile_source(source, "local.eng").prog), set())
        prog = engc.compile_source(source, "local.eng", authored_through=MODULE.count("\n")).prog
        writes = [node for node in walk_stmts(prog) if isinstance(node, WriteFile)]
        self.assertEqual(len(writes), 4)
        self.assertTrue(all(not hasattr(node, "authored_write_file") for node in writes if node.append))
        expected = {((2, 3), (2, 28)), ((2, 30), (2, 55))}
        self.assertEqual(spans(prog), expected)
        self.assertEqual(spans(clone_body(prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(*flags):
                result = subprocess.run([*compiler, "test", "main.eng", *flags],
                                        cwd=root, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertFalse((root / "out.txt").exists())
                return result

            def point(span, tag, hit):
                arm = tag in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if arm else "statement",
                            **{"arm" if arm else "statement": tag}, hit=hit)

            for extra, covered in (("", False), (SECOND, True)):
                (root / "main.eng").write_text(MAIN + extra, encoding="utf-8")
                self.assertIn("PASS First", run().stdout)
                writes = [point([2, 3, 2, 28], "write_file", True),
                          point([2, 30, 2, 55], "write_file", covered)]
                branches = [point([2, 56, 2, 74], "else", True), point([2, 56, 2, 74], "then", covered)]
                appends = [point([3, 3, 3, 28], "append_file", True)]
                reads = [point([4, 3, 4, 39], "read_file", True)]
                returns = [point([5, 3, 5, 20], "return", True)]
                for mode, rows in [("statement", writes + appends + reads + returns),
                                   ("source", writes + branches + appends + reads + returns), ("return", returns)]:
                    report = json.loads(run(f"--{mode}-coverage-preview").stderr)
                    self.assertEqual(report, dict(version=2, format=f"plain-{mode}-coverage-preview",
                                                  complete=True, points=rows))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_WRITE_FILE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
