"""Apps: the description of a product is its code.

    the app is called "Fit".
    the app uses a dark theme with the accent color neon green.
    the navigation bar has "Dashboard" and "Add Workout".
    on the "Dashboard" screen
      show a heading "Welcome back," and then their nickname.
    that's all.
    when someone taps "Save Workout"
      ...
    that's all.

The parser reads these sentences into markers (a Handler whose condition is app_screen / app_tap / app_start, an
Eval of app_show / app_goto), and lower() turns them into the rules of a site: a screen is a page, a tap is a form
sent to its own address. So an app runs the same way in the interpreter and in native programs, and the only new
thing at run time is how the parts are drawn (values.app_piece, runtime/web.c: pl_app_piece).
The app section of compiler-rs/src/parser.rs does exactly the same."""

import difflib
import os
import re

from .core import (Assign, Bin, Break, Builtin, Call, CallStmt, Cmp, Comprehension, Concat, Dec, Eval, Field, ForEach, FromJson,
                   ForRange, FuncDef, Handler, If, RemoveKey, RemoveValue, ListLit, Lookup, Logic, Num, Print, Repeat, Reply, Text, Try, Var, While, stmt_exprs, walk_expr,
                   walk_stmts)
from .errors import EngError

# The accent colors an app can name, and the color of text on them.
ACCENTS = {"neon green": ("#39ff14", "#000000"), "green": ("#22c55e", "#000000"), "lime": ("#84cc16", "#000000"),
           "teal": ("#14b8a6", "#000000"), "cyan": ("#06b6d4", "#000000"), "blue": ("#3b82f6", "#ffffff"),
           "indigo": ("#6366f1", "#ffffff"), "purple": ("#a855f7", "#ffffff"), "pink": ("#ec4899", "#ffffff"),
           "red": ("#ef4444", "#ffffff"), "orange": ("#f97316", "#000000"), "amber": ("#f59e0b", "#000000"),
           "yellow": ("#eab308", "#000000"),
           "gray": ("#6b7280", "#ffffff"), "black": ("#111111", "#ffffff"), "white": ("#ffffff", "#000000"),
           "violet": ("#8b5cf6", "#ffffff"), "fuchsia": ("#d946ef", "#ffffff"), "rose": ("#f43f5e", "#ffffff"),
           "crimson": ("#dc2626", "#ffffff"), "coral": ("#fb7185", "#000000"), "sky": ("#0ea5e9", "#000000"),
           "navy": ("#1e40af", "#ffffff"), "emerald": ("#10b981", "#000000"), "mint": ("#2dd4bf", "#000000"),
           "slate": ("#64748b", "#ffffff")}

# Words people use for a color, and the accent color nearest to each.
COLOR_WORDS = {"azure": "blue", "charcoal": "black", "cobalt": "blue", "gold": "yellow", "golden": "yellow",
               "grey": "gray", "jade": "emerald", "lavender": "violet", "magenta": "fuchsia", "olive": "lime",
               "ruby": "crimson", "salmon": "coral", "sapphire": "blue", "scarlet": "red", "silver": "slate",
               "turquoise": "teal"}

# How an app can look besides its colors: "the app uses glass cards", "a compact layout", "sharp corners", a font.
CARDS = ("glass", "outlined", "flat")
LAYOUTS = ("compact", "spacious")
FONTS = {"serif": "var(--serif)", "monospace": "var(--mono)", "mono": "var(--mono)", "rounded": "var(--rounded)",
         "system": ""}
LOOK_HELP = ('Write it like: the app uses a dark theme with the accent color blue, the app uses glass cards (or outlined '
             'or flat), a compact layout (or spacious), sharp corners, the font "Inter" (or a serif, monospace or '
             'rounded font), the style "style.css", or: the app uses the full width.')


def close(word, pool):
    """The name in pool written almost like word, if there is one."""
    got = difflib.get_close_matches(word, sorted(pool), n=1, cutoff=0.7)
    return got[0] if got else None


def did_you_mean(word, pool):
    c = close(word, pool)
    return f' Did you mean "{c}"?' if c else ""


def nearest_color(words):
    for w in reversed(words):
        if w in COLOR_WORDS:
            return COLOR_WORDS[w]
    whole = close(" ".join(words), ACCENTS)
    if whole:
        return whole
    for w in reversed(words):        # electric violett -> violet
        near = close(w, ACCENTS)
        if near:
            return near
    return None


# The parts a screen can show: "show a ..." followed by one of these words.
PIECES = ("repeater", "heading", "title", "card", "progress", "stat", "picture", "link", "button", "box", "choice", "popup",
          "table", "roster", "routemap")
ICON_PIECES = ("heading", "title", "card", "stat", "link", "button")     # the parts that can have an icon
PIECE_LIST = ("heading, title, card, table, progress ring, stat, picture, link, button, text box, number box, "
              "decimal box, password box, choice and popup; any other text is shown with show or say")


def is_screen_header(text):
    """on the "Dashboard" screen"""
    m = re.match(r'\s*on\s+(?:the\s+)?"[^"]*"\s+screen\b', text, re.IGNORECASE)
    return m is not None


def slug(name):
    out = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return out or "screen"


def ink_for(hex6):
    """Black or white text, whichever reads better on the color."""
    r, g, b = int(hex6[1:3], 16), int(hex6[3:5], 16), int(hex6[5:7], 16)
    return "#000000" if 299 * r + 587 * g + 114 * b > 150000 else "#ffffff"


def new_app():
    return {"name": "", "theme": "light", "accent": "#3b82f6", "ink": "#ffffff", "style": "", "component script": "", "nav": [], "line": 0,
            "wide": False, "tables": 0, "badges": {}, "cards": "", "layout": "", "corners": "", "font": "", "nav icons": {},
            "keeps": {}, "stored": {}, "accounts": None, "email links": False, "only": []}


