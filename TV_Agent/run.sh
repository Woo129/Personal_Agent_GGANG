#!/usr/bin/env bash
# TV Agent 감시 시작 (Linux / WSL)
cd "$(dirname "$0")"
export HACKATHON_DIR="${HACKATHON_DIR:-$(pwd)}"
exec python3 main.py "$@"
