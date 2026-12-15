"""Binary block copy, limited exits and recovery under Linux file-size faults."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from plainc.interpreter import copy_file_blocks

ROOT = Path(__file__).resolve().parents[1]


class BlockCopy(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.src, self.dst = self.dir/'in', self.dir/'out'
        self.data = bytes(range(256))*100 + b'abc'
        self.src.write_bytes(self.data)

    def test_language(self):
        p = self.dir/'copy.eng'
        p.write_text('set block size to 1024.\ncopy file "in" to new file "out" in blocks of block size bytes up to 1025 bytes.\n')
        for cmd in ('core', 'ir', 'explain', 'run'):
            subprocess.run([sys.executable, ROOT/'engc.py', cmd, p], cwd=self.dir, stdout=subprocess.PIPE, check=True)
        self.assertEqual(self.dst.read_bytes(), self.data[:1025])

    def test_exclusive_and_bounded(self):
        for size in (0, -1, 1048577):
            with self.assertRaises(ValueError):
                copy_file_blocks(self.src, self.dst, size)
        for n in (0, 1, 1024, 1025, len(self.data)+3):
            copy_file_blocks(self.src, self.dst, 1024, n)
            with self.assertRaises(FileExistsError):
                copy_file_blocks(self.src, self.dst, 1024)
            self.assertEqual(self.dst.read_bytes(), self.data[:n])
            self.dst.unlink()
        self.assertEqual(list(self.dir.iterdir()), [self.src])

    def test_short_raw_writes_complete_the_block(self):
        named_temp = tempfile.NamedTemporaryFile

        stop = None

        class ShortWriter:
            def __init__(self, *args, **kwargs):
                self.file = named_temp(*args, **kwargs)
                self.name = self.file.name
                self.writes = 0

            def __enter__(self):
                self.file.__enter__()
                return self

            def __exit__(self, *args):
                return self.file.__exit__(*args)

            def write(self, data):
                self.writes += 1
                if self.writes > 1 and isinstance(stop, OSError):
                    raise stop
                if self.writes > 1 and stop == 0:
                    return 0
                return self.file.write(data[:17])

        for stop in (0, OSError("write failed")):
            with self.subTest(stop=stop), patch("tempfile.NamedTemporaryFile", ShortWriter):
                with self.assertRaises(OSError):
                    copy_file_blocks(self.src, self.dst, 64, 141)
                self.assertEqual({p.name for p in self.dir.iterdir()}, {"in"})
        stop = None
        with patch("tempfile.NamedTemporaryFile", ShortWriter):
            copy_file_blocks(self.src, self.dst, 64, 141)
        self.assertEqual(self.dst.read_bytes(), self.data[:141])
        self.assertEqual({p.name for p in self.dir.iterdir()}, {"in", "out"})

    def test_existing_dangling_symlink_is_not_replaced(self):
        target = self.dir/'missing'
        self.dst.symlink_to(target)
        with self.assertRaises(FileExistsError):
            copy_file_blocks(self.src, self.dst, 1024, 1)
        self.assertEqual(self.dst.readlink(), target)
        self.assertFalse(target.exists())
        self.assertEqual({p.name for p in self.dir.iterdir()}, {"in", "out"})

    @unittest.skipUnless(sys.platform == "linux" and os.environ.get("PLAIN_FILE_TEST_NATIVE") == "1",
                         "set PLAIN_FILE_TEST_NATIVE=1 with the Linux native toolchain")
    def test_cli_copy_exceeds_address_limit_and_releases_descriptors(self):
        import resource

        cap = 96 * 1024 * 1024
        length = 104 * 1024 * 1024 + 17
        # Sparse fixture: fixed markers and a partial last block; checksums
        # stream the actual bytes rather than holding either file in memory.
        with self.src.open("wb") as stream:
            stream.write(self.data)
            stream.seek(length - 3)
            stream.write(b"end")

        def checksum(path):
            h = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(65536), b""):
                    h.update(block)
            return h.hexdigest()

        def limits():
            resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
            resource.setrlimit(resource.RLIMIT_NOFILE, (16, 16))

        ref = [sys.executable, "-B", str(ROOT / "engc.py")]
        rust = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()
        self.assertTrue(rust.is_file(), "build plain or set PLAIN_TEST_BINARY")
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", GC_MARKERS="1")
        source = ('copy file "in" to new file "out" in blocks of 65536 bytes.\n'
                  + "".join(f'copy file "in" to new file "part{i}" in blocks of 1024 bytes up to 1025 bytes.\n'
                            for i in range(24)))
        expected = checksum(self.src)
        for tool in (None, ref, [str(rust)]):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory(dir=self.dir) as temp:
                work = Path(temp)
                os.link(self.src, work / "in")
                (work / "case.eng").write_text(source, encoding="utf-8")
                cmd = [*ref, "run", "case.eng"]
                if tool:
                    built = subprocess.run([*tool, "build", "case.eng", "-o", "case"],
                                           cwd=work, env=env, capture_output=True, text=True, timeout=90)
                    self.assertEqual(built.returncode, 0, built.stderr)
                    cmd = ["./case"]
                before = {p.name for p in work.iterdir()}
                parts = {f"part{j}" for j in range(24)}
                result = subprocess.run(cmd, cwd=work, env=env, preexec_fn=limits,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
                output = work / "out"
                self.assertEqual(output.stat().st_size, length)
                self.assertEqual(checksum(output), expected)
                self.assertEqual({p.name for p in work.iterdir()}, before | {"out"} | parts)
                for part in parts:
                    self.assertEqual((work / part).read_bytes(), self.data[:1025])

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('gcc'), 'Linux and GCC required')
    def test_native_runtime(self):
        stub = self.dir/'stub.c'
        stub.write_text("""
