#!/bin/bash
# Copy the dev machine's non-git data to this Mac (incremental, resumable). Secrets and node_modules are excluded.
set -u
DEST=$HOME/jcv-archive/jcv-code-dev
EX=$HOME/jcv-archive/rsync-excludes.txt
for src in /mnt/data/ /home/chenkuichen/.config/jcv-development/ ; do
  name=$(echo "$src" | sed 's|^/||; s|/$||; s|/|_|g')
  mkdir -p "$DEST/$name"
  echo "== $(date '+%F %T') $src -> $DEST/$name"
  rsync -a -z --partial --partial-dir=.rsync-partial --exclude-from="$EX" --exclude='/gh-runner/' -e "ssh -o BatchMode=yes -o ServerAliveInterval=30" "jcv-code-dev:$src" "$DEST/$name/"
  echo "== rc=$? $(date '+%F %T') $(du -sh "$DEST/$name" | cut -f1)"
done
