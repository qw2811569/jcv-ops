#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 ]]; then
    echo 'Usage: bash scripts/check-up-to-date.sh <base branch> <PR head SHA>' >&2
    exit 2
fi

base=$1
head_sha=$2
if [[ ! "$head_sha" =~ ^[0-9a-fA-F]{40}$ ]]; then
    echo 'PR head SHA 缺漏或格式錯誤，無法檢查是否跟上 base 分支。' >&2
    exit 2
fi
if ! git check-ref-format "refs/heads/$base"; then
    echo 'PR base 分支名稱缺漏或格式錯誤。' >&2
    exit 2
fi
if [[ "$(git rev-parse --is-shallow-repository)" != false ]]; then
    echo '需要包含完整歷史的 Git checkout 才能檢查祖先關係。' >&2
    exit 2
fi

base_ref="refs/remotes/origin/$base"
git fetch --no-tags origin "+refs/heads/$base:$base_ref"
# HEAD may be GitHub's synthetic merge commit. Use only the event's PR head.
if git merge-base --is-ancestor "$base_ref" "$head_sha"; then
    printf 'PR head %s 已跟上 %s\n' "$head_sha" "$base"
else
    rc=$?
    if [[ "$rc" == 1 ]]; then
        printf 'PR 沒跟上 %s，請先 gh pr update-branch\n' "$base" >&2
    fi
    exit "$rc"
fi
