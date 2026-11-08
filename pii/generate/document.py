"""Document model shared by every record type.

A document is a list of blocks (headings, paragraphs, key/value tables, ...). Text inside a block is
a mix of plain strings and Spans; a Span is a value we want in the answer key (a name, a phone
number, a date, ...). serialize() turns the blocks into plain text and records the exact character
offsets of every Span, so the text, the HTML and the answer key always agree.
"""
import hashlib
import html
import json
import re
import string
from dataclasses import dataclass, field
from datetime import date

from pii.paths import TEMPLATES

# Categories the detectors are scored on. Everything else (dates, ages, member ids, ...) is annotated
# but not scored.
SCORED = {'PERSON_NAME', 'STREET_ADDRESS', 'PHONE_NUMBER', 'EMAIL_ADDRESS', 'DATE_OF_BIRTH', 'MEDICAL_RECORD_NUMBER'}


@dataclass
class Span:
    value: str
    category: str
    role: str                  # patient, family, clinician, facility, encounter, document, clinical, reference
    labeled: bool = False      # printed right after a label such as "DOB:"
    label: str | None = None
    canonical: str | None = None              # set by text variation: the value before it was changed
    variations: list = field(default_factory=list)


@dataclass
class Bold:
    parts: list


@dataclass
class Block:
    kind: str       # org, title, sub, h2, h3, p, note, kv, table, line, bullet, footer, open, close
    parts: list
    section: str
    narrative: bool
    visit: str


class Doc:
    def __init__(self):
        self.blocks = []
        self.section = ''
        self.visit = ''

    def add(self, kind, parts=None, narrative=False):
        self.blocks.append(Block(kind, parts if parts is not None else [], self.section, narrative, self.visit))
        return self.blocks[-1]


def as_list(x):
    return x if isinstance(x, list) else [x]


def walk(parts):
    """Strings and Spans in reading order, with bold runs flattened."""
    for p in as_list(parts):
        if isinstance(p, Bold):
            yield from walk(p.parts)
        else:
            yield p


def plain(parts):
    return ''.join(p.value if isinstance(p, Span) else p for p in walk(parts))


# --- formatting ---

def fmt_phone(number, style='dash'):
    d = re.sub(r'\D', '', number)[-10:]
    if style == 'paren':
        return f'({d[:3]}) {d[3:6]}-{d[6:]}'
    return f'{d[:3]}-{d[3:6]}-{d[6:]}'


def fmt_date(d, style='us'):
    if style == 'us':
        return d.strftime('%m/%d/%Y')
    if style == 'us_short':
        return f'{d.month}/{d.day}/{d.year}'
    if style == 'long':
        return f'{d.strftime("%B")} {d.day}, {d.year}'
    if style == 'epic':
        return d.strftime('%b %d, %Y')
    raise ValueError(style)


def date_span(d, role, style='us', label=None):
    return Span(fmt_date(d, style), 'DATE', role, label is not None, label)


# --- finding dates and ages in free text ---

MONTHS = ('January|February|March|April|May|June|July|August|September|October|November|December|'
          'Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec')
