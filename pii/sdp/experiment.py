"""Run every operation on every file type and score each cell with word-level F1.

    recognize   text, json, pdf, pdf_scan     content:inspect
    redact      text, json                    content:deidentify with a character mask
                pdf, pdf_scan                 each page as a PNG through image:redact
    tokenize    text, json                    content:deidentify with deterministic encryption

The unit is a whitespace-separated word of the document. A word holding part of an answer-key value
is an identifier word: it is a true positive when all of its identifier characters were caught and
a false negative otherwise, so a half-masked name counts against recall. Any other word is a false
positive if any of it was caught. Words inside a CLIA number or a clinic's name are ignored: they
identify the organization rather than a person, and the answer key does not label them either way.

PDF findings have quotes but no positions, so recognize/pdf and recognize/pdf_scan compare the words
of the quotes with the words of the answer key. Those cells are estimates and are marked as such.

Patients used to tune config/sdp.toml are left out, and --tuning runs on only those patients. One result file is written per document, so an
interrupted run picks up where it stopped.

    python -m pii.sdp.experiment --limit 3
    python -m pii.sdp.experiment --configs all_pii --datasets mixed
    python -m pii.sdp.experiment --report-only
"""
import argparse
import base64
import csv
import difflib
import io
import json
import random
import re
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path

import pymupdf
from PIL import Image, ImageChops

from pii.paths import ROOT
from pii.sdp.client import (SETTINGS, Client, all_pii_config, content_item, documents, findings, inspect_config,
                            json_without_key, relative, save_json, tokenize_config)
from pii.sdp.redact import MASK, kept_characters
from pii.sdp.score import text_offsets_in_json
from pii.sdp.tokenize import DEFAULT_KEY, SURROGATE, load_key, masked

OUT = ROOT / 'output' / 'experiment'
RECORDS = ROOT / 'output' / 'records'
DATASETS = ['clean', 'mixed']
KINDS = ['summaries', 'encounters', 'labs']
CELLS = [('recognize', 'text'), ('recognize', 'json'), ('recognize', 'pdf'), ('recognize', 'pdf_scan'),
         ('redact', 'text'), ('redact', 'json'), ('redact', 'pdf'), ('redact', 'pdf_scan'),
         ('tokenize', 'text'), ('tokenize', 'json')]
ESTIMATED = {('recognize', 'pdf'), ('recognize', 'pdf_scan')}

IGNORED = {'CLIA_NUMBER', 'CLINIC_NAME'}
WORD = re.compile(r'\S+')
PIECE = re.compile(r'[a-z0-9]+')
DPI = 200
RED = {'red': 1.0, 'green': 0.0, 'blue': 0.0}
COVERED = 0.5        # share of a word's box that must be red for the word to count as redacted
PDF_LOCK = threading.Lock()   # PyMuPDF is not thread safe
SAMPLES_PER_CELL = 2
PAGE_LIMIT = 370 * 1024  # 0.5 MB per request, less base64 growth and the detector settings


# --- scoring ---

def clinic_names():
    with open(RECORDS / 'clean' / 'summaries' / 'sites.json') as f:
        sites = json.load(f)
    names = {site['name'] for site in (sites.values() if isinstance(sites, dict) else sites)}
    names |= {'Larkfield Health Central Laboratory', 'Larkfield MyHealth', 'Larkfield Health'}
    return re.compile('|'.join(re.escape(n) for n in sorted(names, key=len, reverse=True)), re.I)


CLINIC = clinic_names()


def word_labels(text, keys):
    """One entry per word: None to skip it, else (category or '', the characters that matter)."""
    owner = [None] * len(text)
    for m in CLINIC.finditer(text):
        for i in range(*m.span()):
            owner[i] = 'CLINIC_NAME'
    for k in keys:
        for i in range(k['start'], k['end']):
            owner[i] = k['category']
    labels = []
    for m in WORD.finditer(text):
        chars = [i for i in range(*m.span()) if text[i].isalnum()]
        tags = {owner[i] for i in chars} - {None}
        if not chars or tags & IGNORED:
            labels.append(None)
        elif tags:
            inside = [i for i in chars if owner[i]]
            labels.append((owner[inside[0]], inside))
        else:
            labels.append(('', chars))
    return labels


