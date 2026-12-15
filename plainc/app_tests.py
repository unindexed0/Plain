"""Plain app tests. Each case drives a fresh app through its ordinary site rules."""
from contextlib import nullcontext
from dataclasses import dataclass, field
import html
import http.client
import json
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlencode

from .errors import EngError
from .fixtures import seeded
from .test_snapshots import Snapshots, valid as valid_snapshot
from .syntax import split_sentences, tokenize


@dataclass
class Step:
    kind: str
    line: int
    value: str
    other: str = ""
    fields: dict = field(default_factory=dict)


@dataclass
class Case:
    name: str
    line: int
    steps: list = field(default_factory=list)
    end: int = 0


def words(tokens, *values):
    return len(tokens) == len(values) and all(t.kind == "WORD" and t.value == v for t, v in zip(tokens, values))


def test_header(sentence):
    return re.match(r"""^test\s+["']""", sentence.text, re.IGNORECASE) is not None


def split_tests(sentences):
    """Keep test sentences out of application declarations and preserve their original locations."""
    rest, cases = [], []
    case, same_line = None, False
    for i, sentence in enumerate(sentences):
        if case and same_line and sentence.line != case.line:
            case = None
        if case and sentence.text.lower() in ("that's all", "that is all"):
            case.end = sentence.line
            case = None
            continue
        if case:
            case.steps.extend(read_steps(sentence))
            continue
        follows = i + 1 < len(sentences) and re.match(r"^(open|fill|tap|expect)\b", sentences[i + 1].text, re.IGNORECASE)
        if not test_header(sentence) or not (sentence.header_colon or follows):
            rest.append(sentence)
            continue
        tokens = tokenize(sentence.text, sentence.line, sentence.file)
        if len(tokens) != 2 or tokens[1].kind != "STR" or not tokens[1].value.strip():
            raise EngError('Write a test name like: test "A visitor can save".', sentence.line, sentence.file)
        case = Case(tokens[1].value, sentence.line)
        cases.append(case)
        same_line = sentence.header_colon
    if case and not same_line:
        raise EngError('Close the test with "that\'s all".', case.line, sentences[-1].file)
    return rest, cases


def read_steps(sentence):
    tokens = tokenize(sentence.text, sentence.line, sentence.file)
    for i in range(1, len(tokens) - 1):
        if words(tokens[i:i + 2], "and", "expect"):
            return [read_step(tokens[:i], sentence), read_step(tokens[i + 1:], sentence)]
    return [read_step(tokens, sentence)]


