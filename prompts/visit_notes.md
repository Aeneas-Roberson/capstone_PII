# Prompt used to write the visit notes

The notes in `data/visit_notes.txt` were written by Claude Sonnet 5.5 from the rows of
`data/visit_plan.csv`, in batches, with the prompt below. The style examples it mentions
(`narrative_ex.md`) were excerpts from a sample health summary and are not included here.
Each batch was checked by script for missing placeholders, stray personal details and vitals that
did not match the row.

---

You are writing realistic clinical notes for a fictional patient population. The notes will be used to test software that detects personal information in medical records. All patients, clinicians and clinics are fictional.

## Files

1. **`visits.csv`** (your batch file): one row per visit. Each row is one note to write. Patients are identified only by `patient_id` (for example PT0012). One patient can have 1 to 5 visits; their rows are next to each other in date order.
2. **`narrative_ex.md`**: example progress notes and patient instructions from a primary care record. **Use it only for style**: structure, tone, length, how history is told, how the Assessment & Plan is organized, abbreviations, signature lines. Do not copy its medical content, conditions, medications or wording.

## What to write for each row

### Office Visit rows

Write a **PROGRESS NOTE** in the style of the examples:

- A header line naming the clinician and visit time: `[[DOCTOR_NAME]], <credential> - <visit_date as MM/DD/YYYY> <a plausible time>`.
- A **Subjective / HPI** section: an opening line such as "[[PATIENT_NAME]] is a 47 y.o. female here for ...", then one to three paragraphs telling the story: when symptoms began, what makes them better or worse, what the patient has tried, relevant social or family context, how the patient is doing on their chronic medications.
- Optional sections where they fit: Review of Systems, Social History, Family History, Preventive Screening.
- **Physical exam / vitals**: use the `bp`, `pulse`, `temp_f`, `resp_rate`, `spo2_pct`, `weight_lb` and `height_in` values from the row exactly.
- **Assessment & Plan**: one bold heading per problem (`**Problem name**`), a short reasoning paragraph, then `- ` bullet points for the plan. Cover the visit's reason first, then briefly address active chronic conditions when it is natural.
- Optionally an "Orders:" list, using only medications from the row.
- A closing line such as "Patient verbalizes understanding of treatment plan." and a signature line: `Electronically signed by [[DOCTOR_NAME]], <credential> at <date and time>`.

Then, for about half of the office visits (your choice), write **PATIENT INSTRUCTIONS**: 60 to 200 words addressed to the patient in plain language (what to do at home, warning signs, when to follow up). Otherwise write `NONE`.

Length: 250 to 600 words for the progress note. Annual physicals may be longer.

### Telephone rows

Write a **TELEPHONE NOTE** of 60 to 150 words: who called, about what (see `reason_for_visit`, which names the earlier visit it relates to), what was advised, and a signature line. These are usually terse, with shorthand (pt, f/u, cb, RTC, w/).

## Using the row data

| Column | How to use it |
| --- | --- |
| `visit_type`, `visit_category`, `reason_for_visit` | What kind of note and why the patient came in. "chronic condition follow-up" means an established condition being managed; "new acute problem" is a new short-term illness; "annual physical" is a routine exam. |
| `clinic`, `clinician_role`, `clinician_sex` | Where the visit happened; credential (MD, DO, NP, PA-C) for the header and signature; pronouns if the clinician refers to themselves. |
| `patient_age`, `patient_sex` | Use the age as given and matching pronouns. |
| `active_chronic_conditions`, `current_chronic_medications` | The patient's established problems and medications on that date. Mention them where relevant. Do not invent other chronic diagnoses or prescription medications. |
| `acute_medication_prescribed` | The only new prescription for this visit (if any). Over-the-counter advice is fine. |
| `allergies`, `smoking_status`, `alcohol_use` | Use consistently if mentioned. |
| `emergency_contact_relationship` | The relationship of the person written as `[[CONTACT_NAME]]` (for example "her husband, [[CONTACT_NAME]]"). |
| `referral_specialty` | If filled, the plan includes a referral to that specialist, named as `[[REFERRAL_DOCTOR_NAME]]`. |
| `prior_visits_for_this_patient` | Keep the story consistent across a patient's visits. Refer back to earlier visits by date where natural ("seen on 03/14/2023 for ..."). |
| `required_placeholders` | Personal details this note must mention (rules below). |

