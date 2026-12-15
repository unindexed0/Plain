"""Opt-in constructor requirements; ordinary fields keep their defaults."""
import io
import unittest

import engc
from plainc.errors import EngError


class RequiredFields(unittest.TestCase):
    ORDER = 'an order has an address (required text) and a courier (text).\n'

    def test_missing_address(self):
        with self.assertRaisesRegex(EngError, 'new order, give the required field "address"'):
            engc.compile_source(self.ORDER + 'set sale to a new order with courier "Sam".\n')

    def test_inherited(self):
        with self.assertRaisesRegex(EngError, 'new delivery, give the required field "address"'):
            engc.compile_source(self.ORDER + 'a delivery is a kind of order.\nset sale to a new delivery.\n')

    def test_present_and_optional(self):
        out = io.StringIO()
        engc.run(engc.compile_source(self.ORDER + 'set sale to a new order with address "Park".\n'
                                     'say the address of sale.\n'), (), out, io.StringIO())
        self.assertEqual(out.getvalue(), 'Park\n')

    def test_legacy(self):
        engc.compile_source('a required has a label (text).\n'
                            'an order has a required address (text) and a tag (required).\n'
                            'set sale to a new order.\n')

    def test_wrong_type(self):
        with self.assertRaisesRegex(EngError, 'holds text'):
            engc.compile_source(self.ORDER + 'set sale to a new order with address 3.\n')