def read_step(t, s):
    if len(t) == 4 and words(t[:2], "open", "the") and t[2].kind == "STR" and words(t[3:], "screen"):
        return Step("open", s.line, t[2].value)
    if len(t) >= 5 and words(t[:2], "fill", "their") and words(t[-2:-1], "with") and t[-1].kind == "STR":
        if all(x.kind == "WORD" for x in t[2:-2]):
            return Step("fill", s.line, " ".join(x.value for x in t[2:-2]), t[-1].value)
    if len(t) >= 2 and words(t[:1], "tap") and t[1].kind == "STR":
        if len(t) == 2:
            return Step("tap", s.line, t[1].value)
        if len(t) >= 6 and words(t[2:4], "with", "their") and t[-1].kind == "STR" and all(x.kind == "WORD" for x in t[4:-1]):
            return Step("tap", s.line, t[1].value, fields={" ".join(x.value for x in t[4:-1]): t[-1].value})
    if len(t) == 4 and words(t[:3], "expect", "the", "popup") and t[-1].kind == "STR":
        return Step("popup", s.line, t[-1].value)
    if len(t) == 6 and words(t[:5], "expect", "the", "screen", "to", "show") and t[-1].kind == "STR":
        return Step("screen", s.line, t[-1].value)
    text_snapshot = len(t) == 7 and words(t[:6], "expect", "the", "screen", "to", "match", "snapshot")
    html_snapshot = len(t) == 8 and words(t[:7], "expect", "the", "screen", "html", "to", "match", "snapshot")
    if (text_snapshot or html_snapshot) and t[-1].kind == "STR":
        if not valid_snapshot(t[-1].value):
            raise EngError("Use a simple snapshot name (ASCII letters, digits, underscores or hyphens).", s.line, s.file)
        return Step("snapshot", s.line, t[-1].value, "html" if html_snapshot else "txt")
    if (len(t) == 9 and words(t[:3], "expect", "json", "at") and t[3].kind == "STR"
            and words(t[4:8], "to", "match", "the", "snapshot") and t[8].kind == "STR"):
        if not valid_snapshot(t[8].value):
            raise EngError("Use a simple snapshot name (ASCII letters, digits, underscores or hyphens).", s.line, s.file)
        return Step("json_snapshot", s.line, t[8].value, t[3].value)
    if words(t[:1], "expect"):
        depth = 0
        for i in range(1, len(t) - 2):
            if i > 1 and depth == 0 and words(t[i:i + 2], "to", "be"):
                return Step("equal", s.line, " ".join(x.text for x in t[1:i]), " ".join(x.text for x in t[i + 2:]))
            if (i > 1 and depth == 0 and i + 3 == len(t) and words(t[i:i + 2], "to", "raise")
                    and t[-1].kind == "STR"):
                return Step("raise", s.line, " ".join(x.text for x in t[1:i]), t[-1].text)
            depth += (t[i].kind == "LP") - (t[i].kind == "RP")
    raise EngError('Write a test action like: open the "Home" screen, fill their name with "Ana", '
                   'tap "Save", or expect the popup "Saved".', s.line, s.file)


def executable_source(source, cases):
    extra = []
    locations = {}
    line = source.count("\n") + 2
    for i, case in enumerate(cases):
        for j, step in enumerate(case.steps):
            if step.kind == "equal":
                extra += [f'when someone opens "/__plain_test/{i}/{j}"',
                          f"  reply ({step.other}) as json.", f"  reply ({step.value}) as json.", "that's all."]
                for n in range(line, line + 4):
                    locations[n] = step.line
                line += 4
    return source + "\n" + "\n".join(extra), locations


def html_attr(tag, attribute):
    found = re.search(rf'\s{attribute}="([^"]*)"', tag)
    return html.unescape(found[1]) if found else ""


def form_values(page):
    fields = {}
    for tag in re.findall(r"<input\b[^>]*>", page):
        name = html_attr(tag, "name")
        kind = html_attr(tag, "type")
        if name.startswith("f-") and kind != "file" and (kind != "checkbox" or " checked" in tag):
            fields[name] = html_attr(tag, "value")
    for tag, content in re.findall(r"(<select\b[^>]*>)(.*?)</select>", page, re.S):
        options = re.findall(r"<option\b[^>]*>", content)
        if options:
            fields[html_attr(tag, "name")] = html_attr(next((o for o in options if " selected" in o), options[0]), "value")
    for tag, content in re.findall(r"(<textarea\b[^>]*>)(.*?)</textarea>", page, re.S):
        fields[html_attr(tag, "name")] = html.unescape(content)
    return fields


