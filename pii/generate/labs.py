"""Lab results, one document per ordered panel, laid out like a patient-portal printout.

Each document has a patient bar (name, DOB, MRN, PCP), the panel name and collection time, one card
per test (reference range, value, High/Low flag, comment), sometimes a short message from the
ordering clinician, and the lab block (ordering provider, times, specimen, performing lab). The
portal and the lab are fictional.

What gets ordered:
  annual physical  CBC, CMP and lipid panel; A1C if 35 or older, overweight or diabetic; TSH if
                   hypothyroid (or 30% of the time as a screen); HIV and hepatitis C screening once,
                   at the first physical, by age
  chronic visit    diabetes: A1C + CMP; hyperlipidemia: lipid + liver panel; hypertension: CMP;
                   hypothyroidism: TSH
Acute visits and phone calls order nothing.

Values come from a seeded per-patient baseline plus noise for each draw, shifted by the patient's
conditions: abnormal in the first 60 days after diagnosis, near goal once treated. Derived values
(anion gap, eGFR, globulin, LDL, ...) are calculated from the others.

    python -m pii.generate.labs --out output/records/clean/labs
"""
import argparse
import html
import random
import string
from datetime import date, datetime, time, timedelta
from pathlib import Path

from pii.generate import plan as P
from pii.generate.document import (Doc, DocumentSet, Span, date_span, fmt_date, fmt_phone, to_html)
from pii.generate.records import Patient, full_name, write_linkage, write_reference
from pii.paths import TEMPLATES

LAB_SEED = 2026110400
LAB = {'name': 'LARKFIELD HEALTH CENTRAL LABORATORY', 'street': '9700 Larkfield Medical Parkway',
       'city_line': 'LONE TREE CO 80124', 'phone': '303-694-2785', 'clia': '06D2184937'}
PORTAL_NOTE = ('Larkfield MyHealth patient portal. Results are released automatically and may be viewed before '
               'your clinician has reviewed them.')

DIABETES = 'Type 2 diabetes mellitus without complication'
HYPERLIPIDEMIA = 'Mixed hyperlipidemia'
HYPERTENSION = 'Essential hypertension'
HYPOTHYROIDISM = 'Hypothyroidism'


# --- test components ---
# kind: range (both limits, drawn as a bar), below (upper limit), above (lower limit), max (upper limit,
# "or below"), value (no bar)

def test(name, unit, kind, lo=None, hi=None, dp=0, value=None, label='range', note='', **extra):
    return {'name': name, 'unit': unit, 'kind': kind, 'lo': lo, 'hi': hi, 'dp': dp, 'value': value,
            'label': label, 'note': note, **extra}


def number(x, dp):
    return f'{x:.{dp}f}'


def trimmed(x):
    """3.50 -> 3.5, 30.0 -> 30, as on the range bar ticks."""
    return f'{x:.3f}'.rstrip('0').rstrip('.')


def range_text(t):
    unit = f" {t['unit']}" if t['unit'] else ''
    word = 'Normal value' if t['label'] == 'value' else 'Normal range'
    if t['kind'] in ('range', 'value') and t['lo'] is not None:
        return f"{word}: {number(t['lo'], t['range_dp'])} - {number(t['hi'], t['range_dp'])}{unit}"
    if t['kind'] == 'below':
        return f"{word}: below {trimmed(t['hi'])}{unit}"
    if t['kind'] == 'above':
        return f"{word}: {trimmed(t['lo'])}{unit} or above"
    if t['kind'] == 'max':
        return f"{word}: {trimmed(t['hi'])}{unit} or below"
    if t.get('plain_unit'):
        return t['unit']
    return f"{word}: {t['normal']}" + (unit if t.get('normal') == 'See Comment' else '')


def flag(t):
    v = t['value']
    if isinstance(v, str):
        return None if v == t.get('normal') else 'Abnormal'
    if t['lo'] is not None and v < t['lo']:
        return 'Low'
    if t['hi'] is not None and (v >= t['hi'] if t['kind'] == 'below' else v > t['hi']):
        return 'High'
    return None


def shown(t):
    return t['value'] if isinstance(t['value'], str) else number(t['value'], t['dp'])