def heading_of(words):
    """The title of a column from a field's name: "shardId" -> "Shard id", "iops" -> "Iops"."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", words).lower()
    return spaced[:1].upper() + spaced[1:]


def is_empty_test(c):
    """their shards are empty (or the number of items in their shards is 0)."""
    return (isinstance(c, Cmp) and c.op == "==" and isinstance(c.left, Builtin) and c.left.name == "length" and
            isinstance(c.right, Num) and c.right.value == 0)


def is_app_marker(e, name):
    return isinstance(e, Builtin) and e.name == name


# ── reading the sentences of an app (called from Parser.sentence) ──

def app_sentence(p, toks):
    """A sentence about the app as a whole, a screen, a tap or a part; None if it is not one. The settings return
    the string "done" (they make no statement)."""
    from .parser import is_word, strip_commas, split_top
    app = p.app
    k = [t.kind for t in toks]
    if len(toks) >= 2 and is_word(toks[0], "app") and is_word(toks[1], "declares"):
        how = 'Write it like: the app declares a unique index for "orders" on "organization" and "number".'
        unique = len(toks) > 2 and is_word(toks[2], "unique")
        at = 2 + unique
        if (len(toks) < at + 5 or not is_word(toks[at], "index") or not is_word(toks[at + 1], "for")
                or k[at + 2] != "STR" or not is_word(toks[at + 3], "on")):
            p.err(how)
        columns = split_top(toks[at + 4:], ("AND", "COMMA"))
        if any(len(part) != 1 or part[0].kind != "STR" for part in columns):
            p.err(how)
        return p.at(Eval(Builtin("app_index", [Text(toks[at + 2].value), Text("unique" if unique else ""),
                                                *[Text(part[0].value) for part in columns]])))
    if len(toks) >= 3 and is_word(toks[0], "app") and is_word(toks[1], "opens") and is_word(toks[2], "websocket"):
        if (len(toks) not in (6, 8) or [t.value for t in toks[3:5]] != ["room", "at"] or k[5] != "STR"
                or (len(toks) == 8 and (toks[6].value != "for" or k[7] != "STR" or not toks[7].value))):
            p.err('Write it like: the app opens a WebSocket room at "/ws/updates".')
        address = toks[5].value
        if len(address) >= 192 or not re.fullmatch(r"/ws(?:/[a-zA-Z0-9_-]+)+", address):
            p.err("A WebSocket room needs a literal /ws/ address shorter than 192 characters.")
        return p.at(Eval(Builtin("app_socket", [Text(address), Text(toks[7].value if len(toks) == 8 else "")])))
    if len(toks) > 4 and [t.value for t in toks[:2]] == ["app", "serves"] and toks[4].value == "owned":
        help_text = ('Write it like: the app serves "/api/orders" as owned "orders" keyed by "code" '
                     'owned by "courier" editing "status".')
        workspace = (len(toks) in (19, 21) and [t.value for t in toks[-5:-2]] == ["in", "workspace", "field"]
                     and k[-2:] == ["STR","STR"])
        tenant, grants = [t.value for t in toks[-2:]] if workspace else ("","")
        if workspace:
            toks, k = toks[:-5], k[:-5]
        if (len(toks) not in (14, 16)
                or [toks[i].value for i in (3,6,7,9,10,12)] != ["as","keyed","by","owned","by","editing"]
                or any(k[i] != "STR" for i in (2,5,8,11,13))
                or (len(toks) == 16 and (toks[14].value != "for" or k[15] != "STR" or not toks[15].value))):
            p.err(help_text)
        path, records, key, owner, edit = [toks[i].value for i in (2,5,8,11,13)]
        if (not re.fullmatch(r"/api/[a-zA-Z0-9_-]+", path)
                or any(not re.fullmatch(r"[a-z][a-z0-9_]*", x) for x in (records,key,owner,edit))
                or len({key,owner,edit}) != 3):
            p.err(help_text)
        role = toks[15].value if len(toks)==16 else ""
        args = [path,records,key,owner,edit,role]
        if workspace:
            if not role or tenant in (key,owner,edit) or not re.fullmatch(r"[a-z][a-z0-9_]*", tenant):
                p.err("Workspace records need a distinct text field and a declared edit role.")
            args.extend((tenant,grants))
        return p.at(Eval(Builtin("app_owned", [Text(x) for x in args])))
    if len(toks) >= 2 and is_word(toks[0], "app") and is_word(toks[1], "checks"):
        if (len(toks) not in (11, 13) or any(k[i] != "STR" for i in (2, 5, 7, 10))
                or [toks[i].value for i in (3, 4, 6, 8, 9)] != ["with", "path", "query", "and", "body"]
                or (len(toks) == 13 and (toks[11].value != "for" or k[12] != "STR" or not toks[12].value))):
            p.err('Write it like: the app checks "/api/order/{id}" with path "order path" query "order query" and body "order body".')
        args = [Text(toks[i].value) for i in (2, 5, 7, 10)]
        return p.at(Eval(Builtin("app_typed", args + [Text(toks[12].value if len(toks) == 13 else "")])))
    if len(toks) >= 2 and is_word(toks[0], "app") and is_word(toks[1], "documents"):
        if (len(toks) != 5 or not is_word(toks[2], "api") or not is_word(toks[3], "version")
                or k[4] != "STR" or not re.fullmatch(r"v[1-9][0-9]*", toks[4].value)):
            p.err('Write it like: the app documents API version "v1".')
        return p.at(Eval(Builtin("app_api_version", [Text(toks[4].value)])))
    if len(toks) >= 2 and is_word(toks[0], "app") and is_word(toks[1], "serves"):
        if (len(toks) not in (5, 7) or k[2] != "STR" or
                [t.value for t in toks[3:5]] != ["as", "resource"] or
                (len(toks) == 7 and (toks[5].value != "for" or k[6] != "STR" or not toks[6].value))):
            p.err('Write it like: the app serves "/api/order" as a resource.')
        path = toks[2].value
        if not re.fullmatch(r"/api(?:/[a-zA-Z0-9_-]+)+", path):
            p.err('An app API address starts with /api/ and uses letters, digits, dashes and underscores in each part.')
        return p.at(Eval(Builtin("app_rest", [Text(path), Text(toks[6].value if len(toks) == 7 else "")])))
    if len(toks) >= 2 and is_word(toks[0], "app") and is_word(toks[1], "answers"):
        if len(toks) < 6 or k[2] != "STR" or not is_word(toks[3], "with") or k[-1] != "ASJSON":
            p.err('Write it like: the app answers "/api/shards" with the shards as json.')
        path = toks[2].value
        if not re.fullmatch(r"/api(?:/[a-zA-Z0-9_-]+)+", path):
            p.err('An app API address starts with /api/ and uses letters, digits, dashes and underscores in each part.')
        value = p.one_expr(toks[4:-1])
        if not isinstance(value, Var) or value.scope not in ("global", "user"):
            p.err('An app API answers with a name the app already keeps, like the shards or their shards.')
        return p.at(Eval(Builtin("app_api", [Text(path), value])))
    if len(toks) >= 3 and is_word(toks[0], "app") and k[1] == "IS" and is_word(toks[2], "called"):
        if len(toks) != 4 or k[3] != "STR":
            p.err('Write it like: the app is called "Fit".')
        app["name"] = toks[3].value
        return p.at(Eval(Builtin("app_name", [Text(toks[3].value)])))    # the name on the home screen
    accounts = len(toks) >= 3 and is_word(toks[0], "app") and is_word(toks[1], "has") and is_word(toks[2], "accounts")
    if (len(toks) >= 2 and is_word(toks[0], "app") and k[1] == "KEEP") or accounts:     # the app keeps shards
        from .parser import USER, Tok
        kept, rest, file = [], toks[2:], None
        at = next((i for i in range(len(rest) - 1, 0, -1) if is_word(rest[i], "in")), None)
        if at is not None and is_word(rest[at + 1], "database"):      # the app keeps shards in the database "ops.db"
            where = rest[at + 2:]
            if len(where) > 1 or (where and where[0].kind != "STR"):
                p.err('Write it like: the app keeps shards in the database "ops.db" (or: in a database).')
            file = where[0].value if where else "app.db"
            rest = rest[:at]
        if accounts:                       # the app has accounts with the roles "admin" and "member"
            how = 'Write it like: the app has accounts, or: the app has accounts with the roles "admin" and "member".'
            email_links = len(rest) >= 4 and all(is_word(t, word) for t, word in zip(rest[1:4], ("with", "email", "links")))
            if email_links:
                rest = rest[:1] + rest[4:]
            roles = []
            if len(rest) > 1:
                if len(rest) < 4 or not is_word(rest[1], "with") or not is_word(rest[2], "roles", "role"):
                    p.err(how)
                for part in split_top(rest[3:], ("COMMA", "AND")):
                    if len(part) != 1 or part[0].kind != "STR" or not part[0].value.strip():
                        p.err(how)
                    if part[0].value in roles:
                        p.err(f'The role "{part[0].value}" is named twice.')
                    roles.append(part[0].value)
            if app["accounts"] is not None:
                p.err("The app has accounts once: keep one of these sentences.")
            app["accounts"] = roles or ["member"]
            app["email links"] = email_links
            rest = rest[:1]
        for part in split_top(rest, ("COMMA", "AND")):
            if not part or any(t.kind != "WORD" or t.value.startswith(USER) for t in part):
                p.err('Write it like: the app keeps shards (a list every visitor shares), or: the app keeps shards and '
                      'alerts.')
            name, said = " ".join(t.value for t in part), " ".join(t.text for t in part)
            if name in app["keeps"]:
                p.err(f'The app already keeps {said}.')
            app["keeps"][name] = said
            if file is not None:
                app["stored"][name] = file
            kept.append(p.define(Tok("WORD", name, said)))
        if not kept:
            p.err('Write it like: the app keeps shards (a list every visitor shares), or: the app keeps shards and alerts.')
        return p.at(Eval(Builtin("app_keeps", kept)))
    if len(toks) >= 2 and is_word(toks[0], "only") and any(
            is_word(t, "can") and any(is_word(u, w) for w in ("open", "tap", "press", "click"))
            for t, u in zip(toks, toks[1:])):
        # only someone signed in can open the "Today" screen / only someone whose role is "admin" can tap "Delete"
        from .parser import split_top
        how = ('Write it like: only someone signed in can open the "Today" screen, or: only someone whose role is '
               '"admin" can tap "Delete shard".')
        can = next((i for i, t in enumerate(toks) if is_word(t, "can")), None)
        if can is None or not is_word(toks[1], "someone"):
            p.err(how)
        who, what = toks[2:can], toks[can + 1:]
        roles = []
        if len(who) == 2 and is_word(who[0], "signed") and is_word(who[1], "in"):
            pass
        elif len(who) >= 4 and who[0].kind == "WHERE" and is_word(who[1], "role") and who[2].kind == "IS":
            for part in split_top(who[3:], ("COMMA", "OR")):
                if len(part) != 1 or part[0].kind != "STR":
                    p.err(how)
                roles.append(part[0].value)
        else:
            p.err(how)
        if len(what) == 3 and is_word(what[0], "open") and what[1].kind == "STR" and is_word(what[2], "screen"):
            kind = "screen"
        elif len(what) == 2 and is_word(what[0], "tap", "press", "click") and what[1].kind == "STR":
            kind = "tap"
        else:
            p.err(how)
        return p.at(Eval(Builtin("app_only", [Text(kind), Text(what[1].value)] + [Text(r) for r in roles])))
    if len(toks) >= 3 and is_word(toks[0], "app") and is_word(toks[1], "uses"):
        rest = toks[2:]
        if len(rest) == 2 and is_word(rest[0], "full") and is_word(rest[1], "width"):   # on a computer
            app["wide"] = True
            return "done"
        if len(rest) == 3 and is_word(rest[0], "component") and is_word(rest[1], "script"):
            name = rest[2].value
            if rest[2].kind != "STR" or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}\.js", name) or app["component script"]:
                p.err("Choose one local component script filename, such as calendar.js.")
            app["component script"] = name
            return "done"
        if len(rest) == 2 and is_word(rest[0], "style") and rest[1].kind == "STR":    # the app uses the style "x.css"
            style = rest[1].value
            app["style"] = style if re.match(r"(/|https?://)", style) else "/" + style    # a file in the served folder
            return "done"
        look = app_look(p, rest)
        if look:
            return look
        if len(rest) >= 2 and is_word(rest[0], "dark", "light") and is_word(rest[1], "theme"):
            app["theme"] = rest[0].value
            rest = rest[2:]
            if not rest:
                return "done"
            if len(rest) >= 4 and is_word(rest[0], "with") and is_word(rest[1], "accent") and \
                    is_word(rest[2], "color", "colour"):
                app["accent"], app["ink"] = color_of(p, rest[3:])
                return "done"
        p.err(LOOK_HELP)
    if len(toks) >= 4 and is_word(toks[0], "badge"):         # a badge saying "Healthy" is green, ...
        from .parser import split_top
        bad = 'Write it like: a badge saying "Healthy" is green, "Rebalancing" is amber and "Degraded" is red.'
        rest = toks[2:] if toks[1].kind == "PRINT" and toks[1].value == "saying" else toks[1:]
        for part in split_top(rest, ("COMMA", "AND")):
            if len(part) < 3 or part[0].kind != "STR" or part[1].kind != "IS":
                p.err(bad)
            app["badges"][part[0].value] = color_of(p, part[2:])[0]
        return "done"
    if len(toks) >= 3 and is_word(toks[0], "navigation") and is_word(toks[1], "bar") and is_word(toks[2], "has"):
        names, icons, j = [], {}, 3
        while j < len(toks) and toks[j].kind == "STR":
            names.append(toks[j].value)
            j += 1
            if j + 2 < len(toks) and is_word(toks[j], "with") and is_word(toks[j + 1], "icon"):   # "Home" with the icon "home"
                icons[names[-1]] = icon_name(p, toks[j + 2])
                j += 3
            if j < len(toks) and toks[j].kind in ("COMMA", "AND"):
                j += 1
        if not names or j != len(toks):
            p.err('Write it like: the navigation bar has "Dashboard", "Add Workout" and "Analytics".')
        app["nav"], app["nav icons"] = names, icons
        app["line"] = p.line
        return "done"
    if k[0] == "ON_OPEN" and len(toks) >= 2 and is_word(toks[1], "app"):          # when someone opens the app
        if len(toks) == 2:
            return p.at(Handler(Builtin("app_start", [])))
        if k[2] != "COMMA":
            p.err("Write it like: when someone opens the app, set their goal to 2000.")
        return p.at(Handler(Builtin("app_start", []), [p.sentence(strip_commas(toks[3:]))]))
    if is_word(toks[0], "on") and len(toks) >= 3 and k[1] == "STR" and is_word(toks[2], "screen"):
        cond = Builtin("app_screen", [Text(toks[1].value)])
        if len(toks) == 3:
            return p.at(Handler(cond))
        if is_word(toks[3], "for"):              # on the "Shard" screen for a shard in their shards by its code
            return p.at(Handler(record_screen(p, toks)))
        if k[3] != "COMMA":
            p.err('Write it like: on the "Dashboard" screen, show a heading "Hello".')
        return p.at(Handler(cond, [p.sentence(strip_commas(toks[4:]))]))
    if k[0] == "IF" and len(toks) >= 4 and is_word(toks[1], "someone") and is_word(toks[2], "taps", "presses", "clicks"):
        if k[3] != "STR":
            p.err('Write it like: when someone taps "Save Workout".')
        cond = Builtin("app_tap", [Text(toks[3].value)])
        if len(toks) == 4:
            return p.at(Handler(cond))
        if k[4] != "COMMA":
            p.err('Write it like: when someone taps "Save", go to the "Dashboard" screen.')
        return p.at(Handler(cond, [p.sentence(strip_commas(toks[5:]))]))
    if len(toks) >= 4 and is_word(toks[0], "in") and is_word(toks[1], "live") and is_word(toks[2], "fragment"):
        message = 'Write it like: in live fragment "order-status". Use 1-24 lowercase letters, digits or hyphens, starting with a letter.'
        if len(toks) != 4 or k[3] != "STR" or not re.fullmatch(r"[a-z][a-z0-9-]{0,23}", toks[3].value):
            p.err(message)
        return p.at(Handler(Builtin("app_layout", [Text("fragment"), Text(toks[3].value)])))
    layout = None
    if len(toks) >= 3 and is_word(toks[0], "side") and k[1] == "BY" and is_word(toks[2], "side"):
        layout, cut = "row", 3                                      # side by side
    elif len(toks) >= 3 and is_word(toks[0], "in") and is_word(toks[2], "columns", "column"):
        if k[1] != "NUM" or str(toks[1].value) not in ("2", "3", "4"):
            p.err("Write it like: in two columns (two, three or four).")
        layout, cut = f"cols cols-{toks[1].value}", 3               # in two columns
    elif len(toks) >= 3 and is_word(toks[0], "in") and k[1] == "STR" and is_word(toks[2], "tab"):
        layout, cut = "tab", 3                                      # in the "List" tab
    elif len(toks) >= 3 and is_word(toks[0], "in") and is_word(toks[1], "section") and k[2] == "STR":
        end = next((i for i in range(3, len(toks)) if k[i] == "COMMA"), len(toks))
        if [t.value for t in toks[3:end]] != ["that", "opens", "and", "closes"]:
            p.err('Write it like: in a section "Advanced" that opens and closes, with the parts on the next lines and '
                  'then that\'s all.')
        layout, cut = "fold", end                                   # in a section "Advanced" that opens and closes
    elif len(toks) >= 3 and is_word(toks[0], "in") and is_word(toks[1], "dialog") and k[2] == "STR":
        end = next((i for i in range(3, len(toks)) if k[i] == "COMMA"), len(toks))
        head, sign = icon_of(p, toks[2:end])
        if len(head) != 1:
            p.err('Write it like: in a dialog "New shard", with the parts on the next lines and then that\'s all.')
        layout, cut = "dialog", end                                 # in a dialog "New shard" (with the icon "plus")
    if layout is not None:
        if layout in ("tab", "fold"):
            cond = Builtin("app_layout", [Text(layout), Text(toks[1 if layout == "tab" else 2].value)])
        elif layout == "dialog":
            cond = Builtin("app_layout", [Text(layout), Text(toks[2].value), Text(sign)])
        else:
            cond = Builtin("app_layout", [Text(layout)])
        if len(toks) == cut:
            return p.at(Handler(cond))
        if k[cut] != "COMMA":
            p.err("Write it like: side by side, show ... , or with the parts on the next lines and then that's all.")
        return p.at(Handler(cond, [p.sentence(strip_commas(toks[cut + 1:]))]))
    if k[0] == "ASK" and len(toks) >= 3 and is_word(toks[-1], "first"):          # ask "Delete every shard?" first
        return p.at(Eval(Builtin("app_ask", [text_of(p, toks[1:-1], "the question")])))
    if k[0] == "REDIRECT" and len(toks) >= 3 and k[1] == "STR" and is_word(toks[2], "screen"):
        return p.at(Eval(Builtin("app_goto", screen_ref(p, toks[1:]).args)))   # (for shard)
    if k[0] == "PRINT" and len(toks) >= 2 and toks[0].value == "show":       # show a shard tile for shard
        from .parser import english_stmt, stmt_key
        calls = [CallStmt(Call(sig, args)) for sig in p.funcs.commands(toks[0]) if sig.part
                 for args, j in p.match(sig.pattern, toks, 0, None, False) if j == len(toks)]
        if calls:
            return p.at(p.choose(calls, "this part", toks, render=english_stmt, key=stmt_key))
    if k[0] == "PRINT" and len(toks) >= 3 and toks[0].value == "show" and is_word(toks[1], "decimal", "password") and \
            is_word(toks[2], "box"):              # "text" and "number" are dropped before reading
        return app_piece(p, toks[2:])
    if k[0] == "PRINT" and len(toks) >= 3 and toks[0].value == "show" and is_word(toks[1], "file") and is_word(toks[2], "box"):
        rest = toks[3:]
        bad = 'Write it like: show a file box "Photo" as their photo, at most 5 MB, of the kinds "png" and "jpg".'
        if len(rest) < 12 or rest[0].kind != "STR" or not is_word(rest[1], "as") or rest[3].kind != "COMMA" or \
                not is_word(rest[4], "at") or not is_word(rest[5], "most") or rest[6].kind != "NUM" or \
                not is_word(rest[7], "mb") or rest[8].kind != "COMMA" or not is_word(rest[9], "of") or \
                not is_word(rest[10], "kinds"):
            p.err(bad)
        kinds = split_top(rest[11:], ("COMMA", "AND"))
        if not 1 <= rest[6].value <= 5 or any(len(k) != 1 or k[0].kind != "STR" or k[0].value not in ("png", "jpg")
                                             for k in kinds):
            p.err("A file box allows 1 to 5 MB and the kinds png and jpg.")
        value = their_var(p, rest[2], "file box")
        return p.at(Eval(Builtin("app_show", [Text("file box"), Text(rest[0].value), value,
                                                Text(str(rest[6].value * 1000000)),
                                                Text(",".join(k[0].value for k in kinds))])))
    if k[0] == "PRINT" and len(toks) >= 3 and toks[0].value == "show" and is_word(toks[1], "bar", "line", "pie") and \
            is_word(toks[2], "chart"):
        return chart_piece(p, toks[1].value, toks[3:])
    if k[0] == "PRINT" and len(toks) >= 2 and toks[0].value == "show" and toks[1].kind == "WORD" and \
            (toks[1].value in PIECES or (toks[1].value == "keyedpicker" and
                os.environ.get("PLAIN_EXPERIMENTAL_KEYED_PICKER") == "1")):
        return app_piece(p, toks[1:])
    if k[0] == "PRINT" and toks[0].value == "show" and as_badge(toks)[1]:      # show the state of shard as a badge
        return p.at(Eval(Builtin("app_show", [Text("badge"), text_of(p, toks[1:-2], "the badge")])))
    return None


def record_screen(p, toks):
    """on the "Shard" screen for a shard in their shards by its code: a screen for one thing of a list, at its own
    address (/shard/SHD-12). The marker keeps the name, the thing, the list and the field that makes the address."""
    from .parser import Tok
    from .syntax import show as show_toks
    name = toks[1].value
    bad = (f'Write it like: on the "{name}" screen for a shard in their shards by its code (the field that is '
           f'different for each one makes its address).')
    j = next((i for i in range(5, len(toks)) if is_word_tok(toks[i], "in")), None)
    if j is None or j != 5 or toks[4].kind != "WORD":
        p.err(bad)
    by = next((i for i in range(j + 1, len(toks)) if toks[i].kind == "BY"), None)
    thing = toks[4].text.lower()
    if by is None:
        p.err(f'A screen for one {thing} needs an address: on the "{name}" screen for a {thing} in '
              f'{show_toks(toks[j + 1:])} by its code (a field that is different for each {thing}).')
    if by == j + 1 or by + 2 > len(toks) or not is_word_tok(toks[by + 1], "its"):
        p.err(bad)
    field = toks[by + 2:]
    names = p.kinds.match_field(field, 0)
    if not names or names[0][1] != len(field):
        near = did_you_mean(field[0].value, [f for f in p.kinds.fields if "_" not in f]) if field else ""
        p.err(f'There is no field "{show_toks(field)}".{near} The address of a {thing} is made from one of its fields: '
              f'by its code.')
    items = p.one_expr(toks[j + 1:by], f"the list the {thing} is in")
    rec = p.define(Tok("WORD", toks[4].value, toks[4].text))
    return Builtin("app_screen", [Text(name), rec, items, Text(names[0][0])])


def is_word_tok(tok, *words):
    return tok.kind == "WORD" and tok.value in words


def screen_ref(p, toks):
    """"Shard" screen for shard, or "Shards" screen: where a link, a card, a table's rows or a tap go. Lowering
    makes it the address (app_href)."""
    if len(toks) < 2 or toks[0].kind != "STR" or not is_word_tok(toks[1], "screen"):
        p.err('Write it like: the "Shards" screen, or for a screen of one thing: the "Shard" screen for shard.')
    if len(toks) == 2:
        return Builtin("app_href", [Text(toks[0].value)])
    if not is_word_tok(toks[2], "for") or len(toks) == 3:
        p.err(f'Write it like: the "{toks[0].value}" screen for shard (the thing it shows).')
    return Builtin("app_href", [Text(toks[0].value), p.one_expr(toks[3:], "the thing the screen shows")])


def opening(p, part):
    """The end of a card or a table: opening the "Shard" screen for shard. Its address, or None."""
    if part and is_word_tok(part[0], "opening"):
        return screen_ref(p, part[1:])
    return None


def app_look(p, rest):
    """the app uses glass cards / a compact layout / sharp corners / the font "Inter" / a serif font /
    the accent color violet: "done", or None if it is none of these."""
    from .parser import is_word
    app = p.app
    word = rest[0].value if rest and rest[0].kind in ("WORD", "ROUNDED") else None
    if len(rest) >= 3 and is_word(rest[0], "accent") and is_word(rest[1], "color", "colour"):
        app["accent"], app["ink"] = color_of(p, rest[2:])
        return "done"
    if len(rest) != 2 or word is None and not is_word(rest[0], "font"):
        return None
    last = rest[1]
    if is_word(last, "cards", "card"):
        if word not in CARDS:
            p.err(f'Cards can\'t look "{word}".{did_you_mean(word, CARDS)} They can be glass, outlined or flat.')
        app["cards"] = word
        return "done"
    if is_word(last, "layout"):
        if word not in LAYOUTS:
            p.err(f'There is no "{word}" layout.{did_you_mean(word, LAYOUTS)} A layout can be compact or spacious.')
        app["layout"] = word
        return "done"
    if is_word(last, "corners"):
        if word not in ("sharp", "square", "round", "rounded"):
            p.err(f'Corners can\'t be "{word}". They can be sharp or round.')
        app["corners"] = "sharp" if word in ("sharp", "square") else ""
        return "done"
    if is_word(rest[0], "font") and last.kind == "STR":           # the app uses the font "Inter"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 \-]*", last.value):
            p.err(f'"{last.value}" is not the name of a font: write it like "Inter" (letters, digits, spaces and -).')
        app["font"] = f'"{last.value}",var(--system)'
        return "done"
    if is_word(last, "font"):
        if word not in FONTS:
            p.err(f'There is no "{word}" font.{did_you_mean(word, FONTS)} Name one in quotes, like the font "Inter", '
                  f'or use a serif, monospace or rounded font.')
        app["font"] = FONTS[word]
        return "done"
    return None


def look_classes(app):
    """The classes of a screen's body: the theme, then how the app looks."""
    return (app["theme"] + (" has-nav" if app["nav"] else "") + (" wide" if app["wide"] else "")
            + (f' cards-{app["cards"]}' if app["cards"] else "") + (f' {app["layout"]}' if app["layout"] else "")
            + (" sharp" if app["corners"] else ""))


