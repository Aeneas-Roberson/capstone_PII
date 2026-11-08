#!/usr/bin/env bash
# Set up a virtualenv and build every record.
#
#   ./build.sh            everything, including PDFs and scans
#   ./build.sh --no-pdf   skip the PDFs (no browser download, much faster)
#
# Needs Python 3.11 or newer. Set PYTHON to pick a specific interpreter.
set -euo pipefail
cd "$(dirname "$0")"

python="${PYTHON:-python3}"
"$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python 3.11 or newer is required" >&2; exit 1; }

[ -x .venv/bin/python ] || "$python" -m venv .venv
.venv/bin/pip install --quiet --disable-pip-version-check -r requirements.txt
if [[ " $* " != *" --no-pdf "* ]]; then
    .venv/bin/python -m playwright install chromium
fi
exec .venv/bin/python -m pii.build "$@"
