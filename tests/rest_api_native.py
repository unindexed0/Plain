"""Actual HTTP from a client to both native CLIs and Python's reference run."""
import concurrent.futures
import contextlib
import http.client
import json
import os
import pathlib
import re
import select
import subprocess
import sys
import tempfile
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[1]
PY = [sys.executable, "-B", str(ROOT / "engc.py")]
RS = [str(pathlib.Path(sys.argv[1]).resolve())]
SOURCE = (ROOT / "examples/apps/rest-order.eng").read_text()
ADDRESS = "/api/order"
REAL = os.environ.get("REST_FRONTEND", "all")


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""
        self.csrf = ""

    def call(self, method, path=ADDRESS, body=None, token=True, media="application/json"):
        headers = {"Cookie": self.cookie} if self.cookie else {}
        if token and self.csrf:
            headers["X-Plain-CSRF"] = self.csrf
        if body is not None:
            headers["Content-Type"] = media
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
            data = r.read()
            cookie = r.getheader("Set-Cookie")
            if cookie:
                self.cookie = cookie.split(";", 1)[0]
            self.csrf = r.getheader("X-Plain-CSRF") or self.csrf
            return r.status, r.headers, data
        finally:
            conn.close()


@contextlib.contextmanager
def launch(frontend, source, where, extra_env=None):
    src = where / "order.eng"
    src.write_text(source)
    env = {**os.environ, "PORT": "0", "PLAIN_WEB_EXIT_AFTER": "256",
           "PLAIN_WEB_THREADS": "3", "PLAIN_NO_UPDATE_CHECK": "1"}
    env.pop("PLAIN_EXPERIMENTAL_CHANNELS", None)
    env.update(extra_env or {})
    if frontend == "reference":
        cmd = [*PY, "run", str(src)]
    else:
        exe = where / "app"
        proc = subprocess.run([*(PY if frontend == "python" else RS), "build", str(src), "-o", str(exe)],
                              cwd=where, env=env, capture_output=True, timeout=50)
        assert proc.returncode == 0, (frontend, proc.stderr)
        cmd = [str(exe)]
    p = subprocess.Popen(cmd, cwd=where, env=env, stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert select.select([p.stderr], [], [], 6)[0], frontend
        line = p.stderr.readline()
        port = re.search(rb"site is running at http://localhost:(\d+)", line)
        assert port, (frontend, line, p.poll())
        yield int(port[1])
    finally:
        if p.poll() is None:
            p.terminate()
        try:
            p.communicate(timeout=7)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()


def exercise(frontend, where):
    with launch(frontend, SOURCE, where) as port:
        a, b = Client(port), Client(port)
        status, _, data = a.call("GET", "/openapi.json")
        assert status == 200
        docs = json.loads(data)["paths"][ADDRESS]
        assert set(docs) == {"get", "post", "put", "patch", "delete"}

        def expect(method, code, data, body=None, **kwargs):
            got, hdr, raw = a.call(method, body=body, **kwargs)
            assert got == code, (frontend, method, code, got, raw)
            assert hdr["Cache-Control"] == "no-store"
            assert (json.loads(raw) if raw else None) == data, (frontend, method, raw)
            assert str(code) in docs[method.lower()]["responses"]
            return hdr

        expect("GET", 404, {"error": "Not found"})
        expect("POST", 403, {"error": "Forbidden"}, b'{"id":1}', token=False)
        expect("POST", 415, {"error": "Expected application/json"}, b'{}', media="text/plain")
        for bad in (b'[]', b'{"a":1,}', b'{"a":1}junk', b'{"a":1,"\\u0061":2}',
                    b'{"a":{"x": [}', b'{"a":"\\uD800"}', b'{"a":1}\x00'):
            expect("POST", 400, {"error": "Expected a valid JSON object"}, bad)
        expect("POST", 413, {"error": "JSON object too large"}, b'{"a":"' + b'x' * 65536 + b'"}')
        obj = {"id": 1, "items": ["pencil"], "status": "new"}
        h = expect("POST", 201, obj, json.dumps(obj))
        assert h["Location"] == ADDRESS
        expect("POST", 409, {"error": "Already exists"}, b'{}')
        assert b.call("GET")[0] == 404
        saved = b.csrf
        b.csrf = a.csrf
        assert b.call("POST", body=b'{}')[0] == 403
        b.csrf = saved
        expect("GET", 200, obj)
        replacement = {"id": 1, "status": "paid", "details": {"count": 2}}
        expect("PUT", 200, replacement, json.dumps(replacement))
        expect("PATCH", 400, {"error": "Expected a valid JSON object"}, b'{"bad":}')
        expect("GET", 200, replacement)
        patched = {**replacement, "status": "shipped", "tracking": None}
        expect("PATCH", 200, patched, b'{"status":"shipped","tracking":null}')
        expect("GET", 200, patched)
        assert a.call("OPTIONS")[0] == 405
        assert a.call("OPTIONS")[1]["Allow"] == "GET, POST, PUT, PATCH, DELETE"
        expect("DELETE", 204, None)
        assert "content" not in docs["delete"]["responses"]["204"]
        expect("GET", 404, {"error": "Not found"})
        expect("DELETE", 404, {"error": "Not found"})
        def create(value):
            clone = Client(port)
            clone.cookie, clone.csrf = a.cookie, a.csrf
            return clone.call("POST", body=json.dumps({"racer": value}))[0]
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(create, (1, 2))) == [201, 409]
        code, _, result = a.call("GET")
        assert code == 200 and json.loads(result)["racer"] in (1, 2)
        return docs


def roles(frontend, where):
    source = SOURCE.replace("The app serves", 'The app has accounts with the roles "operator" and "member".\nThe app serves').replace("as a resource.", 'as a resource for "operator".')
    with launch(frontend, source, where) as port:
        operator, member = Client(port), Client(port)
        for caller in (operator, member):
            assert caller.call("GET")[0] == 403
            assert caller.call("POST", body=b'{}')[0] == 403
        for caller, who in [(operator, "operator"), (member, "member")]:
            status, _, page = caller.call("GET", "/sign-up")
            assert status == 200, (frontend, page)
            signup = urllib.parse.urlencode({"f-newemail": who + "@example.test", "f-newpassword": "local-only-example", "_back": "/sign-up"})
            got, _, payload = caller.call("POST", "/tap/create-account", signup, media="application/x-www-form-urlencoded")
            assert got == 303, (frontend, got, payload)
        assert operator.call("GET")[0] == 404
        assert operator.call("POST", body=b'{"status":"owned"}')[0] == 201
        assert member.call("GET")[0] == 403
        assert member.call("PATCH", body=b'{"status":"forged"}')[0] == 403
        assert operator.call("GET")[2] == b'{"status":"owned"}'


if __name__ == "__main__":
    results = []
    for frontend in ("python", "rust", "reference"):
        if REAL not in ("all", frontend):
            continue
        with tempfile.TemporaryDirectory() as d:
            results.append(exercise(frontend, pathlib.Path(d)))
        with tempfile.TemporaryDirectory() as d:
            roles(frontend, pathlib.Path(d))
        print(frontend, "CRUD, documented statuses, strict JSON, session and role denial OK")
    assert all(x == results[0] for x in results)
