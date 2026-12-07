#!/usr/bin/env bash
# Start the mock Ridgeline stock API (data/mock_stock_api.py).
# Env passthrough: PORT (default 8080), MOCK_FAILURE_RATE (default 0.1), MOCK_LATENCY_MS (default 150).
#   MOCK_FAILURE_RATE=0 ./scripts/run_mock_stock_api.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$ROOT/.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="python3"

exec "$PYTHON" -u "$ROOT/data/mock_stock_api.py"
