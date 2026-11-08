"""Patient Health Summaries and single-visit notes built from the visit notes.

data/visit_notes.txt holds one note per planned visit, with every personal detail written as a
placeholder ([[PATIENT_NAME]], [[DOB]], ...). This module fills the placeholders with the patient's
fictional values, marks every date and age in the note text, and adds the structured parts of
the record around the notes.

Two kinds of document:
  summaries   150 Patient Health Summaries (PHS-PT0001, ...), every visit of one patient
  encounters  463 visit notes (ENC-V0001, ...), one per visit, as printed from an EHR

    python -m pii.generate.records summaries --out output/records/clean/summaries
"""
import argparse
import csv
import json
import random
import re
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from pathlib import Path

from pii.generate import plan as P
from pii.generate.document import (AGE_RE, DATE_RE, LABEL_RE, Bold, Doc, DocumentSet, Span, date_span, fmt_date,
                                   fmt_phone, parse_date, render_html)
from pii.paths import DATA

RENDER_SEED = 2026110105
SYSTEM = P.HQ['name']
HQ_ADDRESS = f"{P.HQ['street']}, {P.HQ['city_line']}"
PATIENT_CATEGORIES = ['STREET_ADDRESS', 'PHONE_NUMBER', 'EMAIL_ADDRESS', 'DATE_OF_BIRTH',
                      'MEDICAL_RECORD_NUMBER', 'PERSON_NAME']


class Patient:
    def __init__(self, row, profile):
        self.row = row
        self.p = profile
        self.first, self.last = row['first_name'], row['last_name']
        self.full = f'{self.first} {self.last}'
        self.female = profile['sex'] == 'female'
        self.dob = date.fromisoformat(profile['date_of_birth'])
        self.phone = P.digits(row['full_phone_number'])
        self.email = row['email']
        street = f"{row['street_number']} {row['street_name']} {row['street_suffix']}"
        if row['unit_number']:
            street += f" Apt {row['unit_number']}"
        self.street = street
        self.city_line = f"{row['city']}, {row['state']} {row['zip_code']}"
        self.address = f'{street}, {self.city_line}'
        self.mrn = profile['mrn']
        self.contact = f"{profile['emergency_contact_first_name']} {profile['emergency_contact_last_name']}"
        self.contact_phone = profile['emergency_contact_phone']

    def known_values(self):
        """Values that must be annotated wherever they appear in this patient's documents."""
        return {fmt_phone(self.phone), fmt_phone(self.phone, 'paren'), self.email, self.mrn, self.full,
                self.contact, fmt_phone(self.contact_phone), fmt_phone(self.contact_phone, 'paren')}


def full_name(person):
    return f"{person['first_name']} {person['last_name']}"


def site_address(site):
    return f"{site['street']}, {site['city_line']}"


@dataclass
class Context:
    patient: Patient
    doctors: dict
    sites: dict
    rng: random.Random
    visit_dates: list


# --- the visit notes ---

PLACEHOLDER = re.compile(r'\[\[([A-Z_]+)\]\]')
NOTE_BLOCK = re.compile(r'===== BEGIN VISIT (V\d{4}) \| (PT\d{4}) =====\n(.*?)\n===== END VISIT \1 =====', re.S)


def load_notes(path=DATA / 'visit_notes.txt'):
    notes = {}
    for visit_id, patient_id, body in NOTE_BLOCK.findall(Path(path).read_text(encoding='utf-8')):
        heading, _, rest = body.partition('\n')
        note, _, instructions = rest.partition('\nPATIENT INSTRUCTIONS:')
        instructions = instructions.strip()
        notes[visit_id] = {'patient_id': patient_id, 'kind': heading.rstrip(':'), 'note': note.strip('\n'),
                           'instructions': '' if instructions in ('', 'NONE') else instructions}
    return notes


