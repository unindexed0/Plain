"""External loopback HTTP and SQLite checks for both public native CLIs and reference run."""
import json
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import urllib.parse

# Reuse the loopback launcher/client without running that separate test suite.
from rest_api_native import Client, PY, RS, launch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "examples/apps/typed-order.eng").read_text()
GOOD = "/api/orders/12?priority=true"
BODY = b'{"reference":"parcel","parcels":3}'


def rows(where):
    with sqlite3.connect(where / "orders.db") as db:
        return db.execute("SELECT warehouse,priority,reference,parcels FROM orders ORDER BY rowid").fetchall()


def check(frontend, where, secured):
    source = SOURCE
    if secured:
        source = source.replace("A warehouse", 'The app has accounts with the roles "operator" and "member".\n\nA warehouse')
        source = source.replace('and body "order".', 'and body "order" for "operator".')
    else:
        source += '\nThe app serves "/api/cart" as a resource.\n'
    with launch(frontend, source, where) as port:
        client = Client(port)
        code, _, spec = client.call("GET", "/openapi.json")
        assert code == 200, (frontend, code, spec)
        document = json.loads(spec)
        op = document["paths"]["/api/orders/{warehouse}"]["post"]
        assert op["x-plain-access"] == ("role: operator" if secured else "session")
        assert [(p["in"], p["name"], p["schema"]["type"], p["required"]) for p in op["parameters"]] == [
            ("header", "X-Plain-CSRF", "string", True), ("path", "warehouse", "integer", True),
            ("query", "priority", "boolean", True)]
        shape = op["requestBody"]["content"]["application/json"]["schema"]
        assert shape["required"] == ["reference", "parcels"] and not shape["additionalProperties"]
        assert shape["properties"]["reference"] == {"type": "string"}
        assert shape["properties"]["parcels"]["type"] == "integer"
        if secured:
            assert client.call("POST", GOOD, BODY)[0] == 403
            member = Client(port)
            for who, visitor in (("operator", client), ("member", member)):
                assert visitor.call("GET", "/sign-up")[0] == 200
                payload = urllib.parse.urlencode({"f-newemail": who+"@example.test",
                    "f-newpassword": "local-only-example", "_back": "/sign-up"})
                assert visitor.call("POST", "/tap/create-account", payload,
                                    media="application/x-www-form-urlencoded")[0] == 303
            assert member.call("POST", GOOD, BODY)[0] == 403
            assert member.call("POST", GOOD, b"malformed")[0] == 403
        else:
            assert document["paths"]["/api/cart"]["post"]["requestBody"]["content"]["application/json"]["schema"] == {
                "type":"object","additionalProperties":True}
            assert client.call("POST", "/api/cart", b'{"parcels":"untyped still works"}')[0] == 201
        assert rows(where) == []
        bad = [
            (GOOD, b'{"reference":"parcel","parcels":"3"}', "body", "parcels"),
            (GOOD, b'{"reference":"parcel","parcels":3.0}', "body", "parcels"),
            (GOOD, b'{"reference":"parcel","parcels":1000000000000000000}', "body", "parcels"),
            (GOOD, b'{"reference":"parcel","parcels":null}', "body", "parcels"),
            (GOOD, b'{"reference":"parcel"}', "body", "parcels"),
            (GOOD, b'{"reference":"parcel","parcels":3,"warehouse":8}', "body", "warehouse"),
            ("/api/orders/wrong?priority=true", BODY, "path", "warehouse"),
            ("/api/orders/%00?priority=true", BODY, "path", "warehouse"),
            ("/api/orders/%FF?priority=true", BODY, "path", "warehouse"),
            ("/api/orders/12?priority=yes", BODY, "query", "priority"),
            ("/api/orders/12?priority=true&priority=false", BODY, "query", "priority"),
            ("/api/orders/12?priority=true&warehouse=8", BODY, "query", "warehouse"),
            ("/api/orders/12", BODY, "query", "priority"),
            ("/api/orders/12?priority=%F", BODY, "query", "priority"),
        ]
        for path, value, location, field in bad:
            got, headers, data = client.call("POST", path, value)
            assert got == 400 and headers["Content-Type"].startswith("application/json"), (frontend, path, got, data)
            assert json.loads(data) == {"error": "Invalid request field", "in": location, "field": field}, (frontend, data)
            assert rows(where) == []
        for body in (b"[]", b'{"reference":"n","parcels":1,"parcels":2}', b'{"reference":"\\u0000","parcels":1}'):
            assert client.call("POST", GOOD, body)[0] == 400
        assert client.call("POST", GOOD, b'{"reference":"' + b"x"*65536 + b'","parcels":1}')[0] == 413
        assert client.call("POST", GOOD, BODY, token=False)[0] == 403
        assert client.call("POST", GOOD, BODY, media="text/plain")[0] == 415
        assert rows(where) == []
        status, headers, data = client.call("POST", "/api/orders/%31%32?priority=tr%75e", BODY)
        assert status == 201 and json.loads(data) == {"reference":"parcel", "parcels":3}, (frontend,status,data)
        assert rows(where) == [(12, "true", "parcel", 3)]
        assert client.call("POST", GOOD, b'{"reference":"second","parcels":"4"}')[0] == 400
        assert rows(where) == [(12, "true", "parcel", 3)]
        return spec


