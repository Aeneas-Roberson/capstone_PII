"""Medical profiles, clinicians, clinic sites and the visit plan.

Every one of the 500 profiles gets a medical profile (MRN, insurance, emergency contact, conditions,
allergies, ...). 150 adults are chosen as patients and given 1 to 5 visits between January 2021 and
December 2025, each seen at a Larkfield Health site (a fictional health system in the south Denver
metro) by one of ten clinicians.

The visit notes in data/visit_notes.txt were written for this plan, so the plan has to come out
exactly the same every time. load_plan() checks it against data/visit_plan.csv, which is the table
the notes were written from.
"""
import csv
import json
import random
import re
from dataclasses import dataclass
from datetime import date, timedelta

from pii.paths import DATA

PROFILE_SEED = 2026110100
SELECTION_SEED = 2026110101
MRN_SEED = 2026110102
VISIT_SEED = 2026110103
DOCTOR_SEED = 2026110104
FIRST_DAY, LAST_DAY = date(2021, 1, 4), date(2025, 12, 19)

CHRONIC = {
    'Essential hypertension': 'lisinopril (ZESTRIL) 10 mg tablet; take 1 tablet by mouth daily',
    'Mixed hyperlipidemia': 'atorvastatin (LIPITOR) 20 mg tablet; take 1 tablet by mouth at bedtime',
    'Type 2 diabetes mellitus without complication':
        'metFORMIN (GLUCOPHAGE) 500 mg tablet; take 1 tablet by mouth 2 times a day with meals',
    'Hypothyroidism': 'levothyroxine (SYNTHROID) 75 mcg tablet; take 1 tablet by mouth every morning on an empty stomach',
    'Gastroesophageal reflux disease': 'omeprazole (PRILOSEC) 20 mg capsule; take 1 capsule by mouth daily before breakfast',
    'Seasonal allergic rhinitis': 'cetirizine (ZYRTEC) 10 mg tablet; take 1 tablet by mouth daily as needed',
    'Migraine without aura': 'SUMAtriptan (IMITREX) 50 mg tablet; take 1 tablet at migraine onset, may repeat once after 2 hours',
}
ACUTE = {
    'Acute maxillary sinusitis':
        'amoxicillin-clavulanate (AUGMENTIN) 875-125 mg tablet; take 1 tablet by mouth 2 times a day for 7 days',
    'Lumbar strain': 'naproxen (NAPROSYN) 500 mg tablet; take 1 tablet by mouth 2 times a day with food as needed',
    'Acute cystitis (urinary tract infection)':
        'nitrofurantoin (MACROBID) 100 mg capsule; take 1 capsule by mouth 2 times a day for 5 days',
    'Right ankle sprain': 'ibuprofen (MOTRIN) 600 mg tablet; take 1 tablet by mouth every 8 hours as needed',
    'Acute bronchitis': 'benzonatate (TESSALON) 100 mg capsule; take 1 capsule by mouth 3 times a day as needed for cough',
    'Allergic contact dermatitis': 'triamcinolone (KENALOG) 0.1% cream; apply thin layer 2 times a day for up to 14 days',
    'Insomnia': 'melatonin 3 mg tablet; take 1 tablet by mouth nightly 1 hour before bedtime',
    'Vitamin D deficiency': 'cholecalciferol (VITAMIN D3) 2,000 unit tablet; take 1 tablet by mouth daily',
}
URGENT_CARE_OK = {'Acute maxillary sinusitis', 'Acute cystitis (urinary tract infection)', 'Right ankle sprain',
                  'Acute bronchitis'}
REFERRALS = {'Essential hypertension': 'D09', 'Mixed hyperlipidemia': 'D09',
             'Type 2 diabetes mellitus without complication': 'D10', 'Hypothyroidism': 'D10'}
