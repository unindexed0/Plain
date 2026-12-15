"""Contextual field selection and competing readings."""
import io
import unittest

import engc
from plainc.errors import AmbiguityError, EngError


class ContextFields(unittest.TestCase):
    SETUP = ('an order has a courier (text).\n'
             'a parcel has a label (text).\n'
             'set sale to a new order with courier "Sam".\n'
             'set box to a new parcel with label "Blue".\n')
    READ = 'say the courier of sale.\n'
    WRONG = 'say the courier of box.\n'
    BOTH = ('to find the courier of an order\n'
            '  give back "Pat".\n'
            "that's all.\n") + READ

    def test_order_field(self):
        out = io.StringIO()
        engc.run(engc.compile_source(self.SETUP + self.READ), (), out, io.StringIO())
        self.assertEqual(out.getvalue(), "Sam\n")

    def test_wrong_receiver_names_kind_and_field(self):
        with self.assertRaisesRegex(EngError, "A parcel has no courier"):
            engc.compile_source(self.SETUP + self.WRONG)

    def test_field_and_function_are_ambiguous(self):
        with self.assertRaises(AmbiguityError) as error:
            engc.compile_source(self.SETUP + self.BOTH)
        self.assertIn("say courier of sale", str(error.exception))
        self.assertIn("say the courier of sale", str(error.exception))
