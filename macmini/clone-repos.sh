#!/bin/bash
set -euo pipefail

if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    printf '這支腳本只在 Apple Silicon Mac 的原生終端機下載專案。\n' >&2
    exit 1
fi

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=macmini/settings.sh
. "$here/settings.sh"
# shellcheck source=macmini/git-layout.sh
. "$here/git-layout.sh"
clear_git_worktree_context

if ! command -v git >/dev/null || ! command -v gh >/dev/null; then
    printf '找不到 Git 或 GitHub CLI，請先跑 bootstrap.sh。\n' >&2
    exit 1
fi
if ! gh auth status --hostname github.com --active >/dev/null 2>&1; then
    printf 'GitHub 登入尚未通過，請先跑 gh auth login。\n' >&2
    exit 1
fi

app="$HOME/app"
if [[ -L "$app" ]]; then
    printf '%s/app 是連結，請確認實體目錄後再下載。\n' '~' >&2
    exit 1
fi
mkdir -p -- "$app"
failed=0
while IFS='|' read -r name remote branch alias; do
    [[ -n "$name" && "$name" != \#* ]] || continue
    dest="$app/$name"
    if [[ -e "$dest" || -L "$dest" ]]; then
        if ! repo_root "$dest" "$remote"; then
            printf 'MISSING %s 已存在，但不是預期的 GitHub 專案。請確認這個目錄。\n' "$name" >&2
            failed=1
            continue
        fi
        printf 'PASS %s 已存在，保留你原本的分支和修改。\n' "$name"
    else
        requested="https://github.com/$remote.git"
        if ! resolved=$(git ls-remote --get-url "$requested" 2>/dev/null) ||
            [[ "$resolved" != "$requested" ]]; then
            printf 'MISSING %s 的 Git 網址被改寫或無法核對，已停在下載前。\n' "$name" >&2
            failed=1
            continue
        fi
        printf '下載 %s（%s）。\n' "$name" "$branch"
        if ! gh repo clone "$requested" "$dest" -- --branch "$branch"; then
            printf 'MISSING %s 下載失敗，請確認網路和 GitHub 存取權。\n' "$name" >&2
            failed=1
            continue
        fi
        if ! repo_root "$dest" "$remote" ||
            ! head_branch=$(git -C "$dest" symbolic-ref --quiet --short HEAD) ||
            [[ "$head_branch" != "$branch" ]]; then
            printf 'MISSING %s 下載後的遠端或分支不符。已保留目錄供確認。\n' "$name" >&2
            failed=1
            continue
        fi
    fi

    [[ -n "$alias" ]] || continue
    link="$app/$alias"
    if [[ -L "$link" && "$(readlink "$link")" = "$name" ]]; then
        printf 'PASS %s 已連到 %s。\n' "$alias" "$name"
    elif [[ -e "$link" || -L "$link" ]]; then
        printf 'MISSING %s 已被占用，請確認這個路徑。\n' "$alias" >&2
        failed=1
    else
        ln -s -- "$name" "$link"
        printf 'PASS %s 已連到 %s。\n' "$alias" "$name"
    fi
done < "$here/repos.tsv"
exit "$failed"
