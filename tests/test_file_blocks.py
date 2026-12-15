"""Binary block copy, limited exits and recovery under Linux file-size faults."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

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

    def test_existing_dangling_symlink_is_not_replaced(self):
        target = self.dir/'missing'
        self.dst.symlink_to(target)
        with self.assertRaises(FileExistsError):
            copy_file_blocks(self.src, self.dst, 1024, 1)
        self.assertEqual(self.dst.readlink(), target)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.dir.glob('.plain-copy-*')))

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
int main(int argc, char **argv) {
    struct rlimit fds = {16,16}, bytes = {512,512};
    if (setrlimit(RLIMIT_NOFILE, &fds)) return 2;
    if (argc > 2) {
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
                        '-I', ROOT/'runtime', ROOT/'runtime/files.c', stub, '-o', self.dir/'copy'], check=True)
        def run(*args):
            return subprocess.run(['./copy', *args], cwd=self.dir).returncode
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
