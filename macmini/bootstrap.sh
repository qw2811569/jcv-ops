#!/bin/bash
set -euo pipefail

dry_run=0
case "${1:-}" in
    --dry-run) dry_run=1 ;;
    '') ;;
    *) printf '用法：bash bootstrap.sh [--dry-run]\n' >&2; exit 2 ;;
esac
if (( $# > 1 )); then
    printf '用法：bash bootstrap.sh [--dry-run]\n' >&2
    exit 2
fi
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    printf '這是 Apple Silicon Mac 安裝包，只能從 Mac 的原生終端機執行。Linux、Intel Mac 或 Rosetta 終端機都不會開始安裝。\n' >&2
    exit 1
fi

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=macmini/settings.sh
. "$here/settings.sh"
# shellcheck source=macmini/shepherdr.sh
. "$here/shepherdr.sh"
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1
export HERDR_RELEASES_URL=https://releases.herdr.dev

brew_installer=https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh
moli_release=https://github.com/lexmount/moli/releases/download/v1.1.19
shepherdr_remote=https://github.com/eliasstravik/shepherdr.git
shepherdr_tag="v$shepherdr_version"
shepherdr_commit=20bb479325dcdc2e61e90e44d2c718454014194d
shepherdr_source="$installer_state/shepherdr-$shepherdr_tag"
herdr_app_installer=https://raw.githubusercontent.com/herdrdev/herdr-app/4cff5791364ab77532c0a6965019fe7bc3df1ce4/distribution/install.sh
herdr_core_installer=https://raw.githubusercontent.com/herdrdev/herdr-core/142356e417f73941723a395720aae3aa42ec43d1/distribution/install.sh
herdr_app_sha=b636d66cf54eb42e16e47fb2be419a9ff2ded0dc1ecc3db46fb2cc193dda92c2
herdr_core_sha=9d29a920d796d11b00fde9ab0958b616179d88acc25edf0fde8b574bde0227d2

if (( ! dry_run )); then
    # Public installers and their curl subprocesses get an empty config.
    download_dir=$(mktemp -d "${TMPDIR:-/tmp}/jcv-macmini.XXXXXXXX")
    trap 'rm -rf -- "$download_dir"' EXIT
    : > "$download_dir/.curlrc"
    export CURL_HOME="$download_dir"
    export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
    unset GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE
    remember_launchagents
fi

run() {
    if (( dry_run )); then
        printf '  %q' "$1"
        shift
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

install_script() (
    local url=$1 interpreter=$2 expected=${3:-} tmp actual
    if (( dry_run )); then
        run curl -q --proto '=https' --tlsv1.2 -fsSL "$url" -o '<temporary-file>'
        if [[ -n "$expected" ]]; then
            run shasum -a 256 '<temporary-file>'
            printf '  預期 SHA256 %s\n' "$expected"
        fi
        run "$interpreter" '<temporary-file>'
        return
    fi
    tmp="$download_dir/install.sh"
    curl -q --proto '=https' --tlsv1.2 -fsSL "$url" -o "$tmp"
    if [[ -n "$expected" ]]; then
        actual=$(shasum -a 256 "$tmp")
        if [[ "${actual%% *}" != "$expected" ]]; then
            printf 'Herdr 安裝器的檔案指紋不同，已停止。請取得新版安裝包。\n' >&2
            exit 1
        fi
    fi
    "$interpreter" "$tmp"
)

link_entry() {
    local target=$1 entry="$HOME/.local/bin/$2"
    if [[ -e "$entry" && ! -L "$entry" ]]; then
        printf '%s 已被其他檔案或目錄占用，請先確認。\n' "$entry" >&2
        return 1
    fi
    mkdir -p -- "$HOME/.local/bin"
    ln -sfn -- "$target" "$entry"
}

printf '準備 Xcode Command Line Tools（Git 和 Homebrew 所需的 Apple 工具）。\n'
if (( dry_run )); then
    run xcode-select -p
    run xcode-select --install
elif xcode-select -p >/dev/null 2>&1; then
    printf '已裝，跳過。\n'
else
    printf '請在 Apple 視窗按「安裝」，等它裝完再回來。\n'
    xcode-select --install
    if [[ -t 0 ]]; then
        read -r -p '裝完後按 Enter 繼續。' _
    fi
    if ! xcode-select -p >/dev/null 2>&1; then
        printf 'Apple 工具還沒裝好。完成後重貼同一行即可接著裝。\n' >&2
        exit 1
    fi
fi

printf '準備 Homebrew（安裝開發工具用的套件管理器）。\n'
if (( dry_run )) || [[ ! -x /opt/homebrew/bin/brew ]]; then
    install_script "$brew_installer" /bin/bash
else
    printf '已裝，跳過。\n'
fi

printf '依 Brewfile 準備 Git、GitHub CLI、Node 版本管理和 Python。\n'
if (( dry_run )) || ! brew bundle check --file "$here/Brewfile"; then
    run brew bundle install --no-upgrade --file "$here/Brewfile"
else
    printf '套件已齊，跳過。\n'
fi

for tool in claude codex; do
    cask=$tool
    [[ "$tool" != claude ]] || cask=claude-code
    printf '準備 %s。\n' "$tool"
    if (( dry_run )) || ! command -v "$tool" >/dev/null; then
        run brew install --cask "$cask"
    else
        printf '已裝，跳過。\n'
    fi
done

for version in "${node_versions[@]}"; do
    printf '準備 Node %s。\n' "$version"
    if (( dry_run )) || ! fnm exec --using="$version" node --version >/dev/null 2>&1; then
        run fnm install "$version"
    else
        printf '已裝，跳過。\n'
    fi
done

printf '準備 Pi。\n'
if (( dry_run )) || ! command -v pi >/dev/null; then
    run fnm exec --using="$node_default" npm install --global --prefix "$HOME/.local" \
        --userconfig=/dev/null --globalconfig=/dev/null --registry=https://registry.npmjs.org/ \
        --ignore-scripts @earendil-works/pi-coding-agent
else
    printf '已裝，跳過。\n'
fi

printf '準備 Moli。\n'
if (( dry_run )) || ! command -v moli >/dev/null; then
    export MOLI_RELEASE_BASE_URL="$moli_release" MOLI_INSTALL_DIR="$HOME/.local/bin"
    if (( dry_run )); then
        run export MOLI_RELEASE_BASE_URL="$MOLI_RELEASE_BASE_URL" MOLI_INSTALL_DIR="$MOLI_INSTALL_DIR"
    fi
    install_script "$moli_release/moli-installer.sh" /bin/sh
else
    printf '已裝，跳過。\n'
fi

printf '準備 Herdr Core（提供 hc）。\n'
if (( dry_run )) || ! command -v herdr-core >/dev/null; then
    export HC_INSTALL_DIR="$HOME/.local/bin" HC_BUNDLE_ONLY=0
    install_script "$herdr_core_installer" /bin/sh "$herdr_core_sha"
else
    printf '已裝，跳過。\n'
fi
if (( ! dry_run )) && ! command -v hc >/dev/null; then
    link_entry "$(command -v herdr-core)" hc
fi

printf '準備 Herdr App。\n'
if (( dry_run )); then
    install_script "$herdr_app_installer" /bin/sh "$herdr_app_sha"
elif ! command -v herdr-app >/dev/null; then
    app="$HOME/Applications/Herdr.app/Contents/MacOS/Herdr"
    [[ -x "$app" ]] || app=/Applications/Herdr.app/Contents/MacOS/Herdr
    if [[ -x "$app" ]]; then
        link_entry "$app" herdr-app
    else
        # App's installer can fetch Core again if it cannot find it.
        command -v herdr-core >/dev/null
        install_script "$herdr_app_installer" /bin/sh "$herdr_app_sha"
    fi
else
    printf '已裝，跳過。\n'
fi

printf '準備 Bun（Shepherdr 背景服務需要的工具）。\n'
if (( dry_run )) || ! command -v bun >/dev/null; then
    run brew install oven-sh/bun/bun
else
    printf '已裝，跳過。\n'
fi

printf '準備 Shepherdr 任務面板、命令和問答卡設定。\n'
if (( ! dry_run )) && ! shepherdr_home_matches; then
    printf '目前家目錄和 Mac 帳號的家目錄不同。請在你的 Mac 帳號開原生終端機重跑。\n' >&2
    exit 1
fi
if (( ! dry_run )) && shepherdr_version_matches && command -v herdr-task >/dev/null &&
    command -v herdr-artifact >/dev/null && shepherdr_loaded && shepherdr_managed_service &&
    shepherdr_hooks_recorded; then
    printf '已核對這套安裝包原先裝好的版本、背景服務與問答卡紀錄，跳過。\n'
else
    if (( ! dry_run )) && ! shepherdr_install_paths_clear; then
        printf '這台 Mac 已有 Claude／Codex 設定、同名背景服務檔或連結目錄。請保留原檔，先向 Assistant 確認再補裝 Shepherdr。\n' >&2
        exit 1
    fi
    if (( ! dry_run )) && ! shepherdr_private_paths_safe; then
        printf '無法排除舊 Shepherdr 私人資料會被搬移。請保留原資料，另行確認。\n' >&2
        exit 1
    fi

    if (( dry_run )) || [[ ! -d "$HOME/.config/herdr-app" ]]; then
        run open -a Herdr
        if (( ! dry_run )); then
            if [[ -t 0 ]]; then
                read -r -p 'Herdr 視窗開好後，回終端機按 Enter。' _
            fi
            if [[ ! -d "$HOME/.config/herdr-app" ]]; then
                printf 'Herdr 還沒設好初始目錄。請打開 Herdr 後重貼安裝那一行。\n' >&2
                exit 1
            fi
        fi
    fi

    if (( dry_run )) || [[ ! -e "$shepherdr_source" && ! -L "$shepherdr_source" ]]; then
        run git -c credential.helper= clone --depth 1 --branch "$shepherdr_tag" \
            "$shepherdr_remote" "$shepherdr_source"
    fi
    if (( ! dry_run )); then
        if ! source_commit=$(git -C "$shepherdr_source" rev-parse --verify HEAD) ||
            [[ "$source_commit" != "$shepherdr_commit" ]] ||
            ! source_status=$(git -C "$shepherdr_source" status --porcelain) ||
            [[ -n "$source_status" ]]; then
            printf 'Shepherdr 的來源目錄與已查核的發行版本不同，已停止。\n' >&2
            exit 1
        fi
    fi

    printf '準備任務面板網頁。下載公開套件時使用乾淨的暫存設定。\n'
    if (( dry_run )); then
        run env HOME='<temporary-directory>' bun install --frozen-lockfile
        run env HOME='<temporary-directory>' bun run build
    else
        (
            cd -- "$shepherdr_source"
            export HOME="$download_dir" XDG_CONFIG_HOME="$download_dir"
            export NPM_CONFIG_USERCONFIG=/dev/null NPM_CONFIG_GLOBALCONFIG=/dev/null
            bun install --frozen-lockfile
            bun run build
        )
        if [[ ! -f "$shepherdr_source/web/dist/index.html" ]]; then
            printf 'Shepherdr 網頁建置後找不到 index.html，已在安裝背景服務前停止。\n' >&2
            exit 1
        fi
    fi
    if (( ! dry_run )) && ! shepherdr_install_paths_clear; then
        printf '準備期間出現既有設定或同名服務檔，已在呼叫 Shepherdr 安裝器前停止。\n' >&2
        exit 1
    fi
    # Upstream adds the hooks only if these directories exist.
    run mkdir -p -m 700 -- "$HOME/.claude" "$HOME/.codex"
    run fnm exec --using="$node_default" /bin/sh "$shepherdr_source/install.sh" \
        --root "$HOME" --no-build --keys keep --yes
    if (( ! dry_run )); then
        if ! shepherdr_version_matches || ! shepherdr_loaded || ! shepherdr_plist_matches ||
            ! shepherdr_hooks_recorded || ! command -v herdr-task >/dev/null ||
            ! command -v herdr-artifact >/dev/null; then
            printf 'Shepherdr 的版本、服務指紋、命令或問答卡紀錄不符。請保留原檔，向 Assistant 回報。\n' >&2
            exit 1
        fi
        if [[ -L "$shepherdr_installed" || -d "$shepherdr_installed" ]]; then
            printf 'Shepherdr 完成紀錄的位置已被占用。請保留原檔並確認。\n' >&2
            exit 1
        fi
        touch -- "$shepherdr_installed"
    fi
fi

if (( ! dry_run )); then
    new_agents=$(extra_launchagents)
    if [[ -n "$new_agents" ]]; then
        printf '發現安裝前沒有的其他 LaunchAgent，請確認來源。\n%s\n' "$new_agents" >&2
        exit 1
    fi
fi

if (( dry_run )); then
    printf '乾跑結束，只有列出命令。\n'
else
    printf '安裝步驟完成。接下來依 README 登入、下載專案，再跑 check.sh。\n'
fi