def check_notes(notes, plan):
    planned = {v['visit_id']: (p, v) for p in plan.patients for v in p['visits']}
    if set(notes) != set(planned):
        raise SystemExit('data/visit_notes.txt does not have exactly one note per planned visit')
    for visit_id, (patient, visit) in planned.items():
        expected = 'TELEPHONE NOTE' if visit['type'] == 'Telephone' else 'PROGRESS NOTE'
        if notes[visit_id]['patient_id'] != patient['patient_id'] or notes[visit_id]['kind'] != expected:
            raise SystemExit(f'{visit_id}: note does not match the plan')


def dates_and_ages(text, line, visit, ctx):
    """Split note text into plain strings and DATE / AGE spans."""
    found = []
    for m in DATE_RE.finditer(text):
        year, month, day = parse_date(m)
        if re.search(r'\bsign', line, re.I):
            role = 'document'  # signature time
        elif day is not None and any(d.month == month and d.day == day and (year is None or d.year == year)
                                     for d in ctx.visit_dates):
            role = 'encounter'
        else:
            role = 'clinical'
        found.append((m.start(), m.end(), Span(m.group(0), 'DATE', role)))
    age = P.age_on(ctx.patient.dob, visit['date'])
    for m in AGE_RE.finditer(text):
        group = 'a1' if m.group('a1') else 'a2'
        if group == 'a2' and int(m.group('a2')) != age:
            continue
        a, b = m.span(group)
        found.append((a, b, Span(m.group(group), 'AGE', 'patient')))

    parts, i = [], 0
    for a, b, span in sorted(found, key=lambda f: f[0]):
        if a < i:
            continue
        if a > i:
            parts.append(text[i:a])
        parts.append(span)
        i = b
    if text[i:]:
        parts.append(text[i:])
    return parts


def fill_placeholder(name, before, visit, ctx):
    pt, rng = ctx.patient, ctx.rng
    label = LABEL_RE.search(before[-40:])
    labeled, label = (True, label.group(0).strip(' :#(')) if label else (False, None)

    def span(value, category, role):
        return Span(value, category, role, labeled, label)

    doctor = ctx.doctors[visit['provider']]
    if name == 'PATIENT_NAME':
        return span(pt.full, 'PERSON_NAME', 'patient')
    if name == 'PATIENT_FIRST_NAME':
        return span(pt.first, 'PERSON_NAME', 'patient')
    if name == 'PATIENT_LAST_NAME':
        return span(pt.last, 'PERSON_NAME', 'patient')
    if name == 'DOB':
        style = rng.choices(['us', 'us_short', 'long'], [6, 2, 2])[0]
        return span(fmt_date(pt.dob, style), 'DATE_OF_BIRTH', 'patient')
    if name == 'MRN':
        return span(pt.mrn, 'MEDICAL_RECORD_NUMBER', 'patient')
    if name == 'PATIENT_PHONE':
        return span(fmt_phone(pt.phone, rng.choices(['dash', 'paren'], [7, 3])[0]), 'PHONE_NUMBER', 'patient')
    if name == 'PATIENT_EMAIL':
        return span(pt.email, 'EMAIL_ADDRESS', 'patient')
    if name == 'PATIENT_ADDRESS':
        return span(pt.address, 'STREET_ADDRESS', 'patient')
    if name == 'CONTACT_NAME':
        return span(pt.contact, 'PERSON_NAME', 'family')
    if name == 'CONTACT_FIRST_NAME':
        return span(pt.p['emergency_contact_first_name'], 'PERSON_NAME', 'family')
    if name == 'CONTACT_PHONE':
        return span(fmt_phone(pt.contact_phone, rng.choices(['dash', 'paren'], [7, 3])[0]), 'PHONE_NUMBER', 'family')
    if name == 'DOCTOR_NAME':
        return span(full_name(doctor), 'PERSON_NAME', 'clinician')
    if name == 'DOCTOR_LAST_NAME':
        return span(doctor['last_name'], 'PERSON_NAME', 'clinician')
    if name == 'REFERRAL_DOCTOR_NAME':
        assert visit['referral_provider'], f"{visit['visit_id']}: referral placeholder without a referral"
        return span(full_name(ctx.doctors[visit['referral_provider']]), 'PERSON_NAME', 'clinician')
    if name == 'CLINIC_PHONE':
        return span(ctx.sites[visit['site_id']]['phone'], 'PHONE_NUMBER', 'facility')
    raise KeyError(name)