ALLERGIES = ['Penicillins (hives, moderate)', 'Sulfa antibiotics (rash, low)', 'Latex (itching, low)',
             'Shellfish (swelling, high)', 'Codeine (nausea and vomiting, low)', 'Bee venom (anaphylaxis, high)',
             'Adhesive tape (skin irritation, low)']
INSURANCE_PLANS = {'Clearbrook Health Plan PPO': 'clb', 'Bramblewood Mutual Health HMO': 'bmh',
                   'Northline Health Cooperative': 'nl', 'Tallgrass Benefit Plan EPO': 'tbp'}
ID_LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ'  # no I or O
CLINICS = {'family': 'Larkfield Family Medicine', 'urgent': 'Larkfield Urgent Care'}

# Telephone calls: topic and how many days after the office visit they are about.
CALL_GAPS = {'medication refill request': (3, 21), 'question about lab results': (3, 21),
             'possible medication side effect': (5, 30), 'symptoms not improving': (5, 30),
             'question about the follow-up plan': (3, 14), 'request for a work or school note': (3, 14)}
CALL_TOPICS = list(CALL_GAPS)

HQ = {'name': 'Larkfield Health', 'street': '9700 Larkfield Medical Parkway', 'city_line': 'Lone Tree, CO 80124',
      'phone': '303-694-2700'}

# The clinicians: id, role, credential, clinic type.
CLINICIANS = [('D01', 'Primary care', 'MD', 'family'), ('D02', 'Primary care', 'MD', 'family'),
              ('D03', 'Primary care', 'MD', 'family'), ('D04', 'Primary care', 'MD', 'family'),
              ('D05', 'Primary care', 'DO', 'family'), ('D06', 'Primary care', 'NP', 'family'),
              ('D07', 'Urgent care', 'MD', 'urgent'), ('D08', 'Urgent care', 'PA-C', 'urgent'),
              ('D09', 'Cardiology', 'MD', 'family'), ('D10', 'Endocrinology', 'MD', 'family')]
PRIMARY_CARE = ['D01', 'D02', 'D03', 'D04', 'D05', 'D06']

# Sites: id, type, name, city, ZIP, clinicians who work there.
SITES = [
    ('LT-FM', 'family', 'Larkfield Family Medicine - Lone Tree', 'Lone Tree', '80124', ['D01', 'D05']),
    ('PK-FM', 'family', 'Larkfield Family Medicine - Parker', 'Parker', '80138', ['D02', 'D06']),
    ('GV-FM', 'family', 'Larkfield Family Medicine - Greenwood Village', 'Greenwood Village', '80112', ['D03', 'D04']),
    ('LT-UC', 'urgent', 'Larkfield Urgent Care - Lone Tree', 'Lone Tree', '80124', ['D07', 'D08']),
    ('LT-SP', 'family', 'Larkfield Specialty Clinics - Lone Tree', 'Lone Tree', '80124', ['D09', 'D10']),
]
# Invented street names for the sites, checked against the profiles' streets.
STREET_STARTS = ['Alder', 'Amberly', 'Ashby', 'Bramble', 'Briar', 'Cobble', 'Copper', 'Corwin', 'Dunmore', 'Elmira',
                 'Fallow', 'Fenwick', 'Galloway', 'Glenhurst', 'Harlow', 'Hazel', 'Heron', 'Kestrel', 'Lark',
                 'Linden', 'Marlow', 'Mossy', 'Nettle', 'Orrin', 'Pell', 'Quill', 'Rowan', 'Saxon', 'Sorrel',
                 'Tamsin', 'Thorn', 'Tolland', 'Vesper', 'Wexley', 'Whitby', 'Wren', 'Yarrow']
STREET_ENDS = ['brook', 'crest', 'dale', 'field', 'gate', 'haven', 'hollow', 'mere', 'moor', 'ridge', 'stead', 'vale',
               'wick', 'worth']

# Personal details every patient's notes must mention at least once.
SCORED_PLACEHOLDERS = ['[[DOB]]', '[[MRN]]', '[[PATIENT_PHONE]]', '[[PATIENT_EMAIL]]', '[[PATIENT_ADDRESS]]',
                       '[[CONTACT_NAME]]']


