"""Run the emitted app script on a returned screen with a minimal DOM double."""
import shutil
import subprocess
import unittest

from plainc.values import APP_JS


@unittest.skipUnless(shutil.which("node"), "Node is required")
class DialogFocus(unittest.TestCase):
    def test_returned_dialog_focus(self):
        script = r"""
const assert = require("node:assert/strict");
const noop = () => {};
const events = {};
const element = () => ({
  addEventListener: noop, appendChild: x => x, dataset: {}, style: {},
  setAttribute: noop, removeAttribute: noop, querySelector: () => null, querySelectorAll: () => []
});
let active, returned = false;
const close = element();
const dialog = {
  ...element(), previousElementSibling: element(),
  showModal() { this.open = true; active = close; },
  querySelector: s => s === ".close" ? close : s === "[aria-invalid=true]" ? wrong : null
};
const wrong = {
  closest: s => s === "dialog" ? dialog : null,
  focus() { if (dialog.open) active = this; }
};
const main = {querySelector: s => s === "[aria-invalid=true]" ? wrong : null};
const location = {href: "https://plain.test/", protocol: "https:"};
const history = {pushState: noop, replaceState: noop};
const getComputedStyle = () => ({getPropertyValue: () => ""});
const document = {
  ...element(), createElement: element, cookie: "", head: element(), body: element(),
  getElementById: id => id === "said" ? element() : null, adoptNode: x => x,
  querySelector: s => s === "main" ? {replaceWith() { returned = true; }} : null,
  querySelectorAll: s => returned && s === "dialog.dialog" ? [dialog] : []
};
class DOMParser {
  parseFromString() {
    return {head: element(), body: element(),
      querySelector: s => s === "main" || s === "main > form" ? main : null};
  }
}
const fetch = async url => ({ok: true, url, headers: {get: () => "text/html"}, text: async () => ""});
const window = {DOMParser, fetch, scrollTo: noop, addEventListener: (k, fn) => events[k] = fn};
""" + APP_JS + r"""
events.popstate();
setImmediate(() => {
  assert.ok(returned && dialog.open);
  assert.ok(active === wrong, "Expected the invalid box, not Close");
});
"""
        subprocess.run(["node"], input=script, text=True, check=True)
