#!/bin/bash
# Install the daily 03:30 backup job (launchd) that runs ~/jcv-archive/daily-sync.sh.
# Copy sync-dev-data.sh, sync-mnt-data-tar.sh, daily-sync.sh, rsync-excludes.txt, home-filter.args,
# build-index.py to ~/jcv-archive first (chmod 700), and run one full sync by hand.
set -e
PL=$HOME/Library/LaunchAgents/local.jcv-archive-sync.plist
mkdir -p "$HOME/jcv-archive/logs"
cat > "$PL" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.jcv-archive-sync</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$HOME/jcv-archive/daily-sync.sh</string></array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>30</integer></dict>
  <key>StandardOutPath</key><string>$HOME/jcv-archive/logs/launchd.log</string>
  <key>StandardErrorPath</key><string>$HOME/jcv-archive/logs/launchd.log</string>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
</dict></plist>
PLIST
plutil -lint "$PL"
launchctl bootout "gui/$(id -u)/local.jcv-archive-sync" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PL"
echo "installed; run now with: launchctl kickstart gui/$(id -u)/local.jcv-archive-sync"