def add_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:
        return d.replace(year=d.year + n, day=28)


def age_on(dob, day):
    return day.year - dob.year - ((day.month, day.day) < (dob.month, dob.day))


def random_date(rng, first, last):
    return first + timedelta(days=rng.randrange((last - first).days + 1))


def digits(phone):
    return re.sub(r'\D', '', phone)[-10:]


def surname_case(name):
    name = name.capitalize()
    return 'Mc' + name[2:].capitalize() if name.startswith('Mc') and len(name) > 2 else name


def name_pools():
    boys = sorted(set(json.loads((DATA / 'first_names_male.json').read_text())))
    girls = sorted(set(json.loads((DATA / 'first_names_female.json').read_text())))
    lasts = []
    for line in (DATA / 'last_names.txt').read_text().splitlines()[:2500]:
        words = line.split()
        if words and words[0].isalpha():
            lasts.append(surname_case(words[0]))
    return boys, girls, lasts


# --- people ---

def make_clinicians(boys, girls, lasts, taken_names):
    rng = random.Random(DOCTOR_SEED)
    taken = set(taken_names)
    clinicians = []
    for doctor_id, role, credential, clinic in CLINICIANS:
        while True:
            female = rng.random() < 0.5
            first, last = rng.choice(girls if female else boys), rng.choice(lasts[:1500])
            if (first, last) not in taken:
                taken.add((first, last))
                break
        clinicians.append({'doctor_id': doctor_id, 'first_name': first, 'last_name': last,
                           'sex': 'female' if female else 'male', 'credential': credential, 'role': role,
                           'clinic': CLINICS[clinic]})
    return clinicians


def member_id(rng, plan, spouse_is_subscriber):
    def d(n):
        return ''.join(rng.choice('0123456789') for _ in range(n))

    if plan == 'clb':
        return 'CLB' + d(9), 'CB-' + d(5)
    if plan == 'bmh':
        return f"BMH{d(8)}-{'02' if spouse_is_subscriber else '01'}", d(6)
    if plan == 'nl':
        return 'NL' + d(8) + rng.choice(ID_LETTERS), 'NHC' + d(4)
    return ''.join(rng.choice(ID_LETTERS) for _ in range(3)) + d(9), 'G' + d(7)