MONTH_NUMBER = {m: i for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun',
                                            'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], 1)}

# Anything date-shaped. Year-less dates only count as MM/DD with two-digit parts and a day other
# than 10, so pain scores and strength grades (6/10, 5/5) are not taken for dates.
DATE_RE = re.compile(
    r'(?<![\d/])(?P<m1>0?[1-9]|1[0-2])/(?P<d1>0?[1-9]|[12]\d|3[01])/(?P<y1>\d{4}|\d{2})(?![\d/])'   # 7/30/2023
    r'|(?<!\d)(?P<y2>(?:19|20)\d{2})-(?P<m2>0[1-9]|1[0-2])-(?P<d2>0[1-9]|[12]\d|3[01])(?!\d)'      # 2023-07-30
    rf'|\b(?P<mn3>{MONTHS})\.?\s+(?P<d3>0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?\b(?:,?\s+(?P<y3>(?:19|20)\d{{2}})\b)?'
    rf'|\b(?P<mn4>{MONTHS})\.?,?\s+(?:of\s+)?(?P<y4>(?:19|20)\d{{2}})\b'                           # March 2023
    r'|(?<![\d/])(?P<m5>0?[1-9]|1[0-2])/(?P<y5>(?:19|20)\d{2})(?![\d/])'                            # 10/2023
    r'|(?<![\d/])(?P<m6>0[1-9]|1[0-2])/(?P<d6>0[1-9]|1[1-9]|2\d|3[01])(?![\d/])')                    # 12/19

# "47 y.o.", "47-year-old", "47 years old" are always the patient's age in these notes. "age 47" is
# only counted when it matches the patient's age, since notes also use it for screening thresholds.
AGE_RE = re.compile(r'(?<![\d.])(?P<a1>\d{1,3})(?=\s?(?:-|\s)?(?:y\.?\s?o\.?|y/o|yo|yrs?\.?\s?old|-?years?-?old|'
                    r'year old|years of age)(?![A-Za-z]))|\b[Aa]ged?\s*:?\s+(?P<a2>\d{1,3})\b')

# A label just before a value ("DOB: ", "MRN ", "cell ") makes that mention labeled.
LABEL_RE = re.compile(r'(?<![A-Za-z])(DOB|D\.O\.B\.?|date of birth|birth ?date|born( on)?|MRN|MR#|'
                      r'medical record (number|no\.?|#)|record number|phone( number)?|cell( phone)?|mobile|'
                      r'home phone|tel\.?|ph|e-?mail( address)?|address|addr\.?)\s*(is|of|at|on file)?\s*[:#(]?\s*$',
                      re.I)


def parse_date(m):
    """(year or None, month, day or None) for a DATE_RE match."""
    g = m.groupdict()
    for i in '1256':
        if g.get('m' + i):
            year = int(g['y' + i]) if g.get('y' + i) else None
            if year is not None and year < 100:
                year += 2000
            return year, int(g['m' + i]), int(g['d' + i]) if g.get('d' + i) else None
    for i in '34':
        if g.get('mn' + i):
            year = int(g['y' + i]) if g.get('y' + i) else None
            return year, MONTH_NUMBER[g['mn' + i][:3].lower()], int(g['d' + i]) if g.get('d' + i) else None
    raise ValueError(m.group(0))


def parse_full_date(text):
    """A date object if text is exactly one complete date, else None."""
    m = DATE_RE.fullmatch(text.strip())
    if not m:
        return None
    year, month, day = parse_date(m)
    if year is None or day is None:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


# --- output ---

def serialize(doc):
    """Return the plain text, the answer-key rows, and (block, start, end) for each block."""
    out, keys, placed = [], [], []
    pos = 0

    def emit(parts, block):
        nonlocal pos
        for p in walk(parts):
            if isinstance(p, Span):
                row = {'category': p.category, 'role': p.role, 'section': block.section,
                       'section_type': 'narrative' if block.narrative else 'structured',
                       'labeled': p.labeled, 'label': p.label, 'value': p.value,
                       'start': pos, 'end': pos + len(p.value), 'scored': p.category in SCORED,
                       'visit_id': block.visit or None}
                if p.variations:
                    row['canonical'] = p.canonical
                    row['variations'] = p.variations
                keys.append(row)
                text = p.value
            else:
                text = p
            out.append(text)
            pos += len(text)

    first = True
    for b in doc.blocks:
        if b.kind in ('open', 'close'):
            continue
        if not first:
            emit(['\n\n' if b.kind in ('title', 'h2', 'h3', 'footer') else '\n'], b)
        first = False
        start = pos
        if b.kind == 'kv':
            for i, (label, value) in enumerate(b.parts):
                emit((['\n'] if i else []) + [f'{label}: '] + as_list(value), b)
        elif b.kind == 'table':
            for i, row in enumerate(b.parts):
                cells = []
                for j, cell in enumerate(row):
                    cells += ([' | '] if j else []) + as_list(cell)
                emit((['\n'] if i else []) + cells, b)
        else:
            emit(b.parts, b)
        placed.append((b, start, pos))
    out.append('\n')
    return ''.join(out), keys, placed


def to_json(doc_id, dataset, meta, text, keys, placed):
    """The whole document as one object: metadata, text, sections with offsets, and the answer key."""
    sections = []
    for b, start, end in placed:
        if not sections or sections[-1]['id'] != b.section:
            sections.append({'id': b.section, 'heading': None, 'section_type': 'structured', 'start': start, 'end': end})
        sec = sections[-1]
        sec['end'] = end
        if b.narrative:
            sec['section_type'] = 'narrative'
        if b.kind in ('h2', 'h3') and sec['heading'] is None:
            sec['heading'] = plain(b.parts)
        elif b.kind == 'title':
            sec['title'] = plain(b.parts)
        elif b.kind in ('org', 'sub', 'footer'):
            sec[b.kind] = plain(b.parts)
        elif b.kind == 'kv':
            sec.setdefault('fields', {}).update({label: plain(v) for label, v in b.parts})
        elif b.kind == 'table':
            head = [plain(c) for c in b.parts[0]]
            sec.setdefault('rows', []).extend(dict(zip(head, (plain(c) for c in row))) for row in b.parts[1:])
        elif b.kind in ('p', 'note'):
            sec.setdefault('items', []).append(plain(b.parts))
        elif b.kind in ('line', 'bullet'):
            sec['text'] = text[sec.setdefault('text_start', start):end]
    return {'doc_id': doc_id, 'dataset': dataset, **meta, 'text': text, 'sections': sections, 'answer_key': keys}


def to_html(parts):
    out = []
    for p in as_list(parts):
        if isinstance(p, Bold):
            out.append(f'<b>{to_html(p.parts)}</b>')
        else:
            out.append(html.escape(p.value if isinstance(p, Span) else p))
    return ''.join(out).replace('\n', '<br>')


SIMPLE_TAGS = {'title': '<h1>{}</h1>', 'sub': '<div class="sub">{}</div>', 'org': '<div class="org">{}</div>',
               'h2': '<h2>{}</h2>', 'h3': '<h3>{}</h3>', 'p': '<p>{}</p>', 'note': '<p class="note">{}</p>',
               'line': '<p class="line">{}</p>', 'bullet': '<p class="line bullet">{}</p>',
               'footer': '<p class="footer">{}</p>'}


def render_html(doc, title):
    """Fill templates/health_summary.html with the document's blocks."""
    head, body = [], []
    for b in doc.blocks:
        target = head if b.section == 'header' else body
        if b.kind in SIMPLE_TAGS:
            target.append(SIMPLE_TAGS[b.kind].format(to_html(b.parts)))
        elif b.kind == 'open':
            target.append(f'<{b.parts[0]} class="{b.parts[1]}">')
        elif b.kind == 'close':
            target.append(f'</{b.parts[0]}>')
        elif b.kind == 'kv':
            rows = ''.join(f'<tr><th>{html.escape(label)}</th><td>{to_html(v)}</td></tr>' for label, v in b.parts)
            target.append(f'<table class="kv">{rows}</table>')
        elif b.kind == 'table':
            th = ''.join(f'<th>{to_html(c)}</th>' for c in b.parts[0])
            rows = ''.join('<tr>' + ''.join(f'<td>{to_html(c)}</td>' for c in row) + '</tr>' for row in b.parts[1:])
            target.append(f'<table class="grid"><thead><tr>{th}</tr></thead><tbody>{rows}</tbody></table>')
    template = string.Template((TEMPLATES / 'health_summary.html').read_text(encoding='utf-8'))
    return template.safe_substitute(title=html.escape(title), header='\n'.join(head), body='\n'.join(body))


def check(doc_id, text, keys, known_values=(), required_categories=()):
    """Stop before anything is written if the text and the answer key disagree.

    Every known personal value and every scored value in the key must be annotated wherever it
    appears, and so must every date-shaped string.
    """
    assert '[[' not in text and ']]' not in text, (doc_id, 'unfilled placeholder')
    assert '**' not in text, (doc_id, 'markdown left in text')
    for k in keys:
        assert text[k['start']:k['end']] == k['value'], (doc_id, k)
    for category in required_categories:
        assert any(k['category'] == category and k['role'] == 'patient' and k['section_type'] == 'narrative'
                   for k in keys), (doc_id, 'no patient value in the notes', category)
    covered = {(k['start'], k['end']) for k in keys}
    values = set(known_values) | {k['value'] for k in keys if k['scored']}
    for value in sorted(values):
        for m in re.finditer(re.escape(value), text):
            assert any(a <= m.start() and m.end() <= b for a, b in covered), (doc_id, 'unannotated', value, m.start())
    dates = [(k['start'], k['end']) for k in keys if k['category'] in ('DATE', 'DATE_OF_BIRTH')]
    for m in DATE_RE.finditer(text):
        assert any(a <= m.start() and m.end() <= b for a, b in dates), (doc_id, 'unannotated date', m.group(0))


def sha256(data):
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


class DocumentSet:
    """Writes one set of documents (text, html, json, answer keys) and its manifest."""

    def __init__(self, out_dir, dataset, variation=None):
        self.out = out_dir
        self.dataset = dataset
        self.variation = variation
        self.documents = []
        for sub in ('text', 'html', 'answer_keys', 'json'):
            (out_dir / sub).mkdir(parents=True, exist_ok=True)

    def write(self, doc_id, doc, meta, page, patient_id, known_values=(), required_categories=(), extra=None):
        """page() builds the HTML; it is called after variation so it sees the varied values."""
        if self.variation:
            self.variation.apply(doc, doc_id)
        text, keys, placed = serialize(doc)
        for n, k in enumerate(keys, 1):
            k.update(doc_id=doc_id, occurrence_id=f'{doc_id}-{n:03d}', patient_id=patient_id)
        check(doc_id, text, keys, known_values, required_categories)

        (self.out / 'text' / f'{doc_id}.txt').write_text(text, encoding='utf-8')
        (self.out / 'html' / f'{doc_id}.html').write_text(page(), encoding='utf-8')
        with open(self.out / 'answer_keys' / f'{doc_id}.jsonl', 'w', encoding='utf-8') as f:
            for k in keys:
                f.write(json.dumps(k, ensure_ascii=False) + '\n')
        record = to_json(doc_id, self.dataset, meta, text, keys, placed)
        record.update(extra or {})
        (self.out / 'json' / f'{doc_id}.json').write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        self.documents.append({'doc_id': doc_id, **meta, 'chars': len(text), 'text_sha256': sha256(text),
                               'occurrences': len(keys), 'scored_occurrences': sum(k['scored'] for k in keys)})
        return keys

    def finish(self, **info):
        self.documents.sort(key=lambda d: d['doc_id'])
        manifest = {'dataset': self.dataset, 'variation': self.variation.name if self.variation else None,
                    **info, 'documents': self.documents}
        (self.out / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
