import unittest

from engc import compile_source
from plainc.interpreter import Interpreter


class ThemeRender(unittest.TestCase):
    def test_authored_theme_and_override_order(self):
        for theme, bg in (("dark", "#0b0b0d"), ("light", "#f5f6f8")):
            for cards in ("flat", "outlined", "glass"):
                with self.subTest(theme=theme, cards=cards):
                    source = f"""the app is called "Look".
the app uses a {theme} theme.
the app uses the accent color emerald.
the app uses {cards} cards.
the app uses a compact layout.
the app uses sharp corners.
the app uses the font "IBM Plex Sans".
the app uses the style "look.css".
on the "Home" screen
  show a stat "Shards" with 6.
that's all.
"""
                    app = compile_source(source, "look.eng")
                    vm = Interpreter(app.prog, app.types)
                    vm.serve_web = lambda handlers: None
                    vm.run()
                    vm.csrf_key = bytes(32)
                    status, _, page = vm.web_request("GET", "/home", b"", "", {}, "127.0.0.1")
                    self.assertEqual(status, 200)
                    self.assertIn(f'<body class="{theme} cards-{cards} compact sharp"', page)
                    self.assertIn(f'body.{theme}{{--bg:{bg};', page)
                    self.assertIn('Shards', page)
                    self.assertIn(':root{--accent:#10b981;--ink:#000000}'
                                  + (':root{--accent-text:#0b8059}' if theme == "light" else "")
                                  + ':root{--font:"IBM Plex Sans",var(--system)}</style>'
                                  '<link rel="stylesheet" href="/look.css">', page)
                    self.assertIn('body.sharp{--radius-s:4px;--radius-m:6px;--radius-l:8px}', page)
                    self.assertIn('.compact .card,.compact .stat{padding:10px max(0px,var(--space-4) - 2px)', page)
                    self.assertIn('box-shadow:var(--shadow-1)', page)
