#!/bin/bash
clear_git_worktree_context() {
    unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY
    unset GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_GRAFT_FILE GIT_SHALLOW_FILE GIT_PREFIX
}

repo_root() {
    local target top origin
    [[ -d "$1" && ! -L "$1" ]] || return 1
    target=$(cd -- "$1" && pwd -P) || return 1
    top=$(git -C "$1" rev-parse --show-toplevel 2>/dev/null) || return 1
    top=$(cd -- "$top" && pwd -P) || return 1
    [[ "$top" = "$target" ]] || return 1
    git -C "$1" rev-parse --verify 'HEAD^{commit}' >/dev/null 2>&1 || return 1
    origin=$(git -C "$1" remote get-url origin 2>/dev/null) || return 1
    case "${origin%.git}" in
        "https://github.com/$2"|"git@github.com:$2"|"ssh://git@github.com/$2") return 0 ;;
    esac
    return 1
}