def bar_html(t):
    v, lo, hi = t['value'], t['lo'], t['hi']
    if t['kind'] == 'range':
        pos, segments, ticks = 25 + 50 * (v - lo) / (hi - lo), [('y', 25), ('g', 50), ('y', 25)], [(25, lo), (75, hi)]
    elif t['kind'] in ('below', 'max'):
        pos, segments, ticks = 67 * v / hi, [('g', 67), ('y', 33)], [(67, hi)]
    else:
        pos, segments, ticks = 33 + 34 * (v - lo) / lo, [('y', 33), ('g', 67)], [(33, lo)]
    pos = min(max(pos, 4), 96)
    track = ''.join(f'<div class="{color}" style="width:{width}%"></div>' for color, width in segments)
    tick_html = ''.join(f'<div class="tick" style="left:{x}%">{trimmed(value)}</div>' for x, value in ticks)
    return (f'<div class="bar"><div class="bub" style="left:{pos:.1f}%"><span>{html.escape(shown(t))}</span></div>'
            f'<div class="track">{track}</div>{tick_html}</div>')


def card_html(t):
    out = [f'<div class="card"><div class="name">{html.escape(t["name"])}</div>',
           f'<div class="range">{html.escape(range_text(t))}</div>']
    if t['kind'] == 'value' or isinstance(t['value'], str):
        out.append(f'<div class="valbox"><div class="lab">Value</div><div class="v">{html.escape(shown(t))}</div></div>')
    else:
        out.append(bar_html(t))
    if flag(t) and t['kind'] == 'value':
        out.append(f'<div class="flag">{flag(t)}</div>')
    if t['note']:
        out.append(f'<div class="comment">{html.escape(t["note"])}</div>')
    out.append('</div>')
    return ''.join(out)


def card_text(t):
    lines = [t['name'], range_text(t), f'Value: {shown(t)}']
    if flag(t):
        lines.append(flag(t))
    if t['note']:
        lines.append(t['note'])
    return '\n'.join(lines)


# --- values ---

class Physiology:
    """One patient's lab values: a stable baseline per test, shifted by their conditions on a date."""

    def __init__(self, profile, patient):
        self.profile = profile
        self.patient = patient
        self.female = profile['sex'] == 'female'
        self.baseline_rng = random.Random(f"{LAB_SEED}:base:{profile['patient_id']}")
        self.baselines = {}
        self.chronic = {c['condition']: c for c in profile['conditions'] if c['type'] == 'chronic'}

    def baseline(self, key, lo, hi):
        if key not in self.baselines:
            self.baselines[key] = self.baseline_rng.uniform(0.2, 0.8)
        return lo + (hi - lo) * self.baselines[key]

    def draw(self, rng, key, lo, hi, spread=0.06):
        return self.baseline(key, lo, hi) + rng.gauss(0, spread * (hi - lo))

    def status(self, condition, day):
        c = self.chronic.get(condition)
        if not c:
            return None
        diagnosed = date.fromisoformat(c['diagnosis_date'])
        return 'untreated' if day < diagnosed + timedelta(days=60) else 'treated'


def cbc(body, rng, day):
    f = body.female
    hgb = body.draw(rng, 'hgb', 12.4, 15.4) if f else body.draw(rng, 'hgb', 13.9, 17.2)
    mcv = body.draw(rng, 'mcv', 83, 97, 0.04)
    mchc = body.draw(rng, 'mchc', 31.8, 34.6, 0.05)
    hct = hgb / mchc * 100
    rbc = hct / mcv * 10
    mch = hgb / rbc * 10
    return [
        test('WBC', 'K/uL', 'range', 3.5, 11.5, 2, round(max(2.9, body.draw(rng, 'wbc', 4.4, 9.6, 0.12)), 2)),
        test('RBC', 'M/uL', 'value', *((3.9, 5.2) if f else (4.3, 6.1)), 2, round(rbc, 2), label='value'),
        test('Hemoglobin', 'g/dL', 'value', *((12.0, 16.0) if f else (14.0, 18.0)), 1, round(hgb, 1), label='value'),
        test('Hematocrit', '%', 'value', *((36.0, 46.0) if f else (40.0, 54.0)), 1, round(hct, 1), label='value'),
        test('MCV', 'fL', 'range', 80, 102, 0, round(mcv)),
        test('MCH', 'pg', 'range', 26.0, 36.0, 1, round(mch, 1)),
        test('MCHC', 'g/dL', 'range', 30.0, 37.0, 1, round(mchc, 1)),
        test('RDW Coefficient of Variation', '%', 'range', 10.0, 15.5, 1, round(body.draw(rng, 'rdw', 11.6, 14.0, 0.05), 1)),
        test('Platelet Count', 'K/uL', 'range', 150, 400, 0, round(body.draw(rng, 'plt', 185, 360, 0.08))),
        test('MPV', 'fL', 'range', 8.6, 12.3, 1, round(body.draw(rng, 'mpv', 9.0, 11.6, 0.06), 1)),
    ]


