import json
import re
import unittest

from plainc.live_fragments import render


def page(contents="Packed", station="North", live=1, nonce="a" * 32, heading="Orders"):
    return (f'<!DOCTYPE html><html><head><style nonce="{nonce}"></style></head>'
            f'<body class="light" data-live="{live}"><main><h1>{heading}</h1>'
            f'<div data-plain-fragment="order-status"><p>{contents}</p></div><!--plain-fragment-end-->'
            f'<div data-plain-fragment="station"><p>{station}</p></div><!--plain-fragment-end-->'
            f'</main><script nonce="{nonce}"></script></body></html>')


def manifest(markup):
    return re.search(r'data-plain-manifest="([^"]+)"', markup)[1]


class LiveFragments(unittest.TestCase):
    def test_only_changed_slot_sent_under_new_nonce_and_revision(self):
        baseline, partial = render(page(), "", "a" * 32)
        self.assertFalse(partial)
        diff, partial = render(page(contents="Shipped", live=8, nonce="b" * 32), manifest(baseline), "b" * 32)
        self.assertTrue(partial)
        data = json.loads(diff)
        self.assertEqual(data["version"], "8")
        self.assertEqual([(d["id"], d["html"]) for d in data["changes"]], [("order-status", "<p>Shipped</p>")])

    def test_unchanged_slots_and_bounded_fallback(self):
        baseline, _ = render(page(), "", "a" * 32)
        previous = manifest(baseline)
        same, partial = render(page(live=2), previous, "a" * 32)
        self.assertTrue(partial)
        self.assertEqual(json.loads(same)["changes"], [])
        for header in ("malformed", previous + "x", "x" * 801, previous.replace("station=", "missing=")):
            markup, partial = render(page(), header, "a" * 32)
            self.assertFalse(partial)
            self.assertEqual(manifest(markup), previous)
        markup, partial = render(page(heading="Dispatch"), previous, "a" * 32)
        self.assertFalse(partial)
        self.assertNotEqual(manifest(markup), previous)
        for markup in (page().replace('"station"', '"order-status"'), page(contents="x" * 17000)):
            self.assertEqual(render(markup, previous, "a" * 32), (markup, False))