def look_css(app):
    """CSS made from the app's description: the accent made readable, its font, then the colors of its badges."""
    return accent_css(app) + (f':root{{--font:{app["font"]}}}' if app["font"] else "") + badge_css(app)


# The background, the cards and the text of each theme (app.css): what text in a color has to be read on.
SURFACES = {"light": ("#f5f6f8", "#ffffff", "#111827"), "dark": ("#0b0b0d", "#17171b", "#f4f4f5")}


def luminance(color):
    """The relative luminance of a color like "#22c55e" (WCAG 2)."""
    def channel(x):
        x = x / 255
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def mix(a, b, k):
    """Color a with k percent of color b, as CSS color-mix in sRGB does."""
    return "#" + "".join(f"{(int(a[i:i + 2], 16) * (100 - k) + int(b[i:i + 2], 16) * k + 50) // 100:02x}"
                         for i in (1, 3, 5))


def readable(color, toward, under, need=4.5):
    """The color, moved toward black or white only as far as it takes to be read on each of under (4.5 : 1)."""
    for k in range(101):
        c = mix(color, toward, k)
        if all(contrast(c, s) >= need for s in under):
            return c
    return toward


def accent_css(app):
    """The accent as text (links, the screen one is on) and under the ink of buttons, each readable (WCAG AA)."""
    bg, card, _ = SURFACES[app["theme"]]
    accent, ink = app["accent"], app["ink"]
    text = readable(accent, "#ffffff" if app["theme"] == "dark" else "#000000", (bg, card))
    fill = readable(accent, "#000000" if ink == "#ffffff" else "#ffffff", (ink,))
    shades = ([f"--accent-text:{text}"] if text != accent else []) + ([f"--accent-fill:{fill}"] if fill != accent else [])
    return f':root{{{";".join(shades)}}}' if shades else ""


def table_piece(p, rest, show, layout="table"):
    """show a table of their shards with the columns name, zone and iops as "IOPS"."""
    from .parser import Tok, is_word, split_top
    from .core import Field
    from .syntax import show as show_toks
    bad = 'Write it like: show a table of their shards with the columns name, zone and iops as "IOPS".'
    if not rest or not is_word(rest[0], "of"):
        p.err(bad)
    body = rest[1:]
    cut = next((i for i in range(len(body) - 1) if is_word(body[i], "with") and is_word(body[i + 1], "columns", "column")),
               None)
    if not cut or cut + 2 >= len(body):
        p.err(bad)
    items = p.one_expr(body[:cut], "what the table shows")
    heads, cols, kinds, opens = [], [], "", None
    for col in split_top(body[cut + 2:], ("COMMA", "AND")):
        if cols and col and is_word(col[0], "opening"):       # , opening the "Shard" screen: a row opens its screen
            if len(col) != 3 or col[1].kind != "STR" or not is_word(col[2], "screen"):
                p.err(f'Write it like: show a table of their shards with the columns name and zone, opening the '
                      f'"Shard" screen (each row opens the screen for its own shard).')
            opens = col[1].value
            continue
        if opens is not None:
            p.err('Opening a screen goes at the end of the table: ..., opening the "Shard" screen.')
        col, badge = as_badge(col)
        kinds += "b" if badge else "t"
        names = p.kinds.match_field(col, 0)
        if not names:
            near = did_you_mean(col[0].value, [f for f in p.kinds.fields if "_" not in f]) if col else ""
            p.err(f'There is no field "{show_toks(col)}".{near} The columns of a table are fields of what it shows.')
        key, j = names[0]
        label = None
        if len(col) >= j + 2 and is_word(col[-2], "as") and col[-1].kind == "STR":     # iops as "IOPS"
            label, col = col[-1].value, col[:-2]
        written = " ".join(t.text for t in col[:j])
        heads.append(Text(heading_of(written) if label is None else label))
        cols.append((key, written, col))
    p.app["tables"] += 1
    row_tok = Tok("WORD", f"__row{p.app['tables']}", "row")
    row = p.define(row_tok)
    cells = [Text(kinds)]
    for key, written, col in cols:
        j = p.kinds.match_field(col, 0)[0][1]
        if j == len(col):
            cells.append(Concat([Field(row, key, written)]))
        else:       # iops with thousands separators: the field of the row, then the rest
            cells.append(Concat([p.one_expr(col[:j] + [Tok("WORD", "of", "of"), row_tok] + col[j:],
                                            "a column of the table")]))
    if opens is not None:
        return show(layout, row, items, ListLit(heads), ListLit(cells), Builtin("app_href", [Text(opens), row]))
    return show(layout, row, items, ListLit(heads), ListLit(cells))


def chart_piece(p, kind, rest):
    """show a bar chart "IOPS by zone" of the iops of s by the zone of s for every s in their shards [where ...].
    Each point is the text "label<tab>value"; the chart adds up the values of the same label (values.chart)."""
    from .parser import is_word, top_positions
    bad = f"Write it like: show a {kind} chart of the iops of s by the zone of s for every s in their shards."
    title = ""
    if rest and rest[0].kind == "STR":           # show a bar chart "IOPS by zone" of ...
        title, rest = rest[0].value, rest[1:]
    if not rest or not is_word(rest[0], "of"):
        p.err(bad)
    body = rest[1:]
    fe = top_positions(body, ("FOREACH",))
    if not fe:
        p.err(bad)
    by = [i for i in top_positions(body[:fe[0]], ("BY",)) if 0 < i < fe[0] - 1]
    if not by:
        p.err(f"Write what each value is shown by: show a {kind} chart of the iops of s by the zone of s for every s "
              f"in their shards.")
    value, label = body[:by[-1]], body[by[-1] + 1:fe[0]]
    found = p.choose(p.whole_values(value + body[fe[0]:]), f"what the {kind} chart shows", body)
    lab = text_of(p, label, f"what the {kind} chart shows each value by")
    if not isinstance(found, Comprehension) or found.expr is None:
        p.err(bad)
    found.expr = Concat([lab, Text("\t"), Builtin("chart_value", [found.expr])])
    return p.at(Eval(Builtin("app_show", [Text(kind + " chart"), found, Text(title)])))


def color_of(p, color):
    """A color written as a name (blue, neon green) or like "#22c55e": the color and the ink that reads on it."""
    if len(color) == 1 and color[0].kind == "STR":
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color[0].value):
            p.err(f'"{color[0].value}" is not a color: write it like "#22c55e", or name one: {", ".join(ACCENTS)}.')
        return color[0].value.lower(), ink_for(color[0].value.lower())
    words = " ".join(t.value for t in color if t.kind == "WORD")
    if len(words.split()) == len(color) and words in ACCENTS:
        return ACCENTS[words]
    near = nearest_color([t.value for t in color if t.kind == "WORD"])
    near = f' Did you mean "{near}"?' if near else ""
    p.err(f'I don\'t know the color "{" ".join(t.text for t in color)}".{near} The colors are: '
          f'{", ".join(ACCENTS)}, or one written like "#22c55e".')


def badge_css(app):
    """The color of each badge the app names, and its text made readable on its tint, as CSS:
    .badge[data-v="Healthy"]{--b:#22c55e;--bt:#15803d}."""
    def quoted(text):
        return "".join(c if c.isascii() and (c.isalnum() or c in " _-") else f"\\{ord(c):x} " for c in text)
    bg, card, fg = SURFACES[app["theme"]]
    toward = "#ffffff" if app["theme"] == "dark" else "#000000"
    words = lambda c: readable(mix(c, fg, 28), toward, (mix(bg, c, 16), mix(card, c, 16)))
    return "".join(f'.badge[data-v="{quoted(t)}"]{{--b:{c};--bt:{words(c)}}}' for t, c in app["badges"].items())


def as_badge(toks):
    """'the state of shard as a badge': the words before it, and whether it was said."""
    from .parser import is_word
    if len(toks) >= 3 and is_word(toks[-2], "as") and is_word(toks[-1], "badge"):
        return toks[:-2], True
    return toks, False


def text_of(p, toks, what):
    """The parts of a text ("Welcome back," and then their nickname) as one Concat."""
    if not toks:
        p.err(f"Write what to show as {what}.")
    cands = [Concat(parts) for parts, j in p.print_args(toks, 0) if j == len(toks)]
    cands += [Concat([w]) for w in p.whole_values(toks)]
    return p.choose(cands, what, toks)


def icon_name(p, tok):
    """The name of an icon from the built-in set (runtime/icons.txt), checked."""
    from .values import ICONS
    if tok.kind != "STR":
        p.err('Write the icon in quotes, like: with the icon "shield".')
    name = tok.value
    if name not in ICONS:
        near = close(name.lower(), ICONS)
        p.err(f'There is no icon "{name}".' + (f' Did you mean "{near}"?' if near else "") +
              f' The icons are: {", ".join(ICONS)}.')
    return name


def icon_of(p, toks):
    """... with the icon "shield" at the end of a part: the part without it, and the icon's name ("" if none)."""
    from .parser import is_word
    if len(toks) >= 3 and is_word(toks[-3], "with") and is_word(toks[-2], "icon"):
        return toks[:-3], icon_name(p, toks[-1])
    return toks, ""


RULE_HELP = ('A box can check: required, like "a pattern", from 1 to 100 (a text box: from 3 to 40 letters), and '
             'or say "..." for the message under it, like: show a text box "Shard id" as their id, required, '
             'like "SHD-[0-9]+", or say "Write it like SHD-12".')


TEXT_BOXES = ("text box", "password box")


def bound(p, tok, kind):
    """A number of from A to B, as text: whole numbers, and decimals for a decimal box."""
    if tok.kind == "DEC":
        if kind != "decimal box":
            p.err(f'A {kind} counts whole numbers: write from 1 to 100.' if kind not in TEXT_BOXES else RULE_HELP)
        return repr(tok.value)
    return str(tok.value)


def box_rules(p, kind, label, toks):
    """required, like "SHD-[0-9]+", from 1 to 100, from 3 to 40 letters, or say "...": what a box checks, as the
    texts of its part: "required" msg, "number" msg, "like" pattern msg, "from" low high msg, "letters" low high msg."""
    from .parser import is_word, split_top
    from .values import pattern_problem
    if not toks:
        return []
    found, say = {}, None
    for part in split_top(toks, ("COMMA", "AND")):
        k = [t.kind for t in part]
        if len(part) == 1 and is_word(part[0], "required"):
            name, more = "required", []
        elif len(part) == 2 and is_word(part[0], "matching") and k[1] == "STR" and kind == "text box":
            name, more = "matching", [part[1].value]
        elif len(part) == 2 and is_word(part[0], "like") and k[1] == "STR":
            if kind not in TEXT_BOXES:
                p.err(f'Only a text box can be like a pattern; a {kind} checks its number: from 1 to 100.')
            why = pattern_problem(part[1].value, True)
            if why:
                p.err(f'The pattern "{part[1].value}" is not understood: {why}.')
            name, more = "like", [part[1].value]
        elif len(part) in (4, 5) and k[0] == "FROM" and k[2] == "TO" and {k[1], k[3]} <= {"NUM", "DEC"}:
            letters = len(part) == 5
            if letters and not is_word(part[4], "letters", "characters"):
                p.err(RULE_HELP)
            if letters == (kind not in TEXT_BOXES):
                p.err(f'A {kind} counts letters: from 3 to 40 letters.' if kind in TEXT_BOXES else
                      f'A {kind} checks its number: from 1 to 100.')
            lo, hi = bound(p, part[1], kind), bound(p, part[3], kind)
            if part[1].value > part[3].value:
                p.err(f'From {lo} to {hi}: the first number must not be the larger.')
            name, more = ("letters", [lo, hi, part[4].value]) if letters else ("from", [lo, hi])
        elif len(part) == 3 and k[0] == "OR" and k[1] == "PRINT" and part[1].value == "say" and k[2] == "STR":
            if say is not None:
                p.err("Write one message for a box: or say \"...\".")
            say = part[2].value
            continue
        else:
            p.err(RULE_HELP)
        if name in found or name in ("from", "letters") and ({"from", "letters"} & set(found)):
            said = {"required": "required", "like": 'like "..."'}.get(name, "from ... to ...")
            p.err(f'This box has {said} twice: keep one.')
        found[name] = more
    if not found:
        p.err('Or say "..." is the message of a check: write the check too, like: required, or say "Name the shard."')
    if kind not in TEXT_BOXES:
        found["number"] = []
    out = []
    for name in ("required", "number", "like", "from", "letters", "matching"):       # the order they are checked in
        if name not in found:
            continue
        more = found[name]
        if say:
            msg = say
        elif name == "required":
            msg = f"{label} is needed."
        elif name == "number":
            msg = f"{label} must be a number."
        elif name == "like":
            msg = f"{label} is not written the right way."
        elif name == "matching":
            msg = f"{label} must match its related field."
        elif name == "from":
            msg = f"{label} must be from {more[0]} to {more[1]}."
        else:
            msg = f"{label} must have {more[0]} to {more[1]} {more[2]}."
        out += [Text(name)] + [Text(x) for x in more[:2]] + [Text(msg)]
    return out


def names_used(body):
    """The names a tap reads or changes, also in the commands it uses."""
    names, seen = set(), set()

    def go(stmts):
        for st in walk_stmts(stmts):
            for e in stmt_exprs(st):
                for x in walk_expr(e):
                    if isinstance(x, Var):
                        names.add(x.name)
                    elif isinstance(x, Call) and x.func.name not in seen:
                        seen.add(x.func.name)
                        go(x.func.body)
    go(body)
    return names


