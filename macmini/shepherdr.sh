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

shepherdr_home_matches() {
    python3.12 -c '
import os
import pwd
import sys

home = os.path.realpath(os.environ["HOME"])
account_home = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
sys.exit(home != account_home or not os.path.isdir(home))
' >/dev/null 2>&1
}

shepherdr_hooks_recorded() {
    local record="$HOME/.config/herdr-app/data/shepherdr/installed.json"
    [[ -f "$record" && -f "$HOME/.claude/settings.json" && -f "$HOME/.codex/hooks.json" ]] || return 1
    # Only read the upstream installation receipt. Do not load the model settings files.
    local physical_home
    physical_home=$(cd -- "$HOME" && pwd -P) || return 1
    jq -e --arg home "$physical_home" '
        (.hooks // []) as $hooks |
        .root == $home and (.version | type == "string") and
        all([".claude/settings.json", ".codex/hooks.json"][]; . as $file |
            any($hooks[]; .[0] == $file and .[1] == "SessionStart" and
                (.[2] | contains("/mods/chat/session-note.sh"))) and
            any($hooks[]; .[0] == $file and .[1] == "PermissionRequest" and
                (.[2] | contains("/mods/chat/ask-hook.sh")))
        )
    ' "$record" >/dev/null 2>&1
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

shepherdr_private_paths_safe() {
    # Match the pinned installer's layout. Its own compatibility links are resumable.
    python3.12 - <<'PYTHON'
import os
from pathlib import Path
import sys

home = Path(os.environ["HOME"])

def absolute_env(name):
    value = Path(os.environ.get(name, ""))
    return value if value.is_absolute() else None

base = absolute_env("SHEPHERDR_HOME")
data = base / "data" if base else (absolute_env("XDG_DATA_HOME") or home / ".local/share") / "shepherdr"
state = base / "state" if base else (absolute_env("XDG_STATE_HOME") or home / ".local/state") / "shepherdr"
destinations = {
    "vault.json": data / "secrets/vault.json",
    "secret-remote": data / "secrets/remote",
    "secret-drop": state / "secret-drop",
    "secret-served": state / "secret-served",
    "browser": state / "browser",
    "shepherdr": state / "service",
}
for name, target in destinations.items():
    old = home / ".herdr" / name
    if os.path.lexists(old) and (
        not old.is_symlink() or os.path.realpath(old) != os.path.realpath(target)
    ):
        sys.exit(1)
PYTHON
}
