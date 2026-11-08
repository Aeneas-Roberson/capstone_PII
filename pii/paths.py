from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'config'
DATA = ROOT / 'data'
TEMPLATES = ROOT / 'templates'
OUTPUT = ROOT / 'output'

PROFILES_ORIGINAL = OUTPUT / 'profiles' / 'original.csv'
PROFILES = OUTPUT / 'profiles' / 'denver.csv'
RECORDS = OUTPUT / 'records'
RUNS = OUTPUT / 'runs'
