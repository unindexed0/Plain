"""Screenless module mocks stay local to one named case and never enter normal builds."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/local_mock"
MOCKS = json.dumps([["available", "rates.eng", "available.eng"],
                    ["unavailable", "rates.eng", "unavailable.eng"]])


class LocalModuleMocks(unittest.TestCase):
    def test_adjacent_repeated_and_production_cases(self):
        compilers = [[sys.executable, str(ROOT / "engc.py")]]
        native = Path(os.getenv("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))
        if native.is_file():
            compilers.append([str(native.resolve())])
        for compiler in compilers:
            with self.subTest(compiler=compiler), tempfile.TemporaryDirectory() as d:
                folder = Path(d)
                consumer = (FIXTURE / "main.eng").read_text()
                original = (FIXTURE / "rates.eng").read_bytes()
                (folder / "rates.eng").write_bytes(original)
                for name in ("available", "unavailable"):
                    (folder / f"{name}.eng").write_bytes((FIXTURE / f"{name}.eng.in").read_bytes())
                checks = [(FIXTURE / f"{name}.test.eng.in").read_text() for name in ("available", "unavailable")]
                plain = 'test "Real": expect the quote of "north" to be 99.\n'
                path = folder / "main.eng"
                path.write_text(consumer + checks[0] + plain + checks[1], encoding="utf-8")

                def run(*args, workers="1", coverage=None):
                    env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS=workers)
                    env.pop("PLAIN_UNIT_COVERAGE", None)
                    if coverage is not None:
                        env["PLAIN_UNIT_COVERAGE"] = str(coverage)
                    return subprocess.run([*compiler, *args], cwd=folder, capture_output=True, text=True, timeout=45,
                                          env=env)

                expected = "PASS available\nPASS Real\nPASS unavailable\n3 tests, 3 passed, 0 failed.\n"
                for workers in ("1", "4", "4"):
                    r = run("test", path.name, "--mock", MOCKS, workers=workers)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, expected, ""))
                    self.assertFalse((folder / "calls.txt").exists())
                    self.assertEqual((folder / "rates.eng").read_bytes(), original)
                report = folder / "coverage.json"
                report.write_bytes(b"do not replace\n")
                r = run("test", path.name, "--mock", MOCKS, coverage=report)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("Unset PLAIN_UNIT_COVERAGE before using --mock.", r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertEqual(report.read_bytes(), b"do not replace\n")
                control = folder / "control.eng"
                control.write_text('test "Real": expect 1 to be 1.\n', encoding="utf-8")
                if sys.platform.startswith("linux"):
                    r = run("test", control.name, coverage=report)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertIn("Coverage:", r.stdout)
                    self.assertEqual(json.loads(report.read_bytes())["version"], 1)
                normal = run("test", path.name)
                self.assertEqual(normal.returncode, 1)
                self.assertIn("PASS Real", normal.stdout)
                self.assertIn("FAIL available", normal.stdout)
                self.assertIn("FAIL unavailable", normal.stdout)
                production = folder / "production.eng"
                production.write_text(consumer + 'say the quote of "north".\n', encoding="utf-8")
                r = run("run", production.name)
                self.assertEqual((r.returncode, r.stdout), (0, "99\n"))
                r = run("build", production.name, "-o", str(folder / "production"))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(subprocess.check_output([folder / "production"], cwd=folder, text=True, timeout=5), "99\n")
                self.assertFalse((folder / "calls.txt").exists())

                for argument, diagnostic in (
                    (json.dumps([["absent", "rates.eng", "available.eng"]]), "must name exactly one"),
                    (json.dumps([["available", "other.eng", "available.eng"]]), "must be a direct local import"),
                    (json.dumps([["available", "rates.eng", "../other.eng"]]), "--mock needs"),
                ):
                    r = run("test", path.name, "--mock", argument)
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn(diagnostic, r.stderr)
                # A replacement is not applied when that filename is reached only
                # through another imported source file.
                (folder / "middle.eng").write_text(consumer, encoding="utf-8")
                wrapped = folder / "wrapped.eng"
                wrapped.write_text('use "middle.eng".\n' + checks[0], encoding="utf-8")
                r = run("test", wrapped.name, "--mock", json.dumps([["available", "rates.eng", "available.eng"]]))
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("must be a direct local import", r.stderr)
                with tempfile.TemporaryDirectory() as other:
                    external = Path(other) / "outside.eng"
                    external.write_text("This is not Plain.\n", encoding="utf-8")
                    link = folder / "linked.eng"
                    try:
                        link.symlink_to(external)
                    except (OSError, NotImplementedError):
                        pass
                    else:
                        r = run("test", path.name, "--mock", json.dumps([["available", "rates.eng", "linked.eng"]]))
                        self.assertNotEqual(r.returncode, 0)
                        self.assertIn("must be a regular sibling file", r.stderr)
                (folder / "available.eng").write_text('use "nested.eng".\n', encoding="utf-8")
                r = run("test", path.name, "--mock", MOCKS)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("cannot import dependencies", r.stderr)


    @unittest.skipIf(os.name == "nt", "this alias uses POSIX symlink/.. lookup semantics")
    def test_symlink_parent_alias_keeps_original_sibling(self):
        compilers = [[sys.executable, str(ROOT / "engc.py")]]
        native = Path(os.getenv("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))
        if native.is_file():
            compilers.append([str(native.resolve())])
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            caller, real = base / "caller", base / "real"
            caller.mkdir()
            real.mkdir()
            (real / "inside").mkdir()
            try:
                (caller / "pivot").symlink_to(real / "inside", target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("directory symlinks unavailable")

            (real / "suite.eng").write_text(
                'use "rates.eng".\n'
                'test "Mocked": expect the quote of 1 to be 7.\n'
                'test "Original": expect the quote of 1 to be 99.\n', encoding="utf-8")
            for module, value in ((real / "rates.eng", 99), (real / "stub.eng", 7), (caller / "rates.eng", 13)):
                module.write_text(f"to find the quote of a number, give back {value}.\n", encoding="utf-8")
            expected = "PASS Mocked\nPASS Original\n2 tests, 2 passed, 0 failed.\n"
            flags = ["--mock", json.dumps([["Mocked", "rates.eng", "stub.eng"]])]
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)
            before = {p: p.read_bytes() for p in base.rglob("*.eng")}
            for compiler in compilers:
                with self.subTest(compiler=compiler):
                    r = subprocess.run([*compiler, "test", "pivot/../suite.eng", *flags], cwd=caller,
                                       capture_output=True, text=True, timeout=30, env=env)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, expected, ""))
                    self.assertEqual({p: p.read_bytes() for p in base.rglob("*.eng")}, before)
