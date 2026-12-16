"""Core IR: what every English sentence turns into. Backends only see these nodes.

Statements get .line and .file attributes from the parser; expressions get .ty
from the type checker.
"""

import json
from dataclasses import dataclass, field


def _args(xs):
    return ", ".join(map(str, xs))


# ───────────── expressions ─────────────

@dataclass(eq=False)
class Num:
    value: int
    def __str__(self): return f"Int({self.value})"

@dataclass(eq=False)
class Dec:
    value: float
    def __str__(self): return f"Dec({self.value!r})"

@dataclass(eq=False)
class Text:
    value: str
    strict_error: str = ""
    def __str__(self): return f"Text({json.dumps(self.value, ensure_ascii=False)})"

@dataclass(eq=False)
class BoolLit:
    value: bool
    def __str__(self): return f"Bool({str(self.value).lower()})"

@dataclass(eq=False)
class Truth:
    def __str__(self): return "Always"

@dataclass(eq=False)
class Var:
    name: str
    display: str = ""
    scope: str = "global"     # global | local | user
    func: str = ""            # owning function for locals
    def __str__(self): return f"Var({self.name})"

@dataclass(eq=False)
class Bin:
    op: str                   # + - * / % ^
    left: object
    right: object
    def __str__(self): return f"Bin({self.op}, {self.left}, {self.right})"

@dataclass(eq=False)
class Cmp:
    op: str                   # > < >= <= == != contains starts ~=
    left: object
    right: object
    def __str__(self): return f"Cmp({self.op}, {self.left}, {self.right})"

@dataclass(eq=False)
class Logic:
    op: str                   # and / or / not
    args: list
    def __str__(self): return f"{self.op.capitalize()}({_args(self.args)})"

@dataclass(eq=False)
class Random:
    low: object
    high: object
    def __str__(self): return f"Random({self.low}, {self.high})"

@dataclass(eq=False)
class OneOf:
    items: list
    def __str__(self): return f"OneOf({_args(self.items)})"

@dataclass(eq=False)
class RandomItem:
    items: object
    def __str__(self): return f"RandomItem({self.items})"

@dataclass(eq=False)
class Concat:
    parts: list
    def __str__(self): return f"Concat({_args(self.parts)})"

@dataclass(eq=False)
class ListLit:
    items: list
    def __str__(self): return f"List({_args(self.items)})"

@dataclass(eq=False)
class EmptyMap:
    def __str__(self): return "Table()"

@dataclass(eq=False)
class Index:
    container: object
    index: object             # None means the last item
    def __str__(self): return f"Item({'last' if self.index is None else self.index}, {self.container})"

@dataclass(eq=False)
class Slice:
    container: object
    start: object
    end: object
    def __str__(self): return f"Items({self.start}, {self.end}, {self.container})"

@dataclass(eq=False)
class Lookup:
    table: object
    key: object
    or_zero: bool = False     # a missing key reads as zero / empty instead of failing
    def __str__(self): return f"Lookup({self.table}, {self.key})"

@dataclass(eq=False)
class Builtin:
    name: str
    args: list
    def __str__(self): return f"{self.name}({_args(self.args)})"

@dataclass(eq=False)
class Call:
    func: object              # FuncSig
    args: list
    def __str__(self): return f"Call({self.func.name}{', ' if self.args else ''}{_args(self.args)})"

@dataclass(eq=False)
class KindInfo:
    """A kind of thing declared with "a book has a title, an author and a year"."""
    name: str                 # "book"
    display: str
    fields: list              # field keys in order: ["title", "author", "year"]
    field_display: dict       # key -> words as written: {"first_name": "first name"}
    id: int = 0
    line: int = 0
    file: str = ""
    field_specs: dict = field(default_factory=dict)   # key -> type written in brackets, or a kind's name
    parent: str = ""          # "a dog is a kind of animal": the kind it is a kind of
    own: list = field(default_factory=list)   # the fields written for this kind itself
    required_fields: set = field(default_factory=set)
    members: list = field(default_factory=list)   # "a shape is either a circle or a square": circle, square

@dataclass(eq=False)
class IsKind:
    """pet is a dog: the thing is of that kind, or of a kind of it."""
    expr: object
    kind: object              # KindInfo
    def __str__(self): return f"IsKind({self.expr}, {self.kind.name})"

@dataclass(eq=False)
class New:
    kind: object              # KindInfo
    inits: list               # (field key, expression)
    def __str__(self):
        inits = ", ".join(f"{k}={v}" for k, v in self.inits)
        return f"New({self.kind.name}{', ' if inits else ''}{inits})"

@dataclass(eq=False)
class Field:
    obj: object
    field: str                # field key
    display: str = ""
    def __str__(self): return f"Field({self.obj}, {self.field})"

@dataclass(eq=False)
class Nothing:
    def __str__(self): return "Nothing"

@dataclass(eq=False)
class FromJson:
    """text as a list of books: JSON read straight into a type."""
    expr: object
    spec: tuple               # ("int",) ("float",) ("text",) ("bool",) ("kind", KindInfo) ("list", s) ("table", s)
    def __str__(self): return f"FromJson({self.expr}, {spec_words(self.spec)})"


def spec_words(spec):
    if spec[0] == "list":
        return f"a list of {spec_words(spec[1])}"
    if spec[0] == "table":
        return f"a table of {spec_words(spec[1])}"
    if spec[0] == "kind":
        return spec[1].name
    if spec[0] == "money":
        return f"money in {spec[1]}"
    if spec[0] == "maybe":
        return f"{spec_words(spec[1])} or nothing"
    return {"int": "numbers", "float": "decimals", "text": "texts", "bool": "yes/no values",
            "ratio": "exact numbers"}[spec[0]]

def spec_phrase(spec):
    """The type in words, as one value: a number, text, a book, a list of decimals."""
    if spec[0] in ("list", "table"):
        inner = spec[1][1].name + "s" if spec[1][0] == "kind" else spec_words(spec[1])
        return f"a {spec[0]} of {inner}"
    if spec[0] == "kind":
        return ("an " if spec[1].name[0] in "aeiou" else "a ") + spec[1].name
    if spec[0] == "money":
        return f"money in {spec[1]}"
    if spec[0] == "maybe":
        return f"{spec_phrase(spec[1])} or nothing"
    return {"int": "a whole number", "float": "a decimal", "text": "text", "bool": "yes or no",
            "ratio": "an exact number"}[spec[0]]