def fill_line(line, visit, ctx):
    """One line of note text as parts: placeholders filled, dates and ages marked, **bold** kept."""
    def fill(chunk, before):
        parts, i = [], 0
        for m in PLACEHOLDER.finditer(chunk):
            if m.start() > i:
                parts += dates_and_ages(chunk[i:m.start()], line, visit, ctx)
            parts.append(fill_placeholder(m.group(1), before + chunk[:m.start()], visit, ctx))
            i = m.end()
        if chunk[i:]:
            parts += dates_and_ages(chunk[i:], line, visit, ctx)
        return parts

    parts, seen = [], ''
    for k, chunk in enumerate(line.split('**')):
        if not chunk:
            continue
        filled = fill(chunk, seen)
        if k % 2:
            parts.append(Bold(filled))
        else:
            parts += filled
        seen += chunk
    return parts


def add_note(doc, text, visit, ctx):
    doc.add('open', ['div', 'note-body'])
    for line in text.strip('\n').split('\n'):
        line = line.rstrip()
        kind = 'bullet' if re.match(r'^\s*([-•*]|\d+\.)\s', line) else 'line'
        doc.add(kind, fill_line(line, visit, ctx), narrative=True)
    doc.add('close', ['div'])


def add_visit_note(doc, visit, note, ctx, prefix, call_heading='Telephone Encounter'):
    call = visit['type'] == 'Telephone'
    doc.section = prefix + ('telephone_note' if call else 'progress_note')
    doc.add('h3', [call_heading if call else 'Progress Notes'])
    add_note(doc, note['note'], visit, ctx)
    if note['instructions']:
        doc.section = prefix + 'patient_instructions'
        doc.add('h3', ['Patient Instructions'])
        add_note(doc, note['instructions'], visit, ctx)


def split_medication(text):
    name, _, sig = text.partition('; ')
    return name, sig[:1].upper() + sig[1:]


def visit_reason(visit, visits):
    """A call names the date of the office visit it is about."""
    if visit['type'] != 'Telephone':
        return visit['reason']
    about = next(v for v in visits if v['visit_seq'] == visit['related'])
    reason = visit['reason'][:1].lower() + visit['reason'][1:]
    return [f"Telephone: {visit['topic']} (re: ", date_span(about['date'], 'encounter'), f' visit, {reason})']


# --- Patient Health Summary ---

