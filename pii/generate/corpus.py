"""The 100,000-person corpus the study profiles are drawn from.

The corpus was first built into a PostgreSQL database. This module rebuilds it in memory from
data/corpus_lookups.json.gz (the name, street, ZIP and area-code tables the database held) and
config/corpus.toml. It draws every field the database had, including ones the medical records
never use (SSN, passport, card, ...), because each draw advances the random stream and the
profiles only come out the same if every draw happens in the same order.
"""
import gzip
import json
import random
import re
import tomllib
import unicodedata
from datetime import date, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from pii.paths import CONFIG, DATA

LOOKUPS = DATA / 'corpus_lookups.json.gz'
SETTINGS = CONFIG / 'corpus.toml'

# Person ids are uuid5(CORPUS_ID, 'person/<n>'). The id was derived from the database snapshot
# when the corpus was first built and is fixed here.
CORPUS_ID = UUID('8194e549-6215-539c-a96e-2a8cd89831c8')
EXCLUDED_STATES = {'OR', 'WV'}


# --- value generators ---

def from_pattern(pattern, rng):
    """Expand a small pattern language: literals, [A-Z], [0-9], [A-Z0-9], each with {n} or {n,m}."""
    atoms = []
    i = 0
    while i < len(pattern):
        for token, chars in (('[A-Z]', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'), ('[0-9]', '0123456789'),
                             ('[A-Z0-9]', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')):
            if pattern.startswith(token, i):
                i += len(token)
                break
        else:
            chars = pattern[i]
            i += 1
        low = high = 1
        if i < len(pattern) and pattern[i] == '{':
            end = pattern.index('}', i)
            bounds = pattern[i + 1:end].split(',')
            low, high = int(bounds[0]), int(bounds[-1])
            i = end + 1
        atoms.append((chars, low, high))
    return ''.join(rng.choice(chars) for chars, low, high in atoms for _ in range(rng.randint(low, high)))


def add_years(d, years):
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # Feb 29
        return date(d.year + years, 2, 28)


def date_of_birth(reference, rng):
    """Uniform over ages 18 to 80 on the reference date."""
    oldest = add_years(reference, -81) + timedelta(days=1)
    youngest = add_years(reference, -18)
    return oldest + timedelta(days=rng.randrange((youngest - oldest).days + 1))


def passport_issue_date(reference, dob, rng):
    earliest = max(add_years(dob, 18), add_years(reference, -10) + timedelta(days=1), date(2022, 1, 1))
    return earliest + timedelta(days=rng.randrange((reference - earliest).days + 1))


def ssn(rng):
    while True:
        value = from_pattern('[0-9]{9}', rng)
        if value[:3] not in ('000', '666') and value[0] != '9' and value[3:5] != '00' and value[5:] != '0000':
            return value


def luhn_ok(number):
    total = 0
    parity = len(number) % 2
    for i, digit in enumerate(map(int, number)):
        n = digit * 2 if i % 2 == parity else digit
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def card_number(brand, rng):
    if brand == 'visa':
        prefix, length = '4', 16
    elif brand == 'mastercard':
        prefix = str(rng.randint(51, 55)) if rng.randrange(2) == 0 else str(rng.randint(2221, 2720))
        length = 16
    elif brand == 'amex':
        prefix, length = rng.choice(['34', '37']), 15
    else:
        prefix, length = rng.choice(['6011', '644', '645', '646', '647', '648', '649', '65']), 16
    body = prefix + from_pattern(f'[0-9]{{{length - len(prefix) - 1}}}', rng)
    return next(body + str(d) for d in range(10) if luhn_ok(body + str(d)))


def documentation_ip(rng):
    network = ('192.0.2', '198.51.100', '203.0.113')[rng.randrange(3)]
    return f'{network}.{rng.randrange(1, 255)}'


def username(first, last, spec, rng, style):
    def ascii_only(s):
        return ''.join(c.lower() for c in unicodedata.normalize('NFKD', s) if c.isascii() and c.isalnum())

    first, last = ascii_only(first), ascii_only(last)
    longest = spec['maximum_length']
    digits = ''.join(rng.choice('0123456789') for _ in range(spec['suffix_digits']))
    if style in ('first_last', 'initial_last'):
        value = f'{first}.{last}' if style == 'first_last' else f'{first[:1]}_{last}'
        if rng.random() < spec['name_suffix_probability']:
            value = value[:longest - len(digits) - 1] + '_' + digits
    elif style == 'name_digits':
        value = rng.choice([first, last]) + digits
    elif style == 'word_pair':
        value = '_'.join(rng.sample(spec['words'], 2))
        value = value[:longest - len(digits) - 1] + '_' + digits
    else:
        alphabet = 'abcdefghijklmnopqrstuvwxyz0123456789'
        value = ''.join(rng.choice(alphabet) for _ in range(rng.randint(spec['minimum_length'], longest)))
    value = value[:longest]
    while len(value) < spec['minimum_length']:
        value += rng.choice('abcdefghijklmnopqrstuvwxyz0123456789')
    return value


def title_case(value, overrides=None):
    """smith -> Smith, MCCOY -> McCoy; mixed-case input is left alone."""
    if overrides and value.lower() in overrides:
        return overrides[value.lower()]

    def word(m):
        w = m.group()
        return w[0].upper() + w[1:].lower() if w.islower() or w.isupper() else w

    value = re.sub(r'[^\W\d_]+', word, value)
    return re.sub(r'\bMc([a-z])', lambda m: 'Mc' + m[1].upper(), value)


def state_order(states, count, rng):
    """Spread the corpus evenly over the states, then shuffle."""
    states = sorted(set(states))
    per_state, extra = divmod(count, len(states))
    bonus = set(rng.sample(states, extra))
    order = [s for s in states for _ in range(per_state + (s in bonus))]
    rng.shuffle(order)
    return order


# --- the corpus ---

def load_settings():
    with open(SETTINGS, 'rb') as f:
        return tomllib.load(f)


def load_lookups():
    with gzip.open(LOOKUPS) as f:
        return json.load(f)


def build():
    """Return {person_id: fields} for the whole corpus."""
    settings = load_settings()
    cfg = settings['population']
    count = settings['generation']['entries']
    reference = settings['generation']['reference_date']
    rng = random.Random(settings['generation']['seed'])
    lookups = load_lookups()

    license_patterns = {state: p for state, p in lookups['dl_baseline_patterns'].items() if p}
    area_codes = {}
    for row in lookups['area_codes']:
        if row['state_code'] not in EXCLUDED_STATES:
            area_codes.setdefault(row['state_code'], set()).add(row['area_code'])
    area_codes = {state: sorted(codes) for state, codes in area_codes.items()}
    locations = {}
    for row in lookups['locations']:
        if row['state_code'] in area_codes and row['state_code'] in license_patterns:
            locations.setdefault(row['state_code'], []).append(row)

    def issuer_ids(kind, names):
        return [str(uuid5(NAMESPACE_URL, f'capstone/fictional-issuer-v2/{kind}/{name}')) for name in names]

    banks = issuer_ids('bank', cfg['issuers']['banks'])
    providers = issuer_ids('medical_provider', cfg['issuers']['medical_providers'])
    insurers = issuer_ids('health_insurer', cfg['issuers']['health_insurers'])
    finance = cfg['finance']
    users = cfg['usernames']
    seen = set()

    def unique(key, make):
        for _ in range(1000):
            value = make()
            text = value[0] if isinstance(value, tuple) else value
            if (key, text) not in seen:
                seen.add((key, text))
                return value
        raise RuntimeError(f'could not draw a unique {key}')

    people = {}
    for n, state in enumerate(state_order(locations, count, rng)):
        loc = rng.choice(locations[state])
        gender = 'female' if rng.random() < cfg['female_name_probability'] else 'male'
        first = rng.choice(lookups['girl_names' if gender == 'female' else 'boy_names'])['name']
        last = rng.choice(lookups['last_names'])['name']
        first = title_case(first, cfg['name_overrides'])
        last = title_case(last, cfg['name_overrides'])

        rng.random()  # same-state check for the area code; always true for this corpus
        phone = rng.choice(area_codes[state]) + f'55501{rng.randrange(100):02d}'
        dob = date_of_birth(reference, rng)
        passport_issue_date(reference, dob, rng)

        bank = rng.choice(banks)
        provider = rng.choice(providers)
        insurer = rng.choice(insurers)
        for key, spec in ((('mrn', provider), cfg['medical_records']), (('member', insurer), cfg['insurance_members'])):
            unique(key, lambda spec=spec: from_pattern(rng.choices(spec['patterns'], spec['weights'])[0], rng))
        style = rng.choices(users['styles'], users['weights'])[0]
        user = unique('username', lambda: (username(first, last, users, rng, style), style))[0]

        def address():
            street = rng.choice(lookups['street_names'])['name']
            suffix = rng.choice(lookups['street_suffixes'])['suffix']
            number = str(rng.randint(1, 10_999))
            unit = None
            if rng.random() < cfg['unit_probability']:
                unit = from_pattern(rng.choices(cfg['unit_patterns'], cfg['unit_pattern_weights'])[0], rng)
            key = json.dumps([loc['city_state_zip_id'], number, street, suffix, unit], separators=(',', ':'))
            return key, (street, suffix, number, unit)

        street, suffix, number, unit = unique('address', address)[1]

        brand = rng.choices(finance['brands'], finance['brand_weights'])[0]
        rng.randint(finance['expiry_min_months'], finance['expiry_max_months'])
        unique('ssn', lambda: ssn(rng))
        unique(('dl', state), lambda: from_pattern(license_patterns[state], rng))
        unique('passport', lambda: chr(ord('A') + rng.randrange(26)) + f'{rng.randrange(100_000_000):08d}')
        unique(('account', bank), lambda: from_pattern(
            f"[0-9]{{{rng.randint(finance['account_min_digits'], finance['account_max_digits'])}}}", rng))
        unique('card', lambda: card_number(brand, rng))
        from_pattern('[0-9]{4}' if brand == 'amex' else '[0-9]{3}', rng)  # card security code
        documentation_ip(rng)

        people[str(uuid5(CORPUS_ID, f'person/{n}'))] = {
            'first_name': first, 'last_name': last, 'gender': gender, 'date_of_birth': dob.isoformat(),
            'full_phone_number': phone, 'street_number': number, 'street_name': title_case(street),
            'street_suffix': title_case(suffix), 'unit_number': unit or '', 'city': loc['city'],
            'state': loc['state_code'], 'zip_code': loc['zip_code'], 'username': user,
        }
    return people
