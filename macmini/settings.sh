#!/bin/bash
# bootstrap、check 和登入後的 shell 共用這份 PATH 與 Node 版本。
if [[ "$(uname -s)" = Darwin ]]; then
    export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/opt/homebrew/opt/python@3.12/libexec/bin:$HOME/.local/bin:$PATH"
fi
node_default=24.13.1
node_versions=(20 22 "$node_default")
