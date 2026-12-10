"""A small client for the DLP API (Google Cloud Sensitive Data Protection) and the run folders.

Authentication uses the gcloud CLI: `gcloud auth login` once, then each run asks gcloud for an
access token. Every run writes to output/runs/<kind>_<UTC time>/: config.json with the exact
request settings, one raw response per document, and a summary.
"""
import base64
import json
import os
import subprocess
import threading
import time
import tomllib
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from pii.paths import CONFIG, ROOT, RUNS

SETTINGS = tomllib.loads((CONFIG / 'sdp.toml').read_text())
REQUEST_LIMIT = 512 * 1024
RETRY_ON = {429, 500, 502, 503, 504}

# Google info types -> answer-key categories
CATEGORY = {'PERSON_NAME': 'PERSON_NAME', 'FIRST_NAME': 'PERSON_NAME', 'LAST_NAME': 'PERSON_NAME',
            'STREET_ADDRESS': 'STREET_ADDRESS', 'PHONE_NUMBER': 'PHONE_NUMBER', 'EMAIL_ADDRESS': 'EMAIL_ADDRESS',
            'DATE_OF_BIRTH': 'DATE_OF_BIRTH', 'MRN': 'MEDICAL_RECORD_NUMBER'}
CATEGORIES = ['PERSON_NAME', 'STREET_ADDRESS', 'PHONE_NUMBER', 'EMAIL_ADDRESS', 'DATE_OF_BIRTH',
              'MEDICAL_RECORD_NUMBER']


def gcloud(*args):
    return subprocess.run(['gcloud', *args], capture_output=True, text=True, check=True).stdout.strip()


class Client:
    def __init__(self):
        self.project = os.environ.get('GOOGLE_CLOUD_PROJECT') or gcloud('config', 'get-value', 'project')
        if not self.project:
            raise SystemExit('set GOOGLE_CLOUD_PROJECT or run `gcloud config set project <id>`')
        self.base = f"https://dlp.googleapis.com/v2/projects/{self.project}/locations/{SETTINGS['location']}"
        self.token = gcloud('auth', 'print-access-token')
        self.refreshing = threading.Lock()

    def refresh(self, stale):
        """Access tokens last about an hour. Several threads can notice at once; one fetches."""
        with self.refreshing:
            if self.token == stale:
                self.token = gcloud('auth', 'print-access-token')

    def call(self, method, body):
        """POST to content:<method>, or to a full method such as image:redact. Returns {'ok', 'response' or 'error', 'attempts', 'bytes'}."""
        path = method if ':' in method else f'content:{method}'
        data = json.dumps(body).encode()
        result = {'ok': False, 'bytes': len(data), 'attempts': 0}
        if len(data) > REQUEST_LIMIT:
            result['error'] = 'request is over the 0.5 MB limit'
            return result
        for attempt in range(1, SETTINGS['max_attempts'] + 1):
            result['attempts'] = attempt
            token = self.token
            request = urllib.request.Request(f'{self.base}/{path}', data=data, headers={
                'Authorization': f'Bearer {token}', 'x-goog-user-project': self.project,
                'Content-Type': 'application/json'})
            started = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=180) as r:
                    result.update(ok=True, response=json.load(r), seconds=round(time.monotonic() - started, 3))
                    result.pop('error', None)
                    return result
            except urllib.error.HTTPError as e:
                result['error'] = f'HTTP {e.code}: ' + e.read().decode(errors='replace')[:2000]
                if e.code == 401:
                    self.refresh(token)
                    continue
                if e.code not in RETRY_ON:
                    return result
            except (urllib.error.URLError, TimeoutError) as e:
                result['error'] = repr(e)
            time.sleep(2 ** attempt)
        return result

    def map(self, fn, items):
        with ThreadPoolExecutor(SETTINGS['workers']) as pool:
            return list(pool.map(fn, items))


