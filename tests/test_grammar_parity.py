"""Seeded differential checks for small Plain sentences. Never run generated programs."""
import json
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile
import unittest

import engc
from plainc.core import dump_program
from plainc.errors import EngError


ROOT = Path(__file__).resolve().parents[1]
PLAIN = Path(os.environ.get("PLAIN_GRAMMAR_BIN", ROOT / "compiler-rs/target/release/plain")).resolve()


def cases(seed, count):
    rng = random.Random(seed)
    for i in range(count):
        name = rng.choice(("score", "total", "points"))
        a, b, c = (rng.randrange(1, 100) for _ in range(3))
        op = rng.choice(("plus", "minus"))
        forms = (
            f"set {name} to {a}.\nsay {name} {op} {b}.",
            f"say {a} plus ({b} times {c}).",
            f"set marks to {a} and {b}.\nsay the number of items in marks.",
            f'if {a} is more than {b}, say "yes".',
            f"set {name} to",
            f'prnit "Hello {b}".',
            f"say {a} plus {b} times {c}.",
            f'set {name} to {a}.\nset {name} to "four".',
        )
        slot = i % len(forms)
        yield f"say {c}.\n" + forms[slot], slot < 4


def reference(path, text):
    try:
        program = engc.compile_source(text, str(path))
    except EngError as exc:
        return json.loads(engc.check_report(str(path), exc)), None
    return json.loads(engc.check_report(str(path))), dump_program(program.prog)


def native(path, text):
    path.write_text(text, encoding="utf-8")

    def invoke(*args):
        return subprocess.run([str(PLAIN), *args], cwd=path.parent, capture_output=True,
                              text=True, timeout=5, env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))

    result = invoke("check", path.name, "--json")
    report = json.loads(result.stdout)
    if result.returncode != int(not report["ok"]):
        raise AssertionError((result.returncode, result.stderr, report))
    if not report["ok"]:
        return report, None
    core = invoke("core", path.name)
    core.check_returncode()
    return report, core.stdout.removesuffix("\n")


def discrepancy(pair):
    (left, a), (right, b) = pair
    if left != right:
        return ("check", left["ok"], right["ok"], left.get("ambiguous"), right.get("ambiguous"),
                tuple(sorted(key for key in left.keys() | right.keys()
                             if key not in left or key not in right or left[key] != right[key])))
    if a != b:
        return ("core", left["ok"], right["ok"])
    return None


def reductions(text):
    lines = text.splitlines()
    if len(lines) > 1:
        for i in range(len(lines)):
            yield "\n".join(lines[:i] + lines[i + 1:])
    for number in re.finditer(r'\b[1-9][0-9]*\b', text):
        yield text[:number.start()] + "0" + text[number.end():]


def regression(text, compare, folder, seed, index):
    """Keep the first discrepancy signature, with a fixed budget."""
    pair = compare(text)
    reason = discrepancy(pair)
    if not reason:
        return None
    candidates = reductions(text)
    for _ in range(32):
        smaller = next(candidates, None)
        if smaller is None:
            break
        trial = compare(smaller)
        if discrepancy(trial) == reason:
            text, pair = smaller, trial
            candidates = reductions(text)
    dest = Path(tempfile.mkdtemp(prefix=f"plain-grammar-{seed}-{index}-", dir=folder))
    (dest / "case.eng").write_text(text, encoding="utf-8")
    data = dict(seed=seed, index=index, reason=reason, reference=pair[0], native=pair[1])
    (dest / "case.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return dest


class GrammarParity(unittest.TestCase):
    def test_seed_and_reference(self):
        sample = list(cases(311, 24))
        self.assertEqual(sample, list(cases(311, 24)))
        self.assertNotEqual(sample, list(cases(312, 24)))
        for text, valid in sample:
            self.assertEqual(reference(Path("case.eng"), text)[0]["ok"], valid, text)

    def test_reduced_regression(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "case.eng"

            def injected(text):
                report, core = reference(path, text)
                # A test double only: neither compiler is changed.
                return (report, core), (report, core.replace("Int(7)", "Int(8)"))

            self.assertIsNone(regression("say 1.", injected, tmp, 311, 0))
            dest = regression("say 12.\nsay 7.\nsay 34.", injected, tmp, 311, 1)
            short = (dest / "case.eng").read_text(encoding="utf-8")
            self.assertEqual(short, "say 7.")
            saved = json.loads((dest / "case.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["reference"], list(reference(path, short)))
            self.assertEqual(saved["reason"][0], "core")
            self.assertNotEqual(saved["reference"], saved["native"])

    def test_reduced_diagnostic_mismatch_preserves_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "case.eng"

            def injected(text):
                report, core = reference(path, text)
                other = dict(report)
                if not report["ok"] and '"prnit"' in report["message"]:
                    other["message"] = 'Injected diagnostic difference for "prnit".'
                return (report, core), (other, core)

            source = 'say 12.\nprnit "Hello".\nsay 34.'
            dest = regression(source, injected, tmp, 311, 5)
            short = (dest / "case.eng").read_text(encoding="utf-8")
            self.assertEqual(short, 'prnit "Hello".')
            saved = json.loads((dest / "case.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["reason"], ["check", False, False, False, False, ["message"]])
            left, right = saved["reference"][0], saved["native"][0]
            self.assertEqual(left["line"], 1)
            self.assertEqual(left, reference(path, short)[0])
            self.assertEqual(left, dict(right, message=left["message"]))
            self.assertNotEqual(left["message"], right["message"])

    def test_reduction_does_not_switch_diagnostic_difference(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "case.eng"

            def compare(text):
                report, core = reference(path, text)
                other = dict(report)
                if not report["ok"]:
                    if "say 12." in text:
                        other["message"] = "Injected message difference."
                    else:
                        other["line"] += 1
                return (report, core), (other, core)

            dest = regression('say 12.\nprnit "Hello".\nsay 34.', compare, tmp, 311, 5)
            short = (dest / "case.eng").read_text(encoding="utf-8")
            self.assertEqual(short, 'say 12.\nprnit "Hello".')
            saved = json.loads((dest / "case.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["reference"][0]["line"], saved["native"][0]["line"])
            self.assertNotEqual(saved["reference"][0]["message"], saved["native"][0]["message"])

    @unittest.skipUnless(PLAIN.is_file(), "build plain or set PLAIN_GRAMMAR_BIN")
    def test_seeded_parity(self):
        seed = int(os.environ.get("PLAIN_GRAMMAR_SEED", "311"))
        count = int(os.environ.get("PLAIN_GRAMMAR_CASES", "24"))
        self.assertTrue(1 <= count <= 64, "PLAIN_GRAMMAR_CASES must be 1..64")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "case.eng"

            def compare(text):
                return reference(path, text), native(path, text)

            for i, (text, valid) in enumerate(cases(seed, count)):
                dest = regression(text, compare, os.environ.get("PLAIN_GRAMMAR_ARTIFACTS"), seed, i)
                if dest:
                    self.fail(f"seed={seed} index={i}: see {dest}\n{(dest / 'case.eng').read_text(encoding='utf-8')}")
                self.assertEqual(reference(path, text)[0]["ok"], valid, text)
