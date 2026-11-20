#!/usr/bin/env bash
set -euo pipefail

# Run as the jcv-code-dev user that owns the installed units.
timer=jcv-ci-wake.timer
service=jcv-ci-wake.service
unit_dir=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
unit_file=$unit_dir/$timer
snapshot=$unit_dir/../ops30-ci-wake-backup
scratch=

fail() {
    printf 'OPS-30: %s\n' "$*" >&2
    exit 1
}

systemd() { systemctl --user "$@"; }

property() { systemd show "$1" --property="$2" --value; }

timer_state() {
    local enabled active
    enabled=$(property "$timer" UnitFileState) || return
    active=$(property "$timer" ActiveState) || return
    printf '%s:%s\n' "$enabled" "$active"
}

supported_state() {
    case "$1" in
        enabled:active|enabled:inactive|disabled:active|disabled:inactive) return 0 ;;
        *) return 1 ;;
    esac
}

local_timer() {
    [[ -f "$unit_file" && ! -L "$unit_file" && $(property "$timer" FragmentPath) == "$unit_file" ]]
}

disk_masked() { [[ -L "$unit_file" && $(readlink -- "$unit_file") == /dev/null ]]; }

masked_and_quiet() {
    disk_masked && [[ $(timer_state) == masked:inactive && $(property "$timer" LoadState) == masked ]] || return 1
    case "$(property "$service" ActiveState)" in
        inactive|failed) return 0 ;;
        *) return 1 ;;
    esac
}

new_scratch() {
    scratch=$(mktemp -d "$unit_dir/../.ops30-ci-wake.XXXXXXXX")
}

cleanup_scratch() {
    if [[ -n "$scratch" ]]; then
        rm -rf -- "$scratch"
    fi
}

check() {
    systemd show "$timer" "$service" -p Id -p LoadState -p ActiveState -p SubState \
        -p UnitFileState -p FragmentPath -p LastTriggerUSec -p NextElapseUSecMonotonic \
        -p Result -p ExecMainStatus -p ExecMainExitTimestamp
    systemd list-timers --all --no-pager "$timer"
    printf 'rollback_snapshot=%s\n' "$([[ -d "$snapshot" ]] && printf present || printf absent)"
    printf 'CHECK_OK\n'
}

save_snapshot() {
    local baseline
    baseline=$(timer_state)
    supported_state "$baseline" || fail "unsupported initial timer state: $baseline"
    local_timer || fail 'expected the installed regular user timer file'
    new_scratch
    cp -p -- "$unit_file" "$scratch/timer"
    printf '%s\n' "$baseline" > "$scratch/baseline"
    mv -T -- "$scratch" "$snapshot"
    scratch=
}

load_snapshot() {
    [[ -d "$snapshot" && ! -L "$snapshot" ]] || fail 'expected a local rollback snapshot'
    [[ -f "$snapshot/timer" && ! -L "$snapshot/timer" && -f "$snapshot/baseline" && ! -L "$snapshot/baseline" ]] \
        || fail 'rollback snapshot is incomplete'
    read -r baseline < "$snapshot/baseline"
    supported_state "$baseline" || fail 'invalid saved timer state'
}

require_original_timer() {
    if [[ ! -f "$unit_file" || -L "$unit_file" ]] || ! cmp -s -- "$unit_file" "$snapshot/timer"; then
        fail 'timer file changed outside OPS-30; inspect before continuing'
    fi
}

apply() {
    local baseline
    if [[ ! -e "$snapshot" && ! -L "$snapshot" ]]; then
        save_snapshot
    fi
    load_snapshot
    if ! masked_and_quiet; then
        if ! disk_masked && [[ -e "$unit_file" || -L "$unit_file" ]]; then
            require_original_timer
            # disable needs the original [Install] section to remove the boot link.
            systemd stop "$timer" "$service"
            systemd disable "$timer"
            rm -- "$unit_file"
        fi
        if ! disk_masked; then
            systemd mask "$timer"
        fi
        systemd daemon-reload
        if ! masked_and_quiet; then
            systemd stop "$timer" "$service"
        fi
    fi
    masked_and_quiet || fail 'persistent mask and stopped units did not read back; keep the snapshot and inspect'
    printf 'APPLY_OK timer=masked:inactive\n'
}

rollback() {
    local baseline current
    if [[ ! -e "$snapshot" && ! -L "$snapshot" ]]; then
        current=$(timer_state)
        if ! supported_state "$current" || ! local_timer; then
            fail 'no rollback snapshot for this timer state'
        fi
        printf 'ROLLBACK_OK timer=%s snapshot=absent\n' "$current"
        return
    fi
    load_snapshot
    if disk_masked || [[ ! -e "$unit_file" && ! -L "$unit_file" ]]; then
        new_scratch
        cp -p -- "$snapshot/timer" "$scratch/timer"
        mv -Tf -- "$scratch/timer" "$unit_file"
    else
        require_original_timer
        new_scratch
    fi
    systemd daemon-reload
    local_timer || fail 'restored timer is not the effective unit; keep the snapshot and inspect'
    current=$(timer_state)
    if [[ ${current%:*} != "${baseline%:*}" ]]; then
        if [[ $baseline == enabled:* ]]; then
            systemd enable "$timer"
        else
            systemd disable "$timer"
        fi
    fi
    current=$(timer_state)
    if [[ ${current#*:} != "${baseline#*:}" ]]; then
        if [[ $baseline == *:active ]]; then
            systemd start "$timer"
        else
            systemd stop "$timer"
        fi
    fi
    if [[ $(timer_state) != "$baseline" ]] || ! local_timer; then
        fail 'original timer state did not read back; keep the snapshot and inspect'
    fi
    mv -T -- "$snapshot" "$scratch/completed"
    printf 'ROLLBACK_OK timer=%s\n' "$baseline"
}

case "${1:-}" in
    --check) [[ $# == 1 ]] || fail 'usage: --check'; check; exit ;;
    --apply) [[ $# == 2 && $2 == --yes ]] || fail '--apply requires --yes' ;;
    --rollback) [[ $# == 1 ]] || fail 'usage: --rollback' ;;
    *) fail 'usage: --check | --apply --yes | --rollback' ;;
esac

umask 077
[[ -d "$unit_dir" && ! -L "$unit_dir" ]] || fail 'expected the local systemd user unit directory'
# Lock the existing directory so a concurrent OPS-30 invocation cannot race a snapshot.
exec {lock_fd}<"$unit_dir"
flock -n "$lock_fd" || fail 'another OPS-30 operation is running'
trap cleanup_scratch EXIT

case "$1" in
    --apply) apply ;;
    --rollback) rollback ;;
esac
