"""Assemble a same-origin bundle from known, installed jQuery distribution files."""
import hashlib
from pathlib import Path
import sys

FILES = [
    ("jquery/jquery.min.js", "03378a725b68b791419d83f47f10ff7ca5819c7d9d1dadba9edd26ef2ce588fd"),
    ("jquery-ui/ui/version.min.js", "f7004361ed6a11d36896f2a00eb92371a267f30d2795afb086f564a6ca6d4c6f"),
    ("jquery-ui/ui/keycode.min.js", "1d4cec3300b0e9aa3c8844db376e182f671ba072c85bcc2dbbe614e930261b78"),
    ("jquery-ui/ui/widgets/datepicker.min.js", "fbc983cbc67fafd2bbbe826f2dabba1db6807c09e1e3307238dc89d22908552c"),
]
HERE = Path(__file__).resolve().parent


def prepare(installed, public):
    parts = []
    for name, digest in FILES:
        data = (installed / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Unrecognized installed component file: {name}")
        parts.append(data)
    destination = public / "components" / "calendar.js"
    destination.parent.mkdir(parents=True, exist_ok=True)
    notice = (b"/*! jQuery UI Datepicker 1.13.2; OpenJS Foundation and contributors. "
              b"MIT license, see THIRD-PARTY-NOTICES.txt. */\n")
    destination.write_bytes(notice + b";\n".join([*parts, (HERE / "adapter.js").read_bytes()]))
    (destination.parent / "THIRD-PARTY-NOTICES.txt").write_bytes((HERE / "THIRD-PARTY-NOTICES.txt").read_bytes())


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), Path(sys.argv[2]))
