"""Find personal information in a record folder with content:inspect, then score the run.

Each document is sent on its own, in each requested format: the plain text, the JSON (with the
answer key removed), the digital PDF or the scanned PDF. Raw responses are kept so a run can be
rescored later without calling the API again.

    python -m pii.sdp.inspect output/records/clean/summaries
    python -m pii.sdp.inspect output/records/mixed/labs --formats text pdf_scan --limit 20
"""
import argparse
import json
from pathlib import Path

from pii.sdp.client import (FORMATS, Client, content_item, findings, inspect_config, new_run, relative, save_json)
from pii.sdp.score import print_table, score_run


def main():
    parser = argparse.ArgumentParser(description='Inspect records with Google SDP.')
    parser.add_argument('records', type=Path, help='a record folder, e.g. output/records/clean/summaries')
    parser.add_argument('--formats', nargs='+', choices=list(FORMATS), default=['text', 'json', 'pdf', 'pdf_scan'])
    parser.add_argument('--limit', type=int, help='only the first N documents')
    args = parser.parse_args()

    folder = args.records.resolve()
    doc_ids = sorted(p.stem for p in (folder / 'text').glob('*.txt'))[:args.limit]
    for fmt in args.formats:
        if not (folder / fmt).is_dir():
            raise SystemExit(f'{folder / fmt} does not exist (build with PDFs, or leave out --formats {fmt})')

    client = Client()
    config = inspect_config()
    run = new_run('inspect', {'records': relative(folder), 'formats': args.formats,
                              'documents': len(doc_ids), 'inspect_config': config})
    print(f'{relative(run)}: {len(doc_ids)} documents x {len(args.formats)} formats')

    def send(job):
        fmt, doc_id = job
        result = client.call('inspect', {'inspectConfig': config, 'item': content_item(folder, fmt, doc_id)})
        row = {'format': fmt, 'doc_id': doc_id, 'ok': result['ok'], 'attempts': result['attempts'],
               'bytes': result['bytes']}
        if result['ok']:
            response = result['response']
            row['response'] = f'responses/{fmt}/{doc_id}.json'
            row['findings'] = len(findings(response))
            row['truncated'] = response.get('result', {}).get('findingsTruncated', False)
            save_json(run / row['response'], response)
        else:
            row['error'] = result['error']
        return row

    rows = client.map(send, [(fmt, doc_id) for fmt in args.formats for doc_id in doc_ids])
    with open(run / 'manifest.jsonl', 'w') as f:
        for row in rows:
            f.write(json.dumps(row) + '\n')
    failed = [r for r in rows if not r['ok']]
    if failed:
        print(f'{len(failed)} requests failed, e.g. {failed[0]["doc_id"]}: {failed[0]["error"][:200]}')
    print_table(score_run(run))


if __name__ == '__main__':
    main()
