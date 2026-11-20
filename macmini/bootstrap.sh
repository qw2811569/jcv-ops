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
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1

brew_installer=https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh
moli_release=https://github.com/lexmount/moli/releases/download/v1.1.19
herdr_app_installer=https://releases.herdr.dev/app/install.sh
herdr_core_installer=https://releases.herdr.dev/core/install.sh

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
    local url=$1 interpreter=$2 tmp
    shift 2
    if (( dry_run )); then
        run curl --proto '=https' --tlsv1.2 -fsSL "$url" -o '<temporary-file>'
        run "$interpreter" '<temporary-file>' "$@"
        return
    fi
    tmp=$(mktemp)
    trap 'rm -f -- "$tmp"' EXIT
    curl --proto '=https' --tlsv1.2 -fsSL "$url" -o "$tmp"
    "$interpreter" "$tmp" "$@"
)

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
if (( dry_run )) || { ! command -v herdr-core >/dev/null && ! command -v hc >/dev/null; }; then
    install_script "$herdr_core_installer" /bin/sh
else
    printf '已裝，跳過。\n'
fi

printf '準備 Herdr App。\n'
if (( dry_run )) || { ! command -v herdr-app >/dev/null &&
    [[ ! -d "$HOME/Applications/Herdr.app" && ! -d /Applications/Herdr.app ]]; }; then
    install_script "$herdr_app_installer" /bin/sh
else
    printf '已裝，跳過。\n'
fi

printf 'Shepherdr、herdr-task 和 herdr-artifact 等上游提供不建 LaunchAgent 的裝法。gcloud 請依 README 另行安裝。\n'

if (( dry_run )); then
    printf '乾跑結束，只有列出命令。\n'
else
    printf '安裝步驟完成。接下來依 README 登入、下載專案，再跑 check.sh。\n'
fi
