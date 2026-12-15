"""Release reachability: compare pre-optimization LLVM IR with the linked image."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

if __package__:
    from .test_build_profiles import TOOLS
else:
    from test_build_profiles import TOOLS

MARKER = "PLAIN_DEAD_0304_BA71D3"
DEAD = f'to report leftovers, say "{MARKER}".\n'
LIB = """use export score.
use private bonus.
to find bonus of a number, give back the number plus 1.
to find score of a number, give back bonus of the number.
"""
CLI = 'use "math.eng" only score as points.\n' + DEAD + """set calculate to a function that turns x into points of x.
say calculate applied to 41.
write "saved" to the file "result.txt".
"""
APP = DEAD + """on the "Home" screen
  show a button "Add".
  for every note in their notes, say note.
that's all.
when someone taps "Add", add "tap-kept-0304" to their notes.
"""
native = unittest.skipUnless(os.name != "nt" and shutil.which("clang"), "requires native clang")


class ReleaseDCE(unittest.TestCase):
    def compile_case(self, tool, folder, source, link=False):
        root = Path(folder)
        (root / "math.eng").write_text(LIB, encoding="utf-8")
        (root / "case.eng").write_text(source, encoding="utf-8")

        def run(*args):
            proc = subprocess.run([*tool, *args], cwd=folder, capture_output=True,
                                  env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"), timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout

        self.assertIn(MARKER.encode(), run("ir", "case.eng"))
        if link:
            run("build", "case.eng", "--profile", "release")
            exe = root / "case.release"
            self.assertNotIn(MARKER.encode(), exe.read_bytes())
            return str(exe)

    def test_marker_present_before_optimization(self):
        for tool in TOOLS:
            for source in (CLI, APP):
                with self.subTest(tool=tool, app=source == APP), tempfile.TemporaryDirectory() as folder:
                    self.compile_case(tool, folder, source)

    @native
    def test_release_keeps_import_closure_and_file_write(self):
        for tool in TOOLS:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as folder:
                exe = self.compile_case(tool, folder, CLI, link=True)
                self.assertEqual(subprocess.check_output([exe], cwd=folder, timeout=10), b"42\n")
                self.assertEqual((Path(folder) / "result.txt").read_bytes(), b"saved\n")

    @native
    def test_release_keeps_ui_only_tap(self):
        if __package__:
            from .test_engc import browse
        else:
            from test_engc import browse
        steps = [("GET", "/home", {}), ("POST", "/tap/add", {"_back": "/home"}), ("GET", "/home", {})]
        for tool in TOOLS:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as folder:
                exe = self.compile_case(tool, folder, APP, link=True)
                before, _, after = browse([exe], steps, folder)
                self.assertIn('formaction="/tap/add"', before[2])
                self.assertNotIn("tap-kept-0304", before[2])
                self.assertIn("tap-kept-0304", after[2])

    @native
    def test_imported_dead(self):
        for tool in TOOLS:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "math.eng").write_text('use export leftover.\n' + LIB + f'to find leftover of a number, give back "{MARKER}".\n', encoding="utf-8")
                (root / "case.eng").write_text('use "math.eng".\nto report leftovers, say leftover of 1.\nsay score of 41.\n', encoding="utf-8")

                def run(*args):
                    return subprocess.check_output([*tool, *args], cwd=folder, timeout=120,
                                                   env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))

                self.assertIn(MARKER.encode(), run("ir", "case.eng"))
                for profile in ("debug", "release"):
                    run("build", "case.eng", "--profile", profile)
                for profile in ("debug", "release"):
                    exe = root / ("case." + profile)
                    self.assertEqual(subprocess.check_output([exe], cwd=folder, timeout=10), b"42\n")
                    self.assertEqual(MARKER.encode() in exe.read_bytes(), profile == "debug")
