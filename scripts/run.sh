#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-fake}"
if [[ $# -gt 0 ]]; then
  shift
fi

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Run ./scripts/setup.sh first." >&2
  exit 1
fi

cd "$PROJECT_ROOT"
case "$MODE" in
  fake)
    exec "$PYTHON_BIN" -m companion.adapters.cli --fake "$@"
    ;;
  live)
    exec "$PYTHON_BIN" -m companion.adapters.cli --env-file .env "$@"
    ;;
  dashboard)
    exec "$PYTHON_BIN" -m companion.dashboard.launch "$@"
    ;;
  api)
    exec "$PYTHON_BIN" -m companion.adapters.http_api --env-file .env "$@"
    ;;
  test)
    exec "$PYTHON_BIN" scripts/check.py "$@"
    ;;
  audio)
    exec "$PYTHON_BIN" -m companion.tools.prepare_audio --env-file .env "$@"
    ;;
  *)
    echo "Usage: $0 {fake|live|dashboard|api|test|audio} [args...]" >&2
    exit 2
    ;;
esac
