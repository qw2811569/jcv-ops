#!/bin/bash
# Copy the dev machine's non-git data to this Mac (incremental, resumable; rerun to resume).
# Credentials ARE included (by request); node_modules/caches/.git/worktrees are excluded (git is on GitHub).
# Keep ~/jcv-archive chmod 700.
#  1. home     : credentials + tool config (~/.ssh ~/.gnupg ~/.config ~/.claude ~/.codex ...)
#  2. app      : ~/app without .git, worktrees and .tmp (ignored/untracked data, PLAN.md, discuss/ ...)
#  3. local    : ~/.local data (work orders, imap evidence, receipts) minus reinstallable tools
#  4. mnt_data : /mnt/data (~160GB, minus gh-runner)
#  5. app      : second pass adding ~/app/**/.tmp and .retired (one-off outputs, ~60GB)
#  Raw AI conversation logs are NOT copied: their useful part is extracted to /mnt/data/conversation-digest (copied with mnt_data).
set -u
DEST=$HOME/jcv-archive/jcv-code-dev
EX=$HOME/jcv-archive/rsync-excludes.txt
H=/home/chenkuichen
SSH="ssh -o BatchMode=yes -o ServerAliveInterval=30"
run() { # name src [extra rsync args...]
  local name=$1 src=$2; shift 2
  mkdir -p "$DEST/$name"
  echo "== $(date '+%F %T') $src -> $DEST/$name"
  rsync -a --partial --partial-dir=.rsync-partial --exclude-from="$EX" "$@" -e "$SSH" "jcv-code-dev:$src" "$DEST/$name/"
  echo "== rc=$? $(date '+%F %T') $(du -sh "$DEST/$name" | cut -f1)"
}
APP_EX=(--exclude=.git --exclude='/*.worktrees/' --exclude='/jcv-podcast.*-wt/' --exclude='/.worktrees/' --exclude='*.img')
umask 077
run home "$H/" $(cat "$HOME/jcv-archive/home-filter.args")
run app "$H/app/" "${APP_EX[@]}" --exclude=.tmp/ --exclude=/.retired/
run local "$H/.local/" --exclude=/share/pipx/ --exclude=/share/claude/ --exclude='/share/node-v*/' --exclude=/share/shepherdr/worktrees/ --exclude=/share/NuGet/ --exclude=/share/man/
run mnt_data /mnt/data/ --exclude=/lost+found/ --exclude=/gh-runner/ --exclude=/ght/ --exclude='*.img' --exclude=/release-staging/ --exclude=/conversation-archives/ --exclude=/archive/codex-sessions/ --exclude=/cold/home/chenkuichen/.local/share/jcv-chat-import/ --exclude='/mac-archives/*/conversations/'
run app "$H/app/" "${APP_EX[@]}"
echo "== ALL DONE $(date '+%F %T')"
