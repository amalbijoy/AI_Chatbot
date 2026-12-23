#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export BACKEND_URL="${BACKEND_URL:-http://localhost:8001}"
STREAMLIT_PORT="${STREAMLIT_SERVER_PORT:-8501}"
STREAMLIT_ADDRESS="${STREAMLIT_SERVER_ADDRESS:-127.0.0.1}"

if [[ -n "${VIRTUAL_ENV:-}" && -x "${VIRTUAL_ENV}/bin/streamlit" ]]; then
    STREAMLIT_BIN="${VIRTUAL_ENV}/bin/streamlit"
elif [[ -x "${SCRIPT_DIR}/.venv/bin/streamlit" ]]; then
    STREAMLIT_BIN="${SCRIPT_DIR}/.venv/bin/streamlit"
elif command -v streamlit >/dev/null 2>&1; then
    STREAMLIT_BIN="$(command -v streamlit)"
else
    echo "Error: streamlit executable not found. Install requirements_streamlit.txt first." >&2
    exit 1
fi

exec "$STREAMLIT_BIN" run "${SCRIPT_DIR}/streamlit_app.py" \
    --server.port "$STREAMLIT_PORT" \
    --server.address "$STREAMLIT_ADDRESS"