def inspect_config(info_types=None, **extra):
    """The inspectConfig for a request, from config/sdp.toml."""
    settings = SETTINGS['inspect']
    config = {'infoTypes': [{'name': n} for n in info_types or settings['info_types']],
              'minLikelihood': settings['min_likelihood'], 'includeQuote': True,
              'limits': {'maxFindingsPerRequest': 0}}  # 0 means the service maximum (3,000)
    mrn = settings.get('mrn')
    if mrn and info_types is None:
        config['customInfoTypes'] = [{'infoType': {'name': 'MRN'}, 'likelihood': 'UNLIKELY',
                                      'regex': {'pattern': mrn['pattern']}}]
        # a hotwordRule inside customInfoTypes is ignored for regex types; a ruleSet works
        config['ruleSet'] = [{'infoTypes': [{'name': 'MRN'}], 'rules': [{'hotwordRule': {
            'hotwordRegex': {'pattern': mrn['hotword']}, 'proximity': {'windowBefore': mrn['window']},
            'likelihoodAdjustment': {'fixedLikelihood': 'VERY_LIKELY'}}}]}]
    config.update(extra)
    return config


def tokenize_config():
    """The plain configuration for tokenizing: only types that do not nest. Names found inside an
    email or street address are dropped so they are not tokenized twice."""
    return inspect_config(SETTINGS['tokenize']['info_types'], ruleSet=[{
        'infoTypes': [{'name': 'PERSON_NAME'}],
        'rules': [{'exclusionRule': {
            'excludeInfoTypes': {'infoTypes': [{'name': 'EMAIL_ADDRESS'}, {'name': 'STREET_ADDRESS'}]},
            'matchingType': 'MATCHING_TYPE_PARTIAL_MATCH'}}]}])


def all_pii_config(no_overlaps=False):
    """The inspectConfig for --all-pii. Tokenizing needs no_overlaps: nested findings would be
    tokenized twice and could not be reversed."""
    settings = SETTINGS['all_pii']
    tiers = settings['tiers']
    custom = []
    for detector in settings['custom']:
        regex = {'pattern': detector['pattern']}
        if 'group' in detector:
            regex['groupIndexes'] = [detector['group']]
        custom.append({'infoType': {'name': detector['name']}, 'likelihood': 'LIKELY', 'regex': regex})
    keep = {name for tier in tiers for name in tier}
    config = {'infoTypes': [{'name': n} for n in settings['info_types'] if n in keep], 'customInfoTypes': custom,
              'minLikelihood': settings['min_likelihood'], 'includeQuote': True,
              'limits': {'maxFindingsPerRequest': 0}}
    if no_overlaps:
        config['ruleSet'] = [{'infoTypes': [{'name': n} for n in tier], 'rules': [{'exclusionRule': {
            'excludeInfoTypes': {'infoTypes': [{'name': n} for earlier in tiers[:i] for n in earlier]},
            'matchingType': 'MATCHING_TYPE_PARTIAL_MATCH'}}]} for i, tier in enumerate(tiers) if i]
    return config


# --- record folders ---

FORMATS = {'text': '.txt', 'json': '.json', 'pdf': '.pdf', 'pdf_scan': '.pdf'}


def documents(folder, limit=None):
    """(doc_id, text, answer key) for each document in a record folder."""
    paths = sorted((folder / 'text').glob('*.txt'))[:limit]
    for path in paths:
        keys = [json.loads(line) for line in (folder / 'answer_keys' / f'{path.stem}.jsonl').open(encoding='utf-8')]
        yield path.stem, path.read_text(encoding='utf-8'), keys


def json_without_key(folder, doc_id):
    """The document's JSON with the answer key removed, as sent to the API."""
    record = json.loads((folder / 'json' / f'{doc_id}.json').read_text(encoding='utf-8'))
    del record['answer_key']
    return record, json.dumps(record, ensure_ascii=False, separators=(',', ':'))


def content_item(folder, fmt, doc_id):
    if fmt == 'text':
        return {'value': (folder / 'text' / f'{doc_id}.txt').read_text(encoding='utf-8')}
    if fmt == 'json':
        return {'value': json_without_key(folder, doc_id)[1]}
    data = (folder / fmt / f'{doc_id}.pdf').read_bytes()
    return {'byteItem': {'type': 'PDF', 'data': base64.b64encode(data).decode()}}


# --- runs ---

def relative(path):
    path = Path(path).resolve()
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


def new_run(kind, config):
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    run = RUNS / f'{kind}_{stamp}'
    (run / 'responses').mkdir(parents=True)
    config = {'started_utc': datetime.now(timezone.utc).isoformat(), **config}
    (run / 'config.json').write_text(json.dumps(config, indent=2) + '\n')
    return run


def save_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def findings(response):
    return response.get('result', {}).get('findings', [])
