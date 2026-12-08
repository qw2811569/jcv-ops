#!/bin/bash
set -euo pipefail
export PATH="${PATH:+${PATH}:}/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${JCV_PYTHON:-$(command -v python3)}"
exec "$PY" -B "$SCRIPT_DIR/deploy_drift.py" "$@"
