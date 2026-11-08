import random
import re
import unittest

from pii.generate.corpus import card_number, from_pattern, luhn_ok, title_case


class CorpusTest(unittest.TestCase):
    def test_patterns(self):
        rng = random.Random(1)
        for _ in range(50):
            self.assertRegex(from_pattern('MRN[A-Z0-9]{8}', rng), r'^MRN[A-Z0-9]{8}$')
            self.assertRegex(from_pattern('[0-9]{8,10}', rng), r'^\d{8,10}$')

    def test_card_numbers_pass_luhn(self):
        rng = random.Random(2)
        for brand in ('visa', 'mastercard', 'amex', 'discover'):
            number = card_number(brand, rng)
            self.assertTrue(luhn_ok(number), number)
            self.assertTrue(re.fullmatch(r'\d{15,16}', number))

    def test_title_case(self):
        self.assertEqual(title_case('MCCOY'), 'McCoy')
        self.assertEqual(title_case('smith'), 'Smith')
        self.assertEqual(title_case('DeShawn'), 'DeShawn')
        self.assertEqual(title_case('mcdonald', {'mcdonald': 'McDonald'}), 'McDonald')


if __name__ == '__main__':
    unittest.main()
