#!/bin/bash
shepherdr_python=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
# 新機安裝時可能還沒有外接碟。只有安裝包的檢查可用 Brewfile 提供的 Python。
if [[ ! -x "$shepherdr_python" ]]; then
    shepherdr_python=python3.13
fi
shepherdr_version=3.1.44
shepherdr_service=dev.shepherdr.service
shepherdr_service_sha=c2c0e25fab7704288830ff01ea7c5ec9cf8a0402e9da316da7139d7315f93a80
launchagents_dir="$HOME/Library/LaunchAgents"
shepherdr_plist="$launchagents_dir/$shepherdr_service.plist"
installer_state="$HOME/.local/share/jcv-macmini"
launchagents_baseline="$installer_state/launchagents-before"
shepherdr_installed="$installer_state/shepherdr-$shepherdr_version-installed"

shepherdr_install_paths_clear() {
    local path
    for path in "$HOME/.claude" "$HOME/.codex" "$HOME/Library" "$launchagents_dir"; do
        [[ ! -L "$path" ]] || return 1
    done
    for path in "$HOME/.claude/settings.json" "$HOME/.codex/hooks.json" "$shepherdr_plist"; do
        [[ ! -e "$path" && ! -L "$path" ]] || return 1
    done
}

shepherdr_loaded() {
    local uid
    [[ -f "$shepherdr_plist" && ! -L "$shepherdr_plist" ]] || return 1
    uid=$(id -u) || return 1
    launchctl print "gui/$uid/$shepherdr_service" >/dev/null 2>&1
}

shepherdr_version_matches() {
    local actual
    actual=$(shepherdr version 2>/dev/null) || return 1
    [[ "$actual" = "shepherdr $shepherdr_version" ]]
}

shepherdr_plist_matches() {
    [[ -f "$shepherdr_plist" && ! -L "$shepherdr_plist" && ! -L "$launchagents_dir" &&
       ! -L "$HOME/Library" ]] || return 1
    local bun
    bun=$(command -v bun) || return 1
    "$shepherdr_python" - "$shepherdr_plist" "$shepherdr_service" "$bun" "$shepherdr_service_sha" <<'PYTHON'
import hashlib
from pathlib import Path
import os
import plistlib
import sys

plist, label, bun, expected_sha = sys.argv[1:]
main = Path(os.environ["HOME"]).resolve() / ".local/share/shepherdr/service/main.ts"
try:
    with open(plist, "rb") as file:
        unit = plistlib.load(file)
    argv = unit.get("ProgramArguments", [])
    if (
        unit.get("Label") != label or "Program" in unit or len(argv) != 2
        or not isinstance(argv[0], str) or Path(argv[0]).resolve() != Path(bun).resolve()
        or argv[1] != str(main) or main.resolve() != main
        or unit.get("RunAtLoad") is not True or unit.get("KeepAlive") is not True
    ):
        sys.exit(1)
    sys.exit(hashlib.sha256(main.read_bytes()).hexdigest() != expected_sha)
except (OSError, ValueError, TypeError, AttributeError, plistlib.InvalidFileException):
    sys.exit(1)
PYTHON
}

shepherdr_managed_service() {
    [[ -f "$shepherdr_installed" && ! -L "$shepherdr_installed" ]] && shepherdr_plist_matches
}

shepherdr_home_matches() {
    # bootstrap.sh 會把任何非零回傳值解讀成家目錄不符。
    if ! command -v "$shepherdr_python" >/dev/null; then
        printf '找不到 %s，請先確認 Brewfile 的 Python 已安裝。\n' "$shepherdr_python" >&2
        exit 1
    fi
    "$shepherdr_python" -c '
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
    [[ -f "$record" && ! -L "$record" && -f "$HOME/.claude/settings.json" &&
       -f "$HOME/.codex/hooks.json" ]] || return 1
    # Only read the upstream installation receipt. Do not load the model settings files.
    local physical_home
    physical_home=$(cd -- "$HOME" && pwd -P) || return 1
    jq -e --arg home "$physical_home" --arg version "$shepherdr_version" '
        (.hooks // []) as $hooks |
        .root == $home and .version == $version and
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
        if [[ "$name" = "$shepherdr_service.plist" ]] && shepherdr_managed_service; then
            continue
        fi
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
    "$shepherdr_python" - <<'PYTHON'
import json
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
private = {
    "vault": ("vault.json", data / "secrets/vault.json"),
    "secret-remote": ("secret-remote", data / "secrets/remote"),
    "secret-drop": ("secret-drop", state / "secret-drop"),
    "secret-served": ("secret-served", state / "secret-served"),
    "browser": ("browser", state / "browser"),
    "service": ("shepherdr", state / "service"),
}

# A pending swap can copy a private backup even when the old path is absent.
journal = state / "migrate.json"
if os.path.lexists(journal):
    if journal.is_symlink() or not journal.is_file():
        sys.exit(1)
    try:
        with journal.open(encoding="utf-8") as stream:
            record = json.load(stream)
        backups = record.get("backups", {})
        phases = record.get("kinds", {})
        if not isinstance(backups, dict) or not isinstance(phases, dict):
            sys.exit(1)
    except (OSError, ValueError, AttributeError):
        sys.exit(1)
    if any(kind in backups or phases.get(kind) in ("copied", "renaming", "swapping")
           for kind in private):
        sys.exit(1)

for name, target in private.values():
    for old in (home / ".herdr" / name, home / ".herdr" / f"{name}.shep-link"):
        if os.path.lexists(old) and (
            not old.is_symlink() or os.path.realpath(old) != os.path.realpath(target)
        ):
            sys.exit(1)
    if os.path.lexists(f"{target}.partial"):
        sys.exit(1)
PYTHON
}
