#!/bin/bash
# Combined mac-mini ops monitor runner (main-ci-red + deploy-drift).
# Runs both checks independently so one failure never skips the other.
set -uo pipefail

export PATH="${PATH:+${PATH}:}/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
JOBS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PY="${JCV_PYTHON:-$(command -v python3)}"
STATE_BASE="${JCV_OPS_STATE_BASE:-/Volumes/JCV-Projects/runtime/jcv-ops/state}"
mkdir -p "$STATE_BASE"

LOCK_FILE="$STATE_BASE/ops-monitor.lock"
if [[ -z "${_JCV_OPS_MONITOR_LOCKED:-}" ]]; then
  export _JCV_OPS_MONITOR_LOCKED=1
  if [[ -x /usr/bin/lockf ]]; then
    /usr/bin/lockf -k -s -t 0 "$LOCK_FILE" /bin/bash "$0" "$@"
    lock_rc=$?
    if [[ "$lock_rc" -eq 75 ]]; then
      echo "ops-monitor already running, skip"
      exit 0
    fi
    exit "$lock_rc"
  elif command -v flock >/dev/null 2>&1; then
    exec 9>"$LOCK_FILE"
    flock -n 9 || { echo "ops-monitor already running, skip"; exit 0; }
  fi
fi

rc=0

JCV_OPS_STATE_DIR="${STATE_BASE}/main-ci-red" \
  "$PY" -B "$JOBS_DIR/main-ci-red/main_ci_red.py" || rc=$?

JCV_OPS_STATE_DIR="${STATE_BASE}/deploy-drift" \
  "$PY" -B "$JOBS_DIR/deploy-drift/deploy_drift.py" || rc=$?

exit "$rc"
