"""Direct block file COPY uses authored entry, including a caught I/O error."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import CopyFile, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find stored of a number
  say "abcdef" to file "source.txt".
  say "α". copy file "source.txt" to new file "partial.txt" in blocks of 2 bytes up to 3 bytes.
  copy file "source.txt" to new file "full.txt" in blocks of 2 bytes if the number is 1.
  if the number is 1
    read the file "full.txt" into fullcopy.
    give back fullcopy.
  that's all.
  try the following
    if the number is 2, copy file "absent.txt" to new file "never.txt" in blocks of 2 bytes.
  if something goes wrong
    give back the error kind.
  that's all.
  read the file "partial.txt" into partcopy.
  give back partcopy.
that's all.
'''
CASES = (
    'test "Partial": expect stored of 0 to be "abc".\n',
    'test "Guarded": expect stored of 1 to be "abcdef\\n".\n',
    'test "Missing": expect stored of 2 to be "file".\n',
)
SPANS = ([3, 12, 3, 95], [4, 3, 4, 69], [10, 25, 10, 92])
NATIVE = Path(os.getenv("PLAIN_COPY_FILE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class CopyFilePreview(unittest.TestCase):
    maxDiff = None

    def test_origin_is_not_generated_and_does_not_change_llvm(self):
        authored = MODULE + 'say stored of 0.\n'
        source = authored + 'copy file "source.txt" to new file "generated.txt" in blocks of 2 bytes.\n'
        ordinary = engc.compile_source(source, "local.eng")
        traced = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))

        def spans(prog):
            nodes = [s for s in walk_stmts(prog) if isinstance(s, CopyFile)]
            self.assertEqual(len(nodes), 4)
            return {(*s.authored_copy_file[0], *s.authored_copy_file[1]) for s in nodes
                    if hasattr(s, "authored_copy_file")}

        self.assertEqual(spans(ordinary.prog), set())
        self.assertEqual(spans(traced.prog), set(map(tuple, SPANS)))
        self.assertEqual(spans(clone_body(traced.prog, "old", "new")), set(map(tuple, SPANS)))

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(count, *flags):
                (root / "main.eng").write_text('use "local.eng".\n' + "".join(CASES[:count]), encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertEqual(sorted(p.name for p in root.iterdir()), ["local.eng", "main.eng"])
                return result

            ordinary = run(3)
            for name in ("Partial", "Guarded", "Missing"):
                self.assertIn("PASS " + name, ordinary.stdout)
            for mode in ("statement", "source", "return"):
                for count in (1, 3):
                    result = run(count, f"--{mode}-coverage-preview")
                    report = json.loads(result.stderr)
                    self.assertTrue(report["complete"])
                    rows = [] if mode == "return" else [
                        dict(file="local.eng", span=span, kind="statement", statement="copy_file", hit=hit)
                        for span, hit in zip(SPANS, (True, count == 3, count == 3))
                    ]
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "copy_file"], rows)
                    if mode != "return":
                        self.assertEqual("not covered: local.eng:10:25 (copy_file)" in result.stdout, count == 1)

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_COPY_FILE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
