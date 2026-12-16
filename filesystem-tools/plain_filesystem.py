"""Extended filesystem functions for caller-owned POSIX directory trees."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import secrets
import stat

CHUNK = 65536
MAX_ENTRIES = 10000
MAX_DEPTH = 64


def components(path):
    if not isinstance(path, str) or "\x00" in path:
        raise ValueError("expected a text path")
    parts = path.split("/")
    if len(parts) > MAX_DEPTH or any(p in ("", ".", "..") for p in parts):
        raise ValueError("expected a relative path made of ordinary components")
    return parts


def check_directory(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise PermissionError("directory must be owned by the caller and not writable by group or others")


def directory_flags():
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise OSError("extended filesystem operations require POSIX directory descriptors")
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def root_slot(root):
    fd = os.open(root, directory_flags())
    try:
        check_directory(fd)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def directory_slot(root, parts):
    fd = os.dup(root)
    try:
        for name in parts:
            child = os.open(name, directory_flags(), dir_fd=fd)
            os.close(fd)
            fd = child
            check_directory(fd)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def regular_source(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("source is not a regular file")
        yield fd
    finally:
        os.close(fd)


def inspect(parent, name):
    st = os.stat(name, dir_fd=parent, follow_symlinks=False)
    kind = ("file" if stat.S_ISREG(st.st_mode) else "directory" if stat.S_ISDIR(st.st_mode)
            else "link" if stat.S_ISLNK(st.st_mode) else "other")
    return {"kind": kind, "bytes": st.st_size if kind == "file" else None,
            "modified": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()}


def walk(root, parts):
    result = []

    def visit(fd, prefix):
        with os.scandir(fd) as entries:
            names = []
            for entry in entries:
                names.append(entry.name)
                if len(names) + len(result) > MAX_ENTRIES:
                    raise ValueError("directory walk exceeds the entry limit")
        for name in sorted(names):
            path = prefix + [name]
            item = inspect(fd, name)
            item["path"] = "/".join(path)
            result.append(item)
            if len(result) > MAX_ENTRIES or len(path) > MAX_DEPTH:
                raise ValueError("directory walk exceeds the depth or entry limit")
            if item["kind"] == "directory":
                with directory_slot(fd, [name]) as child:
                    visit(child, path)

    with directory_slot(root, parts) as start:
        visit(start, parts)
    return result


def target_absent(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise FileExistsError("destination already exists")


def write_all(fd, data):
    rest = memoryview(data)
    while rest:
        written = os.write(fd, rest)
        if written <= 0:
            raise OSError("file write made no progress")
        rest = rest[written:]


def publish_from(source, parent, destination, replace):
    # This is the commit point for an exclusive, stable directory/name slot.
    # The caller, not a precheck, supplies exclusive coordination over these slots.
    name = ".plain-stage-" + secrets.token_hex(16)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    committed = False
    stage_present = True
    try:
        try:
            while block := os.read(source, CHUNK):
                write_all(fd, block)
            os.fsync(fd)
        finally:
            os.close(fd)
        if replace:
            os.replace(name, destination, src_dir_fd=parent, dst_dir_fd=parent)
            stage_present = False
        else:
            os.link(name, destination, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
        committed = True
    finally:
        if stage_present:
            try:
                os.unlink(name, dir_fd=parent)
            except FileNotFoundError:
                pass
            except OSError:
                if not committed:
                    raise


def operate(action, root, first, second):
    if action == "join":
        parts = components(first) + components(second)
        if len(parts) > MAX_DEPTH:
            raise ValueError("joined path exceeds the depth limit")
        return "/".join(parts)
    left = components(first) if first else []
    right = components(second) if second else []
    with root_slot(root) as fd:
        if action == "walk":
            return json.dumps(walk(fd, left), ensure_ascii=True)
        if not left:
            raise ValueError("expected a named source")
        with directory_slot(fd, left[:-1]) as source:
            if action == "metadata":
                return json.dumps(inspect(source, left[-1]), ensure_ascii=True)
            if action not in ("copy", "move", "replace") or not right or left == right:
                raise ValueError("expected distinct named source and destination paths")
            with directory_slot(fd, right[:-1]) as target, regular_source(source, left[-1]) as contents:
                if action == "move":
                    target_absent(target, right[-1])
                    os.rename(left[-1], right[-1], src_dir_fd=source, dst_dir_fd=target)
                elif action == "copy":
                    publish_from(contents, target, right[-1], False)
                else:
                    if inspect(target, right[-1])["kind"] != "file":
                        raise ValueError("replacement requires an existing regular file destination")
                    publish_from(contents, target, right[-1], True)
    return "ok"


def request(args):
    action, root, first, second = args
    try:
        return operate(action, root, first, second)
    except (OSError, ValueError) as e:
        # Report caller-supplied names, not random staging names.
        detail = (e.strerror or str(e)) if isinstance(e, OSError) else str(e)
        raise ValueError(f"{action}: {json.dumps(first)} to {json.dumps(second)}: {detail}") from None
