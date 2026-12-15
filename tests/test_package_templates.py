"""Offline locked package acceptance; set PLAIN_BIN for native parity."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engc  # noqa: E402
from plainc.packages import cached, sha256, write_lock  # noqa: E402

LIB = ('use template "welcome someone" for "greet someone".\n'
       'to greet someone, say "Hi" and then someone.\n')
USE = 'use the package "hello" version "1".\n'
CALL = 'welcome "Ana".\n'


class PackageTemplates(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.urls, self.names = {}, {}
        self.lock = self.root / "plain.lock"
        self.pkg = self.package("hello", LIB)

    def package(self, name, src):
        url = f"https://example.com/{name}.eng"
        path = Path(cached(str(self.root), url))
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(src, encoding="utf-8")
        self.urls[url] = sha256(path.read_bytes())
        self.names[name] = {"url": url, "version": "1.0"}
        write_lock(str(self.root), self.urls, self.names)
        return path

    def case(self, src, output=None, error=None):
        main = self.root / "main.eng"
        main.write_text(src, encoding="utf-8")
        lock = self.lock.read_bytes()
        if output is None:
            with self.assertRaises(engc.EngError) as caught:
                engc.compile_file(str(main))
            message = str(caught.exception)
            if error:
                self.assertIn(error, message)
        else:
            out = io.StringIO()
            engc.run(engc.compile_file(str(main)), out=out)
            self.assertEqual(out.getvalue(), output)
        if os.environ.get("PLAIN_BIN"):
            result = subprocess.run([os.environ["PLAIN_BIN"], "run" if output else "check", str(main)],
                                    capture_output=True, text=True, timeout=60)
            if output is None:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stdout + result.stderr)
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, output)
        self.assertEqual(lock, self.lock.read_bytes())

    def test_direct_only(self):
        self.case(USE + USE + CALL + 'greet "Bo".', "Hi Ana\nHi Bo\n")
        self.case(CALL)
        (self.root / "sibling.eng").write_text(USE + CALL, encoding="utf-8")
        self.case('use "sibling.eng".\n' + CALL)
        self.case('use "sibling.eng".\n' + USE + CALL, "Hi Ana\nHi Ana\n")

    def test_conflict(self):
        self.package("other", LIB.replace("greet", "salute"))
        self.case(USE + 'use "https://example.com/other.eng".\n' + CALL,
                  error="Conflicting template")

    def test_tampered_and_missing(self):
        self.pkg.write_text('use template "bad" for "missing".', encoding="utf-8")
        self.case(USE + CALL, error="recorded in plain.lock")
        self.pkg.unlink()
        self.case(USE + CALL, error="not downloaded")

    def test_declaration_restrictions(self):
        self.case(LIB, error="locked package")
        self.package("hello", LIB.replace("welcome someone", "welcome something"))
        self.case(USE, error="parameters in order")
        self.package("hello", LIB.replace("greet someone, say", "salute someone, say"))
        self.case(USE, error="Expected one command")

    def test_type_checks(self):
        self.package("hello", 'use template "recite an amount" for "report an amount".\n'
                              'to report an amount, say the amount times 2.\n')
        self.case(USE + "recite 6.", "12\n")
        self.case(USE + 'recite "six".')

    def test_slot_order_and_two_values(self):
        self.package("hello", 'use template "pair a guest with a host" for "match a guest with a host".\n'
                              'to match a guest with a host, say guest and then host.\n')
        self.case(USE + 'pair "Ana" with "Bo".', "Ana Bo\n")
        self.package("hello", 'use template "pair a host with a guest" for "match a guest with a host".\n'
                              'to match a guest with a host, say guest and then host.\n')
        self.case(USE, error="parameters in order")

    def test_legacy_collision(self):
        self.case(USE + 'to welcome someone, say "Other".\n' + CALL, error="different things")

    def test_resolved_representation(self):
        if not os.environ.get("PLAIN_BIN"):
            self.skipTest("set PLAIN_BIN to compare compiler output")
        main = self.root / "main.eng"
        main.write_text(USE + CALL, encoding="utf-8")
        python = [sys.executable, "-B", str(Path(engc.__file__))]
        for command in ("core", "ir", "explain", "fmt"):
            args = [command, str(main)] + (["--check"] if command == "fmt" else [])
            results = [subprocess.run(cli + args, capture_output=True, timeout=60)
                       for cli in (python, [os.environ["PLAIN_BIN"]])]
            for result in results:
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(results[0].stdout, results[1].stdout, command)