def egfr(creatinine, age, female):
    """CKD-EPI 2021."""
    k, a = (0.7, -0.241) if female else (0.9, -0.302)
    ratio = creatinine / k
    return 142 * min(ratio, 1) ** a * max(ratio, 1) ** -1.2 * 0.9938 ** age * (1.012 if female else 1)


def liver_tests(body, rng, day):
    on_statin = body.status(HYPERLIPIDEMIA, day) == 'treated'
    protein = round(body.draw(rng, 'tp', 6.3, 7.8), 1)
    albumin = round(body.draw(rng, 'alb', 4.0, 4.9), 1)
    alt = body.draw(rng, 'alt', 14, 38, 0.10)
    if on_statin and rng.random() < 0.15:
        alt += rng.uniform(15, 35)
    globulin = protein - albumin
    return [
        test('Total Protein', 'g/dL', 'range', 5.7, 8.2, 1, protein),
        test('Albumin', 'g/dL', 'range', 3.9, 5.1, 1, albumin),
        test('Globulin, Calculated', 'g/dL', 'range', 1.8, 3.7, 1, round(globulin, 1)),
        test('Albumin/Globulin Ratio', 'g/g', 'range', 1.0, 2.2, 1, round(albumin / globulin, 1)),
        test('Alkaline Phosphatase', 'U/L', 'value', 46, 116, 0, round(body.draw(rng, 'alp', 52, 108, 0.08)), label='value'),
        test('ALT-SGPT', 'U/L', 'value', 10, 49, 0, round(alt), label='value'),
        test('AST-SGOT', 'U/L', 'below', None, 34, 0,
             round(body.draw(rng, 'ast', 15, 29, 0.10) + (alt - 30) * 0.3 * (alt > 49))),
        test('Bilirubin, Total', 'mg/dL', 'range', 0.2, 1.2, 1, round(body.draw(rng, 'bili', 0.3, 0.9, 0.08), 1)),
    ]


def liver_panel(body, rng, day):
    tests = liver_tests(body, rng, day)
    direct = round(min(0.3, max(0.1, rng.gauss(0.15, 0.05))), 1)
    return tests + [test('Bilirubin, Direct', 'mg/dL', 'max', None, 0.3, 1, direct)]


def metabolic_panel(body, rng, day):
    f, age = body.female, P.age_on(body.patient.dob, day)
    diabetes = body.status(DIABETES, day)
    hypertension = body.status(HYPERTENSION, day)
    liver = liver_tests(body, rng, day)
    na = round(body.draw(rng, 'na', 137, 143, 0.05))
    k = round(body.draw(rng, 'k', 3.7, 4.7, 0.08) - (0.25 if hypertension == 'treated' else 0), 1)
    cl = round(body.draw(rng, 'cl', 102, 109, 0.05))
    co2 = round(body.draw(rng, 'co2', 22, 29, 0.06))
    bun = round(body.draw(rng, 'bun', 10, 21, 0.08))
    creatinine = round(body.draw(rng, 'scr', 0.58, 0.95, 0.05) if f else body.draw(rng, 'scr', 0.78, 1.20, 0.05), 2)
    by_status = {'untreated': rng.uniform(150, 230), 'treated': rng.uniform(112, 150)}
    glucose = by_status.get(diabetes) or body.draw(rng, 'glu', 78, 99, 0.08)
    chemistry = [
        test('Sodium', 'mmol/L', 'range', 136, 145, 0, na),
        test('Potassium', 'mmol/L', 'range', 3.4, 5.1, 1, k),
        test('Chloride', 'mmol/L', 'range', 101, 112, 0, cl),
        test('CO2', 'mmol/L', 'range', 20, 31, 0, co2),
        test('Anion Gap', 'mmol/L', 'range', 5, 15, 0, na - cl - co2),
        test('BUN', 'mg/dL', 'range', 9, 23, 0, bun),
        test('Creatinine', 'mg/dL', 'value', *((0.50, 1.00) if f else (0.70, 1.30)), 2, creatinine, label='value'),
        test('eGFR', 'mL/min/1.73 m2', 'above', 60, None, 0, round(egfr(creatinine, age, f)),
             note='GFR < 60 suggests chronic kidney disease\nGFR < 15 suggests kidney failure\nCalculated using '
                  'CKD-EPI (2021) equation, which has not been validated on patients <18 years of age. Race is no '
                  'longer included as a factor.'),
        test('BUN/Creatinine Ratio', 'mg/mg', 'range', 9, 27, 0, round(bun / creatinine)),
        test('Glucose', 'mg/dL', 'range', 74, 106, 0, round(glucose),
             note='Random serum glucose over 200 mg/dL diagnostic of diabetes. Fasting glucose over 125 mg/dL '
                  'diagnostic of diabetes.'),
        test('Calcium', 'mg/dL', 'range', 8.7, 10.4, 1, round(body.draw(rng, 'ca', 8.9, 10.1, 0.06), 1)),
    ]
    return chemistry + liver


