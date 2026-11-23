#!/bin/bash
# Daily backup of the dev machine to ~/jcv-archive (run by launchd: ~/Library/LaunchAgents/local.jcv-archive-sync.plist).
# Incremental: rsync for home/app/local, tar --newer for /mnt/data. Skips if a run is still going.
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
LOCK=$HOME/jcv-archive/.daily-sync.lock
mkdir "$LOCK" 2>/dev/null || { echo "$(date '+%F %T') already running, skip"; exit 0; }
trap 'rmdir "$LOCK"' EXIT
LOG=$HOME/jcv-archive/logs/sync-$(date +%F).log
"$HOME/jcv-archive/sync-dev-data.sh" >>"$LOG" 2>&1
echo "$(date '+%F %T') exit=$? log=$LOG"
find "$HOME/jcv-archive/logs" -name 'sync-*.log' -mtime +30 -delete
