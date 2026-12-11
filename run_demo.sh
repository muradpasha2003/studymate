#!/usr/bin/env bash
# one command: broker + backend + device sim + vision sim, then a pass/fail report
set -e
cd "$(dirname "$0")"
python3 -m pip install -q -r requirements.txt
python3 demo.py --speed "${SPEED:-20}" "$@"
