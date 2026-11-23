#!/bin/bash
# Stream /mnt/data from the dev machine as one zstd-compressed tar over ssh (much faster than
# per-file rsync for ~100k small files; avoids the openrsync -z stall). Re-run overwrites.
set -o pipefail
DEST=$HOME/jcv-archive/jcv-code-dev/mnt_data
umask 077; mkdir -p "$DEST"
echo "== $(date '+%F %T') tar stream /mnt/data -> $DEST"
ssh -o BatchMode=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=10 jcv-code-dev \
  "cd /mnt/data && tar --warning=no-file-changed --ignore-failed-read -cf - \
     --exclude=./gh-runner --exclude=./ght --exclude=./lost+found --exclude='*.img' \
     --exclude=node_modules --exclude=.cache --exclude=__pycache__ --exclude=.pytest_cache \
     --exclude=.venv --exclude=venv --exclude=.next --exclude=.turbo . | zstd -T0 -3 -q" \
  | /opt/homebrew/bin/zstd -d -q | tar -xpf - -C "$DEST"
echo "== rc=$? $(date '+%F %T') $(du -sh "$DEST" | cut -f1) files=$(find "$DEST" -type f | wc -l)"
