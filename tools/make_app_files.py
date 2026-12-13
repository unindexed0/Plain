"""Put runtime/app.css, runtime/app.js and runtime/icons.txt into runtime/web.c as the C strings APP_CSS, APP_JS
and ICONS (one "name\tsvg\n" line for each icon).

plainc/values.py reads the two files itself, made smaller the same way (minify_css, minify_js), so the interpreter
and native programs send a screen byte for byte the same. Run this after changing either file; a test checks it.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from plainc.values import APP_CSS, APP_JS, ICONS  # noqa: E402

WEB_C = os.path.join(ROOT, "runtime", "web.c")


def c_block(name, text):
    lines = []
    for i in range(0, len(text), 110):
        chunk = text[i:i + 110].replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
        lines.append(f'    "{chunk}"')
    return f"static const char {name}[] =\n" + "\n".join(lines) + ";\n"


def main():
    with open(WEB_C, encoding="utf-8") as f:
        text = f.read()
    new = text
    icons = "".join(f"{name}\t{inner}\n" for name, inner in ICONS.items())
    for name, value in (("APP_CSS", APP_CSS), ("APP_JS", APP_JS), ("ICONS", icons)):
        block = re.compile(r"static const char " + name + r"\[\] =\n.*?;\n", re.S)
        made = c_block(name, value)
        if block.search(new):
            new = block.sub(lambda m: made, new, count=1)
        else:      # the first time: right after APP_CSS
            new = new.replace("static const char *part(", made + "\nstatic const char *part(", 1)
    if "--check" in sys.argv:
        sys.exit(0 if new == text else "runtime/web.c is out of date: run python3 tools/make_app_files.py")
    with open(WEB_C, "w", encoding="utf-8") as f:
        f.write(new)


if __name__ == "__main__":
    main()
