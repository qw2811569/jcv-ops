#!/bin/bash
shepherdr_service=dev.shepherdr.service
launchagents_dir="$HOME/Library/LaunchAgents"
installer_state="$HOME/.local/share/jcv-macmini"
launchagents_baseline="$installer_state/launchagents-before"

shepherdr_loaded() {
    local uid
    [[ -f "$launchagents_dir/$shepherdr_service.plist" ]] || return 1
    uid=$(id -u) || return 1
    launchctl print "gui/$uid/$shepherdr_service" >/dev/null 2>&1
}

launchagent_names() {
    local item
    for item in "$launchagents_dir"/* "$launchagents_dir"/.[!.]* "$launchagents_dir"/..?*; do
        [[ -e "$item" || -L "$item" ]] || continue
        printf '%s\0' "${item##*/}"
    done
}

remember_launchagents() {
    if [[ -f "$launchagents_baseline" ]]; then
        return
    fi
    local snapshot
    mkdir -p -m 700 -- "$installer_state"
    snapshot=$(mktemp "$installer_state/launchagents-before.XXXXXX")
    launchagent_names > "$snapshot"
    mv -n -- "$snapshot" "$launchagents_baseline"
    if [[ -e "$snapshot" ]]; then
        rm -f -- "$snapshot"
    fi
}

extra_launchagents() {
    [[ -r "$launchagents_baseline" ]] || return 2
    local name original present
    while IFS= read -r -d '' name; do
        [[ "$name" != "$shepherdr_service.plist" ]] || continue
        present=0
        while IFS= read -r -d '' original; do
            if [[ "$original" = "$name" ]]; then
                present=1
                break
            fi
        done < "$launchagents_baseline"
        if (( ! present )); then
            printf '%q\n' "$name"
        fi
    done < <(launchagent_names)
    return 0
}

legacy_shepherdr_data() {
    # 上游 installer 自帶舊格式遷移。只看名稱是否存在，勿讓安裝搬舊 vault 或 task browser。
    local name path
    for name in vault.json secret-remote secret-drop secret-served browser shepherdr; do
        path="$HOME/.herdr/$name"
        if [[ -e "$path" ]]; then
            return 0
        fi
    done
    return 1
}
