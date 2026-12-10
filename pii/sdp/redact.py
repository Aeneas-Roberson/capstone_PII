"""Redact a record folder with content:deidentify and check what got through.

Every finding is masked character by character. The masked text is then lined up with the original
and each answer-key value is graded: redacted (all its letters and digits masked), partial, or
leaked (nothing masked). Masked characters outside any answer-key value count as over-redaction.

    python -m pii.sdp.redact output/records/clean/summaries
    python -m pii.sdp.redact output/records/mixed/encounters --limit 50
    python -m pii.sdp.redact output/records/clean/labs --all-pii
"""
import argparse
import difflib
from collections import Counter, defaultdict
from pathlib import Path

from pii.sdp.client import (Client, all_pii_config, documents, inspect_config, new_run, relative, save_json)

MASK = '█'


def kept_characters(original, redacted):
    """For each character of the original, whether it survived. Masking does not always keep the
    length the same (overlapping findings), so the texts are aligned rather than indexed."""
    kept = [False] * len(original)
    matcher = difflib.SequenceMatcher(None, original, redacted, autojunk=False)
    for op, a1, a2, _, _ in matcher.get_opcodes():
        if op == 'equal':
            for i in range(a1, a2):
                kept[i] = True
    return kept


def grade(text, redacted, keys):
    kept = kept_characters(text, redacted)
    in_key = [False] * len(text)
    results = []
    for k in keys:
        for i in range(k['start'], k['end']):
            in_key[i] = True
        letters = [i for i in range(k['start'], k['end']) if text[i].isalnum()]  # punctuation left over is not a leak
        masked = sum(not kept[i] for i in letters)
        result = 'redacted' if masked == len(letters) else 'leaked' if masked == 0 else 'partial'
        shown = ''.join(text[i] if kept[i] else '_' for i in range(k['start'], k['end']))
        results.append((k, result, shown))
    other = [i for i, ch in enumerate(text) if not in_key[i] and ch.isalnum()]
    over = sum(not kept[i] for i in other)
    return results, over, len(other)


def main():
    parser = argparse.ArgumentParser(description='Redact records with Google SDP and grade the result.')
    parser.add_argument('records', type=Path)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--all-pii', action='store_true', help='use every detector in [all_pii] of config/sdp.toml')
    args = parser.parse_args()

    docs = list(documents(args.records, args.limit))
    client = Client()
    config = all_pii_config() if args.all_pii else inspect_config()
    deidentify = {'infoTypeTransformations': {'transformations': [
        {'primitiveTransformation': {'characterMaskConfig': {'maskingCharacter': MASK}}}]}}
    run = new_run('redact', {'records': relative(args.records), 'documents': len(docs),
                             'inspect_config': config, 'deidentify_config': deidentify})
    print(f'{relative(run)}: {len(docs)} documents')

    def send(doc):
        doc_id, text, _ = doc
        result = client.call('deidentify', {'inspectConfig': config, 'deidentifyConfig': deidentify,
                                            'item': {'value': text}})
        if result['ok']:
            (run / 'responses' / f'{doc_id}.txt').write_text(result['response']['item']['value'], encoding='utf-8')
        return result

    by_category, by_role = defaultdict(Counter), defaultdict(Counter)
    over = total = failed = 0
    examples = []
    for (doc_id, text, keys), result in zip(docs, client.map(send, docs)):
        if not result['ok']:
            failed += 1
            print(f"{doc_id}: {result['error'][:300]}")
            continue
        graded, masked, other = grade(text, result['response']['item']['value'], keys)
        over += masked
        total += other
        for k, outcome, shown in graded:
            by_category[k['category']][outcome] += 1
            by_role[f"{k['category']}/{k['role']}"][outcome] += 1
            if outcome != 'redacted' and k['scored'] and len(examples) < 50:
                examples.append({'doc_id': doc_id, 'category': k['category'], 'value': k['value'], 'shown': shown})

    summary = {'documents': len(docs), 'failed': failed,
               'by_category': {c: dict(v) for c, v in sorted(by_category.items())},
               'by_role': {c: dict(v) for c, v in sorted(by_role.items())},
               'other_characters_masked': over, 'other_characters': total,
               'over_redaction_rate': round(over / total, 5) if total else None, 'leak_examples': examples}
    save_json(run / 'summary.json', summary)

    print(f"{'category':24} {'redacted':>9} {'partial':>8} {'leaked':>7}")
    for category, c in summary['by_category'].items():
        print(f"{category:24} {c.get('redacted', 0):>9} {c.get('partial', 0):>8} {c.get('leaked', 0):>7}")
    print(f"over-redaction: {summary['over_redaction_rate']} of other letters and digits masked")


if __name__ == '__main__':
    main()
