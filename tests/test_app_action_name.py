import unittest

from engc import EngError, compile_source
from plainc.interpreter import Interpreter


class AppActionName(unittest.TestCase):
    def test_label_does_not_derive_tap_route(self):
        for label in ('Save order', 'Guardar pedido', 'Save <order>'):
            with self.subTest(label=label):
                source = f"""the app is called "Orders".
on the "Home" screen
  show a button "{label}" sending "save".
that's all.
when someone taps "save"
  show a popup "Saved".
that's all.
"""
                app = compile_source(source, "orders.eng")
                vm = Interpreter(app.prog, app.types)
                vm.serve_web = lambda handlers: None
                vm.run()
                vm.csrf_key = bytes(32)
                status, _, page = vm.web_request("GET", "/home", b"", "", {}, "127.0.0.1")
                self.assertEqual(status, 200)
                self.assertIn('formaction="/tap/save"', page)
                self.assertIn(label.replace('<', '&lt;').replace('>', '&gt;'), page)

    def test_missing_handler_diagnostic_uses_action_name(self):
        with self.assertRaisesRegex(EngError, 'missing-action'):
            compile_source("""the app is called "Orders".
on the "Home" screen
  show a button "Save order" sending "missing-action".
that's all.
""", "orders.eng")