class Visitor:
    def __init__(self, port):
        self.port = port
        self.cookie = self.token = self.path = self.page = ""

    def request(self, path, form=None):
        if not path.startswith("/") or path.startswith("//") or any(c in path for c in "\r\n "):
            raise ValueError("The app tried to open an address outside the test site.")
        for _ in range(12):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                conn.request("GET" if form is None else "POST", path, None if form is None else urlencode(form),
                             {"Cookie": self.cookie, "X-Plain-CSRF": self.token,
                              "Content-Type": "application/x-www-form-urlencoded"})
                with conn.getresponse() as answer:
                    self.cookie = answer.getheader("Set-Cookie", self.cookie).split(";", 1)[0]
                    self.token = answer.getheader("X-Plain-CSRF", self.token)
                    body = answer.read().decode("utf-8", errors="replace")
                    if answer.status != 303:
                        if answer.status != 200:
                            raise ValueError(f"The app answered HTTP {answer.status} at {path}.")
                        return path, body
                    path = answer.getheader("Location", "")
                    if not path.startswith("/") or path.startswith("//") or any(c in path for c in "\r\n "):
                        raise ValueError("The app tried to open an address outside the test site.")
                    form = None
            finally:
                conn.close()
        raise ValueError("The app redirected too many times.")

    def open(self, path, fields=None):
        self.path, self.page = self.request(path, fields)


def describe(text):
    return json.dumps(text, ensure_ascii=False, separators=(",", ":"))


