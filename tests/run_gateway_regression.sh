#!/usr/bin/env bash
# Added gateways only. Never dispatches the enterprise/all-delivery matrix.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
exec "$ROOT/.venv/bin/python" -B "$ROOT/tests/helpers/gateway-runner.py" "$@"
