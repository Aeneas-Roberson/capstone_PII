"""Seeded text variation: the inconsistencies real records have.

Names in capitals or with a typo, phone numbers and dates in other layouts, abbreviated addresses,
relabeled fields, stray spaces, scanner mix-ups, ... config/variation.toml says what to vary and how
often. Variation edits the document before it is turned into text, so the text, HTML and answer key
still agree. A changed value keeps the original in `canonical` and lists what was done in `variations`.
"""
import random
import re
import tomllib
from pathlib import Path

from pii.generate.document import AGE_RE, DATE_RE, Bold, Span, parse_full_date

SECTIONS = {'PERSON_NAME': 'person_name', 'PHONE_NUMBER': 'phone', 'DATE': 'date', 'DATE_OF_BIRTH': 'date_of_birth',
            'EMAIL_ADDRESS': 'email', 'STREET_ADDRESS': 'street_address', 'MEDICAL_RECORD_NUMBER': 'mrn'}
OCR_CATEGORIES = {'PERSON_NAME', 'PHONE_NUMBER', 'DATE_OF_BIRTH', 'EMAIL_ADDRESS', 'STREET_ADDRESS',
                  'MEDICAL_RECORD_NUMBER'}
SKIP_ROLES = {'reference'}  # citation dates such as "NCEP, May 2001" on lab reports

KEYBOARD = ['qwertyuiop', 'asdfghjkl', 'zxcvbnm']


def neighbor_key(ch, rng):
    for r, row in enumerate(KEYBOARD):
        i = row.find(ch.lower())
        if i < 0:
            continue
        options = [row[j] for j in (i - 1, i + 1) if 0 <= j < len(row)]
        options += [KEYBOARD[k][min(i, len(KEYBOARD[k]) - 1)] for k in (r - 1, r + 1) if 0 <= k < len(KEYBOARD)]
        key = rng.choice(options)
        return key.upper() if ch.isupper() else key
    return ch


def typo(word, rng):
    """One slip, never on the first letter: a dropped, doubled, swapped or neighboring key."""
    if len(word) < 3:
        return word
    i = rng.randrange(1, len(word))
    kind = rng.choice(['drop', 'double', 'swap', 'neighbor'])
    if kind == 'drop':
        return word[:i] + word[i + 1:]
    if kind == 'double':
        return word[:i] + word[i] + word[i:]
    if kind == 'swap' and i < len(word) - 1 and word[i] != word[i + 1]:
        return word[:i] + word[i + 1] + word[i] + word[i + 2:]
    return word[:i] + neighbor_key(word[i], rng) + word[i + 1:]


# --- one function per category; each returns the new value, or None if the variant does not apply ---

def vary_name(value, kind, rng):
    words = value.split(' ')
    if kind == 'lowercase':
        return value.lower()
    if kind == 'uppercase':
        return value.upper()
    if kind == 'one_lowercase':
        i = rng.randrange(len(words))
        words[i] = words[i].lower()
        return ' '.join(words)
    if kind in ('last_first', 'last_first_upper'):
        if len(words) < 2:
            return None
        flipped = f"{words[-1]}, {' '.join(words[:-1])}"
        return flipped.upper() if kind == 'last_first_upper' else flipped
    if kind == 'initial_first':
        return f"{words[0][0]}. {' '.join(words[1:])}" if len(words) >= 2 else None
    if kind == 'typo':
        long_words = [i for i, w in enumerate(words) if len(w) >= 4]
        if not long_words:
            return None
        i = rng.choice(long_words)
        words[i] = typo(words[i], rng)
        return ' '.join(words)
    if kind == 'extra_space':
        return value.replace(' ', '  ', 1) if ' ' in value else None


def vary_phone(value, kind, rng):
    d = re.sub(r'\D', '', value)[-10:]
    if len(d) != 10:
        return None
    a, b, c = d[:3], d[3:6], d[6:]
    extension = rng.randint(100, 899)  # drawn for every phone so each variant uses the stream the same way
    return {'paren': f'({a}) {b}-{c}', 'paren_nospace': f'({a}){b}-{c}', 'dots': f'{a}.{b}.{c}',
            'digits_only': d, 'spaces': f'{a} {b} {c}', 'plus_one': f'+1 {a}-{b}-{c}',
            'one_dash': f'1-{a}-{b}-{c}', 'extension': f'{a}-{b}-{c} x{extension}'}[kind]


