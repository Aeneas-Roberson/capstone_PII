import unittest
from datetime import date

from pii.generate.document import DATE_RE, Bold, Doc, Span, parse_full_date, serialize


class SerializeTest(unittest.TestCase):
    def test_offsets_point_at_values(self):
        doc = Doc()
        doc.section = 'demographics'
        doc.add('h2', ['Patient'])
        doc.add('kv', [('Name', [Span('Ada Lovelace', 'PERSON_NAME', 'patient', True, 'Name')]),
                       ('Phone', [Span('303-555-0100', 'PHONE_NUMBER', 'patient')])])
        doc.add('line', ['Seen by ', Bold([Span('Dr. Grace Hopper', 'PERSON_NAME', 'clinician')])], narrative=True)
        text, keys, _ = serialize(doc)
        self.assertEqual(len(keys), 3)
        for k in keys:
            self.assertEqual(text[k['start']:k['end']], k['value'])
        self.assertEqual(keys[2]['section_type'], 'narrative')
        self.assertTrue(text.endswith('\n'))


class DateTest(unittest.TestCase):
    def test_scores_are_not_dates(self):
        for text in ('pain 6/10', 'strength 5/5', 'BP 128/82'):
            self.assertIsNone(DATE_RE.search(text), text)

    def test_dates_are_found(self):
        for text in ('07/30/2023', '2023-07-30', 'July 30, 2023', 'Jul 30 2023', 'March 2023', '10/2023'):
            self.assertIsNotNone(DATE_RE.search(text), text)

    def test_full_dates(self):
        self.assertEqual(parse_full_date('7/30/23'), date(2023, 7, 30))
        self.assertEqual(parse_full_date('Sep 4, 2022'), date(2022, 9, 4))
        self.assertIsNone(parse_full_date('March 2023'))
        self.assertIsNone(parse_full_date('02/30/2023'))


if __name__ == '__main__':
    unittest.main()
