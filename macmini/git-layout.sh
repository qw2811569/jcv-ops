#!/bin/bash
repo_root() {
    local prefix origin
    [[ -d "$1" && ! -L "$1" ]] || return 1
    prefix=$(git -C "$1" rev-parse --show-prefix 2>/dev/null) || return 1
    [[ -z "$prefix" ]] || return 1
    git -C "$1" rev-parse --verify 'HEAD^{commit}' >/dev/null 2>&1 || return 1
    origin=$(git -C "$1" config --local --get remote.origin.url 2>/dev/null) || return 1
    case "${origin%.git}" in
        "https://github.com/$2"|"git@github.com:$2"|"ssh://git@github.com/$2") return 0 ;;
    esac
    return 1
}
