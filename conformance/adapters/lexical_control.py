"""Independent one-rule control, intentionally using the 2026 rule in every edition."""
import json
import re
import sys

request = json.load(sys.stdin)
match = re.fullmatch(r"say ([A-Za-z]+)\.\n", request["source"])
if request.get("protocol") != 1 or request["operation"] != "run" or not match:
    print("control only handles a single say WORD. sentence", file=sys.stderr)
    raise SystemExit(2)

# Deliberately omit the 2027 boolean reservation. Nothing here reads the suite
# or its expectations; the same control correctly passes the 2026 case.
print(json.dumps({"status": "ok", "stdout": match[1] + "\n"}))
