"""Real WASI Preview1 acceptance; select the installed SDK with PLAIN_TEST_WASI_LIBC."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SDK = Path(os.environ.get("PLAIN_TEST_WASI_LIBC", "/usr/lib/wasm32-wasi/libc.a"))
WASM = ROOT / "tests/wasi"


@unittest.skipUnless(shutil.which("node") and SDK.is_file(), "requires a real WASI SDK and Node")
class WasiRegions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.compilers = [[sys.executable, str(ROOT / "engc.py")]]
        if os.environ.get("PLAIN_TEST_BINARY"):
            self.compilers.append([os.environ["PLAIN_TEST_BINARY"]])
        self.environment = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        self.environment.pop("PLAIN_WASI_MEMORY", None)

    def run_tool(self, args, mode=None, status=0):
        env = dict(self.environment)
        if mode is not None:
            env["PLAIN_WASI_MEMORY"] = mode
        p = subprocess.run([*map(str, args)], cwd=self.work, env=env,
                           capture_output=True, timeout=90)
        self.assertEqual(p.returncode, status, p.stderr.decode(errors="replace"))
        return p

    def build(self, cli, file, output, mode=None, status=0, native=False):
        return self.run_tool([*cli, "build", file, "-o", output, *([] if native else ["--target", "wasm"])],
                             mode=mode, status=status)

    def source(self, name, text):
        p = self.work / f"{name}.eng"
        p.write_text(text, encoding="utf-8")
        return p

    def test_one_instance_plateaus_with_advancing_iterations(self):
        fixture = WASM / "regions.eng"
        expected = "".join(f"{i + 65}\n" for i in range(1, 20001)).encode("ascii")
        for i, cli in enumerate(self.compilers):
            with self.subTest(compiler=cli):
                wasm = self.work / f"program{i}.wasm"
                out = self.work / f"stdout{i}.txt"
                self.build(cli, fixture, wasm)
                default = wasm.read_bytes()
                self.build(cli, fixture, wasm, "stock")
                self.assertEqual(wasm.read_bytes(), default)
                stock = json.loads(self.run_tool(["node", "--no-warnings", WASM / "pages.mjs", wasm, out]).stdout)
                self.assertEqual(out.read_bytes(), expected)
                self.build(cli, fixture, wasm, "regions")
                self.assertNotEqual(wasm.read_bytes(), default)
                preview = json.loads(self.run_tool(["node", "--no-warnings", WASM / "pages.mjs", wasm, out]).stdout)
                self.assertEqual(out.read_bytes(), expected)
                self.assertEqual(stock["lines"], 20000)
                self.assertEqual(preview["lines"], 20000)
                last = [pages for lines, pages in preview["samples"] if lines >= 5000]
                self.assertGreaterEqual(len(last), 10)
                self.assertLessEqual(max(last), 8)
                self.assertEqual(max(last), min(last))
                self.assertGreater(stock["samples"][-1][1], max(last) + 8)
                native = self.work / f"program{i}-native"
                self.build(cli, fixture, native, "regions", native=True)
                self.assertEqual(self.run_tool([native]).stdout, expected)
                if os.environ.get("PLAIN_WASI_TEST_REPORT"):
                    print(f"compiler={i} stdout_sha256={hashlib.sha256(expected).hexdigest()} "
                          f"stock={stock} regions={preview}", flush=True)

    def test_no_regions_for_unproved_shapes_and_capabilities(self):
        for cli in self.compilers:
            with self.subTest(compiler=cli):
                wasm = self.work / "bad.wasm"
                negative = [
                    ("escape", "Set saved to (1, 2 and 3).\nSay the sum of saved.\n", "regions",
                     b"needs closed whole-number calculations"),
                    ("effect", 'To find subtotal of a number:\n  Write "x" to the file "effect.txt".\n'
                               "  Give back the sum of (1, 2 and the number).\nThat's all.\nSay subtotal of 3.\n",
                     "regions", b"needs closed whole-number calculations"),
                    ("mode", "Say 13.\n", "unknown", b"Set PLAIN_WASI_MEMORY to stock or regions."),
                    ("network", 'Fetch "http://127.0.0.1:9/" into result.\nSay result.\n', "stock",
                     b"would fetch pages from the network"),
                    ("sql", 'Run the query "select 1" on "demo.db".\n', "stock", b"would use a database"),
                ]
                for name, authored, mode, error in negative:
                    p = self.build(cli, self.source(name, authored), wasm, mode, status=1)
                    self.assertIn(error, p.stderr)
                    self.assertFalse(wasm.exists())
                self.assertFalse((self.work / "effect.txt").exists())
                self.assertFalse((self.work / "demo.db").exists())

    def test_real_host_directory_capability_and_diagnostic(self):
        src = self.source("fscap", 'Read the file "notes.txt" into note.\nSay note.\n')
        contents = b"visible" * 4000  # exercise several small WASI read chunks
        (self.work / "notes.txt").write_bytes(contents)
        for cli in self.compilers:
            with self.subTest(compiler=cli):
                wasm = self.work / "fs.wasm"
                self.build(cli, src, wasm)
                allowed = self.run_tool(["node", "--no-warnings", ROOT / "tools/run-wasm.mjs", wasm])
                self.assertEqual(allowed.stdout, contents + b"\n")
                denied = self.run_tool(["node", "--no-warnings", WASM / "pages.mjs", wasm, self.work / "sink"],
                                       status=1)
                self.assertIn(b'I can\'t read the file "notes.txt".', denied.stderr)
                self.assertIn(b"WASI host's preopened directories", denied.stderr)
