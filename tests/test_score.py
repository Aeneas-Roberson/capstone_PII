import json
import unittest

from pii.sdp.score import text_offsets_in_json


class JsonOffsetTest(unittest.TestCase):
    def test_positions_map_back_to_text(self):
        record = {'doc_id': 'X-1', 'text': 'Name: Zoë "Z" Doe\nDOB: 01/02/1990'}
        payload = json.dumps(record, ensure_ascii=False, separators=(',', ':'))
        offsets = text_offsets_in_json(record, payload)
        reverse = {v: k for k, v in offsets.items()}
        for value in ('Zoë "Z" Doe', '01/02/1990'):
            start = record['text'].index(value)
            end = start + len(value)
            self.assertEqual(json.loads('"' + payload[reverse[start]:reverse[end]] + '"'), value)


if __name__ == '__main__':
    unittest.main()
