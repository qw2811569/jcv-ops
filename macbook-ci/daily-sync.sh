#!/bin/bash
# Daily backup of the dev machine to ~/jcv-archive (run by launchd: ~/Library/LaunchAgents/local.jcv-archive-sync.plist).
# Incremental: rsync for home/app/local, tar --newer for /mnt/data. Skips if a run is still going.
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
LOCK=$HOME/jcv-archive/.daily-sync.lock
lock_log() { echo "$(date '+%F %T') $*"; }
lock_error() { lock_log "exit=75 cannot acquire daily-sync lock: $LOCK" >&2; exit 75; }
process_identity() { TZ=UTC0 LC_ALL=C /bin/ps -ww -p "$1" -o lstart= -o command=; }

live_owner() {
  local pid=$1 identity=$2 current command
  [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
  current=$(process_identity "$pid") || return 1
  if [[ -n $identity ]]; then
    # The saved start time and command distinguish this run from a reused PID.
    [[ $current == "$identity" ]]
  else
    # Also accept a lock containing just a PID, but only for this backup script.
    command=$(LC_ALL=C /bin/ps -ww -p "$pid" -o command=) || return 1
    case $command in
      bash\ "$0"|*/bash\ "$0"|bash\ "$HOME/jcv-archive/daily-sync.sh"|*/bash\ "$HOME/jcv-archive/daily-sync.sh") return 0 ;;
    esac
    return 1
  fi
}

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
printf '%s\n%s\n' "$$" "$identity" >"$stage/$marker" || lock_error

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
    pid= identity=
    { IFS= read -r pid; IFS= read -r identity; } 2>/dev/null <"$owner" || :
    if live_owner "$pid" "$identity"; then
      lock_log "exit=75 daily-sync already running (pid=$pid), skip"
      exit 75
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
LOG=$HOME/jcv-archive/logs/sync-$(date +%F).log
HOST=${SYNC_HOST:-jcv-code-dev}
# The Mac may have just woken up or lost its network: wait for dev, up to WAIT_TRIES x WAIT_SECS (default 12 x 5 min).
n=0
until ssh -o BatchMode=yes -o ConnectTimeout=15 "$HOST" true 2>>"$LOG"; do
  n=$((n+1))
  [ $n -ge "${WAIT_TRIES:-12}" ] && { echo "$(date '+%F %T') exit=75 dev unreachable after $n tries log=$LOG"; exit 75; }
  sleep "${WAIT_SECS:-300}"
done
"$HOME/jcv-archive/sync-dev-data.sh" >>"$LOG" 2>&1
rc=$?
echo "$(date '+%F %T') exit=$rc $(tail -1 "$LOG" | grep -o 'failed=.*') log=$LOG"
find "$HOME/jcv-archive/logs" -name 'sync-*.log' -mtime +30 -delete
exit $rc