def tally(labels, removed):
    """Counts from removed(word index, chars, need_all) -> True, False, or None if it cannot be scored."""
    c = Counter()
    for i, label in enumerate(labels):
        if label is None:
            continue
        category, chars = label
        gone = removed(i, chars, bool(category))
        if gone is None:
            c['unaligned'] += 1
        elif category:
            c['tp' if gone else 'fn'] += 1
            c[f"{category}:{'tp' if gone else 'fn'}"] += 1
        else:
            c['fp' if gone else 'tn'] += 1
    return c


def by_characters(flags):
    return lambda i, chars, need_all: (all if need_all else any)(flags[c] for c in chars)


def score_spans(text, labels, spans):
    flags = [False] * len(text)
    for start, end in spans:
        for i in range(start, min(end, len(text))):
            flags[i] = True
    return tally(labels, by_characters(flags))


def score_output(text, labels, output):
    kept = kept_characters(text, output)
    return tally(labels, by_characters([not k for k in kept]))


def pieces(s):
    return PIECE.findall(s.lower())


def score_quotes(found, keys, text):
    """Estimate for findings without positions: compare the words of the quotes and of the key."""
    per_type = defaultdict(Counter)
    for f in found:
        per_type[f['infoType']['name']].update(pieces(f.get('quote', '')))
    budget = Counter()
    for words in per_type.values():
        budget |= words     # the same text found by two detectors is one catch
    for m in CLINIC.finditer(text):
        for w in pieces(m.group()):
            budget[w] -= budget[w] > 0
    c = Counter()
    for k in sorted(keys, key=lambda k: k['category'] in IGNORED):
        for w in pieces(k['value']):
            hit = budget[w] > 0
            budget[w] -= hit
            if k['category'] not in IGNORED:
                c['tp' if hit else 'fn'] += 1
                c[f"{k['category']}:{'tp' if hit else 'fn'}"] += 1
    c['fp'] = sum(max(n, 0) for n in budget.values())
    return c


# --- pages ---

def aligned_words(text, pdf_path):
    """text word index -> (page number, box in points), from the digital PDF, the shared layout."""
    source = [''.join(pieces(m.group())) for m in WORD.finditer(text)]
    placed = []
    with PDF_LOCK:
        with pymupdf.open(pdf_path) as pdf:
            for number, page in enumerate(pdf):
                for x0, y0, x1, y1, word, *_ in page.get_text('words'):
                    placed.append((''.join(pieces(word)), number, (x0, y0, x1, y1)))
    matcher = difflib.SequenceMatcher(None, source, [p[0] for p in placed], autojunk=False)
    where = {}
    for a, b, size in matcher.get_matching_blocks():
        for n in range(size):
            if source[a + n]:
                where[a + n] = placed[b + n][1:]
    return where


def page_images(path):
    with PDF_LOCK:
        with pymupdf.open(path) as pdf:
            return [p.get_pixmap(dpi=DPI, colorspace=pymupdf.csRGB).tobytes('png') for p in pdf]


def within_limit(png):
    """A dense page can pass the request limit as a full-color PNG. Fewer colors, same resolution."""
    if len(png) <= PAGE_LIMIT:
        return png
    smaller = io.BytesIO()
    Image.open(io.BytesIO(png)).convert('RGB').quantize(64).save(smaller, 'PNG', optimize=True)
    return smaller.getvalue()


def red_mask(png):
    r, g, b = Image.open(io.BytesIO(png)).convert('RGB').split()
    return ImageChops.multiply(ImageChops.multiply(r.point(lambda v: 255 * (v > 200)), g.point(lambda v: 255 * (v < 90))),
                               b.point(lambda v: 255 * (v < 90)))


def covered(mask, box):
    """Is the middle of this word's box red? The middle, because a PDF word box includes line spacing."""
    scale = DPI / 72
    x0, y0, x1, y1 = (v * scale for v in box)
    pad_x, pad_y = (x1 - x0) * 0.05, (y1 - y0) * 0.25
    area = (round(x0 + pad_x), round(y0 + pad_y), round(x1 - pad_x), round(y1 - pad_y))
    width, height = area[2] - area[0], area[3] - area[1]
    if width <= 0 or height <= 0:
        return None
    return mask.crop(area).histogram()[255] / (width * height) >= COVERED


# --- configurations and requests ---

MASK_ALL = {'infoTypeTransformations': {'transformations': [
    {'primitiveTransformation': {'characterMaskConfig': {'maskingCharacter': MASK}}}]}}


