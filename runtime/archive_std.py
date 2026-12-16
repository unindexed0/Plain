"""Plain archive worker; only standard library formats, no implicit extraction."""
import ctypes
from contextlib import contextmanager
import gzip
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile

CHUNK = 65536
INPUT_MAX = 64 * 1024 * 1024
PACK_MAX = 32 * 1024 * 1024
ENTRIES = 4096


def name_parts(name):
    if type(name) is not str or not name or len(name.encode("utf-8")) > 1024 or "\\" in name or ":" in name:
        raise ValueError("Invalid archive member name.")
    parts = name.split("/")
    if len(parts) > 32 or any(p in ("", ".", "..") or any(ord(c) < 32 or ord(c) == 127 for c in p) for p in parts):
        raise ValueError("Invalid archive member name.")
    return parts


def flat_target(target):
    path = Path(target)
    if not str(target) or path.name in ("", ".", ".."):
        raise ValueError("Choose a new output path.")
    return path.absolute()


@contextmanager
def source(path, *, bounded=True):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or (bounded and meta.st_size > INPUT_MAX):
            raise ValueError("Expected a regular input file within the archive input limit.")
        yield stream, meta.st_size


@contextmanager
def output_file(target):
    path = flat_target(target)
    fd, stage = tempfile.mkstemp(prefix=".plain-archive-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            yield out
        # Atomic no-replace publication, including when target is a link.
        os.link(stage, path, follow_symlinks=False)
    finally:
        os.unlink(stage)


def publish_dir(stage, target):
    # Python's os.rename can replace an empty existing directory. Require
    # the Linux no-replace primitive instead of a racy exists/rename pair.
    fn = ctypes.CDLL(None, use_errno=True).renameat2
    fn.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    fn.restype = ctypes.c_int
    if fn(-100, os.fsencode(stage), -100, os.fsencode(target), 1) != 0:
        raise OSError(ctypes.get_errno(), "Cannot publish a new extraction directory.")


def limit_of(limit):
    if type(limit) is not int or not 0 <= limit <= 2**63 - 1:
        raise ValueError("The archive output limit must be a non-negative byte count.")
    return limit


def copy(source, target, limit):
    total = 0
    while True:
        block = source.read(min(CHUNK, limit - total + 1))
        if not block:
            return total
        if len(block) > limit - total:
            raise ValueError("Archive output limit exceeded.")
        if target.write(block) != len(block):
            raise OSError("Short archive output write.")
        total += len(block)


def stored_name(raw, directory):
    result = raw[:-1] if directory and raw.endswith("/") else raw
    name_parts(result)
    return result


def members(container, fmt):
    seen = set()
    records = []
    entries = container.infolist() if fmt == "zip" else container
    for item in entries:
        if len(records) >= ENTRIES:
            raise ValueError("Too many archive entries.")
        if fmt == "zip":
            directory = item.is_dir()
            mode = stat.S_IFMT(item.external_attr >> 16) if item.create_system == 3 else 0
            if mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG) or item.flag_bits & 1:
                raise ValueError("Unsupported archive entry kind.")
            if item.orig_filename != item.filename:
                raise ValueError("Invalid archive member name.")
            size = item.file_size
        else:
            directory = item.isdir()
            if item.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE) or item.sparse is not None:
                raise ValueError("Unsupported archive entry kind.")
            size = item.size
        if size < 0 or directory and size:
            raise ValueError("Invalid archive member size.")
        name = stored_name(item.filename if fmt == "zip" else item.name, directory)
        if name in seen:
            raise ValueError("Duplicate archive member name.")
        seen.add(name)
        records.append((name, directory, size, item))
    files = {n for n, d, _, _ in records if not d}
    for n, _, _, _ in records:
        if any(p.as_posix() in files for p in Path(n).parents):
            raise ValueError("Conflicting archive member names.")
    return records


@contextmanager
def read_archive(path, fmt):
    with source(path) as (stream, _):
        with (zipfile.ZipFile(stream) if fmt == "zip" else tarfile.open(fileobj=stream, mode="r:")) as container:
            yield container


