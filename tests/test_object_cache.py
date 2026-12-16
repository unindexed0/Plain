"""Linux application cache: rebuild on damaged bytes, dependency or profile changes."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from plainc import object_cache

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "linux", "Linux native object cache")
class ObjectCache(unittest.TestCase):
    def test_integrity_and_binding(self):
        data = b"BC\xc0\xde" + bytes(24)
        with tempfile.TemporaryDirectory() as d:
            entry = Path(d) / 'record'
            object_cache.publish(entry, "one", data)
            self.assertEqual(object_cache.read_entry(entry, "one"), data)
            self.assertIsNone(object_cache.read_entry(entry, "two"))
            entry.chmod(0o644)
            self.assertIsNone(object_cache.read_entry(entry, "one"))
            self.assertFalse(object_cache.object_bytes(b"\x7fELF" + bytes(12) + b"\x02\x00" + bytes(10)))

    def test_key_inputs_control_codegen_and_staging(self):
        # Isolate cache behavior from the availability of LLVM, Rust and libgc.
        # This is not a native executable test; the objects are test sentinels.
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            cache = base / "cache"
            cache.mkdir(mode=0o700)
            clang = base / "clang"
            clang.write_bytes(b"compiler binary v1")
            alias = base / "alias-clang"
            alias.symlink_to(clang)
            runtime = base / "runtime.o"
            runtime.write_bytes(b"runtime object v1")
            compiled = []

            def generate(argv, *, check):
                self.assertTrue(check)
                data = b"BC\xc0\xde" + bytes([len(compiled)]) * 24
                argv[-1].write_bytes(data)
                compiled.append(data)

            def stage(sources, flags, expected_compiles):
                with tempfile.TemporaryDirectory(dir=base) as build:
                    ll = Path(build) / "out.ll"
                    ll.write_bytes(b"identical LLVM IR")
                    output = Path(object_cache.application_input(ll, sources, "debug", flags, [runtime]))
                    self.assertEqual(output, ll.with_suffix(".o"))
                    self.assertEqual(output.read_bytes(), compiled[-1])
                    self.assertEqual(len(compiled), expected_compiles)

            s1, s2 = ("source v1",), ("source v2",)
            flags = (["-O0"], ["-O0"], [])
            relink = (["-O0"], ["-O0"], ["-fuse-ld=lld"])
            with patch.dict(os.environ, {"PLAIN_OBJECT_CACHE": str(cache)}), \
                    patch.object(object_cache.shutil, "which", return_value=str(clang)) as which, \
                    patch.object(object_cache.subprocess, "check_output", return_value=b"version 1") as version, \
                    patch.object(object_cache.subprocess, "run", side_effect=generate) as compile_call:
                stage(s1, flags, 1)
                stage(s1, flags, 1)
                stage(s2, flags, 2)
                stage(s2, relink, 3)
                stage(s2, relink, 3)
                runtime.write_bytes(b"runtime object v2")
                stage(s2, relink, 4)
                version.return_value = b"version 2"
                stage(s2, relink, 5)
                clang.write_bytes(b"compiler binary v2")
                stage(s2, relink, 6)
                stage(s2, relink, 6)
                which.return_value = str(alias)
                stage(s2, relink, 7)
                version.assert_called_with([alias, "--version"], timeout=5)
                self.assertEqual(compile_call.call_args.args[0][0], alias)
                stage(s2, relink, 7)
                which.return_value = str(clang)
                with tempfile.TemporaryDirectory(dir=base) as build:
                    ll = Path(build) / "out.ll"
                    ll.write_bytes(b"identical LLVM IR")
                    out = Path(object_cache.application_input(ll, s2, "debug", relink, [runtime]))
                    self.assertEqual(out.read_bytes(), compiled[-2])
                    self.assertEqual(len(compiled), 7)

    def test_publish_failure_keeps_completed_private_object(self):
        data = b"BC\xc0\xde" + bytes(24)
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            ll = base / "app.ll"
            ll.write_bytes(b"private LLVM IR")
            cc = base / "clang"
            cc.write_bytes(b"test compiler")
            stage = ll.with_suffix(".o")

            def compile_object(argv, *, check):
                self.assertTrue(check)
                self.assertEqual(argv[-1], stage)
                stage.write_bytes(data)

            with patch.object(object_cache, "private_root", return_value=base), \
                    patch.object(object_cache.shutil, "which", return_value=str(cc)), \
                    patch.object(object_cache.subprocess, "check_output", return_value=b"version"), \
                    patch.object(object_cache.subprocess, "run", side_effect=compile_object) as compile_call, \
                    patch.object(object_cache, "publish", side_effect=PermissionError("cache unavailable")) as publish:
                result = object_cache.application_input(ll, ("source",), None, ([], [], []), [])
            compile_call.assert_called_once()
            publish.assert_called_once()
            self.assertEqual(Path(result), stage)
            self.assertEqual(stage.read_bytes(), data)

    def exercise(self, command):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "private"
            root.mkdir(mode=0o700)
            env = dict(os.environ, PLAIN_OBJECT_CACHE=str(root))
            main = base / "main.eng"
            main.write_text('use "dep.eng".\nsay "done".\n')
            (base / 'dep.eng').write_text('use "child.eng".\n')
            child = base / 'child.eng'
            child.write_text('say "one".\n')
            exe = base / 'out'

            def build(status, profile="debug", output="one"):
                exe.unlink(missing_ok=True)
                result = subprocess.run([*command, 'build', str(main), '--profile', profile, '-o', str(exe)],
                                        capture_output=True, text=True, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                if status:
                    self.assertIn('application object cache: ' + status, result.stderr)
                else:
                    self.assertNotIn('application object cache:', result.stderr)
                self.assertEqual(subprocess.check_output([exe], text=True, env=env), output + '\ndone\n')

            build('miss')
            build('hit')
            entry, = root.glob('*.objcache')
            data = bytearray(entry.read_bytes())
            data[-1] ^= 1
            entry.write_bytes(data)
            build('miss')
            entry.unlink()
            victim = base / 'unrelated'
            victim.write_bytes(b"unchanged")
            entry.symlink_to(victim)
            build('miss')
            self.assertEqual(victim.read_bytes(), b"unchanged")
            self.assertFalse(entry.is_symlink())
            child.write_text('say "one".\nNote: source-only edit.\n')
            build('miss')
            child.write_text('say "two".\n')
            build('miss', output="two")
            build('miss', profile="release", output="two")
            build('hit', output="two")
            symlink = base / "redirect"
            symlink.symlink_to(root, target_is_directory=True)
            env["PLAIN_OBJECT_CACHE"] = str(symlink)
            build(None, output="two")
            env["PLAIN_OBJECT_CACHE"] = str(root)
            root.chmod(0o755)
            build(None, output="two")

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_python_native(self):
        self.exercise([sys.executable, str(ROOT / "engc.py")])

    def test_rust_native(self):
        plain = os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")
        if not Path(plain).is_file() or os.environ.get("PLAIN_HOME"):
            self.skipTest("Rust compiler with system clang required")
        self.exercise([str(plain)])
