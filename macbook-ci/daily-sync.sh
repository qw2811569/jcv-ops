#!/bin/bash
# Daily backup of the dev machine to ~/jcv-archive (run by launchd: ~/Library/LaunchAgents/local.jcv-archive-sync.plist).
# Incremental: rsync for home/app/local, tar --newer for /mnt/data. Skips if a run is still going.
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
LOCK=$HOME/jcv-archive/.daily-sync.lock
mkdir "$LOCK" 2>/dev/null || { echo "$(date '+%F %T') already running, skip"; exit 0; }
trap 'rmdir "$LOCK"' EXIT
LOG=$HOME/jcv-archive/logs/sync-$(date +%F).log
HOST=${SYNC_HOST:-jcv-code-dev}
# The Mac may have just woken up or lost its network: wait for dev, up to WAIT_TRIES x WAIT_SECS (default 12 x 5 min).
n=0
until ssh -o BatchMode=yes -o ConnectTimeout=15 "$HOST" true 2>>"$LOG"; do
  n=$((n+1))
  [ $n -ge "${WAIT_TRIES:-12}" ] && { echo "$(date '+%F %T') exit=75 dev unreachable after $n tries log=$LOG"; exit 75; }
  sleep "${WAIT_SECS:-300}"
done
"$HOME/jcv-archive/sync-dev-data.sh" >>"$LOG" 2>&1
rc=$?
echo "$(date '+%F %T') exit=$rc $(tail -1 "$LOG" | grep -o 'failed=.*') log=$LOG"
find "$HOME/jcv-archive/logs" -name 'sync-*.log' -mtime +30 -delete
exit $rc
