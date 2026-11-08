"""Build every record from scratch and check the result against checksums.sha256.

    python -m pii.build                     # everything, about 2 minutes with PDFs
    python -m pii.build --no-pdf            # text, html, json and answer keys only (seconds)
    python -m pii.build --update-checksums  # after an intended change to the code or inputs

Output:
    output/profiles/original.csv, denver.csv
    output/records/clean/{summaries,encounters,labs}/
    output/records/<variation>/{summaries,encounters,labs}/   one per file in config/variations/

PDFs are not checksummed: Chromium stamps each file with its creation time and uses the system's
fonts, so the bytes differ from machine to machine even when the pages look the same.
"""
import argparse
import hashlib
import shutil
import sys
import time

from pii.generate import labs, pdf, profiles, records
from pii.generate.plan import load_plan
from pii.generate.variation import Variation
from pii.paths import CONFIG, OUTPUT, RECORDS, ROOT

CHECKSUMS = ROOT / 'checksums.sha256'
CHECKED_DIRS = {'text', 'json', 'html', 'answer_keys'}
CHECKED_FILES = {'manifest.json', 'linkage_truth.csv', 'doctors.json', 'sites.json'}


def build_set(name, plan, people, out, variation, with_pdf):
    dataset = f"{variation.name if variation else 'clean'}/{name}"
    if name == 'labs':
        docs = labs.render(plan, people, out, variation, dataset)
    else:
        docs = records.render(name, plan, people, out, variation, dataset)
    line = f'  {dataset}: {len(docs.documents)} documents'
    if with_pdf:
        pdf.print_pdfs(out)
        pdf.scan_pdfs(out)
        line += ' (with PDFs and scans)'
    print(line, flush=True)


def checksums():
    files = sorted((OUTPUT / 'profiles').glob('*.csv'))
    for path in sorted(RECORDS.rglob('*')):
        if path.is_file() and (path.parent.name in CHECKED_DIRS or path.name in CHECKED_FILES):
            files.append(path)
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def compare(got):
    want = {}
    for line in CHECKSUMS.read_text().splitlines():
        digest, path = line.split(maxsplit=1)
        want[path] = digest
    missing = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    changed = sorted(p for p in set(want) & set(got) if want[p] != got[p])
    print(f'\n{len(want) - len(missing) - len(changed)} of {len(want)} files match {CHECKSUMS.name}')
    for label, paths in (('missing', missing), ('unexpected', extra), ('changed', changed)):
        if paths:
            print(f'  {label}: {len(paths)}, e.g. {", ".join(paths[:3])}')
    return not (missing or extra or changed)


def main():
    parser = argparse.ArgumentParser(description='Build all records and verify them.')
    parser.add_argument('--no-pdf', action='store_true', help='skip the PDFs and scans')
    parser.add_argument('--update-checksums', action='store_true', help=f'rewrite {CHECKSUMS.name} from this build')
    args = parser.parse_args()
    start = time.time()

    print('profiles')
    rows = profiles.sample()
    profiles.write_csv(profiles.PROFILES_ORIGINAL, rows)
    people = profiles.relocate(rows)
    profiles.write_csv(profiles.PROFILES, people)
    print(f'  {len(people)} profiles')

    plan = load_plan(people)
    print(f'visit plan\n  {len(plan.patients)} patients, {len(plan.rows)} visits, {len(plan.sites)} sites')

    variations = [None] + [Variation.load(p) for p in sorted((CONFIG / 'variations').glob('*.toml'))]
    shutil.rmtree(RECORDS, ignore_errors=True)
    for variation in variations:
        folder = RECORDS / (variation.name if variation else 'clean')
        print(f'records ({folder.name})')
        for name in ('summaries', 'encounters', 'labs'):
            build_set(name, plan, people, folder / name, variation, not args.no_pdf)

    got = checksums()
    if args.update_checksums:
        CHECKSUMS.write_text(''.join(f'{digest}  {path}\n' for path, digest in sorted(got.items())))
        print(f'\nwrote {CHECKSUMS.name} ({len(got)} files)')
        return
    if not compare(got):
        sys.exit('the build does not match checksums.sha256')
    print(f'build matches ({time.time() - start:.0f}s)')


if __name__ == '__main__':
    main()
