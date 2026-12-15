"""Direct file delete entry is distinct from collection REMOVE."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import DeleteFile, clone_body, walk_stmts
from test_return_coverage_preview import ENGC, ROOT

MODULE = '''to find score of a number
  say "gone" to file "worker-a.txt".
  say "kept" to file "worker-b.txt".
  say "α". delete file "worker-a.txt". remove the file "worker-b.txt" if the number is 2.
  set items to 1 and 2.
  remove item 1 from items.
  if file "worker-a.txt" exists, give back 99.
  if file "worker-b.txt" exists, give back item 1 of items.
  give back 3.
that's all.
'''
MAIN = 'use "local.eng".\ntest "One delete": expect score of 1 to be 2.\n'
SECOND = 'test "Two deletes": expect score of 2 to be 3.\n'
SPANS = ([4, 12, 4, 38], [4, 40, 4, 70])
NATIVE = Path(os.getenv("PLAIN_DELETE_FILE_PREVIEW_BINARY") or
              os.getenv("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()


class DeleteFilePreview(unittest.TestCase):
    maxDiff = None

    def test_origins_clone_without_generated_or_collection_deletes(self):
        authored = MODULE + 'say score of 1.\n'
        source = authored + 'delete file "generated.txt".\n'
        ordinary = engc.compile_source(source, "local.eng")
        traced = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(ordinary), engc.emit_llvm(traced))

        def spans(prog):
            nodes = list(walk_stmts(prog))
            marked = [s for s in nodes if hasattr(s, "authored_delete_file")]
            self.assertEqual(sum(isinstance(s, DeleteFile) for s in nodes), 3)
            self.assertTrue(all(isinstance(s, DeleteFile) and not hasattr(s, "authored_remove") for s in marked))
            return {(*s.authored_delete_file[0], *s.authored_delete_file[1]) for s in marked}

        self.assertEqual(spans(ordinary.prog), set())
        self.assertEqual(spans(traced.prog), set(map(tuple, SPANS)))
        self.assertEqual(spans(clone_body(traced.prog, "old", "new")), set(map(tuple, SPANS)))

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.eng").write_text(MODULE, encoding="utf-8")
            sentinels = {"worker-a.txt": b"project sentinel a", "worker-b.txt": b"project sentinel b"}
            for name, contents in sentinels.items():
                (root / name).write_bytes(contents)
            env = dict(os.environ, PLAIN_TEST_WORKERS="2", PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(source, *flags):
                (root / "main.eng").write_text(source, encoding="utf-8")
                result = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertEqual({name: (root / name).read_bytes() for name in sentinels}, sentinels)
                return result

            self.assertIn("PASS Two deletes", run(MAIN + SECOND).stdout)
            for mode in ("statement", "source", "return"):
                for extra, guarded in (("", False), (SECOND, True)):
                    result = run(MAIN + extra, f"--{mode}-coverage-preview")
                    report = json.loads(result.stderr)
                    self.assertTrue(report["complete"])
                    expected = [] if mode == "return" else [
                        dict(file="local.eng", span=span, kind="statement", statement=label, hit=hit)
                        for span, label, hit in [(SPANS[0], "delete_file", True), (SPANS[1], "delete_file", guarded),
                                                 ([6, 3, 6, 27], "remove", True)]
                    ]
                    self.assertEqual([p for p in report["points"] if p.get("statement") in ("delete_file", "remove")],
                                     expected)
                    if mode != "return":
                        self.assertEqual("not covered: local.eng:4:40 (delete_file)" in result.stdout, not guarded)

    def test_reference(self):
        self.exercise([sys.executable, str(ENGC)])

    @unittest.skipUnless(NATIVE.is_file(), "build Plain or set PLAIN_DELETE_FILE_PREVIEW_BINARY")
    def test_native(self):
        self.exercise([str(NATIVE)])
