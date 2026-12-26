#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787"
export PORT=8787
export QUERY="${QUERY:-WAL checkpoint triggers size}"
export MODE="${MODE:-check}"
bash scripts/run-benchmark.sh