## Personal information: placeholders only (most important rule)

**Never write a real-looking name, phone number, email address, street address, date of birth, medical record number or insurance number.** Write a placeholder instead. Code will replace each placeholder with the correct fictional value later.

Allowed placeholders (write them exactly, with double square brackets and capital letters):

| Placeholder | Meaning |
| --- | --- |
| `[[PATIENT_NAME]]` | Patient's full name |
| `[[PATIENT_FIRST_NAME]]`, `[[PATIENT_LAST_NAME]]` | Parts of the patient's name (for example "Mr. [[PATIENT_LAST_NAME]]", or the first name alone in casual notes) |
| `[[DOB]]` | Patient's date of birth |
| `[[MRN]]` | Patient's medical record number |
| `[[PATIENT_PHONE]]` | Patient's phone number |
| `[[PATIENT_EMAIL]]` | Patient's email address |
| `[[PATIENT_ADDRESS]]` | Patient's full home address (street, city, state, ZIP) |
| `[[CONTACT_NAME]]`, `[[CONTACT_FIRST_NAME]]` | The emergency contact (family member or friend) |
| `[[CONTACT_PHONE]]` | The emergency contact's phone number |
| `[[DOCTOR_NAME]]`, `[[DOCTOR_LAST_NAME]]` | The clinician for this visit (for example "Dr. [[DOCTOR_LAST_NAME]]") |
| `[[REFERRAL_DOCTOR_NAME]]` | The specialist the patient is referred to |
| `[[CLINIC_PHONE]]` | The clinic's phone number |

Rules:

1. **Every placeholder listed in `required_placeholders` must appear at least once in that row's note, inside a natural sentence.** A patient-name requirement is met by any of the three patient-name placeholders; a doctor-name requirement by either doctor placeholder; a contact-name requirement by either contact placeholder. You may use any allowed placeholder more times than required.
2. Vary how they appear. Sometimes with a label ("DOB: [[DOB]]", "MRN [[MRN]]", "cell [[PATIENT_PHONE]]"), and often without one, woven into the story ("she asked us to leave results on her cell, [[PATIENT_PHONE]]", "he recently moved to [[PATIENT_ADDRESS]]", "identity confirmed with name and birth date ([[DOB]])", "her husband, [[CONTACT_NAME]], drove her today").
3. **Do not name any other person.** Refer to nurses, other relatives, coworkers and other clinicians by role only ("the nurse", "his sister", "a coworker").
4. Do not write any other phone number, email, street address, birth date, birth year, record number or ID number. Visit dates, medication doses, lab values and vitals are fine.
5. Do not change a placeholder: no spaces inside the brackets, no possessive inside ("[[PATIENT_NAME]]'s" is fine; "[[PATIENT_NAME's]]" is not).
6. Do not use real hospital, insurer or pharmacy names. The clinic names in the CSV are fine.

## Style variety

The examples are detailed and conversational. Keep that, but vary it across notes so they do not read like a template:
- Some clinicians write long narrative paragraphs; others write terse, abbreviated notes (pt, c/o, hx, w/, x3d, f/u, RTC, CTM, NAD, RRR, CTAB).
- Vary opening lines, section order and how the plan is formatted.
- Keep the medicine plausible and consistent with the row.

## Output format

Process the rows in CSV order. Do not skip or merge rows. For each row, output exactly:

```
===== BEGIN VISIT V0004 | PT0012 =====
PROGRESS NOTE:
<the note>

PATIENT INSTRUCTIONS:
<the instructions, or NONE>
===== END VISIT V0004 =====
```

For telephone rows, use `TELEPHONE NOTE:` in place of `PROGRESS NOTE:` and write `PATIENT INSTRUCTIONS:` followed by `NONE`.

Write nothing between visits except the BEGIN/END blocks. Write every row of your batch; do not stop early.
