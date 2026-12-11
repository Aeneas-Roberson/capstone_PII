# capstone_PII

Synthetic medical records with exact answer keys, and the scripts used to test how well Google
Cloud Sensitive Data Protection (SDP) finds, redacts and tokenizes the personal information in them.

Everything is generated from the inputs in this repository with fixed seeds, so one command
rebuilds the same 2,554 records byte for byte:

```
git clone https://github.com/Aeneas-Roberson/capstone_PII.git
cd capstone_PII
./build.sh
```

The build needs Python 3.11+ and takes about two minutes, most of it printing PDFs. It finishes by
comparing every generated file with `checksums.sha256`. `./build.sh --no-pdf` skips the PDFs and the
browser download and runs in about ten seconds.

All people, clinicians, clinics and the health system (Larkfield Health) are fictional.

The companion study on synthetic hotel documents is in
[capstone_hotel_PII](https://github.com/Aeneas-Roberson/capstone_hotel_PII).

## What gets built

| Set | Documents | What it is |
| --- | ---: | --- |
| `summaries` | 150 | Patient Health Summary: demographics, medications, problems, vitals and every visit note for one patient |
| `encounters` | 463 | One printed note per visit (office visit or telephone call) |
| `labs` | 664 | One lab result per ordered panel, laid out like a patient-portal printout |

Each set is written twice: `output/records/clean/` and `output/records/mixed/`, a copy with
realistic text variation (see below). Every document comes in these formats:

| Folder | Format |
| --- | --- |
| `text/` | plain text; the answer-key offsets point into this file |
| `json/` | the document as JSON: metadata, text, sections and the answer key |
| `html/` | the printable page |
| `pdf/` | digital PDF printed by Chromium, with a text layer |
| `pdf_scan/` | image-only PDF (200 dpi, 1-bit), like an office scan |
| `answer_keys/` | one JSON line per annotated value |

Each set also has a `manifest.json`, and the encounter and lab sets have `linkage_truth.csv`, which
says which documents belong to the same patient and visit.

### Answer keys

Every personal value in a document is annotated where it appears:

```json
{"category": "PHONE_NUMBER", "role": "patient", "section": "encounter_2_telephone_note",
 "section_type": "narrative", "labeled": true, "label": "cell", "value": "720-247-6550",
 "start": 3211, "end": 3223, "scored": true, "visit_id": "V0002", "doc_id": "PHS-PT0001",
 "occurrence_id": "PHS-PT0001-057", "patient_id": "PT0001"}
```

`scored` marks the six categories the per-run scripts below score: `PERSON_NAME`, `STREET_ADDRESS`,
`PHONE_NUMBER`, `EMAIL_ADDRESS`, `DATE_OF_BIRTH` and `MEDICAL_RECORD_NUMBER`. The full experiment
(`pii.sdp.experiment`) counts every annotated value except lab CLIA numbers and clinic names, so
dates, ages and insurance member ids count there too. `role` says whose value it is (patient, family, clinician, facility).
The build stops if any value in the text is not in the key, or any key does not match the text.

## How the records are made

1. **Profiles** (`pii/generate/corpus.py`, `profiles.py`). A 100,000-person corpus is generated from
   name, street and ZIP code lists (`data/corpus_lookups.json.gz`) and `config/corpus.toml`. 500
   people are sampled, given email addresses and phone numbers, and moved to the south Denver metro
   (a real ZIP within 25 miles of Lone Tree, CO, weighted by population).
2. **Visit plan** (`plan.py`). Each profile gets an MRN, insurance, an emergency contact, chronic and
   acute conditions and allergies. 150 adults become patients with 1 to 5 visits each between 2021
   and 2025, seen by ten clinicians at five Larkfield Health sites.
3. **Visit notes** (`data/visit_notes.txt`). The clinicians' notes were written by an LLM (Claude
   Sonnet 5.5) from `data/visit_plan.csv`, with every personal detail as a placeholder such as
   `[[PATIENT_PHONE]]`. They are an input: the build checks that the plan still matches the one the
   notes were written for. The prompt is in `prompts/visit_notes.md`.