def box_check(kind, v, field, rules, problem, wrong, read="form_value", field_name=Text):
    """The checks of a box when a tap uses it: the first that fails puts its message under the box."""
    raw = Builtin(read, [field_name(field)])
    typed = Cmp("!=", raw, Text(""))
    bound = (lambda x: Num(int(x))) if kind == "number box" else \
        (lambda x: Dec(float(x))) if kind == "decimal box" else (lambda x: Num(int(x)))
    tests, i = [], 0
    while i < len(rules):
        name = rules[i]
        if name == "required":
            tests.append((Cmp("==", raw, Text("")), rules[i + 1]))
            i += 2
        elif name == "number":
            tests.append((Logic("and", [typed, Logic("not", [Builtin("is_number", [raw])])]), rules[i + 1]))
            i += 2
        elif name == "matching":
            tests.append((Logic("and", [typed, Cmp("!=", raw, Builtin(read, [field_name(rules[i + 1])]))]), rules[i + 2]))
            i += 3
        elif name == "like":
            tests.append((Logic("and", [typed, Logic("not", [Cmp("pattern", v, Text(rules[i + 1]))])]), rules[i + 2]))
            i += 3
        else:                                 # from low to high: the number, or the length of the text
            what = v if name == "from" else Builtin("length", [v])
            out = Logic("or", [Cmp("<", what, bound(rules[i + 1])), Cmp(">", what, bound(rules[i + 2]))])
            tests.append((Logic("and", [typed, out]), rules[i + 3]))
            i += 4
    chain = None
    for cond, msg in reversed(tests):
        chain = If(cond, [Assign(problem, Text(msg)), Assign(wrong, Num(1))], [chain] if chain else None)
    return chain


def their_var(p, tok, piece):
    from .parser import USER
    if tok is None or tok.kind != "WORD" or not tok.value.startswith(USER):
        p.err(f'A {piece} keeps what is typed in a value of the visitor, like: show a {piece} "Name" as their name.')
    p.user_vars.setdefault(tok.value, tok.text)
    return p.make_var(tok.value)


def app_piece(p, toks):
    """show a heading ..., show a card with ..., show a text box "Name" as their name, ..."""
    from .parser import USER, is_word, split_top
    w = toks[0].value
    rest, sign = icon_of(p, toks[1:]) if w in ICON_PIECES else (toks[1:], "")
    sign_part = [Text(sign)] if sign else []         # the icon goes last (a card keeps it with the kinds of its lines)
    show = lambda kind, *args: p.at(Eval(Builtin("app_show", [Text(kind), *args] + (sign_part if kind not in ("card", "link card") else []))))
    if w == "routemap":
        fields = split_top(rest, ("COMMA",))
        help_text = 'Write: show a routemap label, latitude, longitude, opening the "Delivery" screen for delivery.'
        if not 4 <= len(fields) <= 64 or len(fields) % 4:
            p.err(help_text)
        props = []
        for i in range(0,len(fields),4):
            destination = opening(p, fields[i+3])
            if destination is None:
                p.err(help_text)
            props.extend(text_of(p, part, "a route stop property") for part in fields[i:i+3])
            props.append(destination)
        return show("routemap", *props)
    if w == "repeater":
        if len(rest) != 1 or rest[0].kind != "STR":
            p.err('Write a repeater with the name of a record screen: show a repeater "Address".')
        return show(w, Text(rest[0].value))
    if w == "keyedpicker":
        fields = split_top(rest, ("COMMA",))
        if not 6 <= len(fields) <= 20:
            p.err('Write: show a keyedpicker key, value, label, event, and two or more Text options.')
        return show("keyedpicker", *[p.one_expr(prop, "the picker property") for prop in fields])
    if w in ("heading", "title"):
        return show(w, text_of(p, rest, f"the {w}"))
    if w == "popup":
        return show(w, text_of(p, rest, f"the {w}"))
    if w == "card":
        if not rest or not is_word(rest[0], "with"):
            p.err("Write it like: show a card with the name of workout, the time of workout and the calories of workout.")
        kinds, lines, href = "", [], None
        for part in split_top(rest[1:], ("COMMA", "AND")):
            if href is None and lines and opening(p, part) is not None:    # , opening the "Shard" screen for shard
                href = opening(p, part)
                continue
            if href is not None:
                p.err('Opening a screen goes at the end of the card: show a card with the name of shard, opening the '
                      '"Shard" screen for shard.')
            part, badge = as_badge(part)
            kinds += "b" if badge else "t"
            lines.append(text_of(p, part, "a line of the card"))
        if href is not None:
            return show("link card", href, Text(kinds + ("|" + sign if sign else "")), *lines)
        return show("card", Text(kinds + ("|" + sign if sign else "")), *lines)
    if w in ("table", "roster"):
        return table_piece(p, rest, show, "list" if w == "roster" else w)
    if w == "progress":
        bad = 'Write it like: show a progress ring of burned out of their goal with the label "kcal".'
        if not rest or not is_word(rest[0], "ring") or len(rest) < 2 or not is_word(rest[1], "of"):
            p.err(bad)
        body = rest[2:]
        out = next((i for i in range(len(body) - 1) if is_word(body[i], "out") and is_word(body[i + 1], "of")), None)
        if out is None:
            p.err(bad)
        lab = next((i for i in range(out + 2, len(body) - 1) if is_word(body[i], "with") and
                    is_word(body[i + 1], "label")), len(body))
        value = text_of(p, body[:out], "how much is done")
        total = text_of(p, body[out + 2:lab], "how much there is to do")
        label = text_of(p, body[lab + 2:], "the label") if lab < len(body) else Concat([Text("")])
        return show("ring", value, total, label)
    if w == "stat":
        cut = next((i for i, t in enumerate(rest) if is_word(t, "with")), None)
        if cut is None or cut == 0:
            p.err('Write it like: show a stat "Total time" with the sum of minutes.')
        return show("stat", text_of(p, rest[:cut], "the name of the stat"), text_of(p, rest[cut + 1:], "the stat"))
    if w == "picture":
        cut = next((i for i, t in enumerate(rest) if is_word(t, "described")), None)
        if rest and rest[0].kind != "STR" and cut is not None and cut + 2 < len(rest) and is_word(rest[cut + 1], "as"):
            return show("picture", text_of(p, rest[:cut], "the picture address"),
                        text_of(p, rest[cut + 2:], "what the picture shows"))
        if not rest or rest[0].kind != "STR":
            p.err('Write it like: show a picture "logo.png" described as "The Tip logo" (a file in the served folder, '
                  'or an address).')
        src = rest[0].value
        if not re.match(r"(/|https?://)", src):
            src = "/" + src
        if len(rest) == 1:
            p.err(f'A picture needs words for people who can\'t see it: show a picture "{rest[0].value}" described as '
                  f'"What it shows". A picture that only decorates: show a picture "{rest[0].value}" as decoration.')
        if len(rest) == 3 and is_word(rest[1], "as") and is_word(rest[2], "decoration"):
            return show("picture", Text(src), Text(""))
        if len(rest) < 4 or not is_word(rest[1], "described") or not is_word(rest[2], "as"):
            p.err(f'Write it like: show a picture "{rest[0].value}" described as "What it shows", or show a picture '
                  f'"{rest[0].value}" as decoration.')
        return show("picture", Text(src), text_of(p, rest[3:], "what the picture shows"))
    if w == "link":
        to = next((i for i, t in enumerate(rest) if t.kind == "TO"), None)
        if to is None or to == 0:
            p.err('Write it like: show a link "Help" to "/help".')
        words = text_of(p, rest[:to], "the words of the link")
        if len(rest) > to + 2 and rest[to + 1].kind == "STR" and is_word(rest[to + 2], "screen"):   # to the "X" screen
            return show("link", words, screen_ref(p, rest[to + 1:]))
        return show("link", words, text_of(p, rest[to + 1:], "the address"))
    if w == "button":
        if len(rest) >= 3 and rest[-1].kind == "STR" and is_word(rest[-2], "sending"):
            words = text_of(p, rest[:-2], "the words of the button")
            return p.at(Eval(Builtin("app_show", [Text("button"), Text(rest[-1].value), Text(sign), words])))
        if len(rest) != 1 or rest[0].kind != "STR":
            p.err('Write it like: show a button "Save Workout".')
        return show("button", Text(rest[0].value))
    if w == "box":
        m = re.search(r"\b(text|number|decimal|password)\s+box\b", p.raw_text, re.IGNORECASE)
        if m is None:
            p.err('Write it like: show a text box "Name" as their name, or: show a number box "Age" as their age.')
        if len(rest) < 3 or rest[0].kind != "STR" or not is_word(rest[1], "as") or len(rest) > 3 and \
                rest[2].value.startswith(USER) and (rest[3].kind != "COMMA" or len(rest) == 4):
            p.err(f'Write it like: show a {m.group(1).lower()} box "Label" as their value.')
        kind = m.group(1).lower() + " box"
        cut = next((i for i in range(2, len(rest)) if rest[i].kind == "COMMA"), len(rest))
        if not rest[2].value.startswith(USER):                               # show a text box "Name" as the name of the shard: it changes the shard
            from .core import Field
            v = p.one_expr(rest[2:cut], "what the box changes")
            if not isinstance(v, Field):
                p.err(f'Write it like: show a {m.group(1).lower()} box "{rest[0].value}" as their value, or on a screen '
                      f'for one shard: show a {m.group(1).lower()} box "{rest[0].value}" as the name of the shard.')
            return show(kind, Text(rest[0].value), v, *box_rules(p, kind, rest[0].value, rest[cut + 1:]))
        v = their_var(p, rest[2], kind)
        return show(kind, Text(rest[0].value), v, *box_rules(p, kind, rest[0].value, rest[4:]))
    if w == "choice":
        bad = 'Write it like: show a choice "Category" of "Cardio", "Strength" and "Yoga" as their category.'
        at = next((i for i in range(2, len(rest) - 1) if is_word(rest[i], "as")), None)
        if len(rest) < 5 or rest[0].kind != "STR" or not is_word(rest[1], "of") or at is None:
            p.err(bad)
        opts = [t for t in rest[2:at] if t.kind not in ("COMMA", "AND", "OR")]
        if not opts or any(t.kind != "STR" for t in opts):
            p.err(bad)
        if at + 2 == len(rest):
            v = their_var(p, rest[-1], "choice")
        else:                                     # as the state of the shard: it changes the shard
            from .core import Field
            v = p.one_expr(rest[at + 1:], "what the choice changes")
            if not isinstance(v, Field):
                p.err(bad)
        return show("choice", Text(rest[0].value), v, *[Text(t.value) for t in opts])
    p.err(f"I don't know how to show that. The parts of a screen are: {PIECE_LIST}.")


# ── turning an app into the rules of a site ──

WORDED = ("heading", "title", "button", "link", "stat", "text box", "number box", "decimal box", "password box", "file box", "choice",
          "popup")
VAGUE_LINKS = {"here", "click here", "click", "more", "read more", "learn more", "link", "this", "this link", "go",
               "details", "more details", "see more"}


def written(e):
    """The words of a part when they are written in the program ("Save", or "Save" made into text), else None."""
    if isinstance(e, Concat) and len(e.parts) == 1:
        e = e.parts[0]
    return e.value.strip() if isinstance(e, Text) else None


def has_heading(stmts):
    """Whether these sentences show a heading (as written, or already made into a part of the page)."""
    for st in walk_stmts(stmts):
        if isinstance(st, Eval) and is_app_marker(st.expr, "app_show") and st.expr.args[0].value == "heading":
            return True
        if isinstance(st, Reply) and st.parts and is_app_marker(st.parts[0], "app_piece") and \
                isinstance(st.parts[0].args[0], Text) and st.parts[0].args[0].value == "heading":
            return True
    return False


def stored_kind(p, name, said, node):
    """The kind of the things in a list kept in a database: shards are shard, boxes box, entries entry."""
    last = name.split()[-1]
    for cand in (last[:-1] if last.endswith("s") else None, last[:-2] if last.endswith("es") else None,
                 last[:-3] + "y" if last.endswith("ies") else None):
        if cand and cand in p.kinds.by_name:
            return p.kinds.by_name[cand]
    one = last[:-1] if last.endswith("s") else last
    raise EngError(f'The app keeps {said} in a database, a row for each one, so it needs to know what one is: describe '
                   f'it, like: a {one} has a name and a code.', node.line, node.file)


