"""Only the selected physical single-line definition child has a point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.core import Print, clone_body, walk_stmts
from test_return_coverage_preview import ENGC

MODULE = '''say "\u03bb". to scribble a value, say "\u00e9" and then value.
to gate a number, if the number is 2, say "\u03b2".
to find marked of a number, give back the number.
to find score of a number
  scribble the number.
  if the number is 2, scribble "\u03b2".
  gate the number.
  give back marked of the number.
that's all.
'''
FIRST = 'use "local.eng".\ntest "Base": expect score of 0 to be 0.\n'
SECOND = 'test "Hit": expect score of 2 to be 2.\n'
NATIVE = os.environ.get("PLAIN_SINGLE_LINE_DEFINITION_PREVIEW_BINARY")


class SingleLineDefinitionOriginGolden(unittest.TestCase):
    def test_generated_joined_definitions_and_clone(self):
        authored = MODULE + 'to sketch a number,\n  say the number.\nsketch 2.\nsay score of 2.\n'
        source = authored + 'to frost a value, say "tail" and then value.\nfrost 3.\n'
        plain = engc.compile_source(source, "local.eng")
        traced = engc.compile_source(source, "local.eng", authored_through=authored.count("\n"))
        self.assertEqual(engc.emit_llvm(plain), engc.emit_llvm(traced))

        def sites(prog):
            nodes = [s for s in walk_stmts(prog) if isinstance(s, Print)]
            self.assertTrue(any(s.line >= 10 and not hasattr(s, "authored_print") for s in nodes))
            self.assertTrue(any(s.line > authored.count("\n") for s in nodes))
            return {s.authored_print for s in nodes if hasattr(s, "authored_print")}

        self.assertEqual(sites(plain.prog), set())
        expected = {((1, 1), (1, 8)), ((1, 31), (1, 53)), ((2, 39), (2, 46)), ((13, 1), (13, 15))}
        self.assertEqual(sites(traced.prog), expected)
        self.assertEqual(sites(clone_body(traced.prog, "old", "new")), expected)

    def exercise(self, compiler):
        with tempfile.TemporaryDirectory() as d:
            cwd = Path(d)
            (cwd / "local.eng").write_text(MODULE, encoding="utf-8")
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)

            def run(extra, *flags, chosen=None):
                (cwd / "main.eng").write_text(FIRST + extra, encoding="ascii")
                r = subprocess.run([*compiler, "test", "main.eng", *flags], cwd=cwd, env=chosen or env,
                                   capture_output=True, timeout=60)
                self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
                return r

            self.assertIn(b"PASS Hit", run(SECOND).stdout)
            for extra, hit in (("", False), (SECOND, True)):
                for mode in ("statement", "source"):
                    report = json.loads(run(extra, f"--{mode}-coverage-preview").stderr)
                    self.assertTrue(report["complete"])
                    self.assertEqual([p for p in report["points"] if p.get("statement") == "print"], [
                        dict(file="local.eng", span=span, kind="statement", statement="print", hit=entered)
                        for span, entered in [([1, 1, 1, 8], True), ([1, 31, 1, 53], True), ([2, 39, 2, 46], hit)]
                    ])
                    self.assertTrue(all(p["span"][0] == 6 for p in report["points"] if p["kind"] == "branch"))
                legacy = json.loads(run(extra, "--return-coverage-preview").stderr)
                self.assertEqual([p["span"] for p in legacy["points"]], [[8, 3, 8, 33]])
            run(SECOND, chosen=dict(env, PLAIN_UNIT_COVERAGE="v1.json"))
            self.assertEqual([p["span"] for p in json.loads((cwd / "v1.json").read_bytes())["points"]],
                             [[6, 3, 6, 21], [6, 3, 6, 21]])

    def delimiters(self, compiler):
        with tempfile.TemporaryDirectory() as d:
            cwd = Path(d)
            target = cwd / "main.eng"
            env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS="1")
            env.pop("PLAIN_UNIT_COVERAGE", None)
            suffix = 'scribble 1.\ntest "Case": expect 1 to be 1.\n'

            def run(*flags):
                return subprocess.run([*compiler, "test", "main.eng", *flags], cwd=cwd, env=env,
                                      capture_output=True, timeout=60)

            for body, end in (('say ",," and then the number', 51), ('say (the number, 2 and 3)', 48)):
                target.write_text("to scribble a number, " + body + ".\n" + suffix, encoding="ascii")
                ordinary = run()
                self.assertEqual((ordinary.returncode, ordinary.stderr), (0, b""))
                covered = run("--source-coverage-preview")
                self.assertEqual(covered.returncode, 0, (covered.stdout, covered.stderr))
                self.assertEqual(json.loads(covered.stderr)["points"], [
                    dict(file="main.eng", span=[1, 23, 1, end], kind="statement", statement="print", hit=True),
                    dict(file="main.eng", span=[2, 1, 2, 11], kind="statement", statement="call", hit=True),
                ])

            target.write_text("to scribble a number,, say the number.\n" + suffix, encoding="ascii")
            for flags in ((), ("--source-coverage-preview",)):
                denied = run(*flags)
                self.assertEqual((denied.returncode, denied.stdout, denied.stderr), (
                    1, b"", b'main.eng, line 1:\nI couldn\'t understand this sentence: ", say number".\n'))

    def test_reference(self):
        compiler = [sys.executable, "-B", str(ENGC)]
        self.exercise(compiler)
        self.delimiters(compiler)

    @unittest.skipUnless(NATIVE, "set PLAIN_SINGLE_LINE_DEFINITION_PREVIEW_BINARY to verify native parity")
    def test_native(self):
        compiler = [str(Path(NATIVE).resolve())]
        self.exercise(compiler)
        self.delimiters(compiler)
