#!/usr/bin/env bash
# one command: broker + backend + device sim + vision sim, then a pass/fail report
set -e
cd "$(dirname "$0")"
exec python3 tools/bootstrap.py demo --speed "${SPEED:-20}" "$@"
