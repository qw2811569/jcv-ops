#!/bin/bash
# Back up everything not on GitHub from the dev machine into hidden refs:
#   refs/backup/jcv-code-dev-20261122/{heads/<branch>, stash/<n>, snap/<worktree>}
# Does not modify any branch, worktree, index or stash. Usage: backup-dev.sh [--push]
set -u
NS=${BACKUP_NS:-refs/backup/jcv-code-dev-20261122}
PUSH=${1:-}
SECRET_NAME='(^|/)(\.env(\..*)?|.*\.pem|.*\.key|id_(rsa|ed25519).*|.*credentials.*\.json|.*secret.*|.*token.*\.json|\.npmrc|\.netrc)$'
SECRET_TEXT='(ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[bap]-[0-9A-Za-z-]{10,}|AIza[0-9A-Za-z_-]{35})'
for top in ${BACKUP_REPOS:-/home/chenkuichen/app/test /home/chenkuichen/app/jcv-podcast /home/chenkuichen/app/jcv-courses /home/chenkuichen/app/jcv-self-media /home/chenkuichen/app/jcv-agent-bridge /home/chenkuichen/app/jcv-ops}; do
  cd "$top" || continue; repo=$(basename "$top"); refs=()
  # 1) local branches whose tip is not on GitHub
  while read -r b; do
    [ -n "$(git rev-list -n1 "refs/heads/$b" --not --remotes)" ] && refs+=("+refs/heads/$b:$NS/heads/$b")
  done < <(git for-each-ref --format='%(refname:short)' refs/heads)
  # 2) stashes
  n=0; while read -r s; do refs+=("+$s:$NS/stash/$n"); n=$((n+1)); done < <(git log -g --format=%H refs/stash 2>/dev/null)
  # 3) uncommitted work in the main checkout and every worktree
  skipped=0; snaps=0
  while read -r w; do
    [ -d "$w" ] || continue
    [ -z "$(git -C "$w" status --porcelain 2>/dev/null)" ] && continue
    idx=$(mktemp); head=$(git -C "$w" rev-parse HEAD)
    GIT_INDEX_FILE=$idx git -C "$w" read-tree HEAD
    GIT_INDEX_FILE=$idx git -C "$w" add -A . 2>/dev/null
    while read -r f; do
      p="$w/$f"; drop=""
      [[ "$f" =~ $SECRET_NAME ]] && drop="secret-name"
      [ -z "$drop" ] && [ -f "$p" ] && [ "$(stat -c %s "$p")" -gt 20000000 ] && drop="over-20MB"
      [ -z "$drop" ] && [ -f "$p" ] && grep -IqE "$SECRET_TEXT" "$p" 2>/dev/null && drop="secret-text"
      if [ -n "$drop" ]; then GIT_INDEX_FILE=$idx git -C "$w" rm -q --cached -- "$f" 2>/dev/null; echo "SKIP $repo $drop ${w#/home/chenkuichen/app/}/$f"; skipped=$((skipped+1)); fi
    done < <(GIT_INDEX_FILE=$idx git -C "$w" diff --cached --name-only --diff-filter=AM HEAD)
    tree=$(GIT_INDEX_FILE=$idx git -C "$w" write-tree); rm -f "$idx"
    c=$(git -C "$w" commit-tree "$tree" -p "$head" -m "backup snapshot of uncommitted work in ${w} (jcv-code-dev, 2026-11-22)")
    name=$(echo "${w#/home/chenkuichen/app/}" | tr '/' '_'); refs+=("+$c:$NS/snap/$name"); snaps=$((snaps+1))
  done < <(git worktree list --porcelain | awk '/^worktree /{print $2}')
  echo "PLAN $repo refs=${#refs[@]} snapshots=$snaps skipped-files=$skipped"
  if [ "$PUSH" = "--push" ] && [ ${#refs[@]} -gt 0 ]; then
    printf '%s\n' "${refs[@]}" | xargs -n 50 git push -q origin && echo "PUSHED $repo ${#refs[@]}" || echo "PUSH-FAIL $repo"
  fi
done
