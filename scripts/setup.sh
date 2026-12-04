#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN="${1:-}"
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

mkdir -p artifacts/tmp artifacts/uv-cache
export TEMP="$PROJECT_ROOT/artifacts/tmp"
export TMP="$TEMP"
export UV_CACHE_DIR="$PROJECT_ROOT/artifacts/uv-cache"

if [[ ! -x ".venv/bin/python" ]]; then
  if command -v uv >/dev/null 2>&1; then
    if [[ -n "$PYTHON_BIN" ]]; then
      uv venv --python "$PYTHON_BIN" .venv
    else
      uv venv --python 3.10 .venv
    fi
  else
    PYTHON_CMD="${PYTHON_BIN:-python3}"
    "$PYTHON_CMD" -m venv .venv
  fi
fi

if command -v uv >/dev/null 2>&1; then
  uv pip install --python .venv/bin/python -e "./companion[test]"
else
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -e "./companion[test]"
fi

.venv/bin/python -c 'import sys; from companion.core.config import Config; print(sys.executable); print(sys.version); print(Config().settings.runtime.mode)'