def frontend_parity():
    def both(command, path, *extra):
        runs = [subprocess.run([*cli, command, str(path), *extra], cwd=path.parent,
                               capture_output=True, timeout=15) for cli in (PY, RS)]
        a, b = [(r.returncode, r.stdout, r.stderr) for r in runs]
        assert a == b, (command, a, b)
        return a
    with tempfile.TemporaryDirectory() as d:
        path = pathlib.Path(d) / "order.eng"
        path.write_text(SOURCE)
        for command in ("core", "ir", "explain", "check", "fmt"):
            code, _, error = both(command, path, *(["--check"] if command == "fmt" else []))
            assert code == 0, (command, error)
        cases = [
            (SOURCE.replace('path "warehouse"', 'path ""'), b"must name each path placeholder"),
            (SOURCE.replace('body "order"', 'body "missing"'), b"needs a plain, nonempty kind"),
            (SOURCE.replace('parcels (number)', 'parcels (decimal)'), b"an explicit number, text or yes/no type"),
            (SOURCE.replace('body "order".', 'body "order" for "operator".'), b"role must be declared"),
            (SOURCE + '\nwhen someone posts to "/api/orders/12", reply "shadow".\n',
             b"exactly one matching ordinary POST rule"),
            (SOURCE + '\nthe app serves "/api/orders/12" as a resource.\n',
             b"cannot overlap a generated resource"),
        ]
        owners = (ROOT / "examples/owners/dispatch.eng").read_text()
        cases.append((owners + """
a parcel has a parcels (number).
a warehouse has a warehouse (number).
the app checks "/api/orders/{warehouse}" with path "warehouse" query "" and body "parcel".
when someone posts to "/api/orders/{warehouse}", reply "this must not shadow an owner route".
""", b"cannot overlap a generated owned record route"))
        for bad, problem in cases:
            path.write_text(bad)
            code, out, err = both("check", path)
            assert code != 0 and problem in out + err, (problem, out, err)
        assert not (path.parent / "plain.lock").exists()
    print("Both frontends: exact Core, LLVM, explain, fmt, check and 7 invalid diagnostics; no lock change")


def main():
    docs = []
    for frontend in ("python", "rust", "reference"):
        if os.environ.get("TYPED_FRONTEND", "all") not in ("all",frontend):
            continue
        specs = []
        for secured in (False, True):
            with tempfile.TemporaryDirectory() as d:
                specs.append(check(frontend,pathlib.Path(d),secured))
        docs.append(specs)
        print(frontend, "real HTTP 201 + SQLite, invalid body/query/path did not enter handler; roles and OpenAPI OK")
    assert all(s == docs[0] for s in docs), "OpenAPI is not byte-identical"
    if os.environ.get("TYPED_FRONTEND", "all") == "all":
        frontend_parity()


if __name__=="__main__":
    main()