@dataclass(eq=False)
class ErrorText:
    def __str__(self): return "Error"

@dataclass(eq=False)
class Comprehension:
    """every book in the books where ...  /  the title of book for every book in the books"""
    var: object
    items: object
    expr: object = None       # None keeps the items themselves
    cond: object = None
    def __str__(self):
        return (f"Each({self.var}, {self.items}" + (f", {self.expr}" if self.expr is not None else "") +
                (f", where {self.cond}" if self.cond is not None else "") + ")")

@dataclass(eq=False)
class BestBy:
    """the book in the books with the largest year"""
    var: object
    items: object
    key: object
    largest: bool = True
    def __str__(self): return f"{'Largest' if self.largest else 'Smallest'}By({self.var}, {self.items}, {self.key})"

@dataclass(eq=False)
class Lambda:
    """a function that turns x into x times 2: a function as a value.

    Names from outside that the body uses are copied when the function value is made:
    captures holds (the name inside the function, the value outside it)."""
    name: str                 # unique: "fn.<file>.<line>.<place>"
    params: list
    body: object
    captures: list = field(default_factory=list)
    def __str__(self): return f"Lambda({', '.join(self.params)}; {self.body})"

@dataclass(eq=False)
class Apply:
    """f applied to 5"""
    fn: object
    args: list
    def __str__(self): return f"Apply({self.fn}, {_args(self.args)})"

@dataclass(eq=False)
class Foreign:
    """the C function "cbrt" from "m" taking a decimal and giving back a decimal: a function value that calls
    into a C library, or (lang "Python") into a Python function, with values passed as JSON."""
    name: str                 # unique: "ffi.<file>.<line>.<place>"
    lang: str                 # "C" | "Python"
    symbol: str               # "cbrt", "statistics.median"
    library: str              # "m" ("" for the C library itself)
    params: list              # specs of the values it takes
    ret: tuple                # spec of what it gives back
    def __str__(self):
        return (f"Foreign({self.lang}, {json.dumps(self.symbol)}, {json.dumps(self.library)}; "
                f"{', '.join(spec_words(p) for p in self.params)} -> {spec_words(self.ret)})")

@dataclass(eq=False)
class ToMoney:
    """5 dollars, 19.99 euros: an amount of money, kept exactly in its smallest unit (cents, currency subunits)."""
    expr: object
    currency: str             # "usd"
    name: str = ""            # "dollars"
    digits: int = 2           # places after the point
    def __str__(self): return f"Money({self.expr}, {self.currency})"

@dataclass(eq=False)
class Parallel:
    """E for every x in L [where C], at the same time: each item worked out in its own thread.

    value and keep are function values of the item (None: keep the item itself / keep every item)."""
    items: object
    value: object = None
    keep: object = None
    def __str__(self):
        return (f"Parallel({self.items}" + (f", {self.value}" if self.value is not None else "") +
                (f", where {self.keep}" if self.keep is not None else "") + ")")

@dataclass(eq=False)
class Background:
    """E, in the background: worked out in its own thread while the program goes on.
    work is a function value of no values; what it uses from outside is copied when it starts."""
    work: object
    def __str__(self): return f"Background({self.work})"

@dataclass(eq=False)
class Await:
    """the result of job: waits for background work to finish and gives its value."""
    job: object
    def __str__(self): return f"Await({self.job})"

@dataclass(eq=False)
class Msg:
    def __str__(self): return "Message"

@dataclass(eq=False)
class Name:
    def __str__(self): return "SenderName"

@dataclass(eq=False)
class MsgNum:
    def __str__(self): return "MessageNumber"

@dataclass(eq=False)
class IsNum:
    def __str__(self): return "MessageIsNumber"


# ───────────── statements ─────────────

def dump_body(body, ind):
    return [l for s in body for l in s.dump(ind + "  ")]


@dataclass(eq=False)
class Assign:
    target: object            # Var | Index | Lookup
    expr: object
    def dump(self, ind): return [f"{ind}Assign({self.target}, {self.expr})"]

@dataclass(eq=False)
class AddTo:
    target: object
    expr: object
    create: bool = False      # the name did not exist before this sentence
    kind: str = ""            # num | list | text, decided by the type checker
    def dump(self, ind): return [f"{ind}AddTo({self.target}, {self.expr})"]

@dataclass(eq=False)
class Print:
    parts: list
    def dump(self, ind): return [f"{ind}Print({_args(self.parts)})"]

@dataclass(eq=False)
class WriteFile:
    path: object
    parts: list
    append: bool
    def dump(self, ind): return [f"{ind}{'AppendFile' if self.append else 'WriteFile'}({self.path}, {_args(self.parts)})"]

@dataclass(eq=False)
class Reply:
    parts: list
    buttons: list = field(default_factory=list)
    def dump(self, ind):
        b = f" Buttons({_args(self.buttons)})" if self.buttons else ""
        return [f"{ind}Reply({_args(self.parts)}){b}"]

@dataclass(eq=False)
class Repeat:
    count: object
    body: list = field(default_factory=list)
    def dump(self, ind): return [f"{ind}Repeat({self.count})"] + dump_body(self.body, ind)

@dataclass(eq=False)
class While:
    cond: object
    body: list = field(default_factory=list)
    def dump(self, ind): return [f"{ind}While({self.cond})"] + dump_body(self.body, ind)

@dataclass(eq=False)
class ForEach:
    var: object
    items: object
    body: list = field(default_factory=list)
    def dump(self, ind): return [f"{ind}ForEach({self.var}, {self.items})"] + dump_body(self.body, ind)

@dataclass(eq=False)
class ForRange:
    var: object
    start: object
    end: object
    body: list = field(default_factory=list)
    down: bool = False     # counts down: "from 10 to 1" with written numbers, or "from n down to 1"
    def dump(self, ind):
        return [f"{ind}ForRange({self.var}, {self.start}, {self.end}{', down' if self.down else ''})"] + \
            dump_body(self.body, ind)

