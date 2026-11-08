"""Score an inspection run against the answer keys.

text and json  Findings have character offsets, so each answer-key value is matched exactly.
               exact: same category and same start and end. overlap: same category and any
               overlap. For json, only findings inside the top-level "text" field count.
pdf, pdf_scan  Findings from PDFs carry a quote but no character offsets, so recall is estimated
               by counting quotes against the answer-key values, per document and category.
               Repeated values cannot be told apart, so these numbers are estimates.

Only the categories a run had a detector for are scored (no MRN unless the custom detector was on).

    python -m pii.sdp.score output/runs/inspect_20261107T120000Z
"""
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from pii.paths import ROOT
from pii.sdp.client import CATEGORY, findings, json_without_key, save_json


def spans_by_category(found, offset_map=None):
    """category -> {(start, end)} from findings with codepoint offsets."""
    spans = defaultdict(set)
    for f in found:
        category = CATEGORY.get(f['infoType']['name'])
        where = f.get('location', {}).get('codepointRange')
        if not category or not where or 'end' not in where:
            continue
        start, end = int(where.get('start', 0)), int(where['end'])
        if offset_map is not None:
            if start not in offset_map or end not in offset_map:
                continue
            start, end = offset_map[start], offset_map[end]
        spans[category].add((start, end))
    return spans


def text_offsets_in_json(record, payload):
    """Map positions in the serialized JSON back to positions in record['text']."""
    fields = list(record)
    before = {k: record[k] for k in fields[:fields.index('text')]}
    prefix = json.dumps(before, ensure_ascii=False, separators=(',', ':'))[:-1] + ',"text":"'
    assert payload.startswith(prefix)
    positions = {len(prefix): 0}
    pos = len(prefix)
    for i, ch in enumerate(record['text'], 1):
        pos += len(json.dumps(ch, ensure_ascii=False)) - 2
        positions[pos] = i
    return positions


def normalize(s):
    return re.sub(r'\s+', ' ', s).strip()


def squash(s):
    return re.sub(r'\s+', '', s)  # OCR often drops the space after a comma


def ratio(a, b):
    return round(a / b, 4) if b else None


class Tally:
    def __init__(self):
        self.counts = defaultdict(Counter)
        self.rows = []

    def offsets(self, fmt, doc_id, keys, found, categories):
        for k in keys:
            if not k['scored'] or k['category'] not in categories:
                continue
            spans = found[k['category']]
            s, e = k['start'], k['end']
            exact = (s, e) in spans
            overlap = any(s < b and a < e for a, b in spans)
            self.counts[fmt, k['category']].update(expected=1, exact=int(exact), overlap=int(overlap))
            self.rows.append({'format': fmt, 'doc_id': doc_id, 'occurrence_id': k['occurrence_id'],
                              'category': k['category'], 'role': k['role'], 'section_type': k['section_type'],
                              'labeled': k['labeled'], 'exact': int(exact), 'overlap': int(overlap)})
        for category in categories:
            truth = {(k['start'], k['end']) for k in keys if k['scored'] and k['category'] == category}
            spans = found[category]
            c = self.counts[fmt, category]
            c['detections'] += len(spans)
            c['exact_detections'] += len(spans & truth)
            # a FIRST_NAME inside a full name is not a false positive, so also count detections that
            # overlap any true value of their category
            c['overlapping_detections'] += sum(any(a < e and s < b for s, e in truth) for a, b in spans)

    def quotes(self, fmt, keys, found, categories):
        by_type = defaultdict(Counter)
        for f in found:
            if f['infoType']['name'] in CATEGORY:
                by_type[f['infoType']['name']][normalize(f.get('quote', ''))] += 1
        seen, seen_squashed = defaultdict(Counter), defaultdict(Counter)
        for info_type, quotes in by_type.items():
            # several info types can find the same value; keep the highest count per quote
            seen[CATEGORY[info_type]] |= quotes
            seen_squashed[CATEGORY[info_type]] |= Counter({squash(q): n for q, n in quotes.items()})
        for category in categories:
            values = [k['value'] for k in keys if k['scored'] and k['category'] == category]
            c = self.counts[fmt, category]
            c['expected'] += len(values)
            c['quote_matches'] += sum((Counter(map(normalize, values)) & seen[category]).values())
            c['squashed_quote_matches'] += sum((Counter(map(squash, values)) & seen_squashed[category]).values())

    def summary(self):
        out = []
        for (fmt, category), c in sorted(self.counts.items()):
            row = {'format': fmt, 'category': category, **c}
            if fmt in ('pdf', 'pdf_scan'):
                row['quote_recall_estimate'] = ratio(c['quote_matches'], c['expected'])
                row['squashed_quote_recall_estimate'] = ratio(c['squashed_quote_matches'], c['expected'])
            else:
                row['exact_recall'] = ratio(c['exact'], c['expected'])
                row['overlap_recall'] = ratio(c['overlap'], c['expected'])
                row['exact_precision'] = ratio(c['exact_detections'], c['detections'])
                row['overlap_precision'] = ratio(c['overlapping_detections'], c['detections'])
            out.append(row)
        return out


def score_run(run):
    run = Path(run)
    config = json.loads((run / 'config.json').read_text())
    folder = ROOT / config['records']
    detectors = [t['name'] for t in config['inspect_config']['infoTypes']]
    detectors += [t['infoType']['name'] for t in config['inspect_config'].get('customInfoTypes', [])]
    categories = sorted({CATEGORY[t] for t in detectors if t in CATEGORY})

    tally = Tally()
    skipped = Counter()
    for line in (run / 'manifest.jsonl').read_text().splitlines():
        row = json.loads(line)
        fmt, doc_id = row['format'], row['doc_id']
        if not row['ok'] or row.get('truncated'):
            skipped[fmt] += 1
            continue
        found = findings(json.loads((run / row['response']).read_text()))
        keys = [json.loads(x) for x in (folder / 'answer_keys' / f'{doc_id}.jsonl').open(encoding='utf-8')]
        if fmt == 'text':
            tally.offsets(fmt, doc_id, keys, spans_by_category(found), categories)
        elif fmt == 'json':
            record, payload = json_without_key(folder, doc_id)
            offsets = text_offsets_in_json(record, payload)
            tally.offsets(fmt, doc_id, keys, spans_by_category(found, offsets), categories)
        else:
            tally.quotes(fmt, keys, found, categories)

    summary = {'run': run.name, 'records': config['records'], 'categories': categories,
               'skipped_documents': dict(skipped), 'scores': tally.summary()}
    save_json(run / 'scores.json', summary)
    if tally.rows:
        with open(run / 'occurrences.csv', 'w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(tally.rows[0]))
            writer.writeheader()
            writer.writerows(tally.rows)
    return summary


def print_table(summary):
    print(f"{'format':9} {'category':22} {'expected':>8} {'recall':>7} {'lenient':>8} {'precision':>9}")
    for r in summary['scores']:
        if r['format'] in ('pdf', 'pdf_scan'):
            recall, overlap, precision = r['quote_recall_estimate'], r['squashed_quote_recall_estimate'], None
        else:
            recall, overlap, precision = r['exact_recall'], r['overlap_recall'], r['exact_precision']
        cells = ['-' if x is None else f'{x:.3f}' for x in (recall, overlap, precision)]
        print(f"{r['format']:9} {r['category']:22} {r['expected']:>8} {cells[0]:>7} {cells[1]:>8} {cells[2]:>9}")
    if summary['skipped_documents']:
        print('skipped (failed or truncated):', summary['skipped_documents'])


if __name__ == '__main__':
    for path in sys.argv[1:]:
        print_table(score_run(path))
