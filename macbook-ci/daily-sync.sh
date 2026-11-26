#!/bin/bash
# Daily backup of the dev machine to ~/jcv-archive (run by launchd: ~/Library/LaunchAgents/local.jcv-archive-sync.plist).
# Incremental: rsync for home/app/local, tar --newer for /mnt/data. Skips if a run is still going.
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
LOCK=$HOME/jcv-archive/.daily-sync.lock
lock_log() { echo "$(date '+%F %T') $*"; }
lock_error() { lock_log "exit=75 cannot acquire daily-sync lock: $LOCK" >&2; exit 75; }
process_identity() { TZ=UTC0 LC_ALL=C /bin/ps -ww -p "$1" -o lstart= -o command=; }

daily_sync_command() {
  local command=$1 script=$2 shell option
  shell=${command%% *}
  [[ ${script##*/} == daily-sync.sh && ${shell##*/} == bash ]] || return 1
  command=${command#"$shell "}
  while [[ $command == [-+]* ]]; do
    option=${command%% *}
    command=${command#"$option "}
    [[ $option == -- ]] && break
    # Options taking operands (notably -c) are not script invocations here.
    [[ $option =~ ^[-+][abefhkmnptuvxBCHP]+$ ]] || return 1
  done
  [[ $command == "$script" || $command == "$script "* ]]
}

identity_command() {
  # lstart under LC_ALL=C is 24 characters, followed by padding and the command.
  local command=${1:24}
  printf '%s\n' "${command#"${command%%[![:space:]]*}"}"
}

live_owner() {
  local pid=$1 identity=$2 script=$3 current command
  [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
  current=$(process_identity "$pid") || return 1
  # The saved start time and command distinguish this run from a reused PID.
  [[ -z $identity || $current == "$identity" ]] || return 1
  command=$(identity_command "$current")
  if [[ -n $script ]]; then
    daily_sync_command "$command" "$script" || return 1
  else
    # Accept old records from the installed script or the same manual invocation.
    daily_sync_command "$command" "$0" ||
      daily_sync_command "$command" "$HOME/jcv-archive/daily-sync.sh" || return 1
  fi
}

# A boot stamp prevents locks left on disk across a reboot matching an old PGID.
boot_stamp() {
  if [[ -r /proc/sys/kernel/random/boot_id ]]; then
    cat /proc/sys/kernel/random/boot_id
  elif [[ -x /usr/sbin/sysctl ]]; then
    local value
    value=$(/usr/sbin/sysctl -n kern.boottime) || return 1
    [[ $value == *'}'* ]] || return 1
    printf '%s\n' "${value%%\}*}}"
  fi
}

group_has_workers() {
  local processes
  # Put the scanner outside the group so it cannot count itself as a worker.
  processes=$(LC_ALL=C exec /usr/bin/perl -MPOSIX=setpgid -e '
    defined(setpgid(0, 0)) or exit 2;
    exec "/bin/ps", "-ax", "-o", "pid=", "-o", "pgid=", "-o", "stat=" or exit 2;
  ') || return 2
  /usr/bin/awk -v group="$1" -v orphan_only="$2" '
    $2 == group && $3 !~ /^Z/ { if ($1 == group) leader=1; else worker=1 }
    END { exit(!(worker && (!orphan_only || !leader))) }
  ' <<< "$processes"
}

orphaned_backup() {
  local pid=$1 identity=$2 script=$3 command status
  [[ $pid =~ ^[1-9][0-9]*$ && -n $script ]] || return 1
  command=$(identity_command "$identity")
  daily_sync_command "$command" "$script" || return 1
  # A live but different leader means this ID was reused. Ignore zombies: they
  # cannot write and may linger after an interrupted backup (notably on Linux).
  group_has_workers "$pid" 1 && return 0
  status=$?
  [[ $status == 1 ]] || lock_error
  return 1
}

reap_staging() {
  local path name pid
  for path in "$LOCK".*.*; do
    [[ -d $path && ! -L $path ]] || continue
    name=${path#"$LOCK."}
    [[ $name =~ ^[1-9][0-9]*\.[[:alnum:]]{10}$ ]] || continue
    pid=${name%%.*}
    # Keep stages for any PID still present, even if that PID might be reused.
    /bin/ps -p "$pid" -o pid= >/dev/null 2>&1 && continue
    rm -f "$path/pid.$name" 2>/dev/null
    if rmdir "$path" 2>/dev/null; then
      lock_log "removed stale daily-sync staging directory (pid=$pid)"
    fi
  done
}

# A run owns its process group, even when invoked by a shell without job control.
# Workers inherit it, so its PGID (our PID) stays reserved if only we are killed.
pgid=$(/bin/ps -p "$$" -o pgid=) || lock_error
if [[ ${pgid//[[:space:]]/} != "$$" ]]; then
  exec /usr/bin/perl -MPOSIX=setpgid -e '
    defined(setpgid(0, 0)) or die "daily-sync: setpgid: $!\n";
    my $trace = shift;
    exec "/bin/bash", ($trace eq "yes" ? "-x" : ()), "--", @ARGV
      or die "daily-sync: exec bash: $!\n";
  ' "$( [[ $- == *x* ]] && echo yes )" "$0" "$@"
fi
set +m
reap_staging

# Publish an already populated directory in one rename (no mkdir-to-PID race).
# rename(2) cannot replace a nonempty directory. The unique PID filename lets
# delayed reapers remove only the generation they inspected, never a new owner.
stage=$(mktemp -d "$LOCK.$$.XXXXXXXXXX") || lock_error
marker=pid.$$.${stage##*.}
cleanup_lock() {
  if rm "$LOCK/$marker" 2>/dev/null; then
    rmdir "$LOCK" 2>/dev/null
  fi
  rm -f "$stage/$marker"
  rmdir "$stage" 2>/dev/null || :
}
trap cleanup_lock EXIT
identity=$(process_identity "$$") || lock_error
daily_sync_command "$(identity_command "$identity")" "$0" || lock_error
current_boot=$(boot_stamp) || current_boot=
# The script path denotes the process-group-aware record format.
printf '%s\n%s\n%s\n%s\n' "$$" "$identity" "$0" "$current_boot" >"$stage/$marker" || lock_error

acquired=0
for ((attempt=0; attempt<10; attempt++)); do
  [[ ! -L $LOCK ]] || lock_error
  if [[ ! -e $LOCK ]]; then
    # Use the system Perl for rename(2): mv would move stage *into* a racing lock.
    if /usr/bin/perl -e 'exit(!rename($ARGV[0], $ARGV[1]))' "$stage" "$LOCK"; then
      acquired=1
      break
    fi
    continue
  fi
  [[ -d $LOCK ]] || continue
  reaped=0
  for owner in "$LOCK"/pid.* "$LOCK"/pid; do
    [[ -f $owner && ! -L $owner ]] || continue
    pid= identity= script= boot=
    { IFS= read -r pid; IFS= read -r identity; IFS= read -r script; IFS= read -r boot; } 2>/dev/null <"$owner" || :
    if [[ -z $boot || -z $current_boot || $boot == "$current_boot" ]]; then
      if live_owner "$pid" "$identity" "$script"; then
        lock_log "exit=75 daily-sync already running (pid=$pid), skip"
        exit 75
      fi
      if orphaned_backup "$pid" "$identity" "$script"; then
        lock_log "exit=75 daily-sync backup workers still running (pgid=$pid), skip"
        exit 75
      fi
    fi
    if rm "$owner" 2>/dev/null; then
      reaped=1
      lock_log "cleared stale daily-sync lock (pid=${pid:-unknown})"
    fi
  done
  # Never remove recursively: another contender may have published its lock.
  if rmdir "$LOCK" 2>/dev/null && [[ $reaped == 0 ]]; then
    lock_log "removed stale empty daily-sync lock directory"
  fi
done
[[ $acquired == 1 ]] || lock_error

stop_backup() {
  local signal=$1 status=$2 scan
  # Ignore the signal sent back to this group leader, and keep the lock even
  # if a worker traps the signal or needs extra time to finish shutting down.
  trap '' TERM HUP INT
  kill -s "$signal" -- "-$$" 2>/dev/null || :
  while :; do
    group_has_workers "$$" 0
    scan=$?
    [[ $scan == 1 ]] && break
    sleep 0.2
  done
  exit "$status"
}
trap 'stop_backup TERM 143' TERM
trap 'stop_backup HUP 129' HUP
trap 'stop_backup INT 130' INT

LOG=$HOME/jcv-archive/logs/sync-$(date +%F).log
HOST=${SYNC_HOST:-jcv-code-dev}
# The Mac may have just woken up or lost its network: wait for dev, up to WAIT_TRIES x WAIT_SECS (default 12 x 5 min).
n=0
until ssh -o BatchMode=yes -o ConnectTimeout=15 "$HOST" true 2>>"$LOG"; do
  n=$((n+1))
  [ $n -ge "${WAIT_TRIES:-12}" ] && { echo "$(date '+%F %T') exit=75 dev unreachable after $n tries log=$LOG"; exit 75; }
  sleep "${WAIT_SECS:-300}"
done
# An explicit wait lets Bash run traps promptly. Bash starts asynchronous
# commands with SIGINT ignored, so restore the default before exec.
/usr/bin/perl -e '$SIG{INT} = "DEFAULT"; exec {$ARGV[0]} @ARGV or die "daily-sync: exec sync: $!\n"' \
  "$HOME/jcv-archive/sync-dev-data.sh" >>"$LOG" 2>&1 &
wait "$!"
rc=$?
echo "$(date '+%F %T') exit=$rc $(tail -1 "$LOG" | grep -o 'failed=.*') log=$LOG"
find "$HOME/jcv-archive/logs" -name 'sync-*.log' -mtime +30 -delete
exit $rc