@dataclass(eq=False)
class If:
    cond: object
    then: list = field(default_factory=list)
    else_: list = None
    def dump(self, ind):
        lines = [f"{ind}If({self.cond})"] + dump_body(self.then, ind)
        if self.else_ is not None:
            lines += [f"{ind}Else"] + dump_body(self.else_, ind)
        return lines

@dataclass(eq=False)
class Break:
    def dump(self, ind): return [f"{ind}Break"]

@dataclass(eq=False)
class Continue:
    def dump(self, ind): return [f"{ind}Continue"]

@dataclass(eq=False)
class Exit:
    def dump(self, ind): return [f"{ind}Exit"]

@dataclass(eq=False)
class Return:
    expr: object = None
    def dump(self, ind): return [f"{ind}Return({self.expr if self.expr is not None else ''})"]

@dataclass(eq=False)
class RemoveValue:
    items: object
    value: object
    def dump(self, ind): return [f"{ind}RemoveValue({self.items}, {self.value})"]

@dataclass(eq=False)
class RemoveAt:
    items: object
    index: object
    def dump(self, ind): return [f"{ind}RemoveAt({self.items}, {self.index})"]

@dataclass(eq=False)
class RemoveKey:
    table: object
    key: object
    def dump(self, ind): return [f"{ind}RemoveKey({self.table}, {self.key})"]

@dataclass(eq=False)
class CopyFile:
    args: list  # source, destination, block size, optional limit
    def dump(self, ind): return [f"{ind}CopyFile({_args(self.args)})"]

@dataclass(eq=False)
class DeleteFile:
    path: object
    def dump(self, ind): return [f"{ind}DeleteFile({self.path})"]

@dataclass(eq=False)
class Sort:
    items: object
    var: object = None        # with a key: the name each item gets while its key is worked out
    key: object = None
    descending: bool = False
    def dump(self, ind):
        key = f", by {self.key}" if self.key is not None else ""
        return [f"{ind}Sort({self.items}{key}{', descending' if self.descending else ''})"]

@dataclass(eq=False)
class Eval:
    """Work something out for what it does: wait, run a command, send a request."""
    expr: object
    def dump(self, ind): return [f"{ind}Do({self.expr})"]

@dataclass(eq=False)
class Try:
    body: list = field(default_factory=list)
    handler: list = None      # what to do if something goes wrong; None ignores the error
    def dump(self, ind):
        lines = [f"{ind}Try"] + dump_body(self.body, ind)
        if self.handler is not None:
            lines += [f"{ind}OnError"] + dump_body(self.handler, ind)
        return lines

@dataclass(eq=False)
class Fail:
    parts: list
    kind: str = ""            # fail with "..." as "payment": the sort of error, for "the error kind"
    def dump(self, ind):
        return [f"{ind}Fail({_args(self.parts)}{', as ' + json.dumps(self.kind) if self.kind else ''})"]

@dataclass(eq=False)
class Reverse:
    items: object
    def dump(self, ind): return [f"{ind}Reverse({self.items})"]

@dataclass(eq=False)
class Ask:
    prompt: object
    target: object            # Var
    def dump(self, ind): return [f"{ind}Ask({self.prompt}, {self.target})"]

@dataclass(eq=False)
class CallStmt:
    call: object
    def dump(self, ind): return [f"{ind}{self.call}"]

@dataclass(eq=False)
class Persist:
    path: object
    def dump(self, ind): return [f"{ind}Persist({self.path})"]

@dataclass(eq=False)
class Handler:
    cond: object
    body: list = field(default_factory=list)
    def dump(self, ind): return [f"{ind}OnMessage({self.cond})"] + dump_body(self.body, ind)

@dataclass(eq=False)
class FuncDef:
    sig: object
    def dump(self, ind):
        params = ", ".join(self.sig.params)
        kind = "Function" if self.sig.returns else "Command"
        return [f"{ind}{kind}({self.sig.name}{': ' if params else ''}{params})"] + dump_body(self.sig.body, ind)


@dataclass(eq=False)
class FuncSig:
    name: str                 # unique internal name, e.g. "area_of_and"
    display: str              # the header as written, for messages
    pattern: list             # ("lit", kind, value) | ("param", name)
    params: list
    returns: bool             # "to find ..." gives back a value
    line: int = 0
    file: str = ""
    body: list = field(default_factory=list)
    uses_bot: bool = False
    param_kinds: dict = field(default_factory=dict)   # parameter -> KindInfo ("to describe a book")
    origin: object = None     # for a copy of a generic function: the function it was made from
    member_of: str = ""       # one version of a family ("to describe a dog"): the name of the family's function
    adjective: bool = False   # "a number is even if ...": used only as "n is even"
    dispatch: object = None   # the family's function: (place of the value that decides, versions in order)
    part: bool = False        # "to show a shard tile for a shard": a part of an app's screens, of one's own


# Markers produced by the sentence parser while building blocks.
@dataclass(eq=False)
class End:
    pass

@dataclass(eq=False)
class ElseMark:
    stmt: object = None       # inline statement, or None when a block follows

@dataclass(eq=False)
class ErrorMark:
    stmt: object = None       # "if something goes wrong", inline or with a block

@dataclass(eq=False)
class Seq:
    stmts: list


def dump_program(prog):
    return "\n".join(l for s in prog for l in s.dump(""))


def is_bot(prog):
    return any(isinstance(s, Handler) for s in prog)


def walk_stmts(body):
    """Every statement, depth first, including nested bodies."""
    for s in body:
        yield s
        for attr in ("body", "then", "else_", "handler"):
            sub = getattr(s, attr, None)
            if isinstance(sub, list):
                yield from walk_stmts(sub)
        if isinstance(s, FuncDef):
            yield from walk_stmts(s.sig.body)


def stored_lists(prog):
    """The lists kept in a database by themselves (the app keeps shards in the database "ops.db"): remember
    everything leaves them to the database."""
    names = {s.expr.args[2].args[0].name for s in walk_stmts(prog)
             if isinstance(s, Eval) and isinstance(s.expr, Builtin) and s.expr.name == "db_keep"}
    return names | {"__rows " + n for n in names}


