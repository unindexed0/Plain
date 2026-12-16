"""Byte values are independent of Unicode strings and lists."""
import io
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import engc
from plainc.errors import EngError

ROOT = Path(__file__).resolve().parents[1]
BINARY = os.environ.get("PLAIN_BUFFER_BIN")
BASE = "set data to a byte buffer of size 3.\nset byte 2 of data to 128.\n"
LIMIT_CASE = """set data to a byte buffer of size 1048576.
set byte 1 of data to 0.
set byte 2 of data to 128.
set byte 1048576 of data to 255.
set last to bytes 1048576 to 1048576 of data.
try to set data to a byte buffer of size 1048577, and if that fails, say the error kind.
set byte 1 of last to 7.
say byte 1 of data.
say byte 2 of data.
say byte 1048576 of data.
say byte 1 of last.
try to say byte 2 of last, and if that fails, say the error kind.
"""
LIMIT_OUTPUT = "buffer\n0\n128\n255\n7\nbuffer\n"
CASES = [
    (LIMIT_CASE, LIMIT_OUTPUT),
    (BASE + """set saved to data.
set (copy) draft to data.
set (snapshot) original to data.
set byte 2 of data to 255.
set byte 2 of draft to 0.
say byte 2 of data.
say byte 2 of saved.
say byte 2 of original.
say byte 2 of draft.
""", "255\n128\n128\n0\n"),
    (BASE + """try to set byte 2 of data to 256, and if that fails, say the error kind.
try to set byte 0 of data to 1, and if that fails, say the error kind.
try to set byte 4 of data to 1, and if that fails, say the error kind.
try to set part to bytes 3 to 2 of data, and if that fails, say the error kind.
try to set part to bytes 1 to 4 of data, and if that fails, say the error kind.
try to set data to a byte buffer of size 1048577, and if that fails, say the error kind.
say byte 2 of data.
set data to a byte buffer of size 0.
try to say byte 1 of data, and if that fails, say the error kind.
""", "buffer\n" * 6 + "128\nbuffer\n"),
    ("""set byte to 2.
set buffer to 3.
set marks to 128 and 255.
say item 2 of marks.
say the number of letters in "é".
say 1536 as bytes.
say byte plus buffer.
""", "255\n1\n1.5 KB\n5\n"),
]
INVALID = [
    (BASE + "set byte 2 of data to 1.5.", "whole numbers"),
    (BASE + "set (snapshot) fixeddata to data.\nset byte 1 of fixeddata to 1.", "read-only"),
    (BASE + "say data as json.", "standalone"),
    (BASE + "set items to data and data.", "standalone"),
    ('set data to "text".\nsay byte 1 of data.', "needs a byte buffer"),
]


class ByteBuffers(unittest.TestCase):
    def test_formatting_builtins_keep_the_value_formatter(self):
        text = 'say (1, 2 and 3) joined with "-".'
        out = io.StringIO()
        engc.run(engc.compile_source(text), out=out)
        self.assertEqual(out.getvalue(), "1-2-3\n")

    def test_values(self):
        for text, expected in CASES:
            with self.subTest(text=text):
                out = io.StringIO()
                engc.run(engc.compile_source(text), out=out)
                self.assertEqual(out.getvalue(), expected)

    def test_rejected(self):
        for text, expected in INVALID:
            with self.subTest(text=text), self.assertRaisesRegex(EngError, expected):
                engc.compile_source(text)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("gcc"), "Linux and GCC required")
    def test_native_slice_initializes_bytes_without_redundant_zero_fill(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "buffer"
            runtime = ROOT / "runtime"
            fixture = Path(__file__).with_name("byte_buffer_fill.c")
            subprocess.run(["gcc", "-O2", "-fno-builtin-memset", "-ffunction-sections", "-fdata-sections",
                            "-Wl,--gc-sections,--wrap=memset", "-I", runtime, fixture,
                            runtime / "list.c", "-o", out], check=True, timeout=10)
            result = subprocess.run([out], check=False, capture_output=True, text=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (0, "explicit zero-fill bytes: 0\n", ""))

    @unittest.skipUnless(BINARY, "set PLAIN_BUFFER_BIN for extra native checks")
    def test_limit_case_native_executables(self):
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bytes.eng"
            path.write_text(LIMIT_CASE, encoding="utf-8")
            tools = ([sys.executable, "-B", str(ROOT / "engc.py")], [BINARY])
            for i, cmd in enumerate(tools):
                with self.subTest(tool=cmd):
                    exe = Path(folder) / f"limit-{i}"
                    result = subprocess.run([*cmd, "build", str(path), "-o", str(exe)],
                                            text=True, capture_output=True, env=env, timeout=90)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    result = subprocess.run([exe], text=True, capture_output=True, env=env, timeout=30)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (0, LIMIT_OUTPUT, ""))

    @unittest.skipUnless(BINARY, "set PLAIN_BUFFER_BIN for extra native checks")
    def test_native(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bytes.eng"

            def both(*args):
                result = []
                for cmd in ([sys.executable, "-B", str(ROOT / "engc.py")], [BINARY]):
                    p = subprocess.run([*cmd, args[0], str(path), *args[1:]], capture_output=True, text=True,
                                       timeout=90, env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                    result.append((p.returncode, p.stdout, p.stderr))
                self.assertEqual(*result)
                return result[0]

            for text, expected in CASES:
                path.write_text(text, encoding="utf-8")
                for cmd in ("core", "ir", "explain"):
                    self.assertEqual(both(cmd)[0], 0)
                self.assertEqual(both("run"), (0, expected, ""))
            for text, expected in INVALID:
                path.write_text(text, encoding="utf-8")
                status, report, _ = both("check", "--json")
                self.assertEqual(status, 1)
                self.assertIn(expected, report)