def vary_date(value, kind, rng):
    d = parse_full_date(value)
    if d is None:
        return None
    return {'us_nopad': f'{d.month}/{d.day}/{d.year}', 'us_short_year': d.strftime('%m/%d/%y'),
            'us_dash': d.strftime('%m-%d-%Y'), 'eu_slash': d.strftime('%d/%m/%Y'), 'eu_dot': d.strftime('%d.%m.%Y'),
            'eu_dash': d.strftime('%d-%m-%Y'), 'iso': d.isoformat(), 'long': f'{d.strftime("%B")} {d.day}, {d.year}',
            'abbrev': f'{d.strftime("%b")} {d.day}, {d.year}', 'day_month': f'{d.day} {d.strftime("%B")} {d.year}',
            'military': d.strftime('%d%b%Y').upper()}[kind]


def vary_email(value, kind, rng):
    if '@' not in value:
        return None
    user, domain = value.split('@', 1)
    if kind == 'uppercase':
        return value.upper()
    if kind == 'capitalized':
        user = re.sub(r'[A-Za-z]+', lambda m: m.group(0).capitalize(), user)
        host, rest = domain.split('.', 1)
        return f'{user}@{host.capitalize()}.{rest}'
    if kind == 'obfuscated_at':
        return f'{user} [at] {domain}'
    if kind == 'spaced_at':
        return f'{user} @ {domain}'


STREET_ABBREVIATIONS = {'Street': 'St', 'Avenue': 'Ave', 'Boulevard': 'Blvd', 'Drive': 'Dr', 'Parkway': 'Pkwy',
                        'Road': 'Rd', 'Lane': 'Ln', 'Court': 'Ct', 'Place': 'Pl', 'Circle': 'Cir', 'Terrace': 'Ter',
                        'Trail': 'Trl', 'Cove': 'Cv', 'Highway': 'Hwy'}
STREET_SUFFIX = re.compile(r'\b(' + '|'.join(STREET_ABBREVIATIONS) + r')\b')


def vary_address(value, kind, rng):
    if kind == 'abbreviate':
        new = STREET_SUFFIX.sub(lambda m: STREET_ABBREVIATIONS[m.group(1)], value, count=1)
    elif kind == 'abbreviate_dot':
        new = STREET_SUFFIX.sub(lambda m: STREET_ABBREVIATIONS[m.group(1)] + '.', value, count=1)
    elif kind == 'uppercase':
        new = value.upper()
    elif kind == 'no_commas':
        new = value.replace(',', '')
    elif kind == 'line_break':
        new = value.replace(', ', '\n', 1) if '\n' not in value else None
    elif kind == 'unit_hash':
        new = re.sub(r'\b(?:Apt|Unit|Suite)\.? ?(\w+)', r'#\1', value, count=1)
    elif kind == 'state_name':
        new = re.sub(r'\bCO\b(?= \d{5})', 'Colorado', value, count=1)
    return new if new != value else None


def vary_mrn(value, kind, rng):
    if not value.isalnum() or len(value) < 6:
        return None
    half = len(value) // 2
    return {'dashed': f'{value[:half]}-{value[half:]}', 'spaced': f'{value[:half]} {value[half:]}',
            'prefixed': f'LH{value}', 'leading_zeros': f'00{value}'}[kind]


VARY = {'person_name': vary_name, 'phone': vary_phone, 'date': vary_date, 'date_of_birth': vary_date,
        'email': vary_email, 'street_address': vary_address, 'mrn': vary_mrn}
DATE_VARIANTS = {'us_nopad', 'us_short_year', 'us_dash', 'eu_slash', 'eu_dot', 'eu_dash', 'iso', 'long', 'abbrev',
                 'day_month', 'military'}
VARIANTS = {
    'person_name': {'lowercase', 'uppercase', 'one_lowercase', 'last_first', 'last_first_upper', 'initial_first',
                    'typo', 'extra_space'},
    'phone': {'paren', 'paren_nospace', 'dots', 'digits_only', 'spaces', 'plus_one', 'one_dash', 'extension'},
    'date': DATE_VARIANTS,
    'date_of_birth': DATE_VARIANTS,
    'email': {'uppercase', 'capitalized', 'obfuscated_at', 'spaced_at'},
    'street_address': {'abbreviate', 'abbreviate_dot', 'uppercase', 'no_commas', 'line_break', 'unit_hash',
                       'state_name'},
    'mrn': {'dashed', 'spaced', 'prefixed', 'leading_zeros'},
}

# Characters a scanner confuses.
OCR_SWAPS = [('0', 'O'), ('O', '0'), ('1', 'l'), ('l', '1'), ('5', 'S'), ('8', 'B'), ('rn', 'm'), ('m', 'rn'),
             ('cl', 'd'), ('e', 'c'), ('.com', ',com'), ('@', '©')]


def ocr_slip(value, rng):
    options = [(a, b) for a, b in OCR_SWAPS if a in value]
    if not options:
        return None
    a, b = rng.choice(options)
    i = rng.choice([m.start() for m in re.finditer(re.escape(a), value)])
    return value[:i] + b + value[i + len(a):]