# ───────────── back to English, for messages ─────────────

OP_WORDS = {"+": "plus", "-": "minus", "*": "times", "/": "divided by", "%": "mod", "^": "to the power of"}
CMP_WORDS = {">": "is more than", "<": "is less than", ">=": "is at least", "<=": "is at most",
             "!=": "is not", "==": "is", "~=": "is", "contains": "contains", "starts": "starts with",
             "password": "matches the password hash", "pattern": "matches the pattern",
             "pattern_in": "contains a match for the pattern"}


# How builtins are written: "{0} rounded", "the square root of {0}" (compiler-rs has the same table).
BUILTIN_FORMS = {
    "buffer_read_int": "binary integer {1} at {2} from {0} {3}",
    "buffer_write_int": "binary integer {1} at {2} in {0} {3} with {4}",
    "buffer_read_float": "binary decimal {1} at {2} from {0} {3}",
    "buffer_write_float": "binary decimal {1} at {2} in {0} {3} with {4}",
    "c_packet": "C packet {3} from {4} with {1}, {2} and {0}",
    "buffer_set": "{0} with byte {1} set to {2}",
    "buffer_slice": "bytes {1} to {2} of {0}",
    "buffer_get": "byte {1} of {0}",
    "buffer_new": "a byte buffer of size {0}",
    "squared": "{0} squared",
    "round": "{0} rounded",
    "round_up": "{0} rounded up",
    "round_down": "{0} rounded down",
    "unicode_nfc": "unicode nfc of {0}",
    "unicode_lower": "unicode lowercase of {0}",
    "unicode_upper": "unicode uppercase of {0}",
    "unicode_grapheme_count": "unicode grapheme count of {0}",
    "upper": "{0} in uppercase",
    "path_part": "{0} as a part of an address",
    "db_indexes": "the declared indexes of the table {1} in the database {0}",
    "db_rows": "the rows of the table {1} in the database {0}",
    "db_keep": "{2} kept in the table {1} of the database {0}",
    "thousands": "{0} with thousands separators",
    "chart_value": "{0}",
    "bytes": "{0} as bytes",
    "percent": "{0} as a percent",
    "compact": "{0} in compact form",
    "lower": "{0} in lowercase",
    "trim": "{0} trimmed",
    "to_int": "{0} as a number",
    "to_float": "{0} as a decimal",
    "to_text": "{0} as text",
    "to_json": "{0} as json",
    "html": "{0} as html",
    "fill": "{0} filled with {1}",
    "join": "{0} joined with {1}",
    "split": "{0} split by {1}",
    "replace": "{0} with {1} replaced by {2}",
    "repeat_text": "{0} repeated {1} times",
    "pad": "{0} padded to {1}",
    "pad_left": "{0} padded on the left to {1}",
    "decimals": "{0} with {1} decimals",
    "position": "the position of {0} in {1}",
    "length": "the length of {0}",
    "sum": "the sum of {0}",
    "average": "the average of {0}",
    "largest": "the largest of {0}",
    "smallest": "the smallest of {0}",
    "sqrt": "the square root of {0}",
    "abs": "the absolute value of {0}",
    "words": "the words of {0}",
    "lines": "the lines of {0}",
    "letters": "the letters of {0}",
    "sin": "the sine of {0}",
    "cos": "the cosine of {0}",
    "tan": "the tangent of {0}",
    "log": "the logarithm of {0}",
    "code": "the code of {0}",
    "char": "the letter with code {0}",
    "env": "the environment variable {0}",
    "form_value": "the form field {0}",
    "form_token": "the form token",
    "visitor_zone": "their time zone",
    "https": 'the site uses HTTPS with the certificate {0} and the key {1}',
    "now": "the current time",
    "timestamp": "the current timestamp",
    "millis": "the current time in milliseconds",
    "exit_code": "the exit code",
    "request_path": "the request path",
    "request_body": "the body of the request",
    "request_header": "the header {0}",
    "web_status": "reply with status {0}",
    "web_signature": "the signature in {0} is valid with {1}",
    "arguments": "the arguments",
    "error_kind": "the error kind",
    "file_text": "the file {0}",
    "file_exists": "the file {0} exists",
    "is_number": "{0} is a number",
    "known": "{0} of {1} is known",
    "fetch": "the page at {0}",
    "post": "{0} sent to {1}",
    "redis_get": "the Redis value for {1} on {0} within {2} milliseconds",
    "redis_set": "write a Redis value {2} for {1} on {0} with TTL {3} and timeout {4} milliseconds",
    "redis_delete": "delete the Redis key {1} on {0} within {2} milliseconds",
    "fetch_with": "the page at {0}, waiting at most {1} seconds, trying {2} times",
    "post_with": "{0} sent to {1}, waiting at most {2} seconds, trying {3} times",
    "setting": "the setting {0}",
    "email": "send an email to {0} with the subject {1} saying {2}",
    "fetch_header": "the page at {0}, waiting at most {1} seconds, trying {2} times, with the header {3} set to {4}",
    "post_header": "{0} sent to {1}, waiting at most {2} seconds, trying {3} times, with the header {4} set to {5}",
    "redirect": "go to {0}",
    "new_visit": "start a new visit",
    "new_id": "a new id",
    "new_id_like": "a new id like {0}",
    "serve_files": "serve the files in the folder {0}",
    "app_name": "the app is called {0}",
    "app_piece": "the {0} of the screen with {1}",
    "run": "run {0}",
    "run_output": "the output of running {0}",
    "random_float": "a random decimal from {0} to {1}",
    "kind_name": "the kind name of {0}",
    "to_exact": "{0} exactly",
    "password_hash": "{0} hashed as a password",
    "moment_now": "the current moment",
    "seconds_after": "{1} seconds after {0}",
    "seconds_before": "{1} seconds before {0}",
    "seconds_between": "the seconds between {0} and {1}",
    "minutes_after": "{1} minutes after {0}",
    "minutes_before": "{1} minutes before {0}",
    "minutes_between": "the minutes between {0} and {1}",
    "hours_after": "{1} hours after {0}",
    "hours_before": "{1} hours before {0}",
    "hours_between": "the hours between {0} and {1}",
    "days_after": "{1} days after {0}",
    "days_before": "{1} days before {0}",
    "days_between": "the days between {0} and {1}",
    "weeks_after": "{1} weeks after {0}",
    "weeks_before": "{1} weeks before {0}",
    "weeks_between": "the weeks between {0} and {1}",
    "months_after": "{1} months after {0}",
    "months_before": "{1} months before {0}",
    "months_between": "the months between {0} and {1}",
    "years_after": "{1} years after {0}",
    "years_before": "{1} years before {0}",
    "years_between": "the years between {0} and {1}",
    "in_zone": "{0} in the time zone {1}",
    "date_format": "{0} written in the format {1}",
    "date_read": "{0} read in the format {1}",
    "json_text": "the text at the path {0} in {1}",
    "json_int": "the number at the path {0} in {1}",
    "json_float": "the decimal at the path {0} in {1}",
    "json_bool": "the yes or no at the path {0} in {1}",
    "json_json": "the json at the path {0} in {1}",
    "json_items": "the items at the path {0} in {1}",
    "json_keys": "the keys at the path {0} in {1}",
    "json_shape": "the shape at the path {0} in {1}",
    "json_texts": "the texts at the path {0} in {1}",
    "json_ints": "the numbers at the path {0} in {1}",
    "json_floats": "the decimals at the path {0} in {1}",
    "or_else": "{0} defaulting to {1}",
    "pattern_all": "every match of the pattern {0} in {1}",
    "pattern_replace": "{0} with every match of the pattern {1} replaced by {2}",
    "ui_page": "a page titled {0} with {1}",
    "ui_heading": "a heading saying {0}",
    "ui_paragraph": "a paragraph saying {0}",
    "ui_button": "a button saying {0}",
    "ui_field": "a text field named {0}",
    "ui_password": "a password field named {0}",
    "ui_list": "a list showing {0}",
    "ui_link": "a link saying {0} to {1}",
    "ui_form": "a form sending to {0} with {1}",
}