def medical_profile(row, mrn, patient_id, pools, member_ids):
    boys, girls, lasts = pools
    rng = random.Random(f"{PROFILE_SEED}:{row['person_id']}")
    dob = date.fromisoformat(row['date_of_birth'])
    sex = row['gender']
    age = age_on(dob, date(2025, 7, 1))

    # emergency contact
    kinds = ['sibling', 'friend']
    if age >= 24:
        kinds += ['spouse', 'spouse']
    if age < 50:
        kinds += ['parent']
    if age >= 45:
        kinds += ['child', 'child']
    kind = rng.choice(kinds)
    contact_female = rng.random() < (0.5 if kind != 'spouse' else (0.1 if sex == 'female' else 0.9))
    female_word, male_word = {'spouse': ('wife', 'husband'), 'parent': ('mother', 'father'),
                              'child': ('daughter', 'son'), 'sibling': ('sister', 'brother'),
                              'friend': ('friend', 'friend')}[kind]
    contact_first = rng.choice(girls if contact_female else boys)
    while contact_first == row['first_name']:
        contact_first = rng.choice(girls if contact_female else boys)
    same_last_name = {'spouse': .7, 'parent': .85, 'child': .8, 'sibling': .85, 'friend': 0}[kind]
    contact_last = row['last_name'] if rng.random() < same_last_name else rng.choice(lasts)
    area = digits(row['full_phone_number'])[:3]
    while True:
        contact_phone = f'{area}{rng.randint(200, 999)}{rng.randint(0, 9999):04d}'
        if contact_phone[-7:] != row['full_phone_number'][-7:]:
            break

    # insurance
    plan = rng.choice(sorted(INSURANCE_PLANS))
    spouse_is_subscriber = kind == 'spouse' and rng.random() < 0.35
    while True:
        member, group = member_id(rng, INSURANCE_PLANS[plan], spouse_is_subscriber)
        if member not in member_ids:
            member_ids.add(member)
            break

    height = rng.randint(60, 67) if sex == 'female' else rng.randint(65, 74)
    weight = rng.randint(115, 230) if sex == 'female' else rng.randint(140, 260)
    smoking = rng.choices(['Never', 'Former', 'Current'], [70, 18, 12])[0]
    alcohol = rng.choices(['Never', 'Socially', '1-2 drinks per week', 'Not currently'], [25, 40, 30, 5])[0]
    allergies = [] if rng.random() < 0.5 else rng.sample(ALLERGIES, rng.randint(1, 2))

    conditions = []
    earliest = max(add_years(dob, 18), date(2010, 1, 1))
    if earliest <= date(2025, 6, 30):
        for name in rng.sample(sorted(CHRONIC), rng.randint(0, 3)):
            conditions.append({'condition': name, 'type': 'chronic',
                               'diagnosis_date': str(random_date(rng, earliest, date(2025, 6, 30))),
                               'medication': CHRONIC[name]})
    for name in rng.sample(sorted(ACUTE), rng.randint(1, 3)):
        conditions.append({'condition': name, 'type': 'acute', 'medication': ACUTE[name]})

    return {
        'patient_id': patient_id, 'person_id': row['person_id'], 'date_of_birth': str(dob), 'sex': sex, 'mrn': mrn,
        'pcp_doctor_id': rng.choice(PRIMARY_CARE),
        'preferred_language': 'Spanish' if rng.random() < .07 else 'English',
        'marital_status': 'Married' if kind == 'spouse' else rng.choice(['Single', 'Single', 'Divorced']),
        'emergency_contact_relationship': female_word if contact_female else male_word,
        'emergency_contact_sex': 'female' if contact_female else 'male',
        'emergency_contact_first_name': contact_first, 'emergency_contact_last_name': contact_last,
        'emergency_contact_phone': contact_phone,
        'insurance_plan': plan, 'insurance_member_id': member, 'insurance_group_number': group,
        'insurance_subscriber': 'spouse' if spouse_is_subscriber else 'self',
        'height_in': height, 'baseline_weight_lb': weight, 'smoking_status': smoking, 'alcohol_use': alcohol,
        'allergies': allergies, 'conditions': conditions,
    }


# --- visits ---

