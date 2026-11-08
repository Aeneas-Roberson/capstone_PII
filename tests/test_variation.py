import random
import unittest

from pii.generate.document import Doc, Span, serialize
from pii.generate.variation import (
    Variation,
    vary_address,
    vary_date,
    vary_name,
    vary_phone,
)

CONFIG = {'name': 'test', 'seed': 1, 'phone': {'rate': 1.0, 'variants': {'dots': 1}},
          'person_name': {'rate': 1.0, 'variants': {'uppercase': 1}}}


class VariantTest(unittest.TestCase):
    def test_phone(self):
        rng = random.Random(0)
        self.assertEqual(vary_phone('303-555-0100', 'paren', rng), '(303) 555-0100')
        self.assertEqual(vary_phone('303-555-0100', 'digits_only', rng), '3035550100')

    def test_date(self):
        rng = random.Random(0)
        self.assertEqual(vary_date('08/25/2023', 'eu_slash', rng), '25/08/2023')
        self.assertEqual(vary_date('08/25/2023', 'military', rng), '25AUG2023')
        self.assertIsNone(vary_date('August 2023', 'iso', rng))

    def test_name_and_address(self):
        rng = random.Random(0)
        self.assertEqual(vary_name('Ada Lovelace', 'last_first', rng), 'Lovelace, Ada')
        self.assertEqual(vary_address('12 Elm Street, Parker, CO 80138', 'abbreviate', rng), '12 Elm St, Parker, CO 80138')
        self.assertIsNone(vary_address('12 Elm Street', 'unit_hash', rng))


class ApplyTest(unittest.TestCase):
    def build(self):
        doc = Doc()
        doc.add('kv', [('Name', [Span('Ada Lovelace', 'PERSON_NAME', 'patient', True, 'Name')]),
                       ('Phone', [Span('303-555-0100', 'PHONE_NUMBER', 'patient', True, 'Phone')])])
        return doc

    def test_answer_key_keeps_the_original(self):
        doc = self.build()
        Variation(CONFIG).apply(doc, 'DOC-1')
        text, keys, _ = serialize(doc)
        self.assertIn('ADA LOVELACE', text)
        self.assertIn('303.555.0100', text)
        self.assertEqual(keys[0]['canonical'], 'Ada Lovelace')
        self.assertEqual(keys[1]['variations'], ['phone.dots'])
        for k in keys:
            self.assertEqual(text[k['start']:k['end']], k['value'])

    def test_same_document_same_result(self):
        config = dict(CONFIG, noise={'typo': 0.5, 'extra_space': 0.5})
        a, b = self.build(), self.build()
        Variation(config).apply(a, 'DOC-1')
        Variation(config).apply(b, 'DOC-1')
        self.assertEqual(serialize(a)[0], serialize(b)[0])


if __name__ == '__main__':
    unittest.main()