def english(e, top=True):
    if isinstance(e, Num):
        return str(e.value)
    if isinstance(e, Dec):
        return repr(e.value)
    if isinstance(e, BoolLit):
        return str(e.value).lower()
    if isinstance(e, Text):
        return json.dumps(e.value, ensure_ascii=False)
    if isinstance(e, Var):
        return e.display or e.name
    if isinstance(e, Bin):
        s = f"{english(e.left, False)} {OP_WORDS[e.op]} {english(e.right, False)}"
        return s if top else f"({s})"
    if isinstance(e, Cmp):
        return f"{english(e.left)} {CMP_WORDS[e.op]} {english(e.right)}"
    if isinstance(e, Logic):
        if e.op == "not":
            return f"not ({english(e.args[0])})"
        return f" {e.op} ".join(f"({english(a)})" for a in e.args)
    if isinstance(e, Msg):
        return "the message"
    if isinstance(e, Name):
        return "their name"
    if isinstance(e, MsgNum):
        return "the number they sent"
    if isinstance(e, Random):
        return f"a random number from {english(e.low)} to {english(e.high)}"
    if isinstance(e, OneOf):
        return "one of " + ", ".join(english(x) for x in e.items)
    if isinstance(e, RandomItem):
        return f"one of {english(e.items)}"
    if isinstance(e, Concat):
        s = " and then ".join(english(x) for x in e.parts)
        return s if top else f"({s})"
    if isinstance(e, ListLit):
        if not e.items:
            return "an empty list"
        s = ", ".join(english(x, len(e.items) < 2) for x in e.items)
        return s if top or len(e.items) < 2 else f"({s})"
    if isinstance(e, EmptyMap):
        return "an empty table"
    if isinstance(e, IsNum):
        return "the message is a number"
    if isinstance(e, FromJson):
        s = f"{english(e.expr, False)} as {spec_phrase(e.spec)}"
        return s if top else f"({s})"
    if isinstance(e, Index):
        return f"the last item of {english(e.container)}" if e.index is None else \
            f"item {english(e.index)} of {english(e.container)}"
    if isinstance(e, Slice):
        return f"items {english(e.start)} to {english(e.end)} of {english(e.container)}"
    if isinstance(e, Lookup):
        return f"{english(e.table)} of {english(e.key)}"
    if isinstance(e, Call):
        out, k = [], 0
        for el in e.func.pattern:
            if el[0] == "param":
                out.append(english(e.args[k], False))
                k += 1
            else:
                out.append(str(el[2]))
        s = " ".join(out)
        return s if top else f"({s})"
    if isinstance(e, Builtin):
        if e.name == "db_query" and len(e.args) >= 2:
            s = f"the query {english(e.args[1], False)} on {english(e.args[0], False)}"
            if len(e.args) > 2:
                s += " with " + ", ".join(english(a, False) for a in e.args[2:])
            return s if top else f"({s})"
        if e.name == "app_piece" and len(e.args) == 2 and isinstance(e.args[1], ListLit) and not e.args[1].items:
            return f"the {english(e.args[0], False)} of the screen"      # a part with nothing in it: "chart end"
        form = BUILTIN_FORMS.get(e.name)
        if form is not None and form.count("{") == len(e.args):
            s = form.format(*[english(a, False) for a in e.args])
            return s if top or not e.args else f"({s})"
        if len(e.args) == 1:
            return f"{e.name.replace('_', ' ')} of {english(e.args[0], False)}"
        return f"{e.name.replace('_', ' ')} of ({', '.join(english(a) for a in e.args)})"
    if isinstance(e, Field):
        return f"the {e.display or e.field} of {english(e.obj, False)}"
    if isinstance(e, New):
        if not e.inits:
            return f"a new {e.kind.display}"
        given = [f"{e.kind.field_display.get(k, k)} {english(v, False)}" for k, v in e.inits]
        s = f"a new {e.kind.display} with " + (", ".join(given[:-1]) + " and " + given[-1] if len(given) > 1 else given[0])
        return s if top else f"({s})"
    if isinstance(e, Nothing):
        return "nothing"
    if isinstance(e, ErrorText):
        return "the error"
    if isinstance(e, Comprehension):
        base = f"every {english(e.var)} in {english(e.items)}"
        if e.expr is not None:
            base = f"{english(e.expr)} for {base}"
        s = base + (f" where {english(e.cond)}" if e.cond is not None else "")
        return s if top else f"({s})"
    if isinstance(e, BestBy):
        key = english(e.key)
        return f"the {english(e.var)} in {english(e.items)} with the {'largest' if e.largest else 'smallest'} " \
               f"{key[4:] if key.startswith('the ') else key}"
    if isinstance(e, IsKind):
        return f"{english(e.expr)} is a {e.kind.name}"
    if isinstance(e, ToMoney):
        return f"{english(e.expr, False)} {e.name}"
    if isinstance(e, Foreign):
        return f'the {e.lang} function "{e.symbol}"'
    if isinstance(e, Parallel):
        lam = e.value if e.value is not None else e.keep
        base = f"every {lam.params[0]} in {english(e.items)}"
        if e.value is not None:
            base = f"{english(e.value.body)} for {base}"
        if e.keep is not None:
            base += f" where {english(e.keep.body)}"
        return base + " at the same time"
    if isinstance(e, Background):
        s = f"{english(e.work.body)}, in the background"
        return s if top else f"({s})"
    if isinstance(e, Await):
        return f"the result of {english(e.job, False)}"
    if isinstance(e, Lambda):
        s = f"a function that turns {' and '.join(e.params)} into {english(e.body)}"
        return s if top else f"({s})"
    if isinstance(e, Apply):
        s = f"{english(e.fn, False)} applied to {' and '.join(english(a, False) for a in e.args)}"
        return s if top else f"({s})"
    return str(e)


