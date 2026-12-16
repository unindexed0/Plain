"""Closed typed graph for the private mixed preview; never bypass a rejection."""
from collections import Counter
import re
from plainc import core as C

class Ineligible(ValueError):
    pass

def check(ok, why):
    if not ok:
        raise Ineligible(why)

def preflight(src):
    # No imports, named foreign code, computed words, or compiler file access.
    # This guards the parsing step, not the effect proof.
    forms=(
        r'a note has a name and a code\.',
        r'the app keeps notes in the database "notes\.db"\.',
        r'on the "[A-Za-z0-9 -]+" screen', r'that\x27s all\.',
        r'show a (?:button|heading) "[A-Za-z0-9 -]+"\.',
        r'say the contents of the file "state\.txt"\.',
        r'for every note in the notes, show a card with the name of note\.',
        r'when someone taps "[A-Za-z0-9 -]+"',
        r'add a new note with name "[A-Za-z0-9 -]+" and code "[A-Za-z0-9 -]+" to the notes\.',
        r'write "[A-Za-z0-9 -]+" to the file "state\.txt"\.',
    )
    for line in src.splitlines():
        line=line.strip(" \t")
        check(not line or any(re.fullmatch(f,line) for f in forms), "source outside finite preview syntax")

def attest(program):
    check(not program.funcs.sigs, "function definitions are not admitted")
    effects=Counter()
    def walk(x):
        t=type(x)
        if t is list:
            for item in x: walk(item)
        elif x is None or t in (C.Text,C.Num):
            return
        elif t is C.Var:
            check((x.scope,x.name) in {("global","notes"),("global","__rows notes"),
                  ("user","their.__popup"),("global","note"),("local","note")},
                  "unexpected variable")
        elif t is C.Builtin:
            a=x.args
            if x.name in ("db_rows","db_keep"):
                check(len(a)==(2 if x.name=="db_rows" else 3) and
                      all(type(y) is C.Text for y in a[:2]) and
                      [y.value for y in a[:2]]==["notes.db","notes"],"unbound DB effect")
                if len(a)==3:
                    check(type(a[2]) is C.Builtin and a[2].name=="to_json" and len(a[2].args)==1
                          and type(a[2].args[0]) is C.Var and a[2].args[0].name=="notes","unknown keep payload")
                effects[x.name]+=1
            elif x.name=="file_text":
                check(len(a)==1 and type(a[0]) is C.Text and a[0].value=="state.txt","unbound file read")
                effects[x.name]+=1
            elif x.name=="app_piece":
                check(len(a)==2 and type(a[0]) is C.Text and a[0].value in
                      {"page start","page end","heading","button","screen name","text","card"},
                      "unknown app operation")
            else:
                check(x.name in {"web_is","web_csrf","redirect","web_status","to_json"},"unapproved builtin "+x.name)
            walk(a)
        elif t is C.New:
            check(x.kind.name=="note" and {k for k,_ in x.inits}=={"name","code"},"unexpected note constructor")
            walk([v for _,v in x.inits])
        elif t is C.WriteFile:
            check(not x.append and type(x.path) is C.Text and x.path.value=="state.txt" and
                  all(type(v) is C.Text for v in x.parts),"unbound file write")
            effects["file_write"]+=1
            walk(x.parts)
        else:
            # Explicit field traversal. All other checked Core nodes, including
            # calls, imports, persistence and external query, fail closed.
            shapes={
                C.Assign: "target expr", C.Eval:"expr", C.Reply:"parts buttons",
                C.Handler:"cond body", C.If:"cond then else_", C.Cmp:"left right",
                C.FromJson:"expr", C.ForEach:"var items body",
                C.AddTo:"target expr", C.Concat:"parts",
                C.ListLit:"items", C.Field:"obj",
            }
            check(t in shapes, "unapproved typed node "+t.__name__)
            for field in shapes[t].split():
                check(hasattr(x,field),"unrecognized Core shape "+t.__name__+"."+field)
                walk(getattr(x,field))
    walk(program.prog)
    check(effects["db_rows"]==1 and effects["db_keep"]>=2 and effects["file_text"] and effects["file_write"],
          "each preview capability needs an authored effect")
    return effects
