import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

from plainc.properties import samples, smaller

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/property_tests/reverse.eng.in"


class PropertyRunner(unittest.TestCase):
    def test_generation_and_shrink_order(self):
        self.assertEqual(list(samples(42, 4)), [[], [1, 2], [69, 83], [-58, 30, -44, 35, 92, -72, -43]])
        self.assertEqual(list(smaller([2, -1])), [[-1], [2], [0, -1], [1, -1], [2, 0]])

    def test_frontends(self):
        compilers = [[sys.executable, str(ROOT / "engc.py")]]
        if os.environ.get("PLAIN_TRANSPORT_BIN"):
            compilers.append([os.environ["PLAIN_TRANSPORT_BIN"]])
        elif (ROOT / "compiler-rs/target/release/plain").is_file():
            compilers.append([str(ROOT / "compiler-rs/target/release/plain")])
        for compiler in compilers:
            with self.subTest(compiler=compiler), tempfile.TemporaryDirectory() as folder:
                def run(path, *opts):
                    return subprocess.run([*compiler, "test", str(path), "--property", *opts], timeout=30,
                                          capture_output=True, text=True,
                                          env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))

                good = run(EXAMPLE, "--seed", "42", "--cases", "4")
                self.assertEqual((good.returncode, good.stdout), (0, "PASS Property: 4 cases (seed 42)\n"), good.stderr)
                empty = run(EXAMPLE, "--replay", "[]")
                self.assertEqual((empty.returncode, empty.stdout), (0, "PASS Property: 1 cases (seed 0)\n"), empty.stderr)
                for replay in ("[-0]", "[ 0, -0, 99, -99 ]"):
                    allowed = run(EXAMPLE, "--replay", replay)
                    self.assertEqual((allowed.returncode, allowed.stdout), (0, empty.stdout), allowed.stderr)
                for replay in ("[-0.0]", "[0e0]", "[+0]", "[00]", '["0"]', "[true]", "[100]", "[-100]"):
                    rejected = run(EXAMPLE, "--replay", replay)
                    self.assertEqual((rejected.returncode, rejected.stdout), (1, ""))
                    self.assertIn("Property options", rejected.stderr)
                broken = Path(folder) / "wrong ' property.eng.in"
                broken.write_text(EXAMPLE.read_text().replace("  reverse the copy.\n", "", 1), encoding="utf-8")
                bad = run(broken, "--seed", "42", "--cases", "4")
                self.assertEqual(bad.returncode, 1, bad.stderr)
                result, replay = bad.stdout.splitlines()
                self.assertEqual(result, "FAIL Property: seed 42, case 2, input [1, 2], counterexample [0, 1]")
                args = shlex.split(replay.removeprefix("Replay (POSIX shell): "))
                self.assertEqual(args[:4], ["plain", "test", str(broken), "--property"])
                again = run(args[2], *args[4:])
                self.assertEqual(again.returncode, 1, again.stderr)
                self.assertIn("case 1, input [0, 1], counterexample [0, 1]", again.stdout)
                self.assertIn("Property options", run(EXAMPLE, "--replay", "[false]").stderr)
                broken.write_text(EXAMPLE.read_text().replace("the restored version of sample", "unknown sample"), encoding="utf-8")
                self.assertEqual(run(broken).stdout, "")
                broken.write_text("""set sample to {{sample}}.
to find the truth of some numbers
  if the number of items in numbers is less than 3, give back true.
  give back false.
that's all.
test "Property": expect the truth of sample to be true.
""", encoding="utf-8")
                generated = run(broken, "--seed", "42", "--cases", "4")
                self.assertEqual(generated.returncode, 1, generated.stderr)
                self.assertIn("case 4, input [-58, 30, -44, 35, 92, -72, -43], counterexample [0, 0, 0]", generated.stdout)

                real = Path(folder) / "other folder"
                real.mkdir()
                template = real / "template.eng.in"
                template.write_text('use "math.eng".\nset sample to {{sample}}.\n'
                                    'test "Property": expect the score of 1 to be 0.\n', encoding="utf-8")
                (Path(folder) / "math.eng").write_text(
                    'use export score.\nto find score of a number, give back the number plus 1.\n',
                    encoding="utf-8")
                link = Path(folder) / "entry.eng.in"
                try:
                    link.symlink_to(template)
                except (OSError, NotImplementedError):
                    continue
                via_link = run(link, "--cases", "2")
                self.assertEqual(via_link.returncode, 1, via_link.stderr)
                args = shlex.split(via_link.stdout.splitlines()[-1].removeprefix("Replay (POSIX shell): "))
                self.assertEqual(args[2], str(link))
                replayed = run(args[2], *args[4:])
                self.assertEqual(replayed.returncode, 1, replayed.stderr)
                self.assertIn("counterexample []", replayed.stdout)

    def test_snapshot_update_is_not_a_property_option(self):
        compilers = [[sys.executable, str(ROOT / "engc.py")]]
        native = os.environ.get("PLAIN_TRANSPORT_BIN", str(ROOT / "compiler-rs/target/release/plain"))
        if Path(native).is_file():
            compilers.append([native])
        for compiler in compilers:
            with self.subTest(compiler=compiler), tempfile.TemporaryDirectory() as folder:
                template = Path(folder) / "property.eng.in"
                template.write_text(EXAMPLE.read_text(), encoding="utf-8")
                baseline = Path(folder) / "home.snapshot.txt"
                baseline.write_bytes(b"unchanged\n")
                before = {p.name: p.read_bytes() for p in Path(folder).iterdir()}
                for args in (["--property", "--update-snapshot", "home"],
                             ["--update-snapshot", "home", "--property"]):
                    result = subprocess.run([*compiler, "test", str(template), *args],
                                            capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual({p.name: p.read_bytes() for p in Path(folder).iterdir()}, before)
                result = subprocess.run([*compiler, "test", folder, "--property"],
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Use --property with one file.", result.stderr)