#include "plain_rt.h"
#include <stdlib.h>
#include <stdio.h>
#include <signal.h>
#include <sys/resource.h>
const char *nz(const char *s) { return s; }
void pl_fail_kind(const char *k, const char *fmt, ...) { exit(7); }
void pl_file_copy(const char *, const char *, int64_t, int64_t);
/* Simulate full fwrite count, sticky output error, successful close. */
static int inject;
static FILE *written;
size_t __real_fwrite(const void *, size_t, size_t, FILE *);
int __real_ferror(FILE *);
size_t __wrap_fwrite(const void *p, size_t size, size_t n, FILE *f) {
    if (inject) written = f;
    return __real_fwrite(p, size, n, f);
}
int __wrap_ferror(FILE *f) {
    return (inject && f == written) || __real_ferror(f);
}
int main(int argc, char **argv) {
    inject = argc > 2 && argv[2][0] == 's';
    struct rlimit fds = {16,16}, bytes = {512,512};
    if (setrlimit(RLIMIT_NOFILE, &fds)) return 2;
    if (argc > 2 && !inject) {
        signal(SIGXFSZ, SIG_IGN);
        if (setrlimit(RLIMIT_FSIZE, &bytes)) return 2;
    }
    for (int i=0; i<100; i++) {
        pl_file_copy("in", "out", 1024, atoll(argv[1]));
        if (i<99 && remove("out")) return 3;
    }
}
""")
        subprocess.run(['gcc', '-std=c11', '-ffunction-sections', '-Wl,--gc-sections',
                        '-Wl,--wrap=fwrite,--wrap=ferror',
                        '-I', ROOT/'runtime', ROOT/'runtime/files.c', stub, '-o', self.dir/'copy'], check=True)
        def run(*args):
            return subprocess.run(['./copy', *args], cwd=self.dir).returncode
        self.assertEqual(run('1', 'sticky'), 7)
        self.assertFalse(os.path.lexists(self.dst))
        self.assertFalse(list(self.dir.glob('.plain-copy-*')))
        self.assertEqual(self.src.read_bytes(), self.data)
        self.assertEqual(run('30000','fault'), 7)
        self.assertFalse(self.dst.exists())
        self.assertFalse(list(self.dir.glob('.plain-copy-*')))
        target = self.dir/'missing'
        self.dst.symlink_to(target)
        self.assertEqual(run('1'), 7)
        self.assertEqual(self.dst.readlink(), target)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.dir.glob('.plain-copy-*')))
        self.dst.unlink()
        for n in (0, 1025, 30000):
            self.assertEqual(run(str(n)), 0)
            self.assertEqual(run('1'), 7)
            self.assertEqual(self.dst.read_bytes(), self.data[:n])
            self.dst.unlink()