4. **Documents** (`records.py`, `labs.py`). Placeholders are filled with each patient's values, every
   date and age in the notes is marked, and the structured parts of each record are added around the
   notes. Lab values come from a per-patient baseline shifted by their conditions.
5. **PDFs** (`pdf.py`). Chromium prints each HTML page, and each PDF is then rasterized into a
   scanned copy with no text layer.

### Text variation

`config/variations/mixed.toml` describes the inconsistencies real records have: names in capitals,
last-name-first or with a typo, phone numbers as `(720) 247-6550`, `720.247.6550` or `7202476550`,
dates in day-first and other formats, abbreviated addresses, relabeled fields (`DOB` as `D.O.B.` or
`Birth Date`), extra spaces, typos in the notes, and OCR-style character swaps. Changed values keep
the original in the answer key (`canonical`, `variations`).

To add another variant set, copy the file with a new `name`, edit the rates, and rerun the build
with `--update-checksums`.

## Testing Google SDP

The scripts in `pii/sdp/` call the DLP API through the gcloud CLI:

```
gcloud auth login
gcloud config set project <your-project>        # or export GOOGLE_CLOUD_PROJECT
```

| Command | What it does |
| --- | --- |
| `python -m pii.sdp.inspect <records>` | Runs `content:inspect` on each document as text, JSON, PDF and scanned PDF, then scores the findings |
| `python -m pii.sdp.score <run>` | Rescores a saved run without calling the API |
| `python -m pii.sdp.redact <records>` | Masks every finding with `content:deidentify` and grades each answer-key value as redacted, partial or leaked |
| `python -m pii.sdp.experiment` | The full experiment: every operation on every format for both sets and both configurations (`default` and `all_pii`), scored at the word level with patient-bootstrap intervals; the 30 tuning patients are left out |
| `python -m pii.sdp.tokenize <records>` | Replaces findings with deterministic tokens, reverses them with `content:reidentify`, and reports which values stayed in the clear and which documents can still be linked |

`<records>` is a set folder such as `output/records/mixed/encounters`, and `--limit N` sends only
the first N documents. Each run is saved in `output/runs/` with its exact settings, every raw
response and a summary. The detectors and likelihood threshold are set in `config/sdp.toml`.

Text and JSON findings are matched to the answer key by exact character offsets. PDF findings have no
offsets, so PDF recall is an estimate from matching the quoted values.

## Layout

```
build.sh               set up .venv and run the build
checksums.sha256       expected SHA-256 of every generated file except PDFs
config/                corpus settings, SDP settings, text variation sets
data/                  inputs: lookup tables, phone numbers, ZIP codes, visit plan and notes
pii/build.py           the whole build
pii/generate/          profiles, visit plan, documents, variation, PDFs
pii/sdp/               inspect, score, redact, tokenize
prompts/               the prompt used to write the visit notes
templates/             HTML templates for the summaries, notes and lab results
tests/                 python -m unittest
```

## Reproducibility

The checksums cover the profiles and every text, JSON, HTML, answer-key, manifest and linkage file.
PDFs are left out because Chromium writes a creation time into each file and uses the system's fonts,
so their bytes differ between machines even though the pages are the same. After an intended change
to the code or inputs, run `.venv/bin/python -m pii.build --update-checksums` and commit the new file.

## Data sources

- ZIP codes and cities in the corpus: SimpleMaps US ZIP codes (basic, v1.95.1).
- Denver-area ZIPs (`data/denver_south_zips.csv`): GeoNames US postal codes (CC BY 4.0) with
  population from the Census ACS 2022 5-year estimates, table B01003.
- Last names (`data/last_names.txt`): the US Census Bureau 1990 surname list.
