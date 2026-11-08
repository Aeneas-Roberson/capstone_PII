"""Tokenize a record folder with content:deidentify, then reverse it with content:reidentify.

Each finding is replaced by a deterministic token (AES-SIV under the key below), written as
TOK(<length>):<token>. The same value always gets the same token, in every document, which is what
lets tokenized records still be linked to each other. The run reports whether re-identification
gives back the exact original text, which answer-key values are still in the clear, and how many
patients have two or more documents that share a token.

The key is read from --key (base64 of 16, 24 or 32 bytes). Without --key, a new random key is
written to .secrets/token.key on first use and reused after that.

    python -m pii.sdp.tokenize output/records/clean/encounters --limit 40
"""
import argparse
import base64
import re
import secrets
from collections import Counter, defaultdict
from pathlib import Path

from pii.paths import ROOT
from pii.sdp.client import (SETTINGS, Client, documents, inspect_config, new_run, relative, save_json)

DEFAULT_KEY = ROOT / '.secrets' / 'token.key'
SURROGATE = 'TOK'
TOKEN = re.compile(SURROGATE + r'\((\d+)\):')


def load_key(path):
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(base64.b64encode(secrets.token_bytes(32)).decode() + '\n')
        path.chmod(0o600)
        print(f'new key written to {relative(path)}')
    return path.read_text().strip()


def tokens_in(text):
    """Tokens in tokenized text; the number in TOK(n) is the token's length."""
    return [text[m.end():m.end() + int(m.group(1))] for m in TOKEN.finditer(text)]


def main():
    parser = argparse.ArgumentParser(description='Tokenize records with Google SDP and check the round trip.')
    parser.add_argument('records', type=Path)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--key', type=Path, default=DEFAULT_KEY, help='file with a base64 AES key')
    args = parser.parse_args()

    docs = list(documents(args.records, args.limit))
    key = load_key(args.key)
    client = Client()
    # Drop names found inside an email address or street address, so they are not tokenized twice.
    config = inspect_config(SETTINGS['tokenize']['info_types'], ruleSet=[{
        'infoTypes': [{'name': 'PERSON_NAME'}],
        'rules': [{'exclusionRule': {
            'excludeInfoTypes': {'infoTypes': [{'name': 'EMAIL_ADDRESS'}, {'name': 'STREET_ADDRESS'}]},
            'matchingType': 'MATCHING_TYPE_PARTIAL_MATCH'}}]}])
    crypto = {'cryptoDeterministicConfig': {'cryptoKey': {'unwrapped': {'key': key}},
                                            'surrogateInfoType': {'name': SURROGATE}}}
    transform = {'infoTypeTransformations': {'transformations': [{'primitiveTransformation': crypto}]}}
    find_tokens = {'customInfoTypes': [{'infoType': {'name': SURROGATE}, 'surrogateType': {}}]}
    shown_config = {'infoTypeTransformations': {'transformations': [{'primitiveTransformation': {
        'cryptoDeterministicConfig': {'cryptoKey': '(from ' + relative(args.key) + ')',
                                      'surrogateInfoType': {'name': SURROGATE}}}}]}}
    run = new_run('tokenize', {'records': relative(args.records), 'documents': len(docs),
                               'inspect_config': config, 'deidentify_config': shown_config})
    print(f'{relative(run)}: {len(docs)} documents')

    def send(doc):
        doc_id, text, _ = doc
        forward = client.call('deidentify', {'inspectConfig': config, 'deidentifyConfig': transform,
                                             'item': {'value': text}})
        if not forward['ok']:
            return forward, None
        tokenized = forward['response']['item']['value']
        (run / 'responses' / f'{doc_id}.txt').write_text(tokenized, encoding='utf-8')
        back = client.call('reidentify', {'inspectConfig': find_tokens, 'reidentifyConfig': transform,
                                          'item': {'value': tokenized}})
        return forward, back

    round_trips = failed = 0
    in_clear = Counter()
    expected = Counter()
    token_docs = defaultdict(set)
    patient_docs = defaultdict(set)
    for (doc_id, text, keys), (forward, back) in zip(docs, client.map(send, docs)):
        if not forward['ok']:
            failed += 1
            continue
        tokenized = forward['response']['item']['value']
        round_trips += bool(back and back['ok'] and back['response']['item']['value'] == text)
        for token in tokens_in(tokenized):
            token_docs[token].add(doc_id)
        for k in keys:
            patient_docs[k['patient_id']].add(doc_id)
            if k['scored']:
                expected[k['category']] += 1
                in_clear[k['category']] += k['value'] in tokenized

    shared = {t: d for t, d in token_docs.items() if len(d) > 1}
    linked = [p for p, d in patient_docs.items() if len(d) > 1 and any(len(d & s) > 1 for s in shared.values())]
    multi = [p for p, d in patient_docs.items() if len(d) > 1]
    summary = {'documents': len(docs), 'failed': failed, 'exact_round_trips': round_trips,
               'distinct_tokens': len(token_docs), 'tokens_in_several_documents': len(shared),
               'patients_with_several_documents': len(multi), 'patients_linked_by_a_shared_token': len(linked),
               'values_still_in_clear': {c: {'values': expected[c], 'in_clear': in_clear[c]} for c in sorted(expected)}}
    save_json(run / 'summary.json', summary)
    print(f"round trip exact: {round_trips} of {len(docs) - failed}")
    print(f"tokens: {len(token_docs)} distinct, {len(shared)} appear in more than one document")
    print(f"patients with 2+ documents: {len(multi)}, linked by a shared token: {len(linked)}")
    for c, v in summary['values_still_in_clear'].items():
        print(f"  {c:24} {v['in_clear']} of {v['values']} values still in clear")


if __name__ == '__main__':
    main()