def children(e):
    """The expressions directly inside an expression, in a fixed order (compiler-rs has the same)."""
    if isinstance(e, (Bin, Cmp)):
        return [e.left, e.right]
    if isinstance(e, Random):
        return [e.low, e.high]
    if isinstance(e, Logic):
        return list(e.args)
    if isinstance(e, (OneOf, ListLit, Concat)):
        return list(e.items if not isinstance(e, Concat) else e.parts)
    if isinstance(e, Builtin):
        return list(e.args)
    if isinstance(e, RandomItem):
        return [e.items]
    if isinstance(e, (FromJson, IsKind, ToMoney)):
        return [e.expr]
    if isinstance(e, Index):
        return [e.container] + ([e.index] if e.index is not None else [])
    if isinstance(e, Slice):
        return [e.container, e.start, e.end]
    if isinstance(e, Lookup):
        return [e.table, e.key]
    if isinstance(e, Call):
        return list(e.args)
    if isinstance(e, New):
        return [x for _, x in e.inits]
    if isinstance(e, Field):
        return [e.obj]
    if isinstance(e, Comprehension):
        return [e.var, e.items] + ([e.expr] if e.expr is not None else []) + ([e.cond] if e.cond is not None else [])
    if isinstance(e, BestBy):
        return [e.var, e.items, e.key]
    if isinstance(e, Lambda):
        return [outer for _, outer in e.captures] + [e.body]
    if isinstance(e, Apply):
        return [e.fn] + list(e.args)
    if isinstance(e, Parallel):
        return [e.items] + [x for x in (e.value, e.keep) if x is not None]
    if isinstance(e, Background):
        return [e.work]
    if isinstance(e, Await):
        return [e.job]
    return []


def walk_expr(e):
    """An expression and everything inside it, depth first."""
    yield e
    for c in children(e):
        yield from walk_expr(c)


def stmt_exprs(s):
    """The expressions directly inside a statement (not inside its nested statements)."""
    if isinstance(s, (Assign, AddTo)):
        return [s.target, s.expr]
    if isinstance(s, (Print, Fail)):
        return list(s.parts)
    if isinstance(s, WriteFile):
        return [s.path] + list(s.parts)
    if isinstance(s, Reply):
        return list(s.parts) + list(s.buttons)
    if isinstance(s, Repeat):
        return [s.count]
    if isinstance(s, (While, If, Handler)):
        return [s.cond]
    if isinstance(s, ForEach):
        return [s.var, s.items]
    if isinstance(s, ForRange):
        return [s.var, s.start, s.end]
    if isinstance(s, Return):
        return [s.expr] if s.expr is not None else []
    if isinstance(s, RemoveValue):
        return [s.items, s.value]
    if isinstance(s, RemoveAt):
        return [s.items, s.index]
    if isinstance(s, RemoveKey):
        return [s.table, s.key]
    if isinstance(s, CopyFile): return s.args
    if isinstance(s, (DeleteFile, Persist)):
        return [s.path]
    if isinstance(s, (Eval, Reverse)):
        return [s.expr if isinstance(s, Eval) else s.items]
    if isinstance(s, CallStmt):
        return [s.call]
    if isinstance(s, Sort):
        return [s.items] + ([s.var] if s.var is not None else []) + ([s.key] if s.key is not None else [])
    if isinstance(s, Ask):
        return [s.prompt, s.target]
    return []


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
PERIODS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800}


def is_job(s):
    """every 5 minutes, …: work a site does on a schedule (a Handler whose condition is Builtin "every")."""
    return isinstance(s, Handler) and isinstance(s.cond, Builtin) and s.cond.name == "every"


def job_timing(cond):
    """(seconds between runs, the second of the day it runs at or -1, the weekday 0 Monday … 6 Sunday or -1)."""
    n, unit, at = cond.args[0].value, cond.args[1].value, cond.args[2].value
    second = -1
    if at:
        p = [int(x) for x in at.split(":")]
        second = p[0] * 3600 + p[1] * 60 + (p[2] if len(p) > 2 else 0)
    if unit in WEEKDAYS:
        return 604800, second, WEEKDAYS.index(unit)
    return n * PERIODS[unit], second, -1


