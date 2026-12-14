#!/usr/bin/env bash
# Study Mate: broker + backend only (hardware day). No simulators.
set -e
cd "$(dirname "$0")"
exec python3 tools/bootstrap.py server "$@"