def plan_visits(patient, rng):
    dob = date.fromisoformat(patient['date_of_birth'])
    start = max(FIRST_DAY, add_years(dob, 18))
    days = (LAST_DAY - start).days
    n = rng.randint(1, 5)
    while n > 1 and days < (n - 1) * 15:
        n -= 1
    offsets = sorted(rng.sample(range(days - (n - 1) * 14 + 1), n))
    dates = [start + timedelta(days=offset + i * 14) for i, offset in enumerate(offsets)]  # at least 2 weeks apart

    chronic = [c for c in patient['conditions'] if c['type'] == 'chronic']
    acute_left = [c for c in patient['conditions'] if c['type'] == 'acute']
    physical_years = set()
    visits = []
    for i, day in enumerate(dates):
        visit_type = 'Office Visit' if i == 0 or rng.random() < 2 / 3 else 'Telephone'
        options = [('acute', c) for c in acute_left]
        options += [('chronic', c) for c in chronic if date.fromisoformat(c['diagnosis_date']) <= day]
        if day.year not in physical_years:
            options.append(('physical', None))
        if visit_type == 'Office Visit' and not options:
            visit_type = 'Telephone'

        if visit_type == 'Telephone':
            # This draw used to pick the earlier visit a call was about. Calls are now about the most
            # recent office visit, but the draw stays so the rest of the plan does not change.
            rng.choice(visits)
            office = [v for v in visits if v['type'] == 'Office Visit'][-1]
            visit = {'kind': 'telephone', 'reason': office['reason'], 'condition': office['condition'],
                     'related': office['visit_seq'], 'topic': rng.choice(CALL_TOPICS), 'clinic': 'family',
                     'doctor': patient['pcp_doctor_id'], 'referral': ''}
        else:
            kind, c = rng.choice(options)
            if kind == 'acute':
                acute_left.remove(c)
                reason = c['condition']
            elif kind == 'chronic':
                reason = f"Follow-up of {c['condition']}"
            else:
                physical_years.add(day.year)
                reason = 'Annual physical exam'
            condition = c['condition'] if c else ''
            urgent = kind == 'acute' and condition in URGENT_CARE_OK and rng.random() < 0.5
            visit = {'kind': kind, 'reason': reason, 'condition': condition, 'related': '', 'topic': '',
                     'clinic': 'urgent' if urgent else 'family',
                     'doctor': rng.choice(['D07', 'D08']) if urgent else patient['pcp_doctor_id']}
            refer = kind == 'chronic' and rng.random() < 0.3
            visit['referral'] = REFERRALS.get(condition, '') if refer else ''
        visit.update(visit_seq=i + 1, date=day, type=visit_type)
        visits.append(visit)
    return visits


def date_calls(visits):
    """Date each call a few days to a few weeks after the office visit it is about.

    A call never lands on or before the previous visit, and is at least a day before the next office visit.
    """
    for i, visit in enumerate(visits):
        if visit['type'] != 'Telephone':
            continue
        office = visits[visit['related'] - 1]
        low, high = CALL_GAPS[visit['topic']]
        rng = random.Random(f"{VISIT_SEED}:call_gap:{visit['visit_id']}")
        wanted = office['date'] + timedelta(days=rng.randint(low, high))
        earliest = visits[i - 1]['date'] + timedelta(days=1)
        next_office = next((v['date'] for v in visits[i + 1:] if v['type'] == 'Office Visit'),
                           LAST_DAY + timedelta(days=1))
        latest = min(next_office - timedelta(days=1), LAST_DAY)
        assert earliest <= latest, visit['visit_id']
        visit['date'] = min(max(wanted, earliest), latest)


def assign_placeholders(visits, rng):
    office = [v for v in visits if v['type'] == 'Office Visit']
    for v in visits:
        v['required'] = ['[[PATIENT_NAME]]', '[[DOCTOR_NAME]]']
    for slot in SCORED_PLACEHOLDERS:
        rng.choice(office)['required'].append(slot)
    for v in office:
        for slot in SCORED_PLACEHOLDERS:
            if slot not in v['required'] and rng.random() < 0.25:
                v['required'].append(slot)
        if '[[CONTACT_NAME]]' in v['required'] and rng.random() < 0.5:
            v['required'].append('[[CONTACT_PHONE]]')
        if v['referral']:
            v['required'].append('[[REFERRAL_DOCTOR_NAME]]')
        if rng.random() < 0.5:
            v['required'].append('[[CLINIC_PHONE]]')
    for v in visits:
        if v['type'] == 'Telephone':
            if rng.random() < 0.6:
                v['required'].append('[[DOB]]')
            if rng.random() < 0.6:
                v['required'].append('[[PATIENT_PHONE]]')
            if rng.random() < 0.4:
                v['required'].append('[[CLINIC_PHONE]]')


