"""engc.py debug: run a program sentence by sentence.

Commands (also their first letter): step, next, continue, break N, delete N, show NAME, names, where,
explain, quit, help. The debugger talks on stderr; the program's own output stays on stdout. Commands
and the program's "ask" answers both come from stdin."""

import os
import sys

from .core import FuncDef
from .errors import EngError
from .interpreter import ExitSignal, Interpreter
from .values import fmt

HELP = """step (s)       run the next sentence, going into commands and functions
next (n)       run the next sentence, running commands and functions it calls in one go
continue (c)   run until a stopping place or the end
break N (b N)  stop at line N; delete N takes it away
show NAME      the value of a name (also: print, p)
names          every name and its value here
where          the commands and functions that are running
explain        how the compiler read this sentence
quit (q)       stop the program"""


class Debugger:
    def __init__(self, program, inp=sys.stdin, out=sys.stderr):
        self.program = program
        self.inp, self.out = inp, out
        self.main = program.file
        self.breaks = set()
        self.mode, self.depth = "step", 0
        with open(program.file, encoding="utf-8") as f:
            self.source = f.read().split("\n")
        from .explain import explain
        self.readings = {}
        here = True
        for row in explain(program.prog, program.types, program.file).split("\n"):
            if " | " not in row:
                here = row[:-1] == os.path.basename(program.file)
            elif here:
                n, text = row.split(" | ", 1)
                self.readings.setdefault(int(n), []).append(text)
        self.interp = None

    def say(self, text):
        self.out.write(text + "\n")
        self.out.flush()

    def ours(self, s):
        return (getattr(s, "file", "") or self.main) == self.main

    def at(self, s, depth):
        """Called before every sentence."""
        line = getattr(s, "line", 0)
        stop = self.mode == "step" or (self.mode == "next" and depth <= self.depth) or \
            (line in self.breaks and self.ours(s))
        if not stop or not line:
            return
        where = "" if self.ours(s) else f"{os.path.basename(s.file)}, "
        text = self.source[line - 1].strip() if self.ours(s) and line <= len(self.source) else ""
        self.say(f"{where}line {line}: {text}")
        self.commands(line, depth)

    def commands(self, line, depth, failed=False):
        while True:
            self.out.write("(plain) ")
            self.out.flush()
            got = self.inp.readline()
            if not got:
                raise ExitSignal()
            words = got.split()
            if not words:
                continue
            cmd, rest = words[0].lower(), " ".join(words[1:])
            if cmd in ("s", "step") and not failed:
                self.mode = "step"
                return
            if cmd in ("n", "next") and not failed:
                self.mode, self.depth = "next", depth
                return
            if cmd in ("c", "continue") and not failed:
                self.mode = "continue"
                return
            if cmd in ("q", "quit"):
                raise ExitSignal()
            if cmd in ("b", "break", "d", "delete"):
                if not rest.isdigit():
                    self.say("Write it like: break 12")
                elif cmd in ("b", "break"):
                    self.breaks.add(int(rest))
                    self.say(f"I will stop at line {rest}.")
                else:
                    self.breaks.discard(int(rest))
                    self.say(f"I will not stop at line {rest}.")
            elif cmd in ("p", "print", "show"):
                self.show(rest.lower())
            elif cmd == "names":
                for name, value in self.visible():
                    self.say(f"{name}: {value}")
            elif cmd in ("where", "bt"):
                self.say(f"line {line}")
                for display, at, _ in reversed(self.interp.calls):
                    self.say(f"  in \"{display}\", called on line {at}")
            elif cmd == "explain":
                for text in self.readings.get(line, ["(nothing to show for this line)"]):
                    self.say(text)
            elif cmd in ("h", "help", "?"):
                self.say(HELP)
            else:
                self.say(f'I don\'t know "{cmd}". Type help to see what I understand.')

    def visible(self):
        """(name, value as printed) for the names here: the running function's own, then shared ones."""
        it, types = self.interp, self.program.types
        out = []
        if it.calls:
            func = it.calls[-1][2]
            for name, t in it.local_types.get(func, {}).items():
                if name in it.frames[-1]:
                    out.append((name, fmt(it.frames[-1][name], t)))
        for name, _, t in types.variables("global"):
            if name in it.globals and not any(n == name for n, _ in out):
                out.append((name, fmt(it.globals[name], t)))
        return out

    def show(self, name):
        for n, value in self.visible():
            if n == name or n.replace(".", "'s ") == name:
                self.say(f"{n}: {value}")
                return
        self.say(f'There is no name "{name}" here. Type names to see them all.')


def debug(program, argv=(), inp=sys.stdin, out=sys.stdout, talk=sys.stderr):
    """Run the program under the debugger; gives the exit code."""
    d = Debugger(program, inp, talk)
    it = Interpreter(program.prog, program.types, argv, out, inp)
    it.debugger = d
    d.interp = it
    d.say('Debugging. Type help to see the commands; "continue" runs the program.')
    try:
        it.run()
    except EngError as e:
        out.flush()
        d.say(e.report(os.path.basename(program.file)))
        d.say("The program stopped here. You can look at the names; quit ends it.")
        try:
            d.commands(e.line or 0, 0, failed=True)
        except ExitSignal:
            pass
        return 1
    except ExitSignal:
        pass
    out.flush()
    d.say("The program has finished.")
    return 0
