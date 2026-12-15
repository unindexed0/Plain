"""Only explicit file APPEND, not list or numeric ADD, has a file point."""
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
  set fspath to "out.txt".
  say "base" to file fspath.
  say "α". add "α" to file "out.txt". add "β" to file fspath if the number is 2.
  read the file fspath into content.
  give back content.
that's all.
'''
MAIN = 'use "local.eng".\ntest "Literal": expect stored of 1 to be "base\\nα\\n".\n'
SECOND = 'test "Dynamic": expect stored of 2 to be "base\\nα\\nβ\\n".\n'
SPANS = ([4, 12, 4, 37], [4, 39, 4, 61])
NATIVE = Path(os.getenv("PLAIN_APPEND_FILE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class AppendFilePreview(unittest.TestCase):
    maxDiff = None
    def test_authored_scope_and_clone(self):
        authored = MODULE + '''set xs to 1 and 2.
set total to 3.
add 4 to xs.
add 1 to total.
say stored of 1.
'''
        source = authored + 'add "generated" to file "tail.txt".\n'
        ordinary = engc.compile_source(source, "local.eng")
        traced = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))

        def spans(prog):
            nodes = list(walk_stmts(prog))
            marked = [s for s in nodes if hasattr(s, "authored_append_file")]
            self.assertEqual(sum(isinstance(s, WriteFile) and s.append for s in nodes), 3)
            self.assertTrue(all(isinstance(s, WriteFile) and s.append for s in marked))
            return {(*s.authored_append_file[0], *s.authored_append_file[1]) for s in marked}

        self.assertEqual(spans(ordinary.prog), set())
        expected = set(map(tuple, SPANS))
        self.assertEqual(spans(traced.prog), expected)
        self.assertEqual(spans(clone_body(traced.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, *flags):
                (root / "main.eng").write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertFalse((root / "out.txt").exists())
                return result

            ordinary = run(MAIN + SECOND)
            self.assertIn("PASS Literal", ordinary.stdout)
            self.assertIn("PASS Dynamic", ordinary.stdout)

            def point(span, label, hit=True):
                branch = label in ("else", "then")
                return dict(file="local.eng", span=span, kind="branch" if branch else "statement",
                            **{"arm" if branch else "statement": label}, hit=hit)

            for source, dynamic in ((MAIN, False), (MAIN + SECOND, True)):
                leading = [point([2, 3, 2, 26], "assign"), point([3, 3, 3, 28], "write_file"),
                           point([4, 3, 4, 10], "print"), point(SPANS[0], "append_file"),
                           point(SPANS[1], "append_file", dynamic)]
                branch = [point([4, 62, 4, 80], "else"), point([4, 62, 4, 80], "then", dynamic)]
                trailing = [point([5, 3, 5, 36], "read_file"), point([6, 3, 6, 20], "return")]
                for mode, points in (("statement", leading + trailing),
                                     ("source", leading + branch + trailing),
                                     ("return", trailing[-1:])):
                    result = run(source, f"--{mode}-coverage-preview")
                    self.assertEqual(json.loads(result.stderr), dict(
                        version=2, format=f"plain-{mode}-coverage-preview", complete=True, points=points))

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_APPEND_FILE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