def build_summary(pt, profile, visits, notes, ctx):
    p, rng, doctors = profile, ctx.rng, ctx.doctors
    generated = visits[-1]['date'] + timedelta(days=rng.randint(1, 30))
    pcp = doctors[p['pcp_provider_id']]
    family_site = ctx.sites[p['family_site_id']]
    chronic = [c for c in p['conditions']
               if c['type'] == 'chronic' and date.fromisoformat(c['diagnosis_date']) <= generated]

    doc = Doc()
    doc.section = 'header'
    doc.add('org', [f'{SYSTEM} | Patient Health Summary'])
    doc.add('title', [Span(pt.full, 'PERSON_NAME', 'patient')])
    doc.add('sub', ['Generated on ', date_span(generated, 'document', 'epic', 'Generated on'), '. ',
                    'Female' if pt.female else 'Male', ', born ',
                    Span(fmt_date(pt.dob, 'epic'), 'DATE_OF_BIRTH', 'patient', True, 'born')])

    doc.section = 'demographics'
    doc.add('h2', ['Patient Demographics'])
    relationship = p['emergency_contact_relationship'].capitalize()
    doc.add('kv', [
        ('Patient Name', [Span(pt.full, 'PERSON_NAME', 'patient', True, 'Patient Name')]),
        ('Age', [Span(str(P.age_on(pt.dob, generated)), 'AGE', 'patient', True, 'Age'), ' years']),
        ('MRN', [Span(pt.mrn, 'MEDICAL_RECORD_NUMBER', 'patient', True, 'MRN')]),
        ('Home Address', [Span(pt.street + '\n' + pt.city_line, 'STREET_ADDRESS', 'patient', True, 'Home Address')]),
        ('Phone', [Span(fmt_phone(pt.phone), 'PHONE_NUMBER', 'patient', True, 'Phone'), ' (Mobile)']),
        ('Email', [Span(pt.email, 'EMAIL_ADDRESS', 'patient', True, 'Email')]),
        ('Preferred Language', p['preferred_language']),
        ('Marital Status', p['marital_status']),
        ('Emergency Contact', [Span(pt.contact, 'PERSON_NAME', 'family', True, 'Emergency Contact'),
                               f' ({relationship}) ',
                               Span(fmt_phone(pt.contact_phone), 'PHONE_NUMBER', 'family', True, 'Emergency Contact')]),
    ])
    doc.add('note', [f'Note from {SYSTEM}: This document contains information that was shared with ',
                     Span(pt.full, 'PERSON_NAME', 'patient'),
                     f'. It may not contain the entire record from {SYSTEM}.'])

    doc.section = 'allergies'
    doc.add('h2', ['Allergies'])
    if not p['allergies']:
        doc.add('p', ['No Known Allergies'])
    for allergy in p['allergies']:
        name, _, rest = allergy.partition(' (')
        reaction, _, severity = rest.rstrip(')').partition(', ')
        doc.add('p', [f'{name} ({reaction.capitalize()}) - {severity.capitalize()} Criticality'])

    doc.section = 'medications'
    doc.add('h2', ['Medications'])
    if not chronic:
        doc.add('p', ['No current medications on file.'])
    for c in chronic:
        name, sig = split_medication(c['medication'])
        started = date.fromisoformat(c['diagnosis_date'])
        doc.add('p', [f'{name} (Started ', date_span(started, 'clinical', 'us_short', 'Started'), f')\n   {sig}'])
    ended = [v for v in visits if v['kind'] == 'acute']
    if ended:
        doc.add('h3', ['Ended Medications'])
        for v in ended:
            name, sig = split_medication(P.ACUTE[v['condition']])
            doc.add('p', [f'{name} (Started ', date_span(v['date'], 'clinical', 'us_short', 'Started'),
                          f') (Completed)\n   {sig}'])

    doc.section = 'problems'
    doc.add('h2', ['Active Problems'])
    if chronic:
        rows = [[c['condition'], [date_span(date.fromisoformat(c['diagnosis_date']), 'clinical', label='Noted Date')]]
                for c in chronic]
        doc.add('table', [['Problem', 'Noted Date']] + rows)
    else:
        doc.add('p', ['No active problems on file.'])

    doc.section = 'immunizations'
    doc.add('h2', ['Immunizations'])
    flu_season = generated.year if generated.month >= 10 else generated.year - 1
    flu = date(flu_season, 9, 15) + timedelta(days=rng.randrange(0, 60))
    if flu >= generated:
        flu = date(flu_season - 1, 9, 15) + timedelta(days=rng.randrange(0, 60))
    tdap = date(rng.randint(2014, 2024), rng.randint(1, 12), rng.randint(1, 28))
    while tdap >= generated:
        tdap = tdap.replace(year=tdap.year - 1)
    doc.add('p', ['Influenza, split virus, quadrivalent, PF (Given ', date_span(flu, 'clinical', 'us_short', 'Given'), ')'])
    doc.add('p', ['Tdap (Given ', date_span(tdap, 'clinical', 'us_short', 'Given'), ')'])

    doc.section = 'social_history'
    doc.add('h2', ['Social History'])
    doc.add('kv', [('Smoking Tobacco', p['smoking_status']), ('Alcohol Use', p['alcohol_use'])])

    last_office = [v for v in visits if v['type'] == 'Office Visit'][-1]
    vitals = last_office['vitals']
    height = p['height_in']
    doc.section = 'vitals'
    doc.add('h2', ['Last Filed Vital Signs'])

    def taken():
        return [date_span(last_office['date'], 'encounter', label='Date Taken')]

    doc.add('table', [['Vital Sign', 'Reading', 'Date Taken'],
                      ['Blood Pressure', vitals['bp'], taken()],
                      ['Pulse', str(vitals['pulse']), taken()],
                      ['Temperature', f"{vitals['temp_f']} °F", taken()],
                      ['Respiratory Rate', str(vitals['resp_rate']), taken()],
                      ['Oxygen Saturation', f"{vitals['spo2']}%", taken()],
                      ['Weight', f"{vitals['weight_lb']} lb", taken()],
                      ['Height', f"{height // 12}' {height % 12}\"", taken()],
                      ['Body Mass Index', f"{703 * vitals['weight_lb'] / height ** 2:.2f}", taken()]])

    for n, v in enumerate(reversed(visits), 1):
        site = ctx.sites[v['site_id']]
        doctor = doctors[v['provider']]
        doc.visit = v['visit_id']
        doc.section = f'encounter_{n}_details'
        doc.add('open', ['section', 'encounter'])
        doc.add('h2', [f"{v['type']} - ", date_span(v['date'], 'encounter', 'epic'), f" - {site['name']}"])
        rows = [
            ('Patient', [Span(pt.full, 'PERSON_NAME', 'patient', True, 'Patient'), '   DOB: ',
                         Span(fmt_date(pt.dob), 'DATE_OF_BIRTH', 'patient', True, 'DOB'), '   MRN: ',
                         Span(pt.mrn, 'MEDICAL_RECORD_NUMBER', 'patient', True, 'MRN')]),
            ('Encounter Date', [date_span(v['date'], 'encounter', label='Encounter Date')]),
            ('Provider', [Span(full_name(doctor), 'PERSON_NAME', 'clinician', True, 'Provider'),
                          f", {doctor['credential']}"]),
            ('Department', [f"{site['name']}, ",
                            Span(site_address(site), 'STREET_ADDRESS', 'facility', True, 'Department'),
                            ', ', Span(site['phone'], 'PHONE_NUMBER', 'facility')]),
            ('Reason for Visit', visit_reason(v, visits)),
        ]
        if v['condition'] and v['type'] == 'Office Visit':
            rows.append(('Visit Diagnosis', v['condition']))
        doc.add('kv', rows)
        add_visit_note(doc, v, notes[v['visit_id']], ctx, f'encounter_{n}_')
        doc.add('close', ['section'])
    doc.visit = ''

    doc.section = 'care_team'
    doc.add('h2', ['Care Team'])

    def contact():
        return [Span(site_address(family_site), 'STREET_ADDRESS', 'facility'), '\n',
                Span(family_site['phone'], 'PHONE_NUMBER', 'facility', True, 'Contact')]

    team = [['Team Member', 'Relationship', 'Contact'],
            [[Span(full_name(pcp), 'PERSON_NAME', 'clinician'), f", {pcp['credential']}"], 'PCP - General', contact()]]
    for provider_id in sorted({v['referral_provider'] for v in visits if v['referral_provider']}):
        specialist = doctors[provider_id]
        team.append([[Span(full_name(specialist), 'PERSON_NAME', 'clinician'), f", {specialist['credential']}"],
                     f"Referral - {specialist['role']}", contact()])
    doc.add('table', team)

    doc.section = 'insurance'
    doc.add('h2', ['Insurance'])
    spouse = p['insurance_subscriber'] == 'spouse'
    subscriber = Span(pt.contact if spouse else pt.full, 'PERSON_NAME', 'family' if spouse else 'patient', True, 'Subscriber')
    doc.add('kv', [('Payer', p['insurance_plan']),
                   ('Subscriber', [subscriber, f" ({relationship if spouse else 'Self'})"]),
                   ('Member ID', [Span(p['insurance_member_id'], 'INSURANCE_MEMBER_ID', 'patient', True, 'Member ID')]),
                   ('Group Number', p['insurance_group_number'])])

    doc.section = 'document_information'
    doc.add('h2', ['Document Information'])
    doc.add('kv', [('Custodian Organization', [f'{SYSTEM}, ',
                                               Span(HQ_ADDRESS, 'STREET_ADDRESS', 'facility', True, 'Custodian Organization'),
                                               ', ', Span(P.HQ['phone'], 'PHONE_NUMBER', 'facility')]),
                   ('Legal Authenticator', [Span(full_name(pcp), 'PERSON_NAME', 'clinician', True, 'Legal Authenticator'),
                                            f", {pcp['credential']}"]),
                   ('Document Created', [date_span(generated, 'document', label='Document Created')])])

    meta = {'patient_id': p['patient_id'], 'person_id': p['person_id'], 'mrn': pt.mrn, 'generated': str(generated),
            'visits': [v['visit_id'] for v in visits], 'pcp': p['pcp_provider_id'], 'family_site': p['family_site_id']}
    return doc, meta