def take_vitals(patient, visit, rng):
    if visit['type'] != 'Office Visit':
        return {}
    hypertensive = any(c['condition'] == 'Essential hypertension' for c in patient['conditions'])
    systolic = rng.randint(128, 158) if hypertensive else rng.randint(106, 136)
    diastolic = rng.randint(72, 96) if hypertensive else rng.randint(64, 86)
    feverish = visit['kind'] == 'acute' and visit['condition'] in URGENT_CARE_OK
    return {'bp': f'{systolic}/{diastolic}', 'pulse': rng.randint(58, 98),
            'temp_f': round(rng.uniform(97.8, 100.8) if feverish else rng.uniform(97.3, 99.0), 1),
            'resp_rate': rng.choice([14, 16, 16, 18]), 'spo2': rng.randint(95, 100),
            'weight_lb': patient['baseline_weight_lb'] + rng.randint(-5, 5)}


# --- sites ---

def build_sites(patients, clinicians, used_phones, profile_streets):
    rng = random.Random(f'{DOCTOR_SEED}:sites:v3')
    used_streets = set()
    sites = []
    site_of = {}
    for site_id, kind, name, city, zip_code, slots in SITES:
        while True:
            street_name = rng.choice(STREET_STARTS) + rng.choice(STREET_ENDS)
            if street_name.lower() not in profile_streets and street_name not in used_streets:
                used_streets.add(street_name)
                break
        street = f"{rng.randint(8000, 10999)} {street_name} {rng.choice(['Parkway', 'Boulevard', 'Drive', 'Avenue'])}"
        while True:
            phone = f"{rng.choice(['303', '720'])}{rng.randint(200, 999)}{rng.randint(0, 9999):04d}"
            if phone not in used_phones:
                used_phones.add(phone)
                break
        site = {'site_id': site_id, 'city_id': site_id[:2], 'kind': kind, 'name': name, 'street': street,
                'city': city, 'state': 'CO', 'zip_code': zip_code, 'city_line': f'{city}, CO {zip_code}',
                'phone': f'{phone[:3]}-{phone[3:6]}-{phone[6:]}'}
        sites.append(site)
        for slot in slots:
            site_of[slot] = site

    # Each clinician gets a site-specific id (LT-D01, ...); D01..D10 stay as the role slot.
    doctors = []
    for d in clinicians:
        site = site_of[d['doctor_id']]
        doctors.append({**d, 'doctor_id': f"{site['city_id']}-{d['doctor_id']}", 'slot': d['doctor_id'],
                        'clinic': site['name'], 'site_id': site['site_id']})
    provider = {d['slot']: d['doctor_id'] for d in doctors}
    for p in patients:
        pcp = p['pcp_doctor_id']
        p['family_site_id'] = site_of[pcp]['site_id']
        p['pcp_provider_id'] = provider[pcp]
        p['city_id'] = site_of[pcp]['city_id']
        for v in p['visits']:
            v['site_id'] = site_of[v['doctor']]['site_id']
            v['provider'] = provider[v['doctor']]
            v['referral_provider'] = provider[v['referral']] if v['referral'] else ''
    return sites, doctors


# --- the plan ---

@dataclass
class Plan:
    profiles: list     # medical profiles for all 500 people
    patients: list     # the 150 chosen, each with its visits
    doctors: list      # clinicians with their site ids
    sites: list
    rows: list         # one row per visit, as in data/visit_plan.csv