def names(path, fmt):
    with read_archive(path, fmt) as archive:
        return sorted(n for n, _, _, _ in members(archive, fmt))


def extract(path, target, limit, fmt):
    limit = limit_of(limit)
    target = flat_target(target)
    with read_archive(path, fmt) as archive:
        records = members(archive, fmt)
        if sum(size for _, _, size, _ in records) > limit:
            raise ValueError("Archive output limit exceeded.")
        stage = Path(tempfile.mkdtemp(prefix=".plain-archive-", dir=target.parent))
        try:
            for name, directory, size, item in records:
                dst = stage.joinpath(*name_parts(name))
                if directory:
                    dst.mkdir(parents=True, exist_ok=True)
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                with (archive.open(item) if fmt == "zip" else archive.extractfile(item)) as inp, dst.open("xb") as out:
                    n = copy(inp, out, min(limit, size))
                    if n != size:
                        raise ValueError("Invalid archive member size.")
                    limit -= n
            publish_dir(stage, target)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    return sorted(n for n, _, _, _ in records)


def create(root, filenames, target, fmt):
    if type(filenames) is not list or len(filenames) > ENTRIES:
        raise ValueError("Choose a bounded list of archive member names.")
    for name in filenames:
        name_parts(name)
    if len(set(filenames)) != len(filenames):
        raise ValueError("Duplicate archive member name.")
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Choose an input directory.")
    total = 0
    with output_file(target) as file:
        with (zipfile.ZipFile(file, "w", compression=zipfile.ZIP_DEFLATED)
              if fmt == "zip" else tarfile.open(fileobj=file, mode="w:", format=tarfile.PAX_FORMAT)) as archive:
            for name in filenames:
                path = root.joinpath(*name_parts(name))
                if path.resolve(strict=True) != path:
                    raise ValueError("Archive input paths must not use symbolic links.")
                with source(path) as (inp, size):
                    total += size
                    if total > PACK_MAX:
                        raise ValueError("Archive input limit exceeded.")
                    if fmt == "zip":
                        with archive.open(name, "w") as member:
                            if copy(inp, member, size) != size:
                                raise ValueError("Archive input changed.")
                    else:
                        member = tarfile.TarInfo(name)
                        member.size, member.mode = size, 0o600
                        archive.addfile(member, inp)
    return sorted(filenames)


def compress(path, target):
    with source(path) as (inp, size), output_file(target) as out:
        if size > PACK_MAX:
            raise ValueError("Archive input limit exceeded.")
        with gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0) as compressed:
            return copy(inp, compressed, size)


def decompress(path, target, limit):
    limit = limit_of(limit)
    with source(path) as (inp, size), output_file(target) as out:
        if not size:
            raise ValueError("Invalid GZIP input.")
        with gzip.GzipFile(fileobj=inp, mode="rb") as compressed:
            return copy(compressed, out, limit)


def main():
    if not sys.platform.startswith("linux"):
        raise ValueError("Plain archive operations need Linux.")
    funcs = {"gzip_compress": compress, "gzip_decompress": decompress}
    symbol = sys.argv[1].removeprefix("_plain_std_archive.")
    args = json.load(sys.stdin)
    if symbol in funcs:
        result = funcs[symbol](*args)
    else:
        fmt, _, op = symbol.partition("_")
        if fmt not in ("zip", "tar") or op not in ("create", "names", "extract"):
            raise ValueError("Unknown Plain archive operation.")
        result = {"create": create, "names": names, "extract": extract}[op](*args, fmt=fmt)
    sys.stdout.write(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    try:
        main()
    except FileExistsError:
        sys.exit("Archive output already exists.")
    except (OSError, ValueError, RuntimeError, EOFError, tarfile.TarError, zipfile.BadZipFile) as err:
        sys.exit(str(err).splitlines()[0] if str(err) else "Invalid archive input.")