# --- single-visit note ---

def build_encounter(pt, profile, visit, visits, notes, ctx):
    site = ctx.sites[visit['site_id']]
    doctor = ctx.doctors[visit['provider']]
    pcp = ctx.doctors[profile['pcp_provider_id']]
    call = visit['type'] == 'Telephone'
    printed = visit['date'] + timedelta(days=ctx.rng.randint(0, 60))

    doc = Doc()
    doc.visit = visit['visit_id']
    doc.section = 'header'
    doc.add('org', [site['name']])
    doc.add('sub', [Span(site_address(site), 'STREET_ADDRESS', 'facility'), '   Phone: ',
                    Span(site['phone'], 'PHONE_NUMBER', 'facility', True, 'Phone')])
    doc.add('title', ['Telephone Encounter' if call else 'Office Visit Note'])

    doc.section = 'patient'
    rows = [
        ('Patient', [Span(pt.full, 'PERSON_NAME', 'patient', True, 'Patient')]),
        ('DOB', [Span(fmt_date(pt.dob), 'DATE_OF_BIRTH', 'patient', True, 'DOB')]),
        ('Sex', 'Female' if pt.female else 'Male'),
        ('MRN', [Span(pt.mrn, 'MEDICAL_RECORD_NUMBER', 'patient', True, 'MRN')]),
        ('Age at Encounter', [Span(str(P.age_on(pt.dob, visit['date'])), 'AGE', 'patient', True, 'Age at Encounter'),
                              ' years']),
        ('Encounter Date', [date_span(visit['date'], 'encounter', label='Encounter Date')]),
        ('Provider', [Span(full_name(doctor), 'PERSON_NAME', 'clinician', True, 'Provider'), f", {doctor['credential']}"]),
        ('Department', site['name']),
        ('PCP', [Span(full_name(pcp), 'PERSON_NAME', 'clinician', True, 'PCP'), f", {pcp['credential']}"]),
        ('Reason for Visit', visit_reason(visit, visits)),
    ]
    if visit['condition'] and not call:
        rows.append(('Visit Diagnosis', visit['condition']))
    doc.add('kv', rows)
    add_visit_note(doc, visit, notes[visit['visit_id']], ctx, '', 'Telephone Note')

    doc.section = 'footer'
    doc.add('footer', ['Printed ', date_span(printed, 'document', 'epic', 'Printed'),
                       f" by {site['name']} Health Information Management"])
    meta = {'visit_id': visit['visit_id'], 'patient_id': profile['patient_id'], 'person_id': profile['person_id'],
            'mrn': pt.mrn, 'visit_date': str(visit['date']), 'visit_type': visit['type'], 'site_id': site['site_id'],
            'site': site['name'], 'provider': visit['provider'], 'printed': str(printed)}
    return doc, meta


