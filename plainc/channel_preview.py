"""Explicit experimental typed source unit, not ordinary Plain grammar."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys

from .errors import EngError

FLAG = "PLAIN_EXPERIMENTAL_CHANNELS"
MARKER = "channel preview."
NAME = r"[a-z][a-z0-9_]*"
INTEGER = re.compile(r"-?[0-9]+")


@dataclass(frozen=True)
class ChannelUnit:
    capacity: int
    values: tuple[int, ...]

    def ir(self):
        template = (Path(__file__).parent.parent / "runtime/channel_program.llvm").read_text()
        payload = "[" + ", ".join(f"i64 {v}" for v in self.values) + "]" if self.values else "zeroinitializer"
        return template.replace("@COUNT@", str(len(self.values))).replace("@CAPACITY@", str(self.capacity)).replace("@PAYLOAD@", payload)


def candidate(src):
    return bool(src.split("\n")) and src.split("\n")[0].removesuffix("\r") == MARKER


def parse(src, file):
    """A closed source unit with lexical, uncopyable constructor authority."""
    lines = [(i, s.removesuffix("\r")) for i, s in enumerate(src.split("\n"), 1) if s.removesuffix("\r")]
    if len(lines) != 9:
        raise EngError("A channel preview unit needs exactly eight statements after its header.", 1, file)
    names = set()

    def found(index, pattern, hint):
        line, text = lines[index]
        m = re.fullmatch(pattern, text, re.ASCII)
        if not m:
            raise EngError(hint, line, file)
        return m.groups()

    def new(name, index):
        if name in names:
            raise EngError("Channel unit binding is already declared.", lines[index][0], file)
        names.add(name)

    (owner, cap) = found(1, rf"open channel ({NAME}) of numbers with capacity (-?[0-9]+)\.",
                         "Open a channel of numbers with a literal capacity.")
    new(owner, 1)
    if len(cap.lstrip("-")) > 7 or not 1 <= (capacity := int(cap)) <= 1048576:
        raise EngError("Channel capacity must be from 1 to 1048576.", lines[1][0], file)
    (tx, origin) = found(2, rf"take sender ({NAME}) from ({NAME})\.", "Declare the sender from the original channel binding.")
    if origin != owner:
        raise EngError("Declare the sender from the original channel binding.", lines[2][0], file)
    new(tx, 2)
    (rx, origin) = found(3, rf"take receiver ({NAME}) from ({NAME})\.", "Declare the receiver from the original channel binding.")
    if origin != owner:
        raise EngError("Declare the receiver from the original channel binding.", lines[3][0], file)
    new(rx, 3)
    (producer, endpoint, literal) = found(4, rf"start sender ({NAME}) from ({NAME}) with \[(.*)\]\.",
                                           "Start a sender with a literal list through its sender binding.")
    if not lines[4][1].endswith("].") or endpoint != tx:
        raise EngError("Start a sender with a literal list through its sender binding.", lines[4][0], file)
    new(producer, 4)
    values = []
    for val in literal.split(",") if literal.strip(" ") else ():
        val = val.strip(" ")
        kind = "Text" if val.startswith('"') else "Bool" if val in ("yes", "no", "true", "false") else None
        if kind:
            raise EngError(f"Expected Int channel payload, got {kind}.", lines[4][0], file)
        if not INTEGER.fullmatch(val) or len(val.lstrip("-")) > 19 or not -(1<<63) <= (n := int(val)) < 1<<63:
            raise EngError("Expected a signed 64-bit Int literal in the channel payload.", lines[4][0], file)
        values.append(n)
    if len(values) > 1048576:
        raise EngError("Channel payload list is too large.", lines[4][0], file)
    (drain, endpoint) = found(5, rf"start drain ({NAME}) from ({NAME})\.", "Start a drain from its receiver binding.")
    if endpoint != rx:
        raise EngError("Start a drain from its receiver binding.", lines[5][0], file)
    new(drain, 5)
    (wait,) = found(6, rf"wait for ({NAME})\.", "Wait for the sender before closing the channel.")
    if wait != producer:
        raise EngError("Wait for the sender before closing the channel.", lines[6][0], file)
    (close,) = found(7, rf"close channel ({NAME})\.", "Only the original channel binding may close it.")
    if close != owner:
        raise EngError("Only the original channel binding may close it.", lines[7][0], file)
    (show,) = found(8, rf"say drained ({NAME})\.", "Read the drain result after closing the channel.")
    if show != drain:
        raise EngError("Read the drain result after closing the channel.", lines[8][0], file)
    return ChannelUnit(capacity, tuple(values))


def cli(src, path, cmd, args, as_json, profile):
    """Returns None for ordinary files; no changes to their parser."""
    if os.environ.get(FLAG) != "1" or not candidate(src):
        return None
    if not sys.platform.startswith("linux") or profile is not None or os.environ.get("PLAIN_LIST_PROFILE_LINE"):
        raise EngError("Channel preview requires an uninstrumented native Linux console build.", 0, path)
    if os.environ.get("PLAIN_EXPERIMENTAL_NESTED_CANCEL", "0") != "0":
        raise EngError("Channel units do not use the nested cancellation preview.", 0, path)
    unit = parse(src, path)
    if cmd == "check":
        import json
        print(json.dumps({"ok": True, "file": os.path.basename(path)}) if as_json else f"{os.path.basename(path)}: no problems found.")
    elif cmd == "ir":
        print(unit.ir(), end="")
    elif cmd == "build":
        from .llvm import build_channel_ir
        if args and (len(args) != 2 or args[0] != "-o"):
            raise EngError("Channel preview build supports only the -o option.", 0, path)
        out = args[1] if args else os.path.splitext(path)[0]
        build_channel_ir(unit.ir(), out)
        print(f"built {out}")
    else:
        raise EngError("Channel preview supports check, ir, and build; execute the built file to run it.", 0, path)
    return 0