def plan_row(patient, visit, visits, clinicians):
    day = visit['date']
    chronic = [c for c in patient['conditions'] if c['type'] == 'chronic' and date.fromisoformat(c['diagnosis_date']) <= day]
    doctor = clinicians[visit['doctor']]
    vitals = visit['vitals']
    prior = '; '.join(f"{w['visit_id']} {w['date']} {w['type']}: {w['reason']}" for w in visits if w['date'] < day)
    related = next((w['visit_id'] for w in visits if w['visit_seq'] == visit['related']), '')
    if visit['type'] == 'Office Visit':
        reason = visit['reason']
    else:
        reason = f"Telephone: {visit['topic']} (about {related}: {visit['reason']})"
    category = {'acute': 'new acute problem', 'chronic': 'chronic condition follow-up',
                'physical': 'annual physical', 'telephone': 'telephone follow-up'}[visit['kind']]
    return {
        'visit_id': visit['visit_id'], 'patient_id': patient['patient_id'],
        'visit_number': f"{visit['visit_seq']} of {len(visits)}", 'visit_date': str(day),
        'visit_type': visit['type'], 'clinic': CLINICS[visit['clinic']],
        'clinician_role': f"{doctor['role']}, {doctor['credential']}", 'clinician_sex': doctor['sex'],
        'reason_for_visit': reason, 'visit_category': category,
        'acute_medication_prescribed': ACUTE[visit['condition']] if visit['kind'] == 'acute' else '',
        'patient_age': str(age_on(date.fromisoformat(patient['date_of_birth']), day)), 'patient_sex': patient['sex'],
        'active_chronic_conditions': '; '.join(f"{c['condition']} (diagnosed {c['diagnosis_date']})" for c in chronic) or 'None',
        'current_chronic_medications': '; '.join(c['medication'] for c in chronic) or 'None',
        'allergies': '; '.join(patient['allergies']) or 'No known allergies',
        'smoking_status': patient['smoking_status'], 'alcohol_use': patient['alcohol_use'],
        'emergency_contact_relationship': patient['emergency_contact_relationship'],
        'referral_specialty': clinicians[visit['referral']]['role'] if visit['referral'] else '',
        'bp': vitals.get('bp', ''), 'pulse': str(vitals.get('pulse', '')), 'temp_f': str(vitals.get('temp_f', '')),
        'resp_rate': str(vitals.get('resp_rate', '')), 'spo2_pct': str(vitals.get('spo2', '')),
        'weight_lb': str(vitals.get('weight_lb', '')), 'height_in': str(patient['height_in']) if vitals else '',
        'prior_visits_for_this_patient': prior or 'None',
        'required_placeholders': ' '.join(visit['required']),
    }


def build_plan(rows):
    rows = sorted(rows, key=lambda r: r['person_id'])
    pools = name_pools()
    clinicians = make_clinicians(*pools, {(r['first_name'], r['last_name']) for r in rows})
    mrns = [str(m) for m in random.Random(MRN_SEED).sample(range(10_000_000, 100_000_000), len(rows))]
    member_ids = set()
    profiles = [medical_profile(r, mrns[i], f'PT{i + 1:04d}', pools, member_ids) for i, r in enumerate(rows)]
    adults = [p for p in profiles if add_years(date.fromisoformat(p['date_of_birth']), 18) <= LAST_DAY]
    patients = sorted(random.Random(SELECTION_SEED).sample(adults, 150), key=lambda p: p['patient_id'])

    rng = random.Random(VISIT_SEED)
    by_id = {d['doctor_id']: d for d in clinicians}
    plan_rows = []
    count = 0
    for p in patients:
        p['visits'] = visits = plan_visits(p, rng)
        assign_placeholders(visits, rng)
        for v in visits:
            count += 1
            v['visit_id'] = f'V{count:04d}'
        date_calls(visits)
        for v in visits:
            v['vitals'] = take_vitals(p, v, rng)
            plan_rows.append(plan_row(p, v, visits, by_id))

    used_phones = {digits(r['full_phone_number']) for r in rows}
    used_phones |= {p['emergency_contact_phone'] for p in profiles}
    used_phones.add(digits(HQ['phone']))
    streets = {r['street_name'].lower() for r in rows}
    sites, doctors = build_sites(patients, clinicians, used_phones, streets)
    return Plan(profiles, patients, doctors, sites, plan_rows)


def load_plan(rows):
    """Build the plan and make sure it is the one the visit notes were written for."""
    plan = build_plan(rows)
    with open(DATA / 'visit_plan.csv', newline='', encoding='utf-8') as f:
        expected = list(csv.DictReader(f))
    if plan.rows != expected:
        raise SystemExit('the visit plan no longer matches data/visit_plan.csv, so it does not match the visit notes')
    return plan