NCEP = 'National Cholesterol Education Guidelines\n(NCEP, May 2001):\n\n'


def lipid_panel(body, rng, day):
    status = body.status(HYPERLIPIDEMIA, day)
    if status == 'untreated':
        tc, hdl, tg = rng.uniform(232, 292), rng.uniform(34, 46), rng.uniform(175, 330)
    elif status == 'treated':
        tc, hdl, tg = rng.uniform(150, 198), rng.uniform(38, 52), rng.uniform(110, 185)
    else:
        tc = body.draw(rng, 'tc', 145, 205, 0.06)
        hdl = body.draw(rng, 'hdl', 48, 72, 0.06) if body.female else body.draw(rng, 'hdl', 39, 60, 0.06)
        tg = body.draw(rng, 'tg', 60, 160, 0.08) + (40 if body.status(DIABETES, day) else 0)
    tc, hdl, tg = round(tc), round(hdl), round(tg)
    return [
        test('Cholesterol, Total', 'mg/dL', 'below', None, 200, 0, tc,
             note=NCEP + '<200 mg/dL Desirable\n200-239 mg/dL Borderline Risk\n>=240 mg/dL High Risk'),
        test('Triglycerides', 'mg/dL', 'below', None, 150, 0, tg,
             note=NCEP + '<150 mg/dL Normal Triglycerides\n150-199 mg/dL Borderline High Triglycerides\n'
                         '200-499 mg/dL High Triglycerides\n> or =500 mg/dL Very High Triglycerides'),
        test('HDL Cholesterol', 'mg/dL', 'above', 40, None, 0, hdl),
        test('LDL Cholesterol, Calc', 'mg/dL', 'value', None, None, 0, round(tc - hdl - tg / 5), label='value',
             normal='See Comment',
             note=NCEP + '<100 mg/dL Optimal\n100-129 mg/dL Near Optimal\n130-159 mg/dL Borderline High\n'
                         '160-189 mg/dL High\n> or =190 mg/dL Very High\n\nCalculated using Friedewald (1972) equation.'),
        test('Non-HDL Cholesterol', 'mg/dL', 'value', None, None, 0, tc - hdl, label='value', normal='See Comment',
             note=NCEP + '<130 mg/dL Desirable\n130-159 mg/dL Above Desirable\n160-189 mg/dL Borderline High\n'
                         '190-219 mg/dL High\n> or =220 mg/dL Very High'),
    ]


def a1c(body, rng, day):
    by_status = {'untreated': rng.uniform(6.8, 9.2), 'treated': rng.uniform(6.2, 7.4)}
    value = round(by_status.get(body.status(DIABETES, day)) or body.draw(rng, 'a1c', 4.8, 5.6, 0.06), 1)
    return [
        test('Hemoglobin A1C (HbA1c)', '%', 'range', 4.0, 5.6, 1, value,
             note='Hemoglobin A1c values of 5.7-6.4 percent indicate an increased risk for developing diabetes '
                  'mellitus.\nHemoglobin A1c values greater than or equal to 6.5 percent are diagnostic of diabetes '
                  'mellitus.\nDiagnosis should be confirmed by repeating the HbA1c test.'),
        test('Estimated Average Glucose', 'mg/dL', 'value', None, None, 0, round(28.7 * value - 46.7), label='value',
             normal='', plain_unit=True),
    ]