class Variation:
    def __init__(self, config):
        self.config = config
        self.name = config['name']
        self.seed = config['seed']

    @classmethod
    def load(cls, path):
        config = tomllib.loads(Path(path).read_text())
        for section, allowed in VARIANTS.items():
            unknown = set(config.get(section, {}).get('variants', {})) - allowed
            if unknown:
                raise SystemExit(f'{path}: unknown variants in [{section}]: {", ".join(sorted(unknown))}')
        return cls(config)

    def apply(self, doc, doc_id):
        """Vary one document in place. The same doc_id always gets the same changes."""
        self.rng = random.Random(f'{self.seed}:{doc_id}')
        self.per_document = {}
        self.done = set()
        for block in doc.blocks:
            if block.kind in ('open', 'close'):
                continue
            if block.kind == 'kv':
                block.parts = [(self.relabel(label, value), self.walk(value, block.narrative))
                               for label, value in block.parts]
            elif block.kind == 'table':
                block.parts = [[self.walk(cell, block.narrative) for cell in row] for row in block.parts]
            else:
                block.parts = self.walk(block.parts, block.narrative)

    def walk(self, x, narrative):
        if isinstance(x, list):
            return [self.walk(p, narrative) for p in x]
        if isinstance(x, Bold):
            x.parts = self.walk(x.parts, narrative)
        elif isinstance(x, Span):
            self.vary(x, narrative)
        elif isinstance(x, str) and narrative:
            return self.noise(x)
        return x

    def relabel(self, label, value):
        config = self.config.get('labels', {})
        options = config.get('alternatives', {}).get(label)
        if not options:
            return label
        key = ('labels', label)
        if key not in self.per_document:
            changed = self.rng.random() < config.get('rate', 0)
            self.per_document[key] = self.rng.choice(options) if changed else None
        new = self.per_document[key]
        if not new or new == label:
            return label
        for part in flatten(value):
            if isinstance(part, Span) and part.label == label:
                part.label = new
        return new

    def vary(self, span, narrative):
        if id(span) in self.done or span.role in SKIP_ROLES:
            return
        self.done.add(id(span))
        section = SECTIONS.get(span.category)
        config = self.config.get(section) if section else None
        if config and span.role in config.get('roles', [span.role]):
            kind = self.pick_variant(section, config, narrative)
            if kind:
                new = VARY[section](span.value, kind, self.rng)
                if new and new != span.value:
                    self.change(span, new, f'{section}.{kind}')
        if span.category in OCR_CATEGORIES and self.rng.random() < self.config.get('ocr', {}).get('rate', 0):
            new = ocr_slip(span.value, self.rng)
            if new:
                self.change(span, new, 'ocr')

    @staticmethod
    def change(span, new, what):
        if span.canonical is None:
            span.canonical = span.value
        span.value = new
        span.variations.append(what)

    def pick_variant(self, section, config, narrative):
        scope = self.config.get('scope', {})
        rate = config.get('rate', 0) * scope.get('narrative_rate_multiplier' if narrative else 'structured_rate_multiplier', 1.0)
        weights = {k: w for k, w in config.get('variants', {}).items() if w > 0}

        def draw():
            if weights and self.rng.random() < rate:
                return self.rng.choices(list(weights), list(weights.values()))[0]
            return None

        if scope.get('narrative' if narrative else 'structured', 'occurrence') != 'document':
            return draw()
        key = (section, narrative)
        if key not in self.per_document:
            self.per_document[key] = draw()
        return self.per_document[key]

    def noise(self, text):
        """Typos, doubled spaces and missing spaces after commas in the clinicians' prose."""
        config = self.config.get('noise', {})
        if not text.strip():
            return text
        rng = self.rng
        if config.get('typo'):
            def slip(m):
                word = m.group(0)
                if rng.random() >= config['typo']:
                    return word
                new = typo(word, rng)
                # a typo must not create a new date or age, or the answer key would miss it
                return word if DATE_RE.search(new) or AGE_RE.search(new) else new
            text = re.sub(r'[A-Za-z]{4,}', slip, text)
        if config.get('no_space_after_comma'):
            rate = config['no_space_after_comma']
            text = re.sub(r', (?=[A-Za-z])', lambda m: ',' if rng.random() < rate else ', ', text)
        if config.get('extra_space'):
            rate = config['extra_space']
            text = re.sub(r'(?<=\S) (?=\S)', lambda m: '  ' if rng.random() < rate else ' ', text)
        return text


def flatten(x):
    if isinstance(x, (list, tuple)):
        for p in x:
            yield from flatten(p)
    elif isinstance(x, Bold):
        yield from flatten(x.parts)
    else:
        yield x
