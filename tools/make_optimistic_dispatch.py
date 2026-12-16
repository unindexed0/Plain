"""Compose the optional authored Dispatch overlay without changing stock Dispatch."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def compose():
    source = (ROOT / "examples/apps/dispatch.eng").read_text(encoding="utf-8")
    overlay = (ROOT / "examples/apps/dispatch-optimistic-overlay.eng").read_text(encoding="utf-8")
    anchor = '  show a title "Delivery queue".'
    if source.count(anchor) != 1:
        raise ValueError("The Dispatch board anchor moved.")
    link = ('  if their role is "dispatcher" and the setting "PLAIN_EXPERIMENTAL_OPTIMISTIC_PICKER" is "1"\n'
            '    show a link "Quick assignment" to the "Quick assignment" screen.\n'
            "  that's all.\n")
    return source.replace(anchor, link + anchor) + "\n" + overlay


if __name__ == "__main__":
    sys.stdout.write(compose())