def configurations(key):
    crypto = {'infoTypeTransformations': {'transformations': [{'primitiveTransformation': {
        'cryptoDeterministicConfig': {'cryptoKey': {'unwrapped': {'key': key}},
                                      'surrogateInfoType': {'name': SURROGATE}}}}]}}
    return {'default': {'inspect': inspect_config(), 'tokenize': tokenize_config(), 'crypto': crypto},
            'all_pii': {'inspect': all_pii_config(), 'tokenize': all_pii_config(no_overlaps=True), 'crypto': crypto}}


FIND_TOKENS = {'customInfoTypes': [{'infoType': {'name': SURROGATE}, 'surrogateType': {}}]}


def recognize(client, settings, folder, fmt, doc_id, text, keys, labels):
    result = client.call('inspect', {'inspectConfig': settings['inspect'], 'item': content_item(folder, fmt, doc_id)})
    if not result['ok']:
        raise RuntimeError(result['error'])
    response = result['response']
    found = findings(response)
    if fmt in ('pdf', 'pdf_scan'):
        counts = score_quotes(found, keys, text)
    else:
        spans = [(int(r.get('start', 0)), int(r['end'])) for r in
                 (f['location'].get('codepointRange') for f in found) if r and 'end' in r]
        if fmt == 'json':
            record, payload = json_without_key(folder, doc_id)
            offsets = text_offsets_in_json(record, payload)
            spans = [(offsets[a], offsets[b]) for a, b in spans if a in offsets and b in offsets]
        counts = score_spans(text, labels, spans)
    counts['truncated'] = int(response.get('result', {}).get('findingsTruncated', False))
    return counts, result.get('seconds', 0)


JSON_ESCAPES = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', '\\': '\\', '/': '/'}


def deidentified_text(fmt, output, counts):
    """The document text from the API's output. A mask can land inside an escape such as \\n and leave
    invalid JSON, which is counted; the text field is then read out by hand so it can still be scored."""
    if fmt != 'json':
        return output
    try:
        return json.loads(output)['text']
    except json.JSONDecodeError:
        counts['invalid_json'] = 1
    raw = output[output.index('"text":"') + 8:output.index('","sections":')]
    return re.sub(r'\\(.)', lambda m: JSON_ESCAPES.get(m.group(1), m.group(1)), raw, flags=re.S)


def redact_text(client, settings, folder, fmt, doc_id, text, keys, labels):
    item = content_item(folder, fmt, doc_id)
    result = client.call('deidentify', {'inspectConfig': settings['inspect'], 'deidentifyConfig': MASK_ALL, 'item': item})
    if not result['ok']:
        raise RuntimeError(result['error'])
    output = result['response']['item']['value']
    invalid = Counter()
    counts = score_output(text, labels, deidentified_text(fmt, output, invalid))
    return counts + invalid, result.get('seconds', 0)


def redact_pages(client, settings, folder, fmt, doc_id, text, keys, labels, sample_to=None):
    inspect = {k: v for k, v in settings['inspect'].items() if k != 'includeQuote'}
    names = [t['name'] for t in inspect['infoTypes']] + [t['infoType']['name'] for t in inspect.get('customInfoTypes', [])]
    redactions = [{'infoType': {'name': n}, 'redactionColor': RED} for n in names]
    where = aligned_words(text, folder / 'pdf' / f'{doc_id}.pdf')
    by_page = defaultdict(list)
    for index, (page, box) in where.items():
        by_page[page].append((index, box))

    gone, seconds = {}, 0
    for number, png in enumerate(page_images(folder / fmt / f'{doc_id}.pdf')):
        data = base64.b64encode(within_limit(png)).decode()
        result = client.call('image:redact', {'inspectConfig': inspect, 'imageRedactionConfigs': redactions,
                                              'byteItem': {'type': 'IMAGE_PNG', 'data': data}})
        if not result['ok']:
            raise RuntimeError(result['error'])
        seconds += result.get('seconds', 0)
        redacted = base64.b64decode(result['response']['redactedImage'])
        mask = red_mask(redacted)
        for index, box in by_page[number]:
            gone[index] = covered(mask, box)
        if sample_to is not None and number == 0:
            sample_to.parent.mkdir(parents=True, exist_ok=True)
            sample_to.write_bytes(redacted)
    return tally(labels, lambda i, chars, need_all: gone.get(i)), seconds