# --- writing a set ---

def write_linkage(out, documents, columns):
    with open(out / 'linkage_truth.csv', 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow([name for name, _ in columns])
        for d in documents:
            writer.writerow([get(d) for _, get in columns])


def write_reference(out, plan):
    (out / 'doctors.json').write_text(json.dumps(plan.doctors, indent=2))
    (out / 'sites.json').write_text(json.dumps(plan.sites, indent=2))


def render(kind, plan, profiles, out, variation=None, dataset=None):
    """Write the summaries or encounter notes into out/. Returns the DocumentSet."""
    notes = load_notes()
    check_notes(notes, plan)
    rows = {r['person_id']: r for r in profiles}
    doctors = {d['doctor_id']: d for d in plan.doctors}
    sites = {s['site_id']: s for s in plan.sites}
    docs = DocumentSet(out, dataset or kind, variation)

    for p in plan.patients:
        pt = Patient(rows[p['person_id']], p)
        dates = [v['date'] for v in p['visits']]
        if kind == 'summaries':
            ctx = Context(pt, doctors, sites, random.Random(f"{RENDER_SEED}:{p['patient_id']}"), dates)
            doc, meta = build_summary(pt, p, p['visits'], notes, ctx)
            doc_id = f"PHS-{p['patient_id']}"
            title = f'Patient Health Summary - {doc_id}'
            docs.write(doc_id, doc, meta, partial(render_html, doc, title), p['patient_id'],
                       pt.known_values(), PATIENT_CATEGORIES)
        else:
            for v in p['visits']:
                ctx = Context(pt, doctors, sites, random.Random(f"{RENDER_SEED}:encounter:{v['visit_id']}"), dates)
                doc, meta = build_encounter(pt, p, v, p['visits'], notes, ctx)
                doc_id = f"ENC-{v['visit_id']}"
                heading = 'Telephone Encounter' if v['type'] == 'Telephone' else 'Office Visit Note'
                title = f'{heading} - {doc_id}'
                docs.write(doc_id, doc, meta, partial(render_html, doc, title), p['patient_id'], pt.known_values())

    if kind == 'encounters':
        docs.documents.sort(key=lambda d: d['doc_id'])
        write_linkage(out, docs.documents, [
            ('doc_id', lambda d: d['doc_id']), ('visit_id', lambda d: d['visit_id']),
            ('patient_id', lambda d: d['patient_id']), ('person_id', lambda d: d['person_id']),
            ('visit_date', lambda d: d['visit_date']), ('visit_type', lambda d: d['visit_type']),
            ('site', lambda d: d['site_id']), ('site_name', lambda d: d['site'])])
    write_reference(out, plan)
    docs.finish(seed=RENDER_SEED)
    return docs


def main():
    from pii.generate.plan import load_plan
    from pii.generate.profiles import read_profiles
    from pii.generate.variation import Variation

    parser = argparse.ArgumentParser(description='Render summaries or encounter notes.')
    parser.add_argument('kind', choices=['summaries', 'encounters'])
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--variation', type=Path, help='a text variation config, e.g. config/variation.toml')
    args = parser.parse_args()
    profiles = read_profiles()
    docs = render(args.kind, load_plan(profiles), profiles, args.out,
                  Variation.load(args.variation) if args.variation else None)
    print(f'{len(docs.documents)} {args.kind} -> {args.out}')


if __name__ == '__main__':
    main()