def quoted_list(xs):
    xs = [f'"{x}"' for x in xs]
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def lower(root, p):
    """Replace screens, taps and the start of the app with the rules of a site."""
    from .parser import USER
    app = p.app

    def fail(msg, node):
        raise EngError(msg, node.line, node.file)

    owned_declarations = [s for s in root if isinstance(s, Eval) and is_app_marker(s.expr, "app_owned")]
    if app["email links"]:
        from .core import Persist
        marker = next((s for s in root if isinstance(s, Eval) and is_app_marker(s.expr,"app_keeps")), root[0])
        if os.environ.get("PLAIN_EXPERIMENTAL_OIDC") == "1":
            fail("Email links cannot be combined with the OIDC preview.",marker)
        if owned_declarations:
            fail("Email links cannot be combined with owned or workspace records.",owned_declarations[0])
        room = next((s for s in root if isinstance(s, Eval) and is_app_marker(s.expr, "app_socket")), None)
        if room is not None:
            fail("Email links cannot be combined with WebSocket rooms.", room)
        if app["stored"] or any(isinstance(s,Persist) for s in walk_stmts(root)):
            fail("Email links currently require an in-memory app without stored lists.",marker)
        identity = {USER+name for name in ("email","role","authversion","stagedconfirmation","stagedreset")}
        for st in walk_stmts(root):
            if getattr(st,"file","") == "accounts.eng" or isinstance(st,Eval) and is_app_marker(st.expr,"app_keeps"):
                continue
            if any(isinstance(x,Var) and (x.scope=="global" and x.name=="accounts" or x.name in identity)
                   for e in stmt_exprs(st) for x in walk_expr(e)):
                fail("Use account guards; email links reserve account and session identity state.",st)
    if len(owned_declarations) > 1:
        fail("Declare at most one owned record collection per app.", owned_declarations[1])
    if owned_declarations:
        marker = owned_declarations[0]
        if os.environ.get("PLAIN_EXPERIMENTAL_OIDC") == "1":
            fail("OIDC preview cannot be combined with email-owned records.", marker)
        _, name, key, owner, edit, role, *ws = [a.value for a in marker.expr.args]
        tenant, grants = ws if ws else ("","")
        if (app["accounts"] is None or (role and role not in app["accounts"])
                or name not in app["keeps"] or name in app["stored"]):
            fail("Owned records need accounts, a declared role if given, and a shared in-memory list.", marker)
        if tenant:
            from .owned_records import memberships
            try:
                members = memberships(grants, app["accounts"])
            except ValueError:
                fail("Workspaces need unique email,workspace,role,credential memberships using declared roles.", marker)
        from .core import New, AddTo
        known, first_kind = set(), None
        def named(v):
            return isinstance(v, Var) and v.name == name and v.scope == "global"
        for stmt in root:
            if stmt is marker or isinstance(stmt, Eval) and is_app_marker(stmt.expr, "app_keeps"):
                continue
            if isinstance(stmt, AddTo) and named(stmt.target):
                rec = stmt.expr
                if (not isinstance(rec, New) or first_kind is not None and rec.kind.name != first_kind
                        or not ({key,owner,edit} | ({tenant} if tenant else set())).issubset(rec.kind.fields)
                        or any(not re.fullmatch(r"[a-z][a-z0-9_]*", f) for f in rec.kind.fields)
                        or {f for f,_ in rec.inits} != set(rec.kind.fields)
                        or any(not isinstance(x, Text) for _,x in rec.inits)):
                    fail("Initialize owned records with the same kind and every field as literal text.", stmt)
                data = {f:x.value for f,x in rec.inits}
                identity = (data.get(tenant, ""), data[key])
                if tenant and (data[owner],data[tenant]) not in members:
                    fail("A workspace record owner must be a member of its workspace.", stmt)
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data[key]) or identity in known or not data[owner]:
                    fail("Each owned record needs a unique address key and a nonempty owner.", stmt)
                known.add(identity)
                first_kind = rec.kind.name
                continue
            for st in walk_stmts([stmt]):
                for e in stmt_exprs(st):
                    for x in walk_expr(e):
                        if named(x):
                            fail("An owned list can only be accessed through its generated record routes.", st)
                        if isinstance(x, Var) and (st.file != "accounts.eng" and x.name in (USER + "email", USER + "role")
                                                   or tenant and x.name == USER + "__workspace epoch"):
                            fail("An app with owned records reserves the session identity for built-in accounts.", st)
        if not known:
            fail("Initialize at least one owned record before the app starts.", marker)

    # the app keeps shards: one list every visitor shares, empty at first
    kept_root, stored, onlys, apis, index_nodes, sockets = [], {}, [], [], [], []
    versions = {}
    for s in root:
        if isinstance(s, Eval) and is_app_marker(s.expr, "app_api_version"):
            version = s.expr.args[0].value
            if version in versions:
                fail(f'The app already documents API version "{version}".', s)
            versions[version] = s
        elif isinstance(s, Eval) and is_app_marker(s.expr, "app_only"):
            onlys.append(s)
        elif isinstance(s, Eval) and is_app_marker(s.expr, "app_socket"):
            sockets.append(s)
        elif isinstance(s, Eval) and (is_app_marker(s.expr, "app_api") or is_app_marker(s.expr, "app_rest") or is_app_marker(s.expr, "app_owned") or is_app_marker(s.expr, "app_typed")):
            apis.append(s)
        elif isinstance(s, Eval) and is_app_marker(s.expr, "app_index"):
            index_nodes.append(s)
        elif isinstance(s, Eval) and is_app_marker(s.expr, "app_keeps"):
            for v in s.expr.args:
                a = Assign(v, ListLit([]))
                a.line, a.file = s.line, s.file
                kept_root.append(a)
                if v.name in app["stored"]:
                    stored[v.name] = (v, app["stored"][v.name], stored_kind(p, v.name, app["keeps"][v.name], s), s)
        else:
            kept_root.append(s)
    root = kept_root
    indexes = {}
    protect_unique = False
    if index_nodes:
        from .core import is_job
        if (any(is_app_marker(s.expr, "app_owned") or is_app_marker(s.expr, "app_rest") or is_app_marker(s.expr, "app_typed") for s in apis)
                or any(is_job(s) for s in kept_root)
                or os.environ.get("PLAIN_EXPERIMENTAL_ATOMIC_KEPT") == "1"
                or os.environ.get("PLAIN_EXPERIMENTAL_OIDC") == "1"):
            fail("Model indexes are not combined with owned routes, mutable resources, schedules, "
                 "or the paired-write and OIDC previews.", index_nodes[0])
    for node in index_nodes:
        name, unique, *fields = [x.value for x in node.expr.args]
        if name not in stored:
            fail(f'The indexed list "{name}" must be kept in a database by the app.', node)
        if unique and len(stored) != 1:
            fail("A unique index currently requires one kept database list in the app.", node)
        protect_unique |= bool(unique)
        _, filename, kind, _ = stored[name]
        if (filename in ("", ":memory:") or "\0" in filename or "://" in filename
                or filename.lower().startswith("file:")):
            fail("A model index needs an ordinary SQLite database filename, not a URI or temporary database.", node)
        if len(set(fields)) != len(fields):
            fail("An index cannot list the same field twice.", node)
        for key in fields:
            if key not in kind.fields or key in ("_id", "_order"):
                fail(f'There is no indexable field "{key}" in the kept kind "{kind.name}".', node)
        keys = indexes.setdefault(name, {})
        identity = (bool(unique), tuple(fields))
        if identity in keys:
            fail("The same index is declared twice.", node)
        keys[identity] = node

    def keep_stored(out):
        """The lists kept in a database: read back once the program's own first sentences have run, and written
        (only the rows that changed) when each rule ends."""
        if not stored:
            return out
        from .atomic_kept import lower as atomic_kept
        atomic_kept(out, stored)
        loads, keeps = [], []
        for name, (v, file, kind, s) in stored.items():
            where = [Text(file), Text(name.replace(" ", "_"))]
            p.globals.setdefault("__rows " + name, f"the rows of {v.display}")
            rows = p.make_var("__rows " + name)
            keep = lambda: Eval(Builtin("db_keep", where + [Builtin("to_json", [v])]))
            start = len(loads)
            loads += [Assign(rows, Builtin("db_rows", where)),
                      If(Cmp("!=", rows, Text("")), [Assign(v, FromJson(rows, ("list", ("kind", kind))))]),
                      Assign(rows, Text(""))]
            # Keep the checked read/FromJson pair consecutive: migration and
            # restore tooling inspect it to identify managed tables.
            if name in indexes:
                import json
                definitions = indexes[name]
                columns, entries = [], []
                quote = lambda value: '"' + value.replace('"', '""') + '"'
                table = where[1].value
                for unique, fields in definitions:
                    columns.extend(f for f in fields if f not in columns)
                    tag = "u" if unique else "i"
                    index = "plain_" + tag + "_" + "_".join(k.encode().hex() for k in (table, *fields))
                    sql = ("CREATE " + ("UNIQUE " if unique else "") + "INDEX " + quote(index) + " ON "
                           + quote(table) + " (" + ", ".join(map(quote, fields)) + ")")
                    entries.append([index, sql])
                plan = json.dumps([columns, entries], ensure_ascii=False, separators=(",", ":"))
                idx = next(iter(definitions.values()))
                prepare = Eval(Builtin("db_indexes", where + [Text(plan)]))
                prepare.line, prepare.file = idx.line, idx.file
                loads.append(prepare)
            loads.append(keep())
            keeps.append(keep())
            for st in walk_stmts(loads[start:] + keeps[-1:]):
                if not getattr(st, "line", 0):
                    st.line, st.file = s.line, s.file
        last = max((i for i, st in enumerate(out) if not isinstance(st, Handler)), default=-1)
        out = out[:last + 1] + loads + out[last + 1:]
        for st in out:
            if isinstance(st, Handler):
                st.body = st.body + keeps
                if protect_unique:
                    # The only kept write is last. If SQLite rejects it, roll back reachable
                    # in-memory changes before the rule lock is released; retain the error.
                    undo = Eval(Builtin("indexed_undo", []))
                    wrapped = Try(st.body, [undo])
                    undo.line, undo.file = st.line, st.file
                    wrapped.line, wrapped.file = st.line, st.file
                    st.body = [wrapped]
        return out

    for st in walk_stmts(root):
        if isinstance(st, Eval) and is_app_marker(st.expr, "app_socket"):
            fail("A WebSocket room is declared outside screens, taps and commands.", st)
        if isinstance(st, Eval) and is_app_marker(st.expr, "app_index"):
            fail("An app index is declared outside screens, taps and commands.", st)
        if isinstance(st, Eval) and any(is_app_marker(st.expr, marker)
                                        for marker in ("app_api", "app_rest", "app_owned", "app_api_version", "app_typed")):
            fail("An app API is declared outside screens, taps and commands.", st)
        if isinstance(st, Eval) and is_app_marker(st.expr, "app_keeps"):
            fail('What the app keeps is said once for the whole app, outside screens, taps and commands: '
                 'the app keeps shards.', st)
        if isinstance(st, Eval) and is_app_marker(st.expr, "app_only"):
            fail('Who can open a screen or tap a button is said once for the whole app, outside screens, taps and '
                 'commands: only someone signed in can open the "Today" screen.', st)
        for e in stmt_exprs(st):
            for x in walk_expr(e):
                if isinstance(x, Var) and x.name.startswith(USER) and x.name[len(USER):] in app["keeps"]:
                    said = app["keeps"][x.name[len(USER):]]
                    fail(f'The app keeps {said} for every visitor, so they are no one\'s own: write the {said}, not their '
                         f'{said}.', st)
    screens = [s for s in root if isinstance(s, Handler) and is_app_marker(s.cond, "app_screen")]
    taps = [s for s in root if isinstance(s, Handler) and is_app_marker(s.cond, "app_tap")]
    starts = [s for s in root if isinstance(s, Handler) and is_app_marker(s.cond, "app_start")]
    rest = [s for s in root if not (isinstance(s, Handler) and isinstance(s.cond, Builtin) and
                                    s.cond.name in ("app_screen", "app_tap", "app_start"))]

    if not screens:
        typed = next((s for s in apis if s.expr.name == "app_typed"), None)
        if typed:
            fail("A checked API needs a Home screen.", typed)
        node = (taps + starts)[0] if taps or starts else None
        if node is not None:
            fail('An app needs at least one screen: on the "Home" screen ... that\'s all.', node)
        return keep_stored(root)
    if len(starts) > 1:
        fail('"When someone opens the app" is written twice: keep one.', starts[1])
    paths, names = {}, {}
    for s in screens:
        name = s.cond.args[0].value
        if name in names:
            fail(f'The "{name}" screen is written twice.', s)
        path = "/" + slug(name)
        if path in paths:
            fail(f'The screens "{paths[path]}" and "{name}" would have the same address {path}: rename one.', s)
        paths[path], names[name] = name, path
    records = {s.cond.args[0].value: (s.cond.args[1], s.cond.args[2], s.cond.args[3].value)
               for s in screens if len(s.cond.args) == 4}      # screen -> (the thing, its list, the field of its address)
    for item in app["nav"]:
        if item not in names:
            p.line = app["line"]
            p.err(f'The navigation bar has "{item}", but there is no "{item}" screen.{did_you_mean(item, names)}')
        if item in records:
            p.line = app["line"]
            thing = records[item][0].display
            p.err(f'The "{item}" screen shows one {thing}, so it can\'t be in the navigation bar: open it from a card, '
                  f'a table or a link, like show a card with ..., opening the "{item}" screen for {thing}.')
    homes = [s for s in screens if s.cond.args[0].value not in records and s.file != "accounts.eng"] or \
        [s for s in screens if s.cond.args[0].value not in records]
    if not homes:
        fail('Every screen shows one thing: an app needs a screen to start on, like on the "Shards" screen ... that\'s all.',
             screens[0])
    home_name = homes[0].cond.args[0].value

    # accounts: who can open a screen or tap a button
    guards = {}                        # ("screen" or "tap", its name) -> the roles that may ([] for anyone signed in)
    for s in onlys:
        kind, name, roles = s.expr.args[0].value, s.expr.args[1].value, [a.value for a in s.expr.args[2:]]
        if app["accounts"] is None:
            fail('Only someone signed in can do it, so the app needs accounts: write the app has accounts (or: the app '
                 'has accounts with the roles "admin" and "member").', s)
        if kind == "screen" and name not in names:
            fail(f'There is no "{name}" screen.{did_you_mean(name, names)} The screens are: {", ".join(names)}.', s)
        if kind == "screen" and name in ("Sign in", "Sign up"):
            fail(f'Everyone can open the "{name}" screen: it is how they sign in.', s)
        for r in roles:
            if r not in app["accounts"]:
                fail(f'There is no role "{r}": the roles are {quoted_list(app["accounts"])}. Name them like: the app has '
                     f'accounts with the roles "admin" and "member".', s)
        if (kind, name) in guards:
            fail(f'Who can {"open the" if kind == "screen" else "tap"} "{name}"{" screen" if kind == "screen" else ""} '
                 f'is said twice: keep one.', s)
        guards[(kind, name)] = roles

    def var(name, display):
        p.user_vars.setdefault(USER + name, display)
        return p.make_var(USER + name)

    popup = lambda: var("__popup", "their popup")
    problem_of = lambda field: var("__problem " + field[2:], f"their problem with {field[2:]}")
    wrong = lambda: var("__wrong", "their wrong boxes")
    started = lambda: var("__started", "their start")
    email = lambda: var("email", "their email")
    role = lambda: var("role", "their role")

    def allowed(roles):                # whether the visitor may open the screen or tap the button
        if not roles:
            return Cmp("!=", email(), Text(""))
        tests = [Cmp("==", role(), Text(r)) for r in roles]
        return tests[0] if len(tests) == 1 else Logic("or", tests)

    def refresh(s):
        """At the start of each screen and tap: the visitor's account as it is now (an admin may have changed their
        role; a removed account is signed out)."""
        p.globals.setdefault("__account", "account")
        acct, seen = p.make_var("__account"), var("__account seen", "their account seen")
        found = [Assign(role(), Field(acct, "role", "role")), Assign(seen, Num(1))]
        matches = Cmp("==", Field(acct, "email", "email"), email())
        if app["email links"]:
            matches = Logic("and", [matches, Cmp("==", Field(acct, "email_verified", "email verified"), Num(1)),
                Cmp("==", Field(acct, "login_revision", "login revision"), var("authversion", "their authversion"))])
        out = [Assign(seen, Num(0)),
               If(Cmp("!=", email(), Text("")),
                  [ForEach(acct, p.make_var("accounts"), [If(matches, found)])]),
               If(Cmp("==", seen, Num(0)), [Assign(email(), Text("")), Assign(role(), Text(""))])]
        if os.environ.get("PLAIN_PRIVATE_MFA_REFRESH") == "1":
            out = [Eval(Builtin("mfa_refresh", []))]
        elif os.environ.get("PLAIN_EXPERIMENTAL_OIDC") == "1":
            out = [If(Builtin("oidc_current", []), [], out)]
        for st in walk_stmts(out):
            st.line, st.file = s.line, s.file
        return out
    piece = lambda kind, parts: Builtin("app_piece", [Text(kind), ListLit(parts)])

    asks = {}          # label -> the question asked before its tap (ask "..." first)
    for s in taps:
        if s.body and isinstance(s.body[0], Eval) and is_app_marker(s.body[0].expr, "app_ask"):
            label = s.cond.args[0].value
            if label in asks:
                fail(f'Two rules for "{label}" ask a question first: keep one.', s)
            asks[label] = s.body[0].expr.args[0]
            s.body = s.body[1:]
    field_of = lambda v: "f-" + slug(v.name[len(USER):])
    editing = lambda sc: var("__editing " + slug(sc), f"their changes on {sc}")      # the address a wrong tap was on

    def href(name, thing):             # the address of the screen for one thing: /shard/SHD-12
        key = records[name][2]
        return Builtin("join", [ListLit([Text(names[name] + "/"),
                                         Builtin("path_part", [Concat([Field(thing, key, p.kinds.display_of(key))])])]),
                                Text("")])

    def resolve(e, node):              # the "Shard" screen for shard -> its address
        name = e.args[0].value
        if name not in names:
            fail(f'There is no "{name}" screen.{did_you_mean(name, names)} The screens are: {", ".join(names)}.', node)
        if name in records:
            thing = records[name][0].display
            if len(e.args) < 2:
                fail(f'The "{name}" screen shows one {thing}: say which, like the "{name}" screen for {thing}.', node)
            return href(name, e.args[1])
        if len(e.args) > 1:
            fail(f'The "{name}" screen is not for one thing: write the "{name}" screen.', node)
        return Text(names[name])

    def edit_of(sc, f):                # a box that changes a field of the screen's thing keeps what is typed here first
        return var(f"__edit {slug(sc)} {f.field}", f"their change to the {p.kinds.display_of(f.field)}")
    record_vars = {rec.name for rec, _, _ in records.values()}
    removing = {s.cond.args[0].value for s in taps for st in walk_stmts(s.body)
                if isinstance(st, RemoveValue) and isinstance(st.value, Var) and st.value.name in record_vars}

    def bodies(sig):                   # what a command runs: its own sentences, or those of each version
        return [m.body for m, _ in sig.dispatch[1]] if sig.dispatch else [sig.body]

    def parts_in(stmts):               # the parts of one's own these sentences show, and those they show in turn
        found, todo = {}, [stmts]
        while todo:
            for st in walk_stmts(todo.pop()):
                if isinstance(st, CallStmt) and st.call.func.part and st.call.func.name not in found:
                    found[st.call.func.name] = st.call.func
                    for b in bodies(st.call.func):
                        todo.append(b)
                    if st.call.func.dispatch:
                        for m, _ in st.call.func.dispatch[1]:
                            found.setdefault(m.name, m)
        return found
    shown_on = {}      # a part of one's own -> the screens it is shown on, in order
    screen_parts = {}  # screen -> the parts of one's own it shows
    for s in screens:
        name = s.cond.args[0].value
        screen_parts[name] = parts_in(s.body)
        for part in screen_parts[name]:
            shown_on.setdefault(part, []).append(name)
    checked = {}       # screen -> {name of the visitor's value: field} of its boxes that check what is typed
    for s in screens:
        name = s.cond.args[0].value
        for body in [s.body] + [b for sig in screen_parts[name].values() for b in [sig.body]]:
            for st in walk_stmts(body):
                if isinstance(st, Eval) and is_app_marker(st.expr, "app_show") and \
                        st.expr.args[0].value.endswith(" box") and st.expr.args[0].value != "file box" and len(st.expr.args) > 3:
                    v = st.expr.args[2]
                    if isinstance(v, Field):
                        v = edit_of(name, v)
                    checked.setdefault(name, {})[v.name] = field_of(v)
    edits = {}         # screen -> the visitor's values of the boxes that change a field of its thing
    for s in screens:
        name = s.cond.args[0].value
        for st in walk_stmts(s.body):
            if isinstance(st, Eval) and is_app_marker(st.expr, "app_show") and len(st.expr.args) > 2 and \
                    isinstance(st.expr.args[2], Field) and \
                    (st.expr.args[0].value.endswith(" box") or st.expr.args[0].value == "choice"):
                edits.setdefault(name, []).append(edit_of(name, st.expr.args[2]).name)
    # A record's unbound text discriminator is the same for drawing and saving.
    record_input_guards = {}
    def record_box(st):
        if isinstance(st, Eval) and is_app_marker(st.expr, "app_show"):
            args = st.expr.args
            if (args[0].value.endswith(" box") or args[0].value == "choice") and isinstance(args[2], Field):
                return args[2]
    for screen_node in screens:
        name = screen_node.cond.args[0].value
        if name not in records:
            continue
        rec = records[name][0]
        for branch in screen_node.body:
            c = branch.cond if isinstance(branch, If) else None
            if not (isinstance(c, Cmp) and c.op in ("==", "!=") and isinstance(c.left, Field)
                    and isinstance(c.left.obj, Var) and c.left.obj.name == rec.name and isinstance(c.right, Text)):
                continue
            if edit_of(name, c.left).name in edits.get(name, []):
                continue
            for children, op in ((branch.then, c.op), (branch.else_ or [], "!=" if c.op == "==" else "==")):
                for st in children:
                    f = record_box(st)
                    if f is not None:
                        v = edit_of(name, f).name
                        if edits[name].count(v) != 1:
                            fail("A conditional record box must be the only box editing its field.", st)
                        record_input_guards[name, v] = Cmp(op, c.left, c.right)
    used = {s.cond.args[0].value: names_used(s.body) for s in taps}       # what each tap reads or changes
    buttons = {}       # label -> screens it is on, in order
    inputs = {}        # screen -> [(kind, var, field name)]

    def at(node, src):
        node.line, node.file = src.line, src.file
        return node

    def is_tab(s):
        return isinstance(s, Handler) and is_app_marker(s.cond, "app_layout") and s.cond.args[0].value == "tab"

    def screens_of(screen):            # the screens a part is on: its own screen, or those that show a part of one's own
        return shown_on.get(screen[1], []) if isinstance(screen, tuple) else [screen]

    def rule_offsets(rules):
        i = 0
        while i < len(rules):
            yield i
            i += {"required": 2, "number": 2, "like": 3, "matching": 3}.get(rules[i].value, 4)

    def is_matching(st):
        if not isinstance(st, Eval) or not is_app_marker(st.expr, "app_show"):
            return False
        a = st.expr.args
        return a[0].value == "text box" and any(a[3:][i].value == "matching" for i in rule_offsets(a[3:]))
    keyed = {s.cond.args[0].value for s in screens if any(is_matching(st) for st in walk_stmts(s.body))}
    inline_parent = {}
    inline_bodies = {}
    for sc in screens:
        parent = sc.cond.args[0].value
        for st in walk_stmts(sc.body):
            if not isinstance(st, Eval) or not is_app_marker(st.expr, "app_show") or st.expr.args[0].value != "repeater":
                continue
            target = st.expr.args[1].value
            if (st not in sc.body or parent in records or target not in records or target not in keyed
                    or target in inline_parent or parent in inline_parent.values()
                    or not isinstance(records[target][1], Var) or records[target][1].scope != "user"
                    or ("screen", target) in guards or ("screen", parent) in guards):
                fail("A repeater needs one visitor-owned matching record screen on one ordinary screen, without screen role gates.", st)
            inline_parent[target] = parent

    def route_key(screen, rec):
        key = records[screen][2]
        return Builtin("path_part", [Concat([Field(rec, key, p.kinds.display_of(key))])])
    def row_join(parts):
        return Builtin("join", [ListLit(parts), Text("")])
    def row_name(screen, rec, label):
        return row_join([Text("r"), route_key(screen, rec), Text("|"), Text(label)])
    live_branches = {}
    live_choices = {}
    for sc in screens:
        name = sc.cond.args[0].value
        if name not in inline_parent:
            continue
        rec = records[name][0]
        choices = [st.expr.args for st in sc.body if isinstance(st, Eval)
                   and is_app_marker(st.expr, "app_show") and st.expr.args[0].value == "choice"]
        for branch in sc.body:
            c = branch.cond if isinstance(branch, If) else None
            if not (isinstance(c, Cmp) and c.op == "==" and isinstance(c.left, Field) and isinstance(c.right, Text)
                    and isinstance(c.left.obj, Var) and c.left.obj.name == rec.name):
                continue
            found = [a for a in choices if isinstance(a[2], Field) and a[2].field == c.left.field]
            if not found:
                continue
            if (len(found) != 1 or name in live_choices or branch.else_ or
                not all(record_box(st) is not None and st.expr.args[0].value == "text box" for st in branch.then)):
                fail("A repeater choice can show one branch containing only text boxes.", branch)
            opt = found[0]
            temp = edit_of(name, c.left)
            live_choices[name] = (c.left, field_of(temp), [v.value for v in opt[3:]], temp)
            live_branches[name, id(branch)] = (c, rec)
            for st in branch.then:
                v = edit_of(name, record_box(st)).name
                if edits[name].count(v) != 1:
                    fail("A conditional record box must be the only box editing its field.", st)
                record_input_guards[name, v] = Cmp("==", temp, c.right)

    def draft_table(screen, slot):
        return var(f"__draft {slug(screen)} {slot}", f"their draft {slot} on {screen}")
    def draft_key(screen, rec):
        return href(screen, rec)
    def draft_known(screen, rec):
        return Builtin("known", [draft_table(screen, "active"), draft_key(screen, rec)])
    def draft_value(screen, rec, slot):
        return Lookup(draft_table(screen, slot), draft_key(screen, rec))

    def convert(stmts, where, screen):
        out = []
        for i, s in enumerate(stmts):
            if (screen, id(s)) in live_branches:
                c, rec = live_branches[screen, id(s)]
                field = live_choices[screen][1]
                def branch_ui(value):
                    return at(Reply([piece("dependent start", [row_name(screen, rec, field), c.right])]), s) if value is None else at(
                        If(Cmp("==", value, c.right),
                           [at(Reply([piece("dependent start", [row_name(screen, rec, field), c.right])]), s)],
                           [at(Reply([piece("dependent start", [row_name(screen, rec, field), c.right, Text("hidden")])]), s)]), s)
                out += [at(If(draft_known(screen, rec), [branch_ui(draft_value(screen, rec, field))], [branch_ui(c.left)]), s)]
                out += convert(s.then, where, screen)
                out += [at(Reply([piece("dependent end", [])]), s)]
                continue
            if isinstance(s, CallStmt) and s.call.func.part and where not in ("screen", "part"):
                fail(f'"{s.call.func.display}" is a part of your own: it is shown on a screen, so put it in on the '
                     f'"..." screen (or in another part of your own).', s)
            if isinstance(s, Eval) and is_app_marker(s.expr, "app_show"):
                kind, args = s.expr.args[0].value, s.expr.args[1:]
                if kind == "popup":
                    if where in ("screen", "top", "part"):
                        fail('A popup is shown after a tap: put "show a popup" in when someone taps "...".', s)
                    out.append(at(Assign(popup(), args[0]), s))
                    continue
                if where not in ("screen", "part"):
                    shown = "progress ring" if kind == "ring" else kind
                    fail(f'A {shown} is shown on a screen: put it in on the "..." screen, or in a part of your own '
                         f'(to show a shard tile for a shard ... that\'s all).', s)
                said = written(args[0]) if args else None
                if said == "" and kind in WORDED:
                    fail(f'A {kind} needs words: they are what people read and what a screen reader says.', s)
                if kind == "link" and said is not None and said.lower().strip(" .!?:") in VAGUE_LINKS:
                    fail(f'A link says where it goes: "{said}" says nothing on its own, and screen readers list links by '
                         f'their words. Write it like: show a link "Pricing" to "/pricing".', s)
                if kind.endswith(" chart"):       # the points of the chart are worked out on the screen
                    out.append(at(Reply([piece("chart start", [args[1]])]), s))
                    out.append(at(Reply([Builtin("app_piece", [Text(kind), args[0]])]), s))
                    out.append(at(Reply([piece("chart end", [])]), s))
                    continue
                if kind in ("table", "list"):
                    prefix = "table" if kind == "table" else "list"
                    row, items, heads, cells = args[:4]
                    line = piece(prefix + " row", cells.items) if len(args) == 4 else \
                        piece(prefix + " link row", [resolve(args[4], s)] + cells.items)     # each row opens its screen
                    out.append(at(Reply([piece(prefix + " start", heads.items)]), s))
                    out.append(at(ForEach(row, items, [at(Reply([line]), s)]), s))
                    out.append(at(Reply([piece(prefix + " end", [])]), s))
                    continue
                if kind == "repeater":
                    target = args[0].value
                    rec, items, _ = records[target]
                    row = inline_bodies[target]
                    count = var("__inline count " + slug(target), "their repeated row count")
                    inside = [at(If(Cmp(">=", count, Num(24)), [at(Break(), s)]), s),
                              at(Assign(count, Bin("+", count, Num(1))), s)]
                    out.extend([at(Assign(count, Num(0)), s), at(ForEach(rec, items, inside + row), s)])
                    continue
                if kind == "button":
                    label = args[0].value
                    buttons.setdefault(label, [])
                    for sc in screens_of(screen):
                        if sc not in buttons[label]:
                            buttons[label].append(sc)
                    parts = [args[2] if len(args) == 3 else Text(label), Text("/tap/" + slug(label))] + list(args[1:2])     # and its icon
                    if label in asks:                     # the question asked before the tap: when the screen is made
                        parts = parts[:3] + [Text("")] * (3 - len(parts)) + [asks[label]]
                    boxes = {n: f for sc in screens_of(screen) for n, f in checked.get(sc, {}).items()}
                    saved = set() if label in removing else {n for sc in screens_of(screen) for n in edits.get(sc, [])}
                    if boxes:                             # the boxes of its screens its tap uses, checked first
                        fields = [f for n, f in boxes.items() if n in used.get(label, ()) or n in saved]
                        parts = parts + [Text("")] * (4 - len(parts)) + [Text(" ".join(fields) or "none")]
                    if screen in inline_parent:
                        rec = records[screen][0]
                        parts[1] = row_join([parts[1], Text("/r"), route_key(screen, rec)])
                        if boxes and fields:
                            split = []
                            for f in fields:
                                if split:
                                    split.append(Text(" "))
                                split.append(row_name(screen, rec, f))
                            parts[4] = row_join(split)
                    if label in removing:                 # its tap removes the thing of its screen
                        parts = parts + [Text("")] * (5 - len(parts)) + [Text("danger")]
                elif (kind.endswith(" box") or kind == "choice") and isinstance(args[1], Field):
                    # a box (or a choice) that changes the thing of the screen
                    f = args[1]
                    rec = records[screen][0] if where == "screen" and screen in records else None
                    if rec is None or not isinstance(f.obj, Var) or f.obj.name != rec.name:
                        if rec is None:
                            fail(f'A box changes a field of the thing a screen is for: on the "Shard" screen for a shard '
                                 f'in their shards by its code, show a {kind} "{args[0].value}" as the name of the '
                                 f'shard. Elsewhere a box keeps a value of the visitor: as their name.', s)
                        fail(f'A box on the "{screen}" screen changes the {rec.display} it shows: show a {kind} '
                             f'"{args[0].value}" as the {p.kinds.display_of(f.field)} of the {rec.display}.', s)
                    temp = edit_of(screen, f)
                    field = field_of(temp)
                    rules = list(args[2:]) if kind != "choice" else []
                    for i in range(len(rules)):
                        if rules[i].value != "matching":
                            continue
                        # Only rule tags may introduce a matching argument.
                        if i not in rule_offsets(rules):
                            continue
                        target = rules[i + 1].value
                        candidates = [st.expr.args[2] for screen_node in screens
                            if screen_node.cond.args[0].value == screen
                            for st in screen_node.body
                            if isinstance(st, Eval) and is_app_marker(st.expr, "app_show")
                            and st.expr.args[0].value == "text box" and st.expr.args[1].value == target
                            and isinstance(st.expr.args[2], Field)]
                        if len(candidates) != 1 or candidates[0].field == f.field:
                            fail('A matching check names one different top-level text box on the same record screen.', s)
                        rules[i + 1] = Text(field_of(edit_of(screen, candidates[0])))
                    opts = list(args[2:]) if kind == "choice" else []
                    inputs.setdefault(screen, []).append((kind, temp, field, [a.value for a in rules + opts], f))
                    if screen in keyed and f.field == records[screen][2]:
                        fail("A matching record form must not edit its record key.", s)
                    render_name = row_name(screen, rec, field) if screen in inline_parent else Text(field)
                    render_rules = list(rules)
                    if screen in inline_parent:
                        for i in rule_offsets(rules):
                            if rules[i].value == "matching":
                                render_rules[i + 1] = row_name(screen, rec, rules[i + 1].value)
                    draft = draft_value(screen, rec, field) if screen in keyed else temp
                    if rules and kind != "choice":
                        problem = draft_value(screen, rec, field + " problem") if screen in keyed else problem_of(field)
                        made_box = lambda value: at(Reply([piece(kind, [args[0], render_name, Concat([value]),
                                                                        Concat([problem if value is draft else Text("")])] + render_rules)]), s)
                    else:
                        made_box = lambda value: at(Reply([piece(kind, [args[0], render_name, Concat([value])] + opts)]), s)
                    present = draft_known(screen, rec) if screen in keyed else Cmp("==", editing(screen), href(screen, rec))
                    out.append(at(If(present, [made_box(draft)], [made_box(f)]), s))
                    continue
                elif kind == "text box" and any(args[2:][i].value == "matching" for i in rule_offsets(args[2:])):
                    fail('A matching check needs a text box editing a field on a record screen.', s)
                elif kind == "file box":
                    v, field = args[1], field_of(args[1])
                    for sc in screens_of(screen):
                        inputs.setdefault(sc, []).append((kind, v, field, [a.value for a in args[2:]], None))
                    parts = [args[0], Text(field)] + list(args[2:])
                elif kind.endswith(" box") and len(args) > 2:          # a box that checks what is typed
                    v = args[1]
                    field = field_of(v)
                    problem = problem_of(field)
                    for sc in screens_of(screen):
                        inputs.setdefault(sc, []).append((kind, v, field, [a.value for a in args[2:]], None))
                    out.append(at(Reply([piece(kind, [args[0], Text(field), Concat([v]), Concat([problem])]
                                               + list(args[2:]))]), s))
                    out.append(at(Assign(problem, Text("")), s))      # the message is shown once
                    continue
                elif kind.endswith(" box") or kind == "choice":
                    v = args[1]
                    field = field_of(v)
                    for sc in screens_of(screen):
                        inputs.setdefault(sc, []).append((kind, v, field, [a.value for a in args[2:]], None))
                    parts = [args[0], Text(field), Concat([v])] + list(args[2:])
                else:                                     # the "Shard" screen for shard -> its address
                    parts = [resolve(a, s) if is_app_marker(a, "app_href") else a for a in args]
                shown = at(Reply([piece(kind, parts)]), s)
                if kind == "button" and ("tap", args[0].value) in guards:     # shown only to those who may tap it
                    shown = at(If(allowed(guards[("tap", args[0].value)]), [shown]), s)
                out.append(shown)
                continue
            if isinstance(s, Eval) and is_app_marker(s.expr, "app_ask"):
                fail('Ask "..." first goes at the start of when someone taps "...": the question is asked before the '
                     'tap does anything.', s)
            if isinstance(s, Eval) and is_app_marker(s.expr, "app_goto"):
                name = s.expr.args[0].value
                if name not in names:
                    fail(f'There is no "{name}" screen.{did_you_mean(name, names)} The screens are: {", ".join(names)}.', s)
                if where in ("top", "part"):
                    fail(f'Going to a screen works after a tap: put go to the "{name}" screen in when someone taps "...".', s)
                out.append(at(Eval(Builtin("redirect", [resolve(Builtin("app_href", s.expr.args), s)])), s))
                continue
            if isinstance(s, Handler) and is_app_marker(s.cond, "app_layout"):
                kind = s.cond.args[0].value
                if where not in ("screen", "part"):
                    what = {"tab": "Tabs are shown on a screen: put them",
                            "fold": "A section that opens and closes is shown on a screen: put it",
                            "dialog": "A dialog is shown on a screen: put it"}.get(
                        kind, "Side by side and columns arrange the parts of a screen: put them")
                    fail(f'{what} in on the "..." screen.', s)
                if kind == "fragment":
                    if any(not isinstance(st, Print) and not (
                            isinstance(st, Eval) and is_app_marker(st.expr, "app_show")
                            and st.expr.args[0].value in ("heading", "stat", "badge")) for st in s.body):
                        fail("A live fragment can contain only display text, headings, stats and badges.", s)
                    out.append(at(Reply([piece("fragment start", list(s.cond.args[1:]))]), s))
                    out += convert(s.body, where, screen)
                    out.append(at(Reply([piece("fragment end", [])]), s))
                    continue
                if kind == "tab":
                    first, last = i == 0 or not is_tab(stmts[i - 1]), i + 1 == len(stmts) or not is_tab(stmts[i + 1])
                    if first:
                        run = []
                        for t in stmts[i:]:
                            if not is_tab(t):
                                break
                            label = t.cond.args[1].value
                            if label in run:
                                fail(f'The "{label}" tab is written twice in these tabs.', t)
                            run.append(label)
                        if len(run) < 2:
                            fail(f'Tabs come in twos or more: after in the "{run[0]}" tab ... that\'s all, write the '
                                 f'next one, like in the "Settings" tab ... that\'s all.', s)
                        out.append(at(Reply([piece("tabs start", [Text(x) for x in run])]), s))
                    out.append(at(Reply([piece("tab start", [Text("first" if first else "")])]), s))
                    out += convert(s.body, where, screen)
                    out.append(at(Reply([piece("tab end", [])]), s))
                    if last:
                        out.append(at(Reply([piece("tabs end", [])]), s))
                    continue
                start, end, args = {"fold": ("fold start", "fold end", s.cond.args[1:]),
                                    "dialog": ("dialog start", "dialog end", s.cond.args[1:])}.get(
                    kind, ("group start", "group end", s.cond.args[:1]))
                out.append(at(Reply([piece(start, list(args))]), s))
                out += convert(s.body, where, screen)
                out.append(at(Reply([piece(end, [])]), s))
                continue
            if isinstance(s, If) and where in ("screen", "part") and is_empty_test(s.cond):
                # when their shards are empty, say "No shards yet": what a screen shows when there is nothing yet
                s.then = ([at(Reply([piece("group start", [Text("empty")])]), s)] + convert(s.then, where, screen)
                          + [at(Reply([piece("group end", [])]), s)])
                if s.else_:
                    s.else_ = convert(s.else_, where, screen)
                out.append(s)
                continue
            if isinstance(s, Print) and where in ("screen", "part"):
                out.append(at(Reply([piece("text", [Concat(s.parts)])]), s))
                continue
            if isinstance(s, FuncDef):           # only a part of one's own shows parts; it is on the screens that show it
                s.sig.body = convert(s.sig.body, "part", ("part", s.sig.name)) if s.sig.part else \
                    convert(s.sig.body, "top", None)
            for attr in ("then", "else_", "body", "handler"):
                sub = getattr(s, attr, None)
                if isinstance(sub, list):
                    setattr(s, attr, convert(sub, where, screen))
            out.append(s)
        return out

    rest = convert(rest, "top", None)
    start_body = convert(starts[0].body, "start", None) if starts else []
    nav = [Text(n) for n in app["nav"]] + [Text(names[n]) for n in app["nav"]]
    if app["nav icons"]:
        nav += [Text(app["nav icons"].get(n, "")) for n in app["nav"]]
    for sc in screens:
        name = sc.cond.args[0].value
        if name in inline_parent:
            inline_bodies[name] = ([at(Reply([piece("group start", [Text("empty")])]), sc)]
                                   + convert(sc.body, "screen", name)
                                   + ([at(Reply([piece("choice refresh", [row_join([Text("/repeat-choice/"),
                                       Text(slug(name)), Text("/r"), route_key(name, records[name][0])])])]), sc)] if name in live_choices else [])
                                   + [at(Reply([piece("group end", [])]), sc)])
    made, denied = [], {}
    for s in screens:
        name = s.cond.args[0].value
        path = names[name]
        unnamed = not has_heading(s.body) and not any(has_heading(sig.body) for sig in screen_parts[name].values())
        body = inline_bodies[name] if name in inline_parent else convert(s.body, "screen", name)
        if unnamed:                       # a screen reader starts with the screen's heading: its name, for it alone
            body = [at(Reply([piece("screen name", [Text(name)])]), s)] + body
        first = []
        if starts:
            first.append(at(If(Cmp("==", started(), Num(0)), [at(Assign(started(), Num(1)), starts[0])] + start_body),
                            starts[0]))
        encoding = [Text("multipart")] if any(b[0] == "file box" for b in inputs.get(name, [])) else []
        if app["component script"]:
            encoding = (encoding or [Text("")]) + [Text(app["component script"])]
        top = lambda here: [at(Reply([piece("page start", [Text(app["name"] or name), Text(name),
                                                          Text(look_classes(app)), Text(app["accent"]), Text(app["ink"]),
                                                          here, popup(), Text(app["style"]), Text(look_css(app))] + encoding)]), s),
                            at(Assign(popup(), Text("")), s)]
        end = at(Reply([piece("page end", [Text(path), Text(str(len(app["nav"])))] + nav + [Text(app["name"])])]), s)
        if ("screen", name) in guards:        # the page for a role that may not open the screen
            denied[name] = top(Builtin("request_path", [])) + [
                at(Reply([piece("group start", [Text("empty")])]), s),
                at(Reply([piece("heading", [Text("Not allowed")])]), s),
                at(Reply([piece("text", [Text(f"Your account can't open the {name} screen.")])]), s),
                at(Reply([piece("link", [Text(f"Back to {home_name}"), Text(names[home_name])])]), s),
                at(Reply([piece("group end", [])]), s), end, at(Reply([piece("not allowed", [])]), s)]
        if name in inline_parent:
            made.append(at(Handler(Builtin("web_is", [Text("GET"), Text(path + "/{_record}")]),
                                   [at(Eval(Builtin("redirect", [Text(names[inline_parent[name]])])), s)]), s))
            continue
        if name not in records:
            made.append(at(Handler(Builtin("web_is", [Text("GET"), Text(path)]), first + top(Text(path)) + body + [end]), s))
            continue
        # the screen for one thing: find it by its address, or say it is not here
        rec, items, key = records[name]
        if edits.get(name) and not any(sc == name and label not in removing for label, scs in buttons.items()
                                       for sc in scs):
            fail(f'The boxes on the "{name}" screen change the {rec.display} when a button is tapped: add one, like '
                 f'show a button "Save".', s)
        found = var("__found", "their found")
        page = [at(Assign(found, Num(1)), s)] + top(href(name, rec)) + body + [end, at(Break(), s)]
        same = Cmp("==", Concat([Field(rec, key, p.kinds.display_of(key))]), Builtin("form_value", [Text("_record")]))
        home = names[home_name]
        missing = top(Builtin("request_path", [])) + [
            at(Reply([piece("group start", [Text("empty")])]), s),
            at(Reply([piece("heading", [Text("Not found")])]), s),
            at(Reply([piece("text", [Text(f"There is no {name.lower()} at this address. It may have been removed.")])]), s),
            at(Reply([piece("link", [Text(f"Back to {home_name}"), Text(home)])]), s),
            at(Reply([piece("group end", [])]), s), end, at(Reply([piece("not found", [])]), s)]
        made.append(at(Handler(Builtin("web_is", [Text("GET"), Text(path + "/{_record}")]),
                               first + [at(Assign(found, Num(0)), s), at(ForEach(rec, items, [at(If(same, page), s)]), s),
                                        at(If(Cmp("==", found, Num(0)), missing), s)]), s))
    for s in taps:
        label = s.cond.args[0].value
        if label not in buttons:
            near = close(label, buttons)
            if near:
                fail(f'There is no button "{label}" on any screen. Did you mean "{near}"?', s)
            fail(f'There is no button "{label}" on any screen. Show one with: show a button "{label}".', s)
    tapped = {s.cond.args[0].value for s in taps}
    for label, where in buttons.items():
        if label not in tapped:
            p.line, p.file = screens[0].line, screens[0].file
            for sc in screens:
                if sc.cond.args[0].value == where[0]:
                    p.line, p.file = sc.line, sc.file
            p.err(f'The button "{label}" does nothing: add when someone taps "{label}".')
    for (kind, name) in guards:
        if kind == "tap" and name not in buttons:
            s = next(o for o in onlys if o.expr.args[1].value == name and o.expr.args[0].value == "tap")
            fail(f'There is no button "{name}" on any screen.{did_you_mean(name, buttons)}', s)
    secret = [v for boxes in inputs.values() for kind, v, _, _, _ in boxes if kind == "password box"]
    screen_of_path = {path: name for name, path in names.items()}
    tap_of_path = {"/tap/" + slug(label): label for label in buttons}

    def tap_home(label):               # where a tap goes back to: its screen, or the first one from a screen for one thing
        return names[home_name] if buttons[label][0] in records else names[buttons[label][0]]

    def guard(h):
        """A screen or tap of an app with accounts: the visitor's account first, then whether they may open or tap
        it. Someone not signed in goes to the "Sign in" screen (and comes back after); a role that may not gets a
        403 page, or for a tap its screen again with a popup. A password typed in a tap is forgotten when it ends."""
        method, path = h.cond.args[0].value, h.cond.args[1].value
        body, s = h.body, h
        sign_in = [at(Assign(var("destination", "their destination"),
                             Builtin("request_path", []) if method == "GET" else Text(tap_home(tap_of_path[path]))), s),
                   at(Eval(Builtin("redirect", [Text(names["Sign in"])])), s)]
        if method == "GET":
            name = screen_of_path.get(path[:-len("/{_record}")] if path.endswith("/{_record}") else path)
            roles = guards.get(("screen", name))
            if roles is not None:
                body = [at(If(Cmp("==", email(), Text("")), sign_in,
                              [at(If(allowed(roles), body, denied[name]), s)] if roles else body), s)]
        else:
            label = tap_of_path.get(path)
            roles = guards.get(("tap", label))
            if roles is not None:
                no = [at(Eval(Builtin("redirect", [Text(tap_home(label))])), s),
                      at(Assign(popup(), Text("Your account can't do this.")), s)]
                body = [at(If(Cmp("==", email(), Text("")), sign_in,
                              [at(If(allowed(roles), body, no), s)] if roles else body), s)]
            body = body + [at(Assign(v, Text("")), s) for v in secret]
        h.body = refresh(s) + body
        return h

    def fill(kind, v, field, rules, s):          # what was typed in a box, into the value it is kept in
        if kind == "file box":
            data = Builtin("keep_upload", [Text(field), Num(int(rules[0])), Text(rules[1])])
            spec = ("kind", p.kinds.by_name["__plain_upload"])
            return at(If(Builtin("has_upload", [Text(field)]), [at(Assign(v, FromJson(data, spec)), s)]), s)
        if kind == "choice":
            return at(Assign(v, Builtin("form_choice", [Text(field), ListLit([Text(x) for x in rules])])), s)
        got = Builtin("form_value", [Text(field)])
        if kind == "number box" or kind == "decimal box":
            conv, zero = ("to_int", Num(0)) if kind == "number box" else ("to_float", Dec(0.0))
            return at(If(Builtin("is_number", [got]), [at(Assign(v, Builtin(conv, [got])), s)], [at(Assign(v, zero), s)]), s)
        return at(Assign(v, got), s)

    def record_tap(s, label, sc, stage_only=False):
        """A tap on the screen for one thing: find the thing by the address the tap was sent from, keep what was
        typed, check it, change the thing's fields and then do the tap's own work. A tap that removes the thing
        changes none of its fields and goes back to the first screen."""
        rec, items, key = records[sc]
        gone = label in removing
        all_boxes = inputs.get(sc, [])
        strict = sc in keyed
        if sc in inline_parent and len(all_boxes) > 5:
            fail("A repeater supports at most five fields per row.", s)
        controller = live_choices.get(sc)
        if strict and any((kind != "text box" and not (kind == "choice" and controller and v.name == controller[3].name))
                          or f is None for kind, v, _, _, f in all_boxes):
            fail("A matching record form currently supports only text boxes for fields of its record.", s)
        read = "body_form_value" if strict else "form_value"
        name = (lambda field: row_name(sc, rec, field)) if sc in inline_parent else Text
        boxes = [b for b in all_boxes if b[4] is None or not gone]
        def visible(v, st):
            cond = record_input_guards.get((sc, v.name))
            return at(If(cond, [st]), s) if cond is not None else st
        fills = [visible(v, at(Assign(v, Builtin(read, [name(field)])), s) if strict else fill(kind, v, field, rules, s)) for kind, v, field, rules, _ in boxes]
        if strict:
            fills = [at(Assign(v, Text("")), s) for kind, v, _, _, _ in boxes] + fills
            if controller and not gone:
                ctrl = controller[3]
                fills = [st for st in fills if not isinstance(st, Assign) or not isinstance(st.target, Var) or st.target.name != ctrl.name]
                fills.insert(0, at(Assign(ctrl, Builtin(read, [name(controller[1])])), s))
        tests = [visible(v, box_check(kind, v, field, rules, problem_of(field), wrong(), read, name)) for kind, v, field, rules, f in boxes
                 if rules and kind not in ("file box", "choice") and (f is not None or v.name in used.get(label, ()))]
        for kind, v, field, rules, f in boxes:
            if rules and kind not in ("file box", "choice") and (f is not None or v.name in used.get(label, ())):
                fills.append(at(Assign(problem_of(field), Text("")), s))
        for st in walk_stmts(tests):
            at(st, s)
        def save_field(f, v, field):
            save = at(Assign(f, v), s)
            if strict:
                save = at(If(Builtin("body_form_has", [name(field)]), [save]), s)
            return visible(v, save)
        saves = [save_field(f, v, field) for _, v, field, _, f in boxes if f is not None]
        here = lambda: at(Eval(Builtin("redirect", [Text(names[inline_parent[sc]]) if sc in inline_parent else href(sc, rec)])), s)     # the address again: the key may change
        body = convert(s.body, "tap", None)
        def draft_slots():
            return ["active"] + [slot for kind, v, field, rules, f in all_boxes
                                for slot in ([field, field + " problem"] if rules and kind != "choice" else [field])]
        clear = [at(RemoveKey(draft_table(sc, slot), draft_key(sc, rec)), s) for slot in draft_slots()] if strict else []
        if saves:
            body = (clear + saves if strict else saves + [at(Assign(editing(sc), Text("")), s)]) + [here()] + body
        if gone and edits.get(sc):
            body = (clear if strict else [at(If(Cmp("==", editing(sc), href(sc, rec)), [at(Assign(editing(sc), Text("")), s)]), s)]) + body
        if stage_only:
            keep = [at(Assign(draft_value(sc, rec, "active"), Num(1)), s)]
            for kind, v, field, rules, f in boxes:
                keep.append(at(Assign(draft_value(sc, rec, field), v), s))
                if rules and kind != "choice":
                    keep.append(at(Assign(draft_value(sc, rec, field + " problem"), Text("")), s))
            room = Logic("or", [draft_known(sc, rec), Cmp("<", Builtin("length", [draft_table(sc, "active")]), Num(24))])
            body = [at(If(room, keep), s)]
        elif tests:                             # the tap does its work only when every box it uses is right
            invalid = [at(Assign(editing(sc), href(sc, rec)), s)] if saves else []
            if strict and saves:
                keep = [at(Assign(draft_value(sc, rec, "active"), Num(1)), s)]
                for kind, v, field, rules, f in boxes:
                    keep.append(at(Assign(draft_value(sc, rec, field), v), s))
                    if rules and kind != "choice":
                        keep.append(at(Assign(draft_value(sc, rec, field + " problem"), problem_of(field)), s))
                room = Logic("or", [draft_known(sc, rec), Cmp("<", Builtin("length", [draft_table(sc, "active")]), Num(24))])
                invalid = [at(If(room, keep, [at(Assign(popup(), Text("There are already 24 unsaved record drafts.")), s)]), s)]
            body = [at(Assign(wrong(), Num(0)), s)] + tests + [at(If(Cmp("==", wrong(), Num(0)), body, invalid), s)]
        back = names[home_name] if gone else None
        go = at(Eval(Builtin("redirect", [Text(back)])), s) if back else here()
        same = Cmp("==", href(sc, rec), Builtin(read, [Text("_back")]))
        if sc in inline_parent:
            row = Field(rec, key, p.kinds.display_of(key))
            same = Logic("and", [Cmp("==", row_join([Text("r"), Concat([row])]), Builtin("form_value", [Text("__row")])),
                                 Cmp("==", Builtin(read, [Text("_back")]), Text(names[inline_parent[sc]]))])
        if strict:
            same = Logic("and", [Builtin("body_form_valid", []), same])
        if controller and not gone:
            options = [Cmp("==", Builtin(read, [name(controller[1])]), Text(v)) for v in controller[2]]
            valid_choice = options[0] if len(options) == 1 else Logic("or", options)
            same = Logic("and", [same, valid_choice])
        return [at(Eval(Builtin("redirect", [Text(names[home_name])])), s),     # when the thing is no longer there
                at(ForEach(rec, items, [at(If(same, [go] + fills + body + [at(Break(), s)]), s)]), s)]

    for sc in live_choices:
        stage = next(s for s in screens if s.cond.args[0].value == sc)
        fake = at(Handler(Builtin("app_tap", [Text("__stage")]), []), stage)
        made.append(at(Handler(Builtin("web_is", [Text("POST"), Text("/repeat-choice/" + slug(sc) + "/{__row}")]),
                               record_tap(fake, "__stage", sc, stage_only=True)), stage))
    for s in taps:
        label = s.cond.args[0].value
        where = buttons[label]
        own = [sc for sc in where if sc in records]
        if own and len(where) > 1:
            other = next(sc for sc in where if sc != own[0])
            fail(f'The button "{label}" is on the "{own[0]}" screen, which shows one {records[own[0]][0].display}, and '
                 f'also on the "{other}" screen: give one of them other words.', s)
        if own:
            made.append(at(Handler(Builtin("web_is", [Text("POST"), Text("/tap/" + slug(label) + ("/{__row}" if own[0] in inline_parent else ""))]),
                                   record_tap(s, label, own[0])), s))
            continue
        first = [at(Eval(Builtin("redirect", [Text(names[where[0]])])), s)] if len(where) > 1 else []
        checks = False
        for sc in where:
            fills = [at(Eval(Builtin("redirect", [Text(names[sc])])), s)]
            tests = []
            for kind, v, field, rules, _ in inputs.get(sc, []):
                if rules and kind not in ("file box", "choice") and v.name in used.get(label, ()):
                    tests.append(box_check(kind, v, field, rules, problem_of(field), wrong()))
                    for st in walk_stmts(tests[-1:]):
                        at(st, s)
            for kind, v, field, rules, _ in inputs.get(sc, []):
                fills.append(fill(kind, v, field, rules, s))
            fills += tests                        # what was typed is kept, so a wrong box shows it with the message
            checks = checks or bool(tests)
            if len(where) == 1:
                first += fills
            else:
                first.append(at(If(Cmp("==", Builtin("form_value", [Text("_back")]), Text(names[sc])), fills), s))
        body = convert(s.body, "tap", None)
        if label == "Sign in" and s.file == "accounts.eng":
            login = var("login", "their login")
            body += [at(Eval(Builtin("signin_result", [login, Cmp("!=", email(), Text(""))])), s)]
            locked = at(Assign(popup(), Text("The email or the password is wrong.")), s)
            body = [at(If(Builtin("signin_allowed", [login]), body, [locked]), s)]
        if checks:                                # the tap does its work only when every box it uses is right
            first.insert(0, at(Assign(wrong(), Num(0)), s))
            body = [at(If(Cmp("==", wrong(), Num(0)), body), s)]
        made.append(at(Handler(Builtin("web_is", [Text("POST"), Text("/tap/" + slug(label))]), first + body), s))
    if app["accounts"] is not None:
        made = [guard(h) for h in made]
    start = Text(names[home_name])
    home = at(Handler(Builtin("web_is", [Text("GET"), Text("/")]),
                      [at(Eval(Builtin("redirect", [start])), homes[0])]), homes[0])
    if any(box[0] == "file box" for boxes in inputs.values() for box in boxes):
        rest.append(at(Eval(Builtin("enable_uploads", [])), homes[0]))
    out = keep_stored(rest + made + [home])
    for version, src in versions.items():
        prefix = f"/api/{version}"
        if not any(s.expr.args[0].value == prefix or s.expr.args[0].value.startswith(prefix + "/") for s in apis):
            fail(f'The app has no endpoints for API version "{version}".', src)
    if sockets:
        if any(s.expr.name == "app_owned" for s in apis):
            fail("WebSocket rooms cannot share an app with owned or workspace record routes.", sockets[0])
        from .values import path_match
        paths = [s.cond.args[1].value for s in out if isinstance(s, Handler) and
                 is_app_marker(s.cond, "web_is") and s.cond.args[0].value == "GET"]
        for src in sockets:
            address, role_name = src.expr.args
            if any(path_match(path, address.value) is not None for path in paths):
                fail(f'The WebSocket address "{address.value}" already has a GET rule.', src)
            paths.append(address.value)
            accounts = app["accounts"]
            roles = [role_name.value] if role_name.value else []
            if roles and (accounts is None or roles[0] not in accounts):
                fail(f'The WebSocket role "{roles[0]}" is not declared by the app.', src)
            body = [at(Eval(piece("websocket room", [address, Text("account" if accounts is not None else "session")])), src)]
            if accounts is not None:
                body = refresh(src) + [at(If(allowed(roles), body,
                                     [at(Eval(piece("websocket denied", [])), src)]), src)]
            out.append(at(Handler(Builtin("web_is", [Text("GET"), address]), body), src))
    if not apis:
        return out

    from .values import path_match
    routes = [(s.cond.args[0].value, s.cond.args[1].value) for s in out if isinstance(s, Handler) and
              is_app_marker(s.cond, "web_is")]

    def api_route(path, body, src, method="GET", rest=False):
        if any((m == method or m == "*") and path_match(route, path) is not None for m, route in routes):
            fail(f'The app API address "{path}" already has a {method} rule.', src)
        routes.append((method, path))
        args = [Text(method), Text(path)]
        if rest:
            args.append(Text("rest-header-token"))
        out.append(at(Handler(Builtin("web_is", args), body), src))

    from .typed_request import contract
    links = []
    typed_paths = set()
    for s in apis:
        if s.expr.name != "app_typed":
            continue
        address, path_kind, query_kind, body_kind, access_role = (a.value for a in s.expr.args)
        try:
            encoded = contract(p.kinds, address, path_kind, query_kind, body_kind)
        except ValueError as err:
            fail(str(err), s)
        role_list = [access_role] if access_role else []
        if access_role and (app["accounts"] is None or access_role not in app["accounts"]):
            fail("A checked API role must be declared by the app.", s)
        def overlaps(other):
            a, b = address.strip("/").split("/"), other.strip("/").split("/")
            return len(a) == len(b) and all(x == y or (x.startswith("{") and x.endswith("}")) or
                                           (y.startswith("{") and y.endswith("}")) for x, y in zip(a, b))
        targets = [r for r in out if isinstance(r, Handler) and is_app_marker(r.cond, "web_is")
                   and r.cond.args[0].value in ("POST", "*") and overlaps(r.cond.args[1].value)]
        if (address in typed_paths or len(targets) != 1 or len(targets[0].cond.args) != 2 or
                [a.value for a in targets[0].cond.args] != ["POST", address]):
            fail("A checked API needs exactly one matching ordinary POST rule and no overlapping POST rule.", s)
        r = targets[0]
        if any(other.expr.name == "app_rest" and overlaps(other.expr.args[0].value) for other in apis):
            fail("A checked API cannot overlap a generated resource.", s)
        for other in apis:
            if other.expr.name == "app_owned":
                base = other.expr.args[0].value
                if overlaps(base) or overlaps(base + "/{_owned_key}"):
                    fail("A checked API cannot overlap a generated owned record route.", s)
        typed_paths.add(address)
        access = "role: " + access_role if access_role else "signed-in" if app["accounts"] is not None else "session"
        meta = Builtin("api_typed", [Text(encoded), Text(address), Text(access)])
        guarded = [at(If(Cmp("==", piece("typed check", [meta, Text(address)]), Text("ok")), r.body), s)]
        if app["accounts"] is not None:
            guarded = refresh(s) + [at(If(allowed(role_list), guarded, [at(Eval(piece("rest denied", [])), s)]), s)]
        r.body = guarded
        r.cond.args.append(Text("rest-header-token"))
        links.append(f'<li>POST <a href="{address}">{address}</a></li>')
    for s in apis:
        if s.expr.name == "app_typed":
            continue
        if s.expr.name == "app_owned":
            address, name, key, owner, edit, required_role, *ws = s.expr.args
            current = p.make_var(name.value)
            declared = Builtin("api_workspace" if ws else "api_owned", [address, edit])
            data = Builtin("owned_acl", [current, declared, key, owner, edit, email(), required_role, var("role", "their role")])
            if ws:
                active = var("__workspace epoch", "their workspace epoch")
                data = Builtin("workspace_acl", [*data.args, *ws, active])
                for route, methods in (("/workspace", ("GET","POST","*")), ("/workspace/events/{_workspace_epoch}", ("GET","*"))):
                    if any(path_match(existing, route) is not None or path_match(route, existing) is not None
                           for _, existing in routes):
                        fail("A workspace address conflicts with an existing route.", s)
                    for method in methods:
                        api_route(route, refresh(s) + [at(Eval(data), s)], s, method, rest=True)
                links.append('<li>GET/POST <a href="/workspace">/workspace</a> (active workspace)</li>')
            ui = "/owned" + address.value[4:]
            for base, verb in ((address.value, "PATCH"), (ui, "POST")):
                leaf = base + "/{_owned_key}"
                for existing_method, existing in routes:
                    if any(path_match(existing, probe) is not None or path_match(probe, existing) is not None
                           for probe in (base, leaf)):
                        fail("An owned record address conflicts with an existing route.", s)
                for route, methods in ((base, ("GET", "*")), (leaf, ("GET", verb, "*"))):
                    for method in methods:
                        op = Assign(current, data) if method == verb else Eval(data)
                        api_route(route, refresh(s) + [at(op, s)], s, method, rest=True)
            links.append(f'<li>GET <a href="{address.value}">{address.value}</a> (owned records)</li>')
            continue
        address, value = s.expr.args
        if s.expr.name == "app_rest":
            roles = [value.value] if value.value else []
            if roles and app["accounts"] is None:
                fail("A resource role needs an app with accounts.", s)
            if roles and roles[0] not in app["accounts"]:
                fail(f'The resource role "{roles[0]}" is not declared by the app.', s)
            current = var("__rest " + address.value, "their resource at " + address.value)
            access = "role: " + roles[0] if roles else "signed-in" if app["accounts"] is not None else "session"
            for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "*"):
                data = piece("rest resource", [current, Builtin("api_resource", [address, Text(access)])])
                action = at(Eval(data) if method in ("GET", "*") else Assign(current, data), s)
                body = [action]
                if app["accounts"] is not None:
                    body = refresh(s) + [at(If(allowed(roles), body,
                              [at(Eval(piece("rest denied", [])), s)]), s)]
                api_route(address.value, body, s, method, rest=True)
                if method != "*":
                    links.append(f'<li>{method} <a href="{address.value}">{address.value}</a></li>')
            continue
        if app["accounts"] is not None and value.name == "accounts":
            fail("An app API can't publish the accounts list. Make a list with just the public fields first.", s)
        if value.scope == "user" and value.name[len(USER):] in app["keeps"]:
            said = app["keeps"][value.name[len(USER):]]
            fail(f'The app keeps {said} for every visitor, so they are no one\'s own: write the {said}, not their {said}.', s)
        first = []
        if value.scope == "user" and starts:
            first.append(at(If(Cmp("==", started(), Num(0)), [at(Assign(started(), Num(1)), starts[0])] + start_body),
                            starts[0]))
        out_body = first + [at(Reply([piece("api json", [Builtin("api_data", [value, address])])]), s)]
        api_route(address.value, out_body, s)
        links.append(f'<li>GET <a href="{address.value}">{address.value}</a></li>')
    docs = '<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>API</title><h1>API</h1><ul>' + \
        "".join(links) + '</ul><p><a href="/openapi.json">OpenAPI document</a></p></html>'
    api_route("/api", [at(Reply([Text(docs)]), apis[0])], apis[0])
    api_route("/openapi.json", [at(Reply([piece("api json", [Builtin("api_schema", [])])]), apis[0])], apis[0])
    for version, src in versions.items():
        api_route(f"/api/{version}/openapi.json",
                  [at(Reply([piece("api json", [Builtin("api_schema", [Text(version)])])]), src)], src)
    return out
