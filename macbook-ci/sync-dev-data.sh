#!/bin/bash
# Copy the dev machine's non-git data to this Mac (incremental, resumable; rerun to resume).
# Credentials ARE included (by request); node_modules/caches/.git/worktrees are excluded (git is on GitHub).
# Keep ~/jcv-archive chmod 700.
#  1. home     : credentials + tool config (~/.ssh ~/.gnupg ~/.config ~/.claude ~/.codex ...)
#  2. app      : ~/app without .git, worktrees and .tmp (ignored/untracked data, PLAN.md, discuss/ ...)
#  3. local    : ~/.local data (work orders, imap evidence, receipts) minus reinstallable tools
#  4. mnt_data : /mnt/data (~16GB after the 2026-11-22 cleanup), streamed by sync-mnt-data-tar.sh
#  5. app      : second pass adding ~/app/**/.tmp and .retired (one-off outputs, ~60GB)
#  Raw AI conversation logs are NOT copied: their useful part is extracted to /mnt/data/conversation-digest (copied with mnt_data).
set -u
FAIL=0; WARN=0
DEST=$HOME/jcv-archive/jcv-code-dev
EX=$HOME/jcv-archive/rsync-excludes.txt
H=/home/chenkuichen
SSH="ssh -o BatchMode=yes -o ServerAliveInterval=30"
run() { # name src [extra rsync args...]
  local name=$1 src=$2; shift 2
  mkdir -p "$DEST/$name"
  echo "== $(date '+%F %T') $src -> $DEST/$name"
  rsync -a --partial --partial-dir=.rsync-partial --exclude-from="$EX" "$@" -e "$SSH" "jcv-code-dev:$src" "$DEST/$name/"
  local rc=$?
  echo "== rc=$rc $(date '+%F %T') $(du -sh "$DEST/$name" | cut -f1)"
  case $rc in 0) ;; 24) WARN=$((WARN+1)); echo "== WARN $name: some files vanished while copying";; *) FAIL=$((FAIL+1)); echo "== FAIL $name rc=$rc";; esac
}
APP_EX=(--exclude=.git --exclude='/*.worktrees/' --exclude='/jcv-podcast.*-wt/' --exclude='/.worktrees/' --exclude='*.img')
umask 077
run home "$H/" $(cat "$HOME/jcv-archive/home-filter.args")
run app "$H/app/" "${APP_EX[@]}" --exclude=.tmp/ --exclude=/.retired/
run local "$H/.local/" --exclude=oracle/socket --exclude=root.sock --exclude=/share/pipx/ --exclude=/share/claude/ --exclude='/share/node-v*/' --exclude=/share/shepherdr/worktrees/ --exclude=/share/NuGet/ --exclude=/share/man/
# /mnt/data: ~100k small files; per-file openrsync is far too slow and stalled with -z, so stream it as one zstd tar.
"$HOME/jcv-archive/sync-mnt-data-tar.sh" || { FAIL=$((FAIL+1)); echo "== FAIL mnt_data"; }
run app "$H/app/" "${APP_EX[@]}"
echo "== ALL DONE $(date '+%F %T') failed=$FAIL warnings=$WARN"
[ $FAIL = 0 ]
