#!/bin/bash
# Pilot wrapper for com.jiucai.mac-disk-watch:
# 1) Always run read-only prod_watch.py first and preserve its exit code.
# 2) Run cd_puller.py in an isolated subprocess; CD errors never alter prod_watch's exit code.
set -u

PYTHON_BIN="${PYTHON_BIN:-/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14}"
if [ -z "${PROD_WATCH_SCRIPT:-}" ]; then
  if [ -L /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current ] || [ -f /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/prod_watch.py ]; then
    PROD_WATCH_SCRIPT="/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/prod_watch.py"
  else
    PROD_WATCH_SCRIPT="/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/prod_watch.py"
  fi
fi
PROD_WATCH_CONFIG="${PROD_WATCH_CONFIG:-/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json}"
CD_PULLER_SCRIPT="${CD_PULLER_SCRIPT:-/Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py}"
CD_REGISTRY="${CD_REGISTRY:-/Volumes/JCV-Projects/runtime/_cd/registry.json}"
CD_BUDGET_SEC="${CD_BUDGET_SEC:-240}"
CD_DRY_RUN="${CD_DRY_RUN:-0}"
CD_LOG_FILE="${CD_LOG_FILE:-/Volumes/JCV-Projects/runtime/_cd/logs/cd-puller.log}"

"$PYTHON_BIN" -I "$PROD_WATCH_SCRIPT" --config "$PROD_WATCH_CONFIG"
pw_rc=$?

if [ -f "$CD_PULLER_SCRIPT" ] && [ -f "$CD_REGISTRY" ]; then
  log_dir=$(dirname "$CD_LOG_FILE")
  mkdir -p "$log_dir" 2>/dev/null || true
  if [ "$CD_DRY_RUN" = "1" ]; then
    "$PYTHON_BIN" -I "$CD_PULLER_SCRIPT" run \
      --registry "$CD_REGISTRY" \
      --budget-sec "$CD_BUDGET_SEC" \
      --dry-run >> "$CD_LOG_FILE" 2>&1
    cd_rc=$?
  else
    "$PYTHON_BIN" -I "$CD_PULLER_SCRIPT" run \
      --registry "$CD_REGISTRY" \
      --budget-sec "$CD_BUDGET_SEC" >> "$CD_LOG_FILE" 2>&1
    cd_rc=$?
  fi
  if [ "$cd_rc" -ne 0 ]; then
    printf 'pilot-wrapper: cd_puller exited %s (isolated from prod_watch exit=%s)\n' "$cd_rc" "$pw_rc" >&2
  fi
fi

exit "$pw_rc"
