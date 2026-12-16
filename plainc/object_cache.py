"""Opt-in private Linux cache for application objects. Never caches the final link."""
import hashlib
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tempfile


LIMIT = 64 * 1024 * 1024


def private_root():
    raw = os.environ.get("PLAIN_OBJECT_CACHE")
    if not raw or sys.platform != "linux":
        return None
    root = Path(raw)
    if not root.is_absolute() or root.resolve(strict=True) != root:
        return None
    uid = os.geteuid()
    for parent in root.parents:
        st = parent.lstat()
        if st.st_uid not in (0, uid) or (st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX):
            return None
    st = root.lstat()
    if stat.S_ISDIR(st.st_mode) and st.st_uid == uid and stat.S_IMODE(st.st_mode) == 0o700:
        return root


def digest(parts):
    h = hashlib.sha256()
    for part in parts:
        data = part if isinstance(part, bytes) else os.fsencode(part)
        h.update(len(data).to_bytes(8, "big"))
        h.update(data)
    return h.hexdigest()


def object_bytes(data):
    return (20 <= len(data) <= LIMIT and
            (data.startswith(b"BC\xc0\xde") or
             (data.startswith(b"\x7fELF") and data[16:18] in (b"\x01\x00", b"\x00\x01"))))


def read_entry(path, key):
    try:
        st = path.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1
                or stat.S_IMODE(st.st_mode) != 0o600 or st.st_size > LIMIT + 64):
            return None
        data = path.read_bytes()
        obj = data[64:]
        if object_bytes(obj) and digest([key, obj]).encode() == data[:64]:
            return obj
    except OSError:
        pass


def publish(path, key, obj):
    if not object_bytes(obj):
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stage:
        try:
            stage.write(digest([key, obj]).encode())
            stage.write(obj)
            stage.close()
            os.replace(stage.name, path)
        finally:
            Path(stage.name).unlink(missing_ok=True)


def application_input(ll, sources, profile, flags, objs):
    """Always link from private staging, never from a file supplied by the cache."""
    try:
        root = private_root()
        if root is None or not sources:
            return ll
        selected = shutil.which("clang")
        if selected is None:
            return ll
        cc = Path(selected).absolute()
        canonical = cc.resolve(strict=True)
        version = subprocess.check_output([cc, "--version"], timeout=5)
        here = Path(__file__).parent
        parts = ["plain-py-object-v1", sys.version, platform.machine(), sys.platform, cc, canonical, canonical.read_bytes(), version,
                 profile or "default", repr(flags), repr(sources), Path(ll).read_bytes()]
        parts.extend(p.read_bytes() for p in sorted(here.glob("*.py")))
        parts.extend(Path(p).read_bytes() for p in objs)
        key = digest(parts)
        entry = root / ("py-" + key + ".objcache")
        stage = Path(ll).with_suffix(".o")
        obj = read_entry(entry, key)
        if obj is not None:
            with stage.open("xb") as f:
                f.write(obj)
            print("application object cache: hit", file=sys.stderr)
        else:
            print("application object cache: miss", file=sys.stderr)
            subprocess.run([cc, *flags[0], "-Wno-override-module", "-c", ll, "-o", stage], check=True)
            built = stage.read_bytes()
            try:
                publish(entry, key, built)
            except OSError:
                pass  # The private object is ready even when cache publication fails.
        return str(stage)
    except (OSError, RuntimeError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
        return ll  # Existing one-shot compilation is always a safe fallback.