def tsh(body, rng, day):
    by_status = {'untreated': rng.uniform(6.2, 14.5), 'treated': rng.uniform(0.9, 3.6)}
    value = by_status.get(body.status(HYPOTHYROIDISM, day)) or body.draw(rng, 'tsh', 0.9, 3.4, 0.08)
    tests = [test('TSH', 'uIU/mL', 'range', 0.550, 4.780, 2, round(value, 2))]
    if not 0.55 <= value <= 4.78:  # reflex to free T4
        free_t4 = rng.uniform(0.55, 0.86) if value > 4.78 else rng.uniform(1.8, 2.4)
        tests.append(test('Free T4', 'ng/dL', 'range', 0.89, 1.76, 2, round(free_t4, 2)))
    return tests


def screening(name, note):
    def panel(body, rng, day):
        return [test(name, '', 'value', value='Non-Reactive', label='value', note=note, normal='Non-Reactive')]
    return panel


PANELS = {
    'CBC': ('CBC WITHOUT DIFFERENTIAL', cbc),
    'CMP': ('COMPREHENSIVE METABOLIC PANEL', metabolic_panel),
    'LIPID': ('LIPID PANEL', lipid_panel),
    'A1C': ('HEMOGLOBIN A1C', a1c),
    'TSH': ('TSH WITH REFLEX TO FREE T4', tsh),
    'LFP': ('LIVER FUNCTION PANEL', liver_panel),
    'HIV': ('HIV SCREENING WITH REFLEX TO CONFIRMATION',
            screening('HIV 1 and 2 Ab with HIV 1 p24 Ag', 'HIV1 p24 Ag and HIV1/HIV2 Ab not detected.')),
    'HCV': ('HEPATITIS C ANTIBODY QUAL (SCREENING VS DIAGNOSTIC)',
            screening('Hepatitis C Antibody, Qualitative', 'A negative test result does not exclude the possibility '
                      'of exposure to, or infection with Hepatitis C Virus.')),
}
CHRONIC_ORDERS = {DIABETES: ['A1C', 'CMP'], HYPERLIPIDEMIA: ['LIPID', 'LFP'], HYPERTENSION: ['CMP'],
                  HYPOTHYROIDISM: ['TSH']}


def orders(profile, patient, visit, first_physical, rng):
    if visit['type'] != 'Office Visit':
        return []
    if visit['kind'] == 'chronic':
        return list(CHRONIC_ORDERS.get(visit['condition'], []))
    if visit['kind'] != 'physical':
        return []
    age = P.age_on(patient.dob, visit['date'])
    chronic = {c['condition'] for c in profile['conditions'] if c['type'] == 'chronic'}
    bmi = 703 * visit['vitals']['weight_lb'] / profile['height_in'] ** 2
    panels = ['CBC', 'CMP', 'LIPID']
    if age >= 35 or bmi >= 25 or DIABETES in chronic:
        panels.append('A1C')
    if HYPOTHYROIDISM in chronic or rng.random() < 0.3:
        panels.append('TSH')
    if first_physical:
        if 15 <= age <= 65:
            panels.append('HIV')
        if 18 <= age <= 79:
            panels.append('HCV')
    return panels


def clinician_message(panel, tests, rng):
    abnormal = [t for t in tests if flag(t)]
    if abnormal:
        if panel == 'A1C':
            text = (f'Your A1C is {shown(abnormal[0])}. That is above goal, so we will talk about adjusting your '
                    'diabetes plan. Please schedule a follow-up visit.')
        elif panel == 'LIPID':
            text = ("Your cholesterol is higher than we would like. Let's discuss diet, exercise and whether a "
                    'medication makes sense at your follow-up.')
        elif panel == 'TSH':
            text = 'Your thyroid test is outside the normal range. We will recheck it in 6-8 weeks after any dose change.'
        elif panel in ('CMP', 'LFP') and any(t['name'].startswith(('ALT', 'AST', 'Alkaline')) for t in abnormal):
            text = ('Your liver enzymes are mildly elevated. This is often temporary. Please avoid alcohol and we will '
                    'recheck in about 3 months.')
        else:
            text = (f'{abnormal[0]["name"]} is slightly outside the normal range. This is not concerning by itself '
                    'and we can recheck it at your next visit.')
        return text if rng.random() < 0.7 else None
    if rng.random() < 0.25:
        return rng.choice(['Your results look great! No changes needed.',
                           'Everything is in the normal range. Keep up the good work.',
                           'These results are normal. See you at your next visit.'])
    return None


