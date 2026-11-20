#!/bin/bash
# 由目前的 Bash 或 Zsh 用「. /路徑/activate.sh」載入。
if [ -n "${ZSH_VERSION:-}" ]; then
    eval 'macmini_script=${(%):-%x}'
    macmini_shell=zsh
else
    macmini_script=${BASH_SOURCE[0]}
    macmini_shell=bash
fi

# shellcheck source=macmini/settings.sh
. "$(dirname "$macmini_script")/settings.sh"
if ! macmini_fnm_env=$(fnm env --shell "$macmini_shell"); then
    printf '無法載入 Node 環境，請先跑 bootstrap.sh。\n' >&2
    return 1
fi
eval "$macmini_fnm_env"
fnm use "$node_default" || return
unset macmini_script macmini_shell macmini_fnm_env
