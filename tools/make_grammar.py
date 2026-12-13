"""Make the editor grammar (TextMate, used by VS Code and others) from lexicon.json, so highlighting
always knows exactly the words the compilers know. Run: python3 tools/make_grammar.py"""

import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# keyword groups: what the words do, for the colours editors give them
GROUPS = {
    "keyword.control.plain": ["IF", "OTHERWISE", "THEN", "REPEAT", "WHILE", "UNTIL", "FOREACH", "END", "ON_ERROR",
                              "TRY", "BREAK", "CONTINUE", "RETURN", "EXIT", "ON_OPEN", "ON_POST", "WHEN_SENDS",
                              "PARALLEL", "BACKGROUND", "WAIT"],
    "keyword.operator.word.plain": ["IS", "AND", "OR", "NOT", "PLUS", "MINUS", "TIMES", "MUL", "DIV", "MOD", "POW",
                                    "GT", "LT", "GE", "LE", "NE", "CONTAINS", "STARTS", "CONCAT", "APPLY",
                                    "PWMATCH", "PATMATCH", "PATFIND", "WHERE"],
    "support.function.plain": None,     # every other phrase of the language
}


def words(phrases):
    """A regex that matches any of the phrases as whole words, longest first, any letter case."""
    alts = sorted({p for p in phrases}, key=lambda p: (-len(p), p))
    parts = [r"\s+".join(re.escape(w) for w in p.split()) for p in alts]
    return r"(?i)\b(?:" + "|".join(parts) + r")\b"


def grammar():
    with open(os.path.join(ROOT, "lexicon.json"), encoding="utf-8") as f:
        lex = json.load(f)
    used = set()
    patterns = [
        {"name": "comment.line.plain", "match": r"(?i)^\s*(?:note:|#).*$"},
        {"name": "string.quoted.double.plain", "begin": '"', "end": '"',
         "patterns": [{"name": "constant.character.escape.plain", "match": r'\\["\\nt]'},
                      {"name": "variable.other.placeholder.plain", "match": r"\{\{\w+\}\}"}]},
        {"name": "constant.numeric.plain", "match": r"(?<![\w.])-?\d+(?:\.\d+)?\b"},
        {"name": "constant.language.plain", "match": r"(?i)\b(?:true|false|yes|no|nothing|pi)\b"},
    ]
    cur = [f for k, v in lex["words"].items() if k.startswith("CUR_") for f in v]
    patterns.append({"name": "support.type.currency.plain", "match": words(cur)})
    used |= {k for k in lex["words"] if k.startswith("CUR_")}
    for scope, kinds in GROUPS.items():
        if kinds is None:
            kinds = [k for k in lex["words"] if k not in used]
        phrases = [f for k in kinds if k in lex["words"] for f in lex["words"][k]]
        used |= set(kinds)
        if phrases:
            patterns.append({"name": scope, "match": words(phrases)})
    patterns.append({"name": "storage.type.plain", "match": r"(?i)\b(?:has|is a kind of|to find|to)\b"})
    return {"$schema": "https://raw.githubusercontent.com/martinring/tmlanguage/master/tmlanguage.json",
            "name": "Plain", "scopeName": "source.plain", "fileTypes": ["eng"], "patterns": patterns}


def text():
    return json.dumps(grammar(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    path = os.path.join(ROOT, "editors", "vscode", "syntaxes", "plain.tmLanguage.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text())
    print(f"wrote {os.path.relpath(path, ROOT)}")
