#!/bin/bash
set -uo pipefail

if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    printf 'MISSING macOS arm64（請在 Apple Silicon Mac 的原生終端機檢查）\n'
    exit 1
fi

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=macmini/settings.sh
. "$here/settings.sh"
# shellcheck source=macmini/git-layout.sh
. "$here/git-layout.sh"
clear_git_worktree_context
# shellcheck source=macmini/shepherdr.sh
. "$here/shepherdr.sh"
failed=0

pass() { printf 'PASS    %s\n' "$*"; }
missing() {
    printf 'MISSING %s\n' "$*"
    failed=1
}

version() {
    local mode=$1 label=$2 output
    shift 2
    if output=$("$@" 2>/dev/null) && [[ -n "$output" ]]; then
        pass "$label · ${output%%$'\n'*}"
    elif [[ "$mode" = required ]]; then
        missing "$label"
    else
        printf 'MISSING %s（%s）\n' "$label" "$mode"
    fi
}

pass 'macOS arm64'
if xcode-select -p >/dev/null 2>&1; then
    if clt=$(/usr/sbin/pkgutil --pkg-info=com.apple.pkg.CLTools_Executables 2>/dev/null) &&
        clt_version=$(printf '%s\n' "$clt" | awk '/^version:/ {print $2}') &&
        [[ -n "$clt_version" ]]; then
        pass "Xcode Command Line Tools · $clt_version"
    else
        version required Xcode xcodebuild -version
    fi
else
    missing 'Xcode Command Line Tools'
fi
if memory=$(sysctl -n hw.memsize 2>/dev/null) && [[ "$memory" =~ ^[0-9]+$ ]]; then
    pass "記憶體 · $(awk -v bytes="$memory" 'BEGIN {printf "%.1f GiB", bytes/1073741824}')"
else
    missing '記憶體'
fi
if shepherdr_loaded && shepherdr_managed_service; then
    pass "$shepherdr_service 已載入，服務檔指紋符合"
    printf '%s\n' \
        'WARN    請打開 Herdr 跑一個小任務，確認背景服務有回應。' \
        'WARN    若曾手動修改服務檔，請另核對 PATH 和其他設定。' \
        'WARN    若使用 Tailscale，請確認 Shepherdr 的網頁分享位置。'
else
    missing "$shepherdr_service 尚未載入或服務檔未核對"
    if ! shepherdr_install_paths_clear; then
        printf 'WARN    此安裝包只替新機設定 Shepherdr。若已有問答卡設定或同名背景服務檔，請保留原檔，先確認再補裝。\n'
    fi
fi
if shepherdr_hooks_recorded; then
    pass 'Claude Code 與 Codex 兩套問答卡都有安裝紀錄'
else
    missing 'Shepherdr 問答卡安裝紀錄未齊（請保留原檔並向 Assistant 回報）'
fi
if extra=$(extra_launchagents); then
    if [[ -z "$extra" ]]; then
        pass '和安裝前相比，只有 Shepherdr 可以是新增的 LaunchAgent'
    else
        missing '發現安裝前沒有的其他 LaunchAgent，請確認來源'
        printf '%s\n' "$extra"
    fi
else
    missing '找不到安裝前的 LaunchAgents 清單，請先跑 bootstrap.sh'
fi

disk=$(df -Pk "$HOME" 2>/dev/null | awk 'NR == 2 && $4 ~ /^[0-9]+$/ {printf "%.1f GiB", $4/1048576}')
if [[ -n "$disk" ]]; then
    pass "家目錄所在磁碟的可用空間 · $disk"
else
    missing '家目錄所在磁碟的可用空間'
fi

for tool in brew bash git gh jq rg fnm "$shepherdr_python" python3.13 claude codex moli hc bun; do
    version required "$tool" "$tool" --version
done
for node_version in "${node_versions[@]}"; do
    version required "Node $node_version" fnm exec --using="$node_version" node --version
done
if command -v pi >/dev/null; then
    version required Pi fnm exec --using="$node_default" pi --version
else
    missing Pi
fi

version required 'Herdr App' herdr-app --version
if shepherdr_version_matches; then
    pass "Shepherdr · $shepherdr_version"
else
    missing "Shepherdr 版本應為 $shepherdr_version（已安裝的版本請先核對）"
fi
version required herdr-task herdr-task --version
version required herdr-artifact herdr-artifact --version
version 另行安裝 gcloud env CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK=1 gcloud --version

app="$HOME/app"
while IFS='|' read -r name remote branch alias; do
    [[ -n "$name" && "$name" != \#* ]] || continue
    dest="$app/$name"
    if ! command -v git >/dev/null || ! repo_root "$dest" "$remote"; then
        missing "$name（找不到正確的專案，預期 $branch）"
    elif current=$(git -C "$dest" symbolic-ref --quiet --short HEAD 2>/dev/null) &&
        [[ "$current" = "$branch" ]]; then
        pass "$name · $branch"
    else
        missing "$name（目前 ${current:-分離的 HEAD}，預期 $branch；請確認你的工作分支）"
    fi
    if [[ -n "$alias" ]]; then
        if [[ -L "$app/$alias" && "$(readlink "$app/$alias")" = "$name" && -d "$app/$alias" ]]; then
            pass "$alias → $name"
        else
            missing "$alias → $name"
        fi
    fi
done < "$here/repos.tsv"

# 先完成離線檢查，再讓 gh 向 GitHub 確認登入。只使用退出碼。
if command -v gh >/dev/null && gh auth status --hostname github.com --active >/dev/null 2>&1; then
    pass 'GitHub 已登入'
else
    missing 'GitHub 登入未確認（請檢查網路或執行 gh auth login）'
fi
exit "$failed"
