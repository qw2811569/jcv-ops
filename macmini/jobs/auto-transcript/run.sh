#!/bin/bash
set -euo pipefail
export PATH="${PATH:+${PATH}:}/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-1}"
export TRANSFORMERS_OFFLINE="${TRANSFORMERS_OFFLINE:-1}"
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-4}"
export MKL_NUM_THREADS="${MKL_NUM_THREADS:-4}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${JCV_PYTHON:-$(command -v python3)}"
exec "$PY" -B "$SCRIPT_DIR/auto_transcript.py" "$@"
