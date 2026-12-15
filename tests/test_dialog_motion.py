"""Check the shared stylesheet used by authored and confirmation dialogs."""
import unittest

from plainc.values import APP_CSS


class DialogMotion(unittest.TestCase):
    def test_open_animation_respects_motion_preference(self):
        normal, media, reduced = APP_CSS.partition("@media (prefers-reduced-motion:reduce){")
        self.assertTrue(media)
        self.assertIn("--fast:120ms", normal)
        self.assertIn("dialog.dialog[open]{animation:rise var(--fast) var(--ease)}", normal)
        self.assertIn("dialog.dialog[open]{animation:none}", reduced)