# --- one document ---

def clock(t):
    return t.strftime('%I:%M %p').lstrip('0')


def range_decimals(t):
    if t['name'] == 'WBC':
        return 2
    if t['name'] == 'TSH':
        return 3
    return t['dp']


def build_lab(pt, profile, visit, panel, tests, doctors, rng, collected, message):
    title = PANELS[panel][0]
    orderer = doctors[visit['provider']]
    pcp = doctors[profile['pcp_provider_id']]
    resulted = collected + timedelta(minutes=rng.randint(240, 780))
    arm = rng.choice(['Left', 'Right'])
    orderer_name = full_name(orderer)

    doc = Doc()
    doc.visit = visit['visit_id']
    page = []  # HTML pieces; callables are filled in after variation

    doc.section = 'header'
    bar = ['Name: ', Span(pt.full, 'PERSON_NAME', 'patient', True, 'Name'),
           ' | DOB: ', Span(fmt_date(pt.dob, 'us_short'), 'DATE_OF_BIRTH', 'patient', True, 'DOB'),
           ' | MRN: ', Span(pt.mrn, 'MEDICAL_RECORD_NUMBER', 'patient', True, 'MRN'),
           ' | PCP: ', Span(full_name(pcp), 'PERSON_NAME', 'clinician', True, 'PCP'), f", {pcp['credential']} |",
           '\nLegal Name: ', Span(pt.full, 'PERSON_NAME', 'patient', True, 'Legal Name')]
    doc.add('line', bar)
    doc.add('title', [title])
    collected_line = ['Collected on ', date_span(collected.date(), 'encounter', 'epic'), f' {clock(collected)}']
    doc.add('line', collected_line)
    page += [lambda: f'<div class="ptbar">{to_html(bar)}</div>', f'<h1>{html.escape(title)}</h1>',
             lambda: f'<div class="collected">{to_html(collected_line)}</div>',
             '<div class="about">About your test results</div>']

    doc.section = 'results'
    if message:
        sent = resulted + timedelta(minutes=rng.randint(600, 2400))
        sender = [Span(orderer_name, 'PERSON_NAME', 'clinician'), f", {orderer['credential']} ",
                  date_span(sent.date(), 'document', 'epic'), f' at {clock(sent)}']
        body = ['Hi ', Span(pt.first, 'PERSON_NAME', 'patient'), f',\n\n{message}']
        doc.add('note', sender + ['\n'] + body)
        page.append(lambda: f'<div class="msg"><div class="who"><div class="avatar"></div>{to_html(sender[:2])}'
                            f'<small>{to_html(sender[2:])}</small></div>{to_html(body)}</div>')
    doc.add('h2', ['Results'])
    page.append('<h2>Results</h2>')
    for t in tests:
        t.setdefault('range_dp', range_decimals(t))
        pieces = card_text(t).split('May 2001')  # the NCEP citation date is annotated so the date check passes
        parts = [pieces[0]]
        for piece in pieces[1:]:
            parts += [Span('May 2001', 'DATE', 'reference'), piece]
        doc.add('p', parts)
    single = len(tests) <= 2 and panel in ('A1C', 'TSH', 'HIV', 'HCV')
    page.append(f'<div class="grid{" single" if single else ""}">' + ''.join(card_html(t) for t in tests) + '</div>')

    doc.section = 'lab'
    performing_lab = [LAB['name'], '\n', Span(f"{LAB['street']}\n{LAB['city_line']}", 'STREET_ADDRESS', 'facility'),
                      '\n', Span(LAB['phone'], 'PHONE_NUMBER', 'facility'), '\n',
                      Span(LAB['clia'], 'CLIA_NUMBER', 'facility', True, 'CLIA #'), ' (CLIA #)']
    lab_block = doc.add('kv', [
        ('Ordering provider', [Span(orderer_name, 'PERSON_NAME', 'clinician', True, 'Ordering provider'),
                               f", {orderer['credential']}"]),
        ('Collection date', [date_span(collected.date(), 'encounter', 'epic', 'Collection date'), f' {clock(collected)}']),
        ('Specimens', f'Blood (Arm, {arm})'),
        ('Result date', [date_span(resulted.date(), 'document', 'epic', 'Result date'), f' {clock(resulted)}']),
        ('Result status', 'Final'),
        ('Resulting lab', performing_lab),
    ])

    def lab_info():
        # read the block when the page is built: variation may have renamed labels or changed values
        *rows, (last_label, last_value) = lab_block.parts
        out = ''.join(f'<div><span class="k">{html.escape(k)}: </span><span class="vv">{to_html(v)}</span></div>'
                      for k, v in rows)
        return out + f'<div class="k">{html.escape(last_label)}:</div><div class="labaddr">{to_html(last_value)}</div>'

    page.append(lambda: f'<div class="labinfo">{lab_info()}</div>')
    doc.section = 'footer'
    doc.add('footer', [PORTAL_NOTE])
    page.append(f'<div class="portal">{html.escape(PORTAL_NOTE)}</div>')

    meta = {'visit_id': visit['visit_id'], 'patient_id': profile['patient_id'], 'person_id': profile['person_id'],
            'mrn': pt.mrn, 'panel': panel, 'collected': collected.isoformat(timespec='minutes'),
            'resulted': resulted.isoformat(timespec='minutes'), 'visit_date': str(visit['date']),
            'visit_type': visit['type'], 'site_id': visit['site_id'], 'provider': visit['provider'],
            'abnormal': [t['name'] for t in tests if flag(t)], 'message': bool(message)}

    def render_page():
        template = string.Template((TEMPLATES / 'lab_result.html').read_text(encoding='utf-8'))
        body = '\n'.join(piece() if callable(piece) else piece for piece in page)
        return template.safe_substitute(title=html.escape(f'{title} - {pt.full}'), body=body)

    return doc, meta, render_page