def tokenize(client, settings, folder, fmt, doc_id, text, keys, labels):
    item = content_item(folder, fmt, doc_id)
    forward = client.call('deidentify', {'inspectConfig': settings['tokenize'], 'deidentifyConfig': settings['crypto'],
                                         'item': item})
    if not forward['ok']:
        raise RuntimeError(forward['error'])
    output = forward['response']['item']['value']
    invalid = Counter()
    counts = score_output(text, labels, masked(deidentified_text(fmt, output, invalid))) + invalid
    back = client.call('reidentify', {'inspectConfig': FIND_TOKENS, 'reidentifyConfig': settings['crypto'],
                                      'item': {'value': output}})
    if not back['ok']:
        raise RuntimeError(back['error'])
    counts['round_trip'] = int(back['response']['item']['value'] == item['value'])
    return counts, forward.get('seconds', 0) + back.get('seconds', 0)


# --- running ---

def tuning_patients():
    """The patients of the documents config/sdp.toml was tuned on."""
    count = SETTINGS['experiment']['tuning_patients']
    paths = sorted((RECORDS / 'clean' / 'summaries' / 'answer_keys').glob('*.jsonl'))[:count]
    return {json.loads(p.open(encoding='utf-8').readline())['patient_id'] for p in paths}


def result_path(config, dataset, kind, op, fmt, doc_id):
    return OUT / config / dataset / kind / f'{op}_{fmt}' / f'{doc_id}.json'


def run_document(client, settings, job):
    config, dataset, kind, op, fmt, folder, doc_id, text, keys, sample = job
    labels = word_labels(text, keys)
    started = time.monotonic()
    if op == 'recognize':
        counts, seconds = recognize(client, settings, folder, fmt, doc_id, text, keys, labels)
    elif op == 'tokenize':
        counts, seconds = tokenize(client, settings, folder, fmt, doc_id, text, keys, labels)
    elif fmt in ('text', 'json'):
        counts, seconds = redact_text(client, settings, folder, fmt, doc_id, text, keys, labels)
    else:
        target = OUT / 'samples' / config / dataset / kind / f'{fmt}_{doc_id}.png' if sample else None
        counts, seconds = redact_pages(client, settings, folder, fmt, doc_id, text, keys, labels, target)
    save_json(result_path(config, dataset, kind, op, fmt, doc_id),
              {'patient_id': keys[0]['patient_id'], 'seconds': round(seconds, 3),
               'elapsed': round(time.monotonic() - started, 3), 'counts': dict(counts)})


def run(args, client):
    settings_by_name = configurations(load_key(DEFAULT_KEY))
    tuned = tuning_patients()
    included = (lambda p: p in tuned) if args.tuning else (lambda p: p not in tuned)
    for config in args.configs:
        for dataset in args.datasets:
            for kind in args.kinds:
                folder = RECORDS / dataset / kind
                docs = [d for d in documents(folder) if d[2] and included(d[2][0]['patient_id'])][:args.limit]
                for op, fmt in CELLS:
                    if f'{op}/{fmt}' not in args.cells:
                        continue
                    jobs = [(config, dataset, kind, op, fmt, folder, doc_id, text, keys, i < SAMPLES_PER_CELL)
                            for i, (doc_id, text, keys) in enumerate(docs)
                            if not result_path(config, dataset, kind, op, fmt, doc_id).exists()]
                    if not jobs:
                        continue

                    def attempt(job):
                        try:
                            run_document(client, settings_by_name[config], job)
                            return None
                        except Exception as e:  # the document is retried on the next run
                            return f'{job[6]}: {e!r}'[:300]

                    errors = [e for e in client.map(attempt, jobs) if e]
                    print(f'{config}/{dataset}/{kind} {op}/{fmt}: {len(jobs) - len(errors)} of {len(jobs)} done'
                          + (f'; first error {errors[0]}' if errors else ''), flush=True)


# --- report ---

def f1(c):
    precision = c['tp'] / (c['tp'] + c['fp']) if c['tp'] + c['fp'] else None
    recall = c['tp'] / (c['tp'] + c['fn']) if c['tp'] + c['fn'] else None
    if not precision or not recall:
        return precision, recall, 0.0 if precision is not None and recall is not None else None
    return precision, recall, 2 * precision * recall / (precision + recall)


