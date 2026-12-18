"""Acceptance rehearsal for the generated offline site, using real Chromium."""
import argparse
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.playground import EXAMPLES, Handler

RUNNABLE = {"hello_plain", "fizzbuzz", "parallel", "functions", "anyjson", "exact", "money"}
EDITED = """set total to 6.
repeat 3 times:
  set total to total times 2.
if total is 48:
  say "Caf\u00e9: " and then total.
"""
LONG = """set total to 0.
while 1 is 1:
  set total to total plus 1.
"""


def cli_parity(command, path):
    result = subprocess.run([*command, "check", str(path), "--json"], check=True,
                            text=True, capture_output=True)
    assert '"ok": true' in result.stdout, result.stdout
    explain = subprocess.check_output([*command, "explain", str(path)], text=True)
    result = subprocess.check_output([*command, "run", str(path)], text=True)
    assert result == "Caf\u00e9: 48\n", result
    return explain


def example_matrix(page, folder, native):
    chooser = page.locator("#examples")
    status = page.locator("#status")
    source = page.locator("#source")
    out = page.locator("#output")
    names = chooser.locator("option").all_text_contents()[1:]
    assert names == [name.replace("_", " ") +
        ("" if name in RUNNABLE else " (check/explain only)") for name in EXAMPLES], names
    path = folder / "program.eng"
    for index, name in enumerate(EXAMPLES):
        chooser.select_option(str(index))
        initial = source.input_value()
        assert initial == (ROOT / "examples" / f"{name}.eng").read_text(encoding="utf-8")
        if name == "hello_plain":
            edited = initial.replace("five times", "three times")
        elif name == "parallel":
            edited = initial.replace("27, 97", "31, 41").replace("more than 200", "more than 150")
        elif name == "functions":
            edited = initial.replace("rate to 10", "rate to 15").replace("multiplier by 3", "multiplier by 8")
        elif name == "fizzbuzz":
            edited = initial.replace("15 times", "17 times")
        else:
            edited = initial.rstrip() + '\nsay "Offline edit: " and then 73.\n'
        assert edited != initial
        for label, authored in [("shipped", initial), ("edited", edited)]:
            source.fill(authored)
            path.write_text(authored, encoding="utf-8")
            reference = [sys.executable, str(ROOT / "engc.py")]
            page.locator("#check").click()
            expect(out).to_have_text("No problems found.")
            page.locator("#explain").click()
            expect(status).to_have_text("Ready.")
            explained = subprocess.check_output([*reference, "explain", str(path)], text=True)
            assert out.text_content() == explained, (name, label)
            if native:
                assert subprocess.check_output([native, "explain", str(path)], text=True) == explained
            page.locator("#run").click()
            if name in RUNNABLE:
                expect(status).to_have_text("Finished.")
                expected = subprocess.check_output([*reference, "run", str(path)], text=True)
                if native:
                    assert subprocess.check_output([native, "run", str(path)], text=True) == expected
                assert out.text_content() == expected, (name, label)
                print(f"{name:12} {label:7} CHECK/EXPLAIN/RUN matched ({len(expected.splitlines())} lines)")
            else:
                expect(status).to_have_text("Stopped with a problem.")
                expect(out).to_contain_text("The offline Run target supports only")
                detail = (out.text_content() or "").split(":", 1)[0]
                where = f" at {detail}" if detail.startswith("line ") else " at an unsupported definition"
                print(f"{name:12} {label:7} CHECK/EXPLAIN matched; RUN refused{where}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("--chromium", required=True)
    parser.add_argument("--native", help="optional Rust native CLI for comparison (requires Clang)")
    args = parser.parse_args()
    packed = (args.assets / "offline-assets.js").read_text(encoding="ascii")
    compiler_bytes = json.loads(packed.removeprefix("globalThis.plainOfflineAssets = ").removesuffix(";\n"))["wasm"]
    with TemporaryDirectory() as folder:
        path = Path(folder) / "program.eng"
        path.write_text(EDITED, encoding="utf-8")
        reference = cli_parity([sys.executable, str(ROOT / "engc.py")], path)
        if args.native:
            assert cli_parity([args.native], path) == reference
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=args.chromium)
            context = browser.new_context(service_workers="block")
            page = context.new_page()
            page.set_default_timeout(5000)
            requests, workers = [], []
            context.on("request", lambda request: requests.append((request.method, request.url)))
            page.on("worker", lambda worker: workers.append(worker.url))
            status = page.locator("#status")
            out = page.locator("#output")
            source = page.locator("#source")
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.plain_offline_assets = args.assets.resolve()
                thread = Thread(target=server.serve_forever)
                thread.start()
                try:
                    origin = f"http://127.0.0.1:{server.server_port}"
                    page.goto(origin + "/offline/")
                    expect(status).to_have_text("Ready offline. You can disconnect now.")
                    assert {url.removeprefix(origin) for method, url in requests} == {
                        "/offline/", "/offline/offline.css", "/offline/offline-assets.js", "/offline/page.js"}
                    assert all(method == "GET" for method, _ in requests)
                    context.set_offline(True)
                    assert page.evaluate("navigator.onLine") is False
                finally:
                    server.shutdown()
                    thread.join()
            # The listening socket is now closed, in addition to offline emulation.
            before = requests.copy()
            assert EDITED != source.input_value()
            source.fill(EDITED)
            page.locator("#check").click()
            expect(out).to_have_text("No problems found.")
            page.locator("#explain").click()
            expect(status).to_have_text("Ready.")
            assert out.text_content() == reference
            page.locator("#run").click()
            expect(status).to_have_text("Finished.")
            assert out.text_content() == "Caf\u00e9: 48\n"
            print("OFFLINE: server closed, navigator.onLine=false, post-load edit checked/explained/compiled/ran; output matched reference")

            source.fill("say \"allowed inside a string: use\". USE \"private.eng\".")
            page.locator("#check").click()
            expect(out).to_contain_text("cannot use other files")
            source.fill("write \"a\" to file \"private.txt\".")
            page.locator("#run").click()
            expect(out).to_contain_text("No files, network")
            source.fill("say 1 plus \"wrong\".")
            page.locator("#check").click()
            expect(status).to_have_text("Stopped with a problem.")
            expect(out).to_contain_text("line 1")
            for count, failed in ((32768, False), (32769, True)):
                source.fill(f"repeat {count} times:\n  say 1.\n")
                page.locator("#run").click()
                expect(status).to_have_text("Stopped with a problem." if failed else "Finished.")
                output = out.text_content()
                assert output[:65536] == "1\n" * 32768
                if failed:
                    assert "output limit" in output[65536:]
                    assert len(output) < 65536 + 120
                else:
                    assert len(output) == 65536
            source.fill("repeat 32767 times:\n  say 1.\nthat's all.\nsay \"AB\".")
            page.locator("#run").click()
            expect(status).to_have_text("Stopped with a problem.")
            retained, problem = out.text_content()[:65534], out.text_content()[65534:]
            assert retained == "1\n" * 32767, (len(retained), retained[:150], retained[-150:], problem[:120])
            assert "output limit" in problem and not problem.startswith("AB")
            source.fill("say " + " " * 5000 + '"'+ ("\u00e9" * 2000) + '".')
            page.locator("#check").click()
            expect(out).to_contain_text("8192 UTF-8 bytes")
            print("LIMITS: malformed type, inline module import, file write, oversized UTF-8 and flooding output refused")

            source.fill('say "Started.".\n' + LONG)
            page.locator("#run").click()
            expect(status).to_have_text("Running…")
            expect(out).to_contain_text("Started.")
            assert out.text_content() == "Started.\n"
            source.fill(EDITED)
            assert source.input_value() == EDITED
            expect(status).to_have_text("Running…")
            page.locator("#stop").click()
            expect(status).to_have_text("Stopped.")
            page.locator("#run").click()
            expect(status).to_have_text("Finished.")
            assert out.text_content() == "Caf\u00e9: 48\n"
            for effect in ('fetch "http://127.0.0.1/" into result.', 'write "x" to file "test.txt".'):
                source.fill("set xs to 1, 2 and 3. " + effect)
                page.locator("#check").click()
                expect(out).to_have_text("No problems found.")
                page.locator("#run").click()
                expect(out).to_contain_text("No files, network")
            source.fill("set xs to 1, 2 and 3.\n" + LONG)
            page.locator("#run").click()
            page.wait_for_timeout(500)
            source.fill("set xs to 2, 4 and 7. say the largest of xs.")
            expect(page.locator("#stop")).to_be_enabled()
            page.locator("#stop").click()
            expect(status).to_have_text("Stopped.")
            page.locator("#run").click()
            expect(status).to_have_text("Finished.")
            assert out.text_content() == "7\n"
            print("CORE: fetch and write checked but refused; stopped unending Core, edited during execution and reran largest")
            record_source = """a shipment has a destination (text) and a count (number).
set first to a new shipment with destination "North" and count 12.
set second to a new shipment with destination "South" and count 24.
set batch to first and second.
for every parcel in batch
  say the destination of parcel and then ":" and then the count of parcel plus 1.
that's all.
"""
            fixture = Path(folder) / "record.eng"
            cli = [sys.executable, str(ROOT / "engc.py")]
            for authored in (record_source, record_source.replace("North", "West").replace("24", "7")):
                fixture.write_text(authored, encoding="utf-8")
                source.fill(authored)
                page.locator("#check").click()
                expect(out).to_have_text("No problems found.")
                page.locator("#explain").click()
                expect(status).to_have_text("Ready.")
                assert out.text_content() == subprocess.check_output([*cli, "explain", str(fixture)], text=True)
                page.locator("#run").click()
                expect(status).to_have_text("Finished.")
                expected = subprocess.check_output([*cli, "run", str(fixture)], text=True)
                assert out.text_content() == expected
                if args.native:
                    assert subprocess.check_output([args.native, "run", str(fixture)], text=True) == expected
            source.fill(record_source.replace("destination of parcel", "weight of parcel"))
            page.locator("#check").click()
            expect(status).to_have_text("Stopped with a problem.")
            expect(out).to_contain_text("weight")
            source.fill(record_source.replace("set batch to first and second.", "set the count of first to 5.\nset batch to first and second."))
            page.locator("#check").click()
            expect(out).to_have_text("No problems found.")
            page.locator("#run").click()
            expect(status).to_have_text("Stopped with a problem.")
            expect(out).to_contain_text("The offline Run target supports only")
            print("RECORDS: edited offline construction and immutable field reads matched CLI; unknown field and unchecked mutation refused")
            arithmetic = """a parcel has a count (number).
set current to a new parcel with count 12.
say "Before division" and then the count of current.
say 1 / 0.
"""
            for authored in (arithmetic, arithmetic.replace("count 12", "count 9").replace("1 / 0", "1 mod 0")):
                fixture.write_text(authored, encoding="utf-8")
                source.fill(authored)
                page.locator("#check").click()
                expect(out).to_have_text("No problems found.")
                page.locator("#run").click()
                expect(status).to_have_text("Stopped with a problem.")
                count = 12 if authored == arithmetic else 9
                assert out.text_content() == f"Before division {count}\nline 4: Division by zero.\n"
                for cmd in [cli] + ([[args.native]] if args.native else []):
                    failed = subprocess.run([*cmd, "run", str(fixture)], capture_output=True, text=True)
                    assert failed.returncode == 1 and failed.stdout == f"Before division {count}\n", failed
                    assert ("line 4:" in failed.stderr or ":4:" in failed.stderr) and "Division by zero." in failed.stderr, failed
            print("ARITHMETIC: Core division and remainder preserve prior output and report authored line 4, matching both CLIs")
            example_matrix(page, Path(folder), args.native)
            source.fill('say "Number" and then (-7 / 3) and then "!".')
            page.locator("#run").click()
            expect(status).to_have_text("Finished.")
            assert out.text_content() == "Number -2!\n"
            source.fill('if 1 is 1 or (1 / 0) is 1, say "short-circuited".')
            page.locator("#run").click()
            expect(status).to_have_text("Finished.")
            assert out.text_content() == "short-circuited\n"
            for operator in ("/", "mod"):
                authored = 'say "Before division.".\n' + "\n" * 69 + f'say "unfinished" and then (1 {operator} 0).'
                fixture.write_text(authored, encoding="utf-8")
                source.fill(authored)
                page.locator("#run").click()
                expect(status).to_have_text("Stopped with a problem.")
                assert out.text_content() == "Before division.\nline 71: Division by zero.\n"
                for cmd in [cli] + ([[args.native]] if args.native else []):
                    failed = subprocess.run([*cmd, "run", str(fixture)], capture_output=True, text=True)
                    assert failed.returncode == 1 and failed.stdout == "Before division.\n", failed
                    assert ("line 71:" in failed.stderr or ":71:" in failed.stderr) and "Division by zero." in failed.stderr
            source.fill(LONG)
            page.locator("#run").click()
            expect(status).to_have_text("Running…")
            expect(status).to_have_text("Time limit reached.", timeout=14000)
            expect(page.locator("#run")).to_be_enabled()
            print("TIME LIMIT: a second unending Wasm run terminated automatically")
            assert page.evaluate("""async (source) => {
              const bytes = Uint8Array.from(atob(source), (c) => c.charCodeAt(0));
              const compiler = await WebAssembly.compile(bytes);
              if (WebAssembly.Module.imports(compiler).length) return false;
              const { exports: { memory } } = await WebAssembly.instantiate(compiler);
              const currentPages = memory.buffer.byteLength / 65536;
              if (currentPages > 512) return false;
              memory.grow(512 - currentPages);
              try { memory.grow(1); } catch (error) {
                return error instanceof RangeError && memory.buffer.byteLength === 32 * 1024 * 1024;
              }
              return false;
            }""", compiler_bytes)
            network = [(method, url) for method, url in requests if not url.startswith("blob:")]
            assert network == before, requests
            assert len(workers) >= 9 and all(url.startswith("blob:") for url in workers), workers
            print("STOP: real unending Wasm stopped; edited during run, immediately compiled and ran again in a fresh worker; zero post-load requests")
            print("MEMORY: Chromium verified zero compiler host imports, growth to 32 MiB, and RangeError for one more page")
            browser.close()


if __name__ == "__main__":
    main()