def job_first_run(timing, now):
    """When a job first runs after now (seconds since 1970, UTC); runtime/web.c works it out the same way."""
    every, at, weekday = timing
    if at < 0 and weekday < 0:
        return now + every
    day = int(now) // 86400 * 86400
    t = day + max(at, 0)
    if weekday >= 0:
        t += (weekday - (int(now) // 86400 + 3) % 7) % 7 * 86400     # 1970-01-01 was a Thursday
        if t <= now:
            t += 7 * 86400
    elif t <= now:
        t += 86400
    return t


def job_words(cond):
    """every 5 minutes, every day at 03:00, every monday at 09:00"""
    n, unit, at = cond.args[0].value, cond.args[1].value, cond.args[2].value
    s = f"every {unit}" if n == 1 else f"every {n} {unit}s"
    return s + (f" at {at}" if at else "")


def is_as_one(s):
    """do the following as one change: a Try whose handler undoes what its body changed and fails again."""
    return isinstance(s, Try) and s.handler is not None and len(s.handler) == 1 and isinstance(s.handler[0], Eval) \
        and isinstance(s.handler[0].expr, Builtin) and s.handler[0].expr.name in ("as_one_undo", "indexed_undo")


def as_one_names(body, prog, func):
    """The names whose values a change made as one keeps, to put back if it fails: every name it mentions (of its
    own function, the program's and the visitor's), and the program's and the visitor's names that the functions
    it calls mention. Whatever the block can change is reached from these: things, lists and tables are put back
    in place, so other names holding the same ones see them as they were."""
    out, seen, funcs, lams = [], set(), set(), [False]

    def var(v, own):
        if v.scope in ("global", "user") or (own and v.scope == "local" and func in (None, v.func)):
            key = (v.scope, v.name, v.func if v.scope == "local" else "")
            if key not in seen:
                seen.add(key)
                out.append(v)

    def stmts(body, own):
        for s in walk_stmts(body):
            for top in stmt_exprs(s):
                expr(top, own)

    def func_(sig):
        if sig.name not in funcs:
            funcs.add(sig.name)
            stmts(sig.body, False)
            for version, _ in (sig.dispatch[1] if sig.dispatch else []):
                func_(version)

    def expr(e, own):
        for x in walk_expr(e):
            if isinstance(x, Var):
                var(x, own)
            elif isinstance(x, Call):
                func_(x.func)
            elif isinstance(x, Apply) and not lams[0]:
                lams[0] = True
                for lam in lambdas_in(prog):
                    expr(lam.body, False)

    stmts(body, True)
    return out


def free_reads(e, name):
    """Whether an expression reads the program's name (not one that "every x in …" gives its own value to)."""
    if isinstance(e, Var):
        return e.name == name and e.scope == "global"
    if isinstance(e, (Comprehension, BestBy)) and isinstance(e.var, Var) and e.var.name == name:
        return free_reads(e.items, name)
    return any(free_reads(c, name) for c in children(e))


def read_before_set(body, name, done=False):
    """Whether a rule's statements may read the program's name before giving it a value of their own: (may read,
    surely set at the end)."""
    for s in body:
        reads = lambda *es: not done and any(free_reads(e, name) for e in es if e is not None)
        if isinstance(s, Assign) and isinstance(s.target, Var) and s.target.name == name:
            if reads(s.expr):
                return True, done
            done = True
        elif isinstance(s, (ForEach, ForRange)):
            bound = isinstance(s.var, Var) and s.var.name == name
            if reads(*([s.items] if isinstance(s, ForEach) else [s.start, s.end])):
                return True, done
            if read_before_set(s.body, name, done or bound)[0]:
                return True, done
        elif isinstance(s, If):
            if reads(s.cond):
                return True, done
            bad, a = read_before_set(s.then, name, done)
            if bad:
                return True, done
            bad, b = read_before_set(s.else_ or [], name, done)
            if bad:
                return True, done
            done = a and b
        elif isinstance(s, (While, Repeat)):
            if reads(s.cond if isinstance(s, While) else s.count) or read_before_set(s.body, name, done)[0]:
                return True, done
        elif isinstance(s, Try):
            if read_before_set(s.body, name, done)[0] or read_before_set(s.handler or [], name, done)[0]:
                return True, done
        elif isinstance(s, Sort) and isinstance(s.var, Var) and s.var.name == name:
            if reads(s.items):
                return True, done
        elif reads(*stmt_exprs(s)):
            return True, done
    return False, done


def rule_temporaries(prog):
    """The program's names that are a rule's own: used only in rules (no sentence outside them, no function), and
    in each rule given a value before they are read. Each request gets its own, so rules can run at the same time."""
    def mentioned(stmts):
        out = []
        for s in walk_stmts(stmts):
            for top in stmt_exprs(s):
                for e in walk_expr(top):
                    if isinstance(e, Var) and e.scope == "global" and e.name not in out:
                        out.append(e.name)
        return out
    handlers = [s for s in prog if isinstance(s, Handler) and not is_job(s)]
    outside = set(mentioned([s for s in prog if not isinstance(s, (Handler, FuncDef)) or is_job(s)]))
    for s in prog:
        if isinstance(s, FuncDef):
            outside |= set(mentioned(s.sig.body))
    names = []
    for h in handlers:
        for n in mentioned(h.body):
            if n not in names:
                names.append(n)
    return [n for n in names if n not in outside and not any(
        n in mentioned(h.body) and read_before_set(h.body, n)[0] for h in handlers)]


FRESH = (ListLit, EmptyMap, Comprehension, New)


def rule_kinds(prog, temps):
    """What each rule of a site may change, so rules can run at the same time: 0 nothing outside the request,
    1 only the visitor's own values, 2 what visitors share (or something outside the program: files, commands).
    Lists, tables and things can be held by several names, so changing one in place counts as changing what is
    shared, unless it was made fresh in the same rule or function."""
    temps = set(temps)
    memo = {}

    def fresh(stmts, names):
        """Of the names, those given only new lists, tables and things in these statements."""
        ok = set(names)
        for s in walk_stmts(stmts):
            if isinstance(s, Assign) and isinstance(s.target, Var) and not isinstance(s.expr, FRESH):
                ok.discard(s.target.name)
            if isinstance(s, (ForEach, ForRange, Sort)) and isinstance(s.var, Var):
                ok.discard(s.var.name)
            for top in stmt_exprs(s):
                for e in walk_expr(top):
                    if isinstance(e, (Comprehension, BestBy)) and isinstance(e.var, Var):
                        ok.discard(e.var.name)
        return ok

    def body_kind(stmts, own, made):
        """own(v): the name is the rule's or the function's own; made: own names holding only fresh values."""
        level = 0

        def assign(v):
            if not isinstance(v, Var):
                return 2
            if v.scope == "user":
                return 1
            return 0 if own(v) else 2

        def in_place(e):
            return 0 if isinstance(e, Var) and own(e) and e.name in made else 2

        def target(t):
            if isinstance(t, Var):
                return assign(t)
            if isinstance(t, Index):
                return in_place(t.container)
            if isinstance(t, Lookup):
                return in_place(t.table)
            return in_place(t.obj) if isinstance(t, Field) else 2

        def expr(e):
            k = 0
            for x in walk_expr(e):
                if isinstance(x, (Comprehension, BestBy)):
                    k = max(k, assign(x.var))
                elif isinstance(x, Call):
                    k = max(k, func_kind(x.func))
                elif isinstance(x, Apply):
                    k = max(k, func_kind(None))
                elif isinstance(x, Foreign):
                    k = 2
                elif isinstance(x, Builtin) and x.name in ("run", "run_output", "indexed_undo"):
                    k = 2
                elif isinstance(x, Builtin) and x.name == "new_visit":
                    k = max(k, 1)
            return k

        for s in walk_stmts(stmts):
            if isinstance(s, (CopyFile, WriteFile, DeleteFile, Persist, Exit, Ask)):
                return 2
            if isinstance(s, Assign):
                level = max(level, target(s.target))
            elif isinstance(s, AddTo):
                level = max(level, in_place(s.target) if s.kind == "list" else target(s.target))
            elif isinstance(s, (RemoveValue, RemoveAt, Reverse)):
                level = max(level, in_place(s.items))
            elif isinstance(s, RemoveKey):
                level = max(level, in_place(s.table))
            elif isinstance(s, Sort):
                level = max(level, in_place(s.items), assign(s.var) if s.var is not None else 0)
            elif isinstance(s, (ForEach, ForRange)):
                level = max(level, assign(s.var))
            for top in stmt_exprs(s):
                level = max(level, expr(top))
            if level == 2:
                return 2
        return level

    def func_kind(sig):
        """A function's: what any of its versions may change. None: any function value of the program."""
        key = sig.name if sig is not None else ""
        if key in memo:
            return memo[key]
        memo[key] = 0               # a function that calls itself is judged by the rest of its body
        if sig is None:
            k = 0
            for lam in lambdas_in(prog):
                k = max(k, body_kind([Eval(lam.body)], lambda v, lam=lam: v.scope == "local" and v.func == lam.name,
                                     set()))
        else:
            sigs = [sig] + [m for m, _ in (sig.dispatch[1] if sig.dispatch else [])]
            k = 0
            for g in sigs:
                own = lambda v, g=g: v.scope == "local" and v.func == g.name and v.name not in g.params
                local = {e.name for s in walk_stmts(g.body) for top in stmt_exprs(s) for e in walk_expr(top)
                         if isinstance(e, Var) and own(e)}
                k = max(k, body_kind(g.body, own, fresh(g.body, local)))
        memo[key] = k
        return k

    kinds = []
    for h in [s for s in prog if isinstance(s, Handler) and not is_job(s)]:
        own = lambda v: v.scope == "global" and v.name in temps
        kinds.append(body_kind(h.body, own, fresh(h.body, temps)))
    return kinds


def foreign_in(prog):
    """Every C or Python function used in the program, once each, in a fixed order."""
    out, seen = [], set()
    for s in walk_stmts(prog):
        for top in stmt_exprs(s):
            for e in walk_expr(top):
                if isinstance(e, Foreign) and e.name not in seen:
                    seen.add(e.name)
                    out.append(e)
    return out


PY_RUNNER = ("import json, sys, importlib\n"
             "parts, err = sys.argv[1].split('.'), None\n"
             "for k in range(len(parts) - 1, -1, -1):\n"
             "    try:\n"
             "        f = importlib.import_module('.'.join(parts[:k]) or 'builtins')\n"
             "        break\n"
             "    except ImportError as e:\n"
             "        err = err or e\n"
             "for p in parts[k:]:\n"
             "    if err and not hasattr(f, p):\n"
             "        raise err\n"
             "    f = getattr(f, p)\n"
             "out, sys.stdout = sys.stdout, sys.stderr\n"
             "out.write(json.dumps(f(*json.load(sys.stdin))))\n")


def lambdas_in(prog):
    """Every function value written in the program, once each, in a fixed order."""
    out, seen = [], set()
    for s in walk_stmts(prog):
        for top in stmt_exprs(s):
            for e in walk_expr(top):
                if isinstance(e, Lambda) and e.name not in seen:
                    seen.add(e.name)
                    out.append(e)
    return out


def clone_body(body, old_name, new_name):
    """A fresh copy of a function body for one use of a generic function.

    Functions and kinds are shared, not copied; types from earlier checks are dropped;
    local variables move to the new function's name."""
    from dataclasses import fields as dc_fields, is_dataclass
    import copy

    def walk(x):
        if isinstance(x, list):
            return [walk(i) for i in x]
        if isinstance(x, tuple):
            return tuple(walk(i) for i in x)
        if not is_dataclass(x) or isinstance(x, (FuncSig, KindInfo)):
            return x
        new = copy.copy(x)
        for f in dc_fields(x):
            setattr(new, f.name, walk(getattr(x, f.name)))
        new.__dict__.pop("ty", None)
        if isinstance(new, Var) and new.func == old_name:
            new.func = new_name
        elif isinstance(new, Var) and new.func.startswith("fn."):
            new.func = f"{new.func}.{new_name}"       # a function value inside the copy gets its own name
        if isinstance(new, Lambda):
            new.name = f"{new.name}.{new_name}"
        return new
    return walk(body)