def render(plan, profiles, out, variation=None, dataset='labs'):
    rows = {r['person_id']: r for r in profiles}
    doctors = {d['doctor_id']: d for d in plan.doctors}
    used_phones = {fmt_phone(r['full_phone_number']) for r in profiles} | {s['phone'] for s in plan.sites}
    assert LAB['phone'] not in used_phones and LAB['phone'] != P.HQ['phone'], 'lab phone number is already in use'
    docs = DocumentSet(out, dataset, variation)

    for p in plan.patients:
        pt = Patient(rows[p['person_id']], p)
        body = Physiology(p, pt)
        first_physical = True
        for v in p['visits']:
            rng = random.Random(f"{LAB_SEED}:{v['visit_id']}")
            panels = orders(p, pt, v, first_physical and v['kind'] == 'physical', rng)
            if v['kind'] == 'physical' and v['type'] == 'Office Visit':
                first_physical = False
            if not panels:
                continue
            drawn = datetime.combine(v['date'], time(0)) + timedelta(minutes=rng.randint(7 * 60 + 30, 11 * 60 + 45))
            for panel in panels:
                tests = PANELS[panel][1](body, rng, v['date'])
                message = clinician_message(panel, tests, rng)
                doc, meta, page = build_lab(pt, p, v, panel, tests, doctors, rng, drawn, message)
                results = [{'name': t['name'], 'value': t['value'], 'unit': t['unit'], 'reference': range_text(t),
                            'flag': flag(t)} for t in tests]
                docs.write(f"LAB-{v['visit_id']}-{panel}", doc, meta, page, p['patient_id'], pt.known_values(),
                           extra={'results': results})

    docs.documents.sort(key=lambda d: d['doc_id'])
    write_linkage(out, docs.documents, [
        ('doc_id', lambda d: d['doc_id']), ('visit_id', lambda d: d['visit_id']),
        ('encounter_doc_id', lambda d: f"ENC-{d['visit_id']}"), ('patient_id', lambda d: d['patient_id']),
        ('person_id', lambda d: d['person_id']), ('panel', lambda d: d['panel']),
        ('collected', lambda d: d['collected']), ('site', lambda d: d['site_id']),
        ('provider', lambda d: d['provider'])])
    write_reference(out, plan)
    docs.finish(seed=LAB_SEED, lab=LAB)
    return docs


def main():
    from pii.generate.plan import load_plan
    from pii.generate.profiles import read_profiles
    from pii.generate.variation import Variation

    parser = argparse.ArgumentParser(description='Render lab results.')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--variation', type=Path)
    args = parser.parse_args()
    profiles = read_profiles()
    docs = render(load_plan(profiles), profiles, args.out, Variation.load(args.variation) if args.variation else None)
    print(f'{len(docs.documents)} lab results -> {args.out}')


if __name__ == '__main__':
    main()
