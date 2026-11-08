"""Build the 500 study profiles.

1. Sample 500 people from the 100,000-person corpus (pii.generate.corpus).
2. Give each one an email address built from their name, birth year, city or username.
3. Give each one a phone number: the corpus area code with a supplied 7-digit number
   (data/phone_suffixes.txt, matched to profiles in person_id order).
4. Move everyone to the south Denver metro: a real ZIP within 25 miles of Lone Tree, CO, drawn by
   population, and a 303 or 720 area code. Name, birth date, street address and email stay the same.

Writes output/profiles/original.csv (after step 3) and output/profiles/denver.csv (after step 4).
The records are built from denver.csv.

    python -m pii.generate.profiles
"""
import csv
import random
import re
import unicodedata

from pii.generate import corpus
from pii.paths import DATA, PROFILES, PROFILES_ORIGINAL

SAMPLE_SEED = 2026102601
EMAIL_SEED = 2026102801
RELOCATE_SEED = 2026110300

COLUMNS = ['person_id', 'first_name', 'last_name', 'gender', 'date_of_birth', 'full_phone_number', 'street_number',
           'street_name', 'street_suffix', 'unit_number', 'city', 'state', 'zip_code', 'email']

# Fountain Inn, SC is in the 864 area code; the corpus lookup listed it under 843.
AREA_CODE_FIXES = {'8afd7d2e-9642-548d-95a9-77756a7bf8bd': '864'}

DENVER_AREA_CODES = {'303': 0.6, '720': 0.4}


# --- emails ---

DOMAINS = [('gmail.com', 40), ('yahoo.com', 14), ('outlook.com', 12), ('hotmail.com', 10), ('icloud.com', 10),
           ('aol.com', 5), ('comcast.net', 4), ('protonmail.com', 3), ('att.net', 2)]
COLORS = ['blue', 'red', 'green', 'silver', 'gold', 'black', 'purple', 'orange', 'teal', 'gray']
HOBBIES = ['golf', 'runs', 'hikes', 'cooks', 'reads', 'travels', 'fishing', 'music', 'photo', 'skis']
INDUSTRIES = ['law', 'realty', 'design', 'tech', 'consulting', 'sales', 'nurse', 'cpa', 'media', 'build']
EMAIL_PATTERNS = [
    (('first_name', 'last_name'), 22), (('first_initial', 'last_name'), 12),
    (('first_initial', 'last_name', 'birth_year'), 12), (('first_name', 'last_name', 'birth_year'), 8),
    (('first_name', 'last_initial'), 7), (('last_name', 'first_name'), 5),
    (('last_name', 'first_initial', 'area_code'), 5), (('first_name', 'last_name', 'number'), 6),
    (('first_name', 'color'), 3), (('first_name', 'hobby'), 3), (('first_name', 'industry'), 3),
    (('industry', 'last_name'), 2), (('first_initial', 'last_initial', 'city'), 2),
    (('first_name', 'city', 'area_code'), 2), (('username',), 4), (('first_name', 'birth_year'), 4),
]
SEPARATORS = [('', 55), ('.', 30), ('_', 10), ('-', 5)]


def slug(value):
    text = unicodedata.normalize('NFKD', str(value)).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]', '', text)


def weighted(rng, options):
    return rng.choices([v for v, _ in options], weights=[w for _, w in options])[0]


def assign_emails(rows):
    rng = random.Random(EMAIL_SEED)
    taken = set()
    for row in rows:
        parts = {k: slug(row[k]) for k in ('first_name', 'last_name', 'city', 'username')}
        parts['birth_year'] = row['date_of_birth'][:4]
        parts['area_code'] = row['full_phone_number'][:3]
        parts['first_initial'] = parts['first_name'][0]
        parts['last_initial'] = parts['last_name'][0]
        parts['color'], parts['hobby'], parts['industry'] = rng.choice(COLORS), rng.choice(HOBBIES), rng.choice(INDUSTRIES)
        patterns = [(p, w) for p, w in EMAIL_PATTERNS if all(parts.get(f) or f == 'number' for f in p)]
        for _ in range(1000):
            fields = weighted(rng, patterns)
            words = [str(rng.randint(1, 99)) if f == 'number' else parts[f] for f in fields]
            if 'birth_year' in fields and rng.random() < 0.4:
                words[fields.index('birth_year')] = parts['birth_year'][-2:]
            sep = '' if fields == ('username',) else weighted(rng, SEPARATORS)
            local = sep.join(words)
            domain = weighted(rng, DOMAINS)
            if len(local) > 64 or not local[0].isalpha():
                continue
            key = (local.replace('.', '') if domain == 'gmail.com' else local, domain)  # gmail ignores dots
            if key not in taken:
                taken.add(key)
                row['email'] = f'{local}@{domain}'
                break
        else:
            raise RuntimeError(f"no unique email for {row['person_id']}")


# --- steps ---

def sample():
    people = corpus.build()
    chosen = sorted(random.Random(SAMPLE_SEED).sample(sorted(people), 500))
    rows = [{'person_id': pid, **people[pid]} for pid in chosen]
    assign_emails(rows)
    suffixes = [s.replace('-', '') for s in (DATA / 'phone_suffixes.txt').read_text().split()]
    assert len(suffixes) == len(rows)
    for row, suffix in zip(rows, suffixes):
        area = AREA_CODE_FIXES.get(row['person_id'], row['full_phone_number'][:3])
        row['full_phone_number'] = area + suffix
    assert len({r['full_phone_number'] for r in rows}) == len(rows)
    assert len({r['email'] for r in rows}) == len(rows)
    return rows


def relocate(rows):
    with open(DATA / 'denver_south_zips.csv', newline='') as f:
        zips = [z for z in csv.DictReader(f) if int(z['population_acs2022'] or 0) > 0]
    weights = [int(z['population_acs2022']) for z in zips]
    codes = list(DENVER_AREA_CODES)
    used = set()
    moved = []
    for row in rows:
        rng = random.Random(f"{RELOCATE_SEED}:{row['person_id']}")
        z = rng.choices(zips, weights)[0]
        first_choice = rng.choices(codes, list(DENVER_AREA_CODES.values()))[0]
        for code in [first_choice] + [c for c in codes if c != first_choice]:
            phone = code + row['full_phone_number'][3:]
            if phone not in used:
                break
        else:
            raise RuntimeError(f"no free phone number for {row['person_id']}")
        used.add(phone)
        moved.append({**row, 'city': z['city'], 'state': 'CO', 'zip_code': z['zip_code'], 'full_phone_number': phone})
    return moved


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction='ignore', lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def read_profiles(path=PROFILES):
    with open(path, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def main():
    rows = sample()
    write_csv(PROFILES_ORIGINAL, rows)
    denver = relocate(rows)
    write_csv(PROFILES, denver)
    print(f'{len(rows)} profiles in {PROFILES.parent} ({len({r["zip_code"] for r in denver})} Denver-area ZIP codes)')


if __name__ == '__main__':
    main()