def bootstrap(by_patient, rounds=1000):
    """95% interval for F1, resampling patients, since one patient's documents are not independent."""
    patients = list(by_patient)
    rng = random.Random(0)
    scores = []
    for _ in range(rounds):
        c = Counter()
        for p in rng.choices(patients, k=len(patients)):
            c.update(by_patient[p])
        scores.append(f1(c)[2] or 0.0)
    scores.sort()
    return scores[int(rounds * .025)], scores[int(rounds * .975)]


def report():
    rows, groups = [], defaultdict(list)
    for path in OUT.glob('*/*/*/*/*.json'):
        config, dataset, kind, cell = path.parts[-5:-1]
        op, fmt = cell.split('_', 1)
        record = json.loads(path.read_text())
        groups[config, dataset, 'all', op, fmt].append(record)
        groups[config, dataset, kind, op, fmt].append(record)
    for (config, dataset, kind, op, fmt), records in sorted(groups.items()):
        total, by_patient = Counter(), defaultdict(Counter)
        for r in records:
            total.update(r['counts'])
            by_patient[r['patient_id']].update({k: r['counts'].get(k, 0) for k in ('tp', 'fp', 'fn')})
        precision, recall, score = f1(total)
        low, high = bootstrap(by_patient)
        row = {'config': config, 'dataset': dataset, 'document_type': kind, 'operation': op, 'format': fmt,
               'estimate': (op, fmt) in ESTIMATED, 'documents': len(records), 'patients': len(by_patient),
               'f1': score, 'f1_low': low, 'f1_high': high, 'precision': precision, 'recall': recall,
               'tp': total['tp'], 'fp': total['fp'], 'fn': total['fn'], 'unaligned_words': total['unaligned'],
               'truncated': total['truncated'], 'invalid_json': total['invalid_json'], 'round_trips': total['round_trip'] if op == 'tokenize' else '',
               'seconds_per_document': sum(r['seconds'] for r in records) / len(records)}
        for key in sorted(k for k in total if k.endswith(':tp')):
            name = key[:-3]
            row[f'recall_{name}'] = total[key] / (total[key] + total[f'{name}:fn'])
        rows.append(row)

    fields = sorted({k for r in rows for k in r}, key=lambda k: (k.startswith('recall_'), list(rows[0]).index(k) if k in rows[0] else 99, k))
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / 'results.csv', 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"{'config':8} {'dataset':6} {'operation':10} {'format':9} {'docs':>5} {'F1':>7} {'95% interval':>17} "
          f"{'prec':>6} {'recall':>6}")
    for r in rows:
        if r['document_type'] == 'all':
            mark = '~' if r['estimate'] else ' '
            print(f"{r['config']:8} {r['dataset']:6} {r['operation']:10} {r['format']:9} {r['documents']:>5} "
                  f"{r['f1']:>6.4f}{mark} [{r['f1_low']:.4f}, {r['f1_high']:.4f}] {r['precision']:>6.4f} {r['recall']:>6.4f}")
    print(f'~ estimated from quotes. Full table: {relative(OUT / "results.csv")}')


def main():
    parser = argparse.ArgumentParser(description='Run every operation on every file type and score with F1.')
    parser.add_argument('--configs', nargs='+', default=['all_pii', 'default'], choices=['all_pii', 'default'])
    parser.add_argument('--datasets', nargs='+', default=DATASETS, choices=DATASETS)
    parser.add_argument('--kinds', nargs='+', default=KINDS, choices=KINDS)
    parser.add_argument('--cells', nargs='+', default=[f'{o}/{f}' for o, f in CELLS], choices=[f'{o}/{f}' for o, f in CELLS])
    parser.add_argument('--limit', type=int, help='only the first N documents of each set')
    parser.add_argument('--report-only', action='store_true')
    parser.add_argument('--tuning', action='store_true', help='run on the tuning patients only, under output/experiment/tuning')
    parser.add_argument('--min-likelihood', help='override min_likelihood of [all_pii]')
    args = parser.parse_args()
    global OUT
    if args.tuning:
        OUT = OUT / 'tuning' / (args.min_likelihood or SETTINGS['all_pii']['min_likelihood'])
    if args.min_likelihood:
        SETTINGS['all_pii']['min_likelihood'] = args.min_likelihood
    if not args.report_only:
        run(args, Client())
    report()


if __name__ == '__main__':
    main()
