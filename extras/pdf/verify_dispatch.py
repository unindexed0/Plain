"""Real Dispatch database, all three execution paths, independent Poppler checks."""
import argparse
from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import selectors
import shutil
import sqlite3
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples/apps/dispatch-invoice.eng"
FONT_HASH = "57f73e11f51999432bf7ab22ce55b6f945d5eca1bf824404cfa9ec2e3718c84e"
CUSTOMER = "\u041a\u043b\u0438\u0435\u043d\u0442 \u0421\u0435\u0432\u0435\u0440"
ZONE = "\u0421\u0435\u0432\u0435\u0440"


def fixture(work, env):
    server_env = dict(env, PORT="0", PLAIN_WEB_EXIT_AFTER="1")
    with subprocess.Popen([sys.executable, str(ROOT / "engc.py"), "run", str(ROOT / "examples/apps/dispatch.eng")],
                          cwd=work, env=server_env, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, text=True) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                if not selector.select(timeout=10):
                    raise RuntimeError("Dispatch did not start.")
                assert "http://localhost:" in process.stderr.readline()
        finally:
            process.terminate()
            process.wait(timeout=10)
    db = work / "dispatch.db"
    with sqlite3.connect(db) as con:
        before = con.execute("SELECT count(*) FROM deliveries").fetchone()[0]
        assert before == 8
        con.executemany("""INSERT INTO deliveries
            (_order, reference, customer, zone, parcels, time_window, courier, status)
            VALUES (?, ?, ?, ?, ?, '10:00-12:00', 'Unassigned', 'Unassigned')""",
            [(i + before, f"DLV-{2000+i}", f"{CUSTOMER} {i:03d}", ZONE, i % 9 + 1)
             for i in range(1, 131)])
        return dict(con.execute("SELECT reference, customer FROM deliveries ORDER BY reference"))


def read_pdf(path, orders):
    data = subprocess.check_output(["pdftotext", "-layout", path, "-"], text=True)
    pages = [p for p in data.split("\f") if p.strip()]
    assert len(pages) >= 3, len(pages)
    counts = []
    seen = []
    for page in pages:
        assert len(re.findall(r"^Delivery\s+Customer\s+Zone\s+Parcels\s*$", page, flags=re.M)) == 1
        rows = re.findall(r"^\s*(DLV-\d+)\s+(.*?)\s{2,}(.+?)\s{2,}\d+\s*$", page, flags=re.M)
        counts.append(len(rows))
        for ref, customer, _ in rows:
            assert orders[ref] == customer, (ref, orders[ref], customer)
            seen.append(ref)
    assert seen == list(orders), Counter(seen) - Counter(orders.keys())
    assert data.count(CUSTOMER) == 130 and "\ufffd" not in data
    fonts = subprocess.check_output(["pdffonts", path], text=True)
    assert re.search(r"DejaVuSans.*\byes\s+yes\s+yes\b", fonts), fonts
    images = subprocess.check_output(["pdfimages", "-list", path], text=True)
    assert re.search(r"^\s*1\s+0\s+image\s+96\s+48\s+", images, re.M), images
    # Independently exercise Poppler rendering, not just metadata and extraction.
    subprocess.run(["pdftoppm", "-f", "1", "-l", str(len(pages)), "-r", "50", "-png",
                    path, path.with_suffix("")], check=True)
    for i in range(1, len(pages) + 1):
        with Image.open(path.parent / f"{path.stem}-{i}.png") as page:
            assert page.width > 300 and page.height > 400
            assert min(page.convert("L").getextrema()) < 100
    print(f"{path.name}: {len(pages)} pages {counts}; all {len(seen)} ordered rows; "
          "Cyrillic round-trip; embedded Unicode font; PNG render", flush=True)
    return data


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--rust", type=Path, default=ROOT / "compiler-rs/target/release/plain")
    parser.add_argument("--output", type=Path, help="Copy sample PDF to this directory.")
    opt = parser.parse_args()
    assert hashlib.sha256(opt.font.read_bytes()).hexdigest() == FONT_HASH, "Expected verified DejaVu Sans."
    font = opt.font.resolve()
    env = dict(os.environ, PYTHONPATH=str(ROOT / "extras/pdf"), PLAIN_PYTHON=sys.executable)
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        orders = fixture(work, env)
        original = (work / "dispatch.db").read_bytes()
        logo = work / "logo.png"
        image = Image.new("RGB", (96, 48), "#1b3761")
        ImageDraw.Draw(image).rectangle((12, 12, 30, 32), fill="#f0af44")
        image.save(logo)
        start = [sys.executable, str(ROOT / "engc.py")]
        modes = {"interpreter": [*start, "run", str(EXAMPLE)]}
        for mode, compiler in [("python-native", start), ("rust-native", [str(opt.rust.resolve())])]:
            exe = str(work / f"invoice-{mode}")
            subprocess.run([*compiler, "build", EXAMPLE, "-o", exe], cwd=work, env=env, check=True)
            modes[mode] = [exe]
        reference = None
        empty = work / "missing-db"
        empty.mkdir()
        failure_text = None
        for mode, command in modes.items():
            result = work / f"{mode}.pdf"
            out = subprocess.check_output([*command, result, font, logo], cwd=work, env=env, text=True)
            assert out.strip() == str(result)
            data = read_pdf(result, orders)
            assert reference is None or data == reference
            reference = data
            original_pdf = result.read_bytes()
            failed = subprocess.run([*command, result, font, work / "absent.png"], cwd=work, env=env,
                                    text=True, capture_output=True)
            assert failed.returncode == 1 and "plain_pdf.write_table" in failed.stderr, failed.stderr
            assert failed.stderr == failure_text or failure_text is None
            failure_text = failed.stderr
            missing = subprocess.run([*command, result, font, logo], cwd=empty, env=env,
                                     text=True, capture_output=True)
            assert missing.returncode == 1 and "Dispatch database not found" in missing.stderr, missing.stderr
            assert not list(empty.iterdir())
            assert result.read_bytes() == original_pdf
            assert (work / "dispatch.db").read_bytes() == original
            if opt.output is not None and mode == "rust-native":
                shutil.copyfile(result, opt.output / "Dispatch-invoice.pdf")
        assert not list(work.glob(".plain-pdf-*"))


if __name__ == "__main__":
    main()