def equal_values(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(equal_values(a[key], b[key]) for key in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(equal_values(x, y) for x, y in zip(a, b))
    return a == b


def perform(visitor, case, index, snapshots):
    from .app import slug

    pending = {}
    for j, step in enumerate(case.steps):
        try:
            if step.kind == "open":
                visitor.open("/" + slug(step.value))
                pending.clear()
            elif step.kind == "fill":
                pending["f-" + slug(step.value)] = step.other
            elif step.kind == "tap":
                target = "/tap/" + slug(step.value)
                if f'formaction="{target}"' not in visitor.page:
                    raise ValueError(f"There is no {describe(step.value)} button on this screen.")
                fields = form_values(visitor.page)
                fields.update(pending)
                fields.update({"f-" + slug(k): v for k, v in step.fields.items()})
                fields["_back"] = visitor.path
                visitor.open(target, fields)
                pending.clear()
            elif step.kind == "popup":
                popup = re.search(r'<div class="popup" role="status">(.*?)</div>', visitor.page, re.S)
                got = html.unescape(popup[1]) if popup else ""
                if not popup or got != step.value:
                    raise ValueError(f"Expected popup {describe(step.value)}, got {describe(got) if popup else 'no popup'}.")
            elif step.kind == "json_snapshot":
                _, body = visitor.request(step.other)
                snapshots.check(step.value, body, "json")
            elif step.kind in ("screen", "snapshot"):
                main, end, _ = visitor.page.partition("<main>")[2].partition("</main>")
                shown = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", main)).split())
                if step.kind == "snapshot":
                    if step.other == "html":
                        if not end or not main:
                            raise ValueError("The screen did not send a main HTML element.")
                        # Exclude document metadata and replace only the server's ephemeral CSRF value.
                        marker = f'name="_csrf" value="{visitor.token}"'
                        content = main.replace(marker, 'name="_csrf" value="[csrf]"', 1) if visitor.token else main
                        snapshots.check(step.value, "<main>" + content + "</main>\n", "html")
                    else:
                        snapshots.check(step.value, shown + "\n")
                elif step.value not in shown:
                    raise ValueError(f"Expected the screen to show {describe(step.value)}, got {describe(shown)}.")
            else:
                _, result = visitor.request(f"/__plain_test/{index}/{j}")
                left, sep, right = result.partition("\n")
                if not sep:
                    raise ValueError("The test did not return both values.")
                try:
                    expected, actual = json.loads(left), json.loads(right)
                except ValueError:
                    raise ValueError("The test did not return JSON values.") from None
                if not equal_values(expected, actual):
                    raise ValueError(f"Expected {describe(expected)}, got {describe(actual)}.")
        except (OSError, ValueError, http.client.HTTPException) as err:
            return f"line {step.line}: {err}"
    return ""


def test_child(path, trace_path=None, authored_through=None, mode="branch"):
    import engc
    from .core import Builtin, Eval
    source = sys.stdin.read()
    if trace_path is None:
        program = engc.compile_source(source, path)
    else:
        program = engc.compile_source(source, path, authored_through=int(authored_through))
    program.prog[:] = [s for s in program.prog if not (isinstance(s, Eval) and isinstance(s.expr, Builtin) and s.expr.name == "https")]
    if trace_path is None:
        engc.run(program)
    else:
        from pathlib import Path
        from .app_coverage_trace import AppTrace

        with open(trace_path, "x", encoding="utf-8") as trace:
            AppTrace(program, Path(path).resolve().parent, trace, returns=mode == "return").run()


def site_address(process):
    ready = queue.Queue()

    def read():
        for line in process.stderr:
            if line.startswith("The site is running at "):
                ready.put(line.strip())
                break
        else:
            ready.put("")
        for _ in process.stderr:
            pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    return ready, reader


def literal_pair(source, cases, fixtures, update, *, setting=None):
    """Prove eligibility from every physical line, including all test bodies.

    Only literal navigation and per-visitor popups; no imports, expressions, storage, or snapshots.
    Fail closed even for harmless variations of this small source grammar.
    """
    if setting is None:
        setting = os.getenv("PLAIN_LITERAL_SCREEN_WORKERS", "")
    if setting not in ("2", "4") or len(cases) < 2 or fixtures or update is not None:
        return False
    if any(step.kind not in ("open", "screen", "tap", "popup") or (step.kind == "tap" and step.fields)
           for case in cases for step in case.steps):
        return False
    literal = r'"[A-Za-z0-9 _-]+"'
    allowed = re.compile(
        rf'on the {literal} screen|show a heading {literal}\.|test {literal}|'
        rf'open the {literal} screen\.|expect the screen to show {literal}\.|'
        rf'show a button {literal}\.|when someone taps {literal}|go to the {literal} screen\.|tap {literal}\.|'
        rf'show a popup {literal}\.|expect the popup {literal}\.|'
        r"that's all\."
    )
    return all(not line.strip(" \t") or allowed.fullmatch(line.strip(" \t"))
               for line in source.split("\n"))


def run_tests(source, path, compile_source, fixtures=(), update_snapshot=None, *, mocks=None, app_trace=None, return_trace=None, unit_return_trace=None, unit_statements=False, unit_branches=False):
    from .app import is_screen_header

    mode = "branch"
    if return_trace is not None:
        if app_trace is not None:
            raise ValueError("Select one internal app trace mode.")
        mode, app_trace = "return", return_trace
    if app_trace is not None:
        if os.name != "posix":
            raise EngError("Internal app tracing requires POSIX process termination.", 0, path)
        if update_snapshot is not None or mocks:
            raise EngError("App tracing cannot update snapshots or run mocks.", 0, path)
    code, cases = split_tests(split_sentences(source, path))
    if mocks:
        from .test_mocks import validate
        if any(is_screen_header(s.text) for s in code):
            raise EngError("Mocks require screenless tests.", 0, path)
        validate(mocks, cases, path)
    names = [step.value for case in cases for step in case.steps if step.kind in ("snapshot", "json_snapshot")]
    snapshots = Snapshots(path, update_snapshot, names)
    if app_trace is not None and (not cases or not any(is_screen_header(s.text) for s in code)):
        raise EngError("App coverage requires screens and tests.", 0, path)
    if unit_return_trace is not None and (not cases or any(is_screen_header(s.text) for s in code)):
        label = "Source" if unit_branches else "Statement" if unit_statements else "Return"
        raise EngError(f"{label} coverage requires screenless tests.", 0, path)
    if not cases:
        print("No tests found.")
        return 0
    if not any(is_screen_header(s.text) for s in code):
        if names:
            raise EngError("Screen snapshots require an app with screens.", 0, path)
        from .unit_tests import run_units
        return run_units(source, path, cases, compile_source, fixtures, mocks=mocks, return_trace=unit_return_trace, statements=unit_statements, branches=unit_branches)
    for case in cases:
        for step in case.steps:
            if step.kind == "raise":
                raise EngError("Expected errors require a test without screens.", step.line, path)
    executable, locations = executable_source(source, cases)
    try:
        compile_source(executable, path)
    except EngError as err:
        for issue in [err, *err.more]:
            if issue.file == path and issue.line in locations:
                issue.line = locations[issue.line]
        raise
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    call = "test_child(sys.argv[1])" if app_trace is None else "test_child(sys.argv[1], *sys.argv[3:])"
    command = [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[2]); "
               "from plainc.app_tests import test_child; " + call, os.path.abspath(path), root]
    scope = nullcontext()
    authored_through = str(source.count("\n") + 1) if app_trace is not None else None

    def execute(i, case):
        with (tempfile.TemporaryDirectory() if app_trace is not None else scope) as trace_dir, seeded(
                "plain-test-", fixtures, path, case.line) as working, subprocess.Popen(
                command if trace_dir is None else [*command, os.path.join(trace_dir, "trace.jsonl"), authored_through, mode],
                cwd=working, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                env=dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="1000000", PLAIN_LOG_LEVEL="off"),
                text=True) as proc:
            reader = None
            completed = False
            try:
                ready, reader = site_address(proc)
                proc.stdin.write(executable)
                proc.stdin.close()
                try:
                    startup = ready.get(timeout=15)
                except queue.Empty:
                    startup = ""
                if not startup.startswith("The site is running at http://localhost:"):
                    problem = f"line {case.line}: I couldn't start the test app over HTTP."
                else:
                    visitor = Visitor(int(startup.rsplit(":", 1)[-1]))
                    visitor.open("/")
                    problem = perform(visitor, case, i, snapshots)
                    completed = not problem
            except (OSError, ValueError, http.client.HTTPException) as err:
                problem = f"line {case.line}: {err}"
            finally:
                stopped_live = proc.poll() is None
                if stopped_live:
                    proc.kill()
                proc.wait()
                if reader is not None:
                    reader.join()
            if app_trace is not None:
                from .app_coverage_trace import read_points

                points = None
                if completed and stopped_live and proc.returncode == -signal.SIGKILL:
                    try:
                        points = read_points(os.path.join(trace_dir, "trace.jsonl"))
                    except (OSError, ValueError, TypeError):
                        pass
                app_trace(case.name, points)
        return problem

    def results():
        setting = os.getenv("PLAIN_LITERAL_SCREEN_WORKERS", "")
        if app_trace is not None or not literal_pair(source, cases, fixtures, update_snapshot, setting=setting):
            for i, case in enumerate(cases):
                yield case, execute(i, case)
            return
        from concurrent.futures import ThreadPoolExecutor
        width = int(setting)
        with ThreadPoolExecutor(max_workers=width) as pool:
            for start in range(0, len(cases), width):
                jobs = []
                for i, case in enumerate(cases[start:start + width], start):
                    try:
                        jobs.append((case, pool.submit(execute, i, case)))
                    except (OSError, RuntimeError) as err:
                        # Submission can enqueue before worker startup fails.
                        # Leaving the pool waits for work that did start; never retry it.
                        group = "paired" if width == 2 else "parallel literal-screen"
                        raise EngError(f"Could not submit a {group} app test: {err}",
                                       case.line, path) from err
                for case, job in jobs:
                    try:
                        result = job.result()
                    except OSError as err:
                        # Child launch precedes the per-process HTTP error handler.
                        result = f"line {case.line}: {err}"
                    yield case, result

    failed = 0
    for case, problem in results():
        print(f"{'FAIL' if problem else 'PASS'} {case.name}")
        if problem:
            print(f"  {problem}")
            failed += 1
    if not failed:
        try:
            snapshots.save()
        except (OSError, ValueError) as err:
            raise EngError(str(err), 0, path) from None
    print(f"{len(cases)} tests, {len(cases) - failed} passed, {failed} failed.")
    return int(failed > 0)
