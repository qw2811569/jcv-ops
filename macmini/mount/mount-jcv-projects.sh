#!/bin/bash
# mac-mini 開機登入後自動掛載外接 SSD（T7 Shield 上的 sparsebundle）。
# 必須安裝於內碟正式路徑（~/.local/libexec/jcv/mount-jcv-projects.sh），不可放 SSD 避免循環依賴。
set -u

JCV_PROJECTS_BUNDLE="${JCV_PROJECTS_BUNDLE:-/Volumes/T7 Shield/JCV-Projects.sparsebundle}"
JCV_ARCHIVE_BUNDLE="${JCV_ARCHIVE_BUNDLE:-/Volumes/T7 Shield/JCV-Archive.sparsebundle}"
JCV_PROJECTS_MOUNT="${JCV_PROJECTS_MOUNT:-/Volumes/JCV-Projects}"
JCV_ARCHIVE_MOUNT="${JCV_ARCHIVE_MOUNT:-/Volumes/JCV-Archive}"
JCV_IMAP_RECOVERY_MOUNT="${JCV_IMAP_RECOVERY_MOUNT:-/Volumes/jcv-imap-recovery}"
JCV_MOUNT_MAX_ATTEMPTS="${JCV_MOUNT_MAX_ATTEMPTS:-60}"
JCV_MOUNT_SLEEP_SECONDS="${JCV_MOUNT_SLEEP_SECONDS:-10}"
JCV_MOUNT_BIN="${JCV_MOUNT_BIN:-/sbin/mount}"
JCV_HDIUTIL_BIN="${JCV_HDIUTIL_BIN:-/usr/bin/hdiutil}"
JCV_OSASCRIPT_BIN="${JCV_OSASCRIPT_BIN:-/usr/bin/osascript}"
JCV_PYTHON_BIN="${JCV_PYTHON_BIN:-/usr/bin/python3}"
JCV_MOUNT_ENV_FILE="${JCV_MOUNT_ENV_FILE:-$HOME/.config/jcv/portfolio-dashboard/portfolio-runtime.env}"
JCV_MOUNT_STATE_DIR="${JCV_MOUNT_STATE_DIR:-$HOME/Library/Logs/jcv-mount}"
JCV_MOUNT_THROTTLE_SECONDS="${JCV_MOUNT_THROTTLE_SECONDS:-21600}"
TELEGRAM_API_BASE="${TELEGRAM_API_BASE:-https://api.telegram.org}"
JCV_MOUNT_HOST_LABEL="${JCV_MOUNT_HOST_LABEL:-mac-mini}"
JCV_MOUNT_NOW_EPOCH="${JCV_MOUNT_NOW_EPOCH:-}"
JCV_MOUNT_DRY_RUN="${JCV_MOUNT_DRY_RUN:-0}"

usage() {
  cat <<'EOF'
Usage: mount-jcv-projects.sh [--dry-run] [--help]
  --dry-run   唯讀檢查目前掛載狀態、sparsebundle 目錄與 Telegram env 鍵名存在性；不呼叫 hdiutil、不寫狀態、不發通知。
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run)
      JCV_MOUNT_DRY_RUN=1
      shift
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      printf '%s ERROR: unknown option: %s\n' "$(date '+%F %T')" "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

log_line() {
  printf '%s %s\n' "$(date '+%F %T')" "$1"
}

is_mounted() {
  local target="$1"
  local mount_out=""
  local line=""
  mount_out="$("$JCV_MOUNT_BIN" 2>/dev/null)" || return 1
  while IFS= read -r line; do
    case "$line" in
      *" on ${target} ("*)
        return 0
        ;;
    esac
  done <<EOF
$mount_out
EOF
  return 1
}

mount_archive() {
  if is_mounted "$JCV_ARCHIVE_MOUNT"; then
    log_line "archive already mounted ($JCV_ARCHIVE_MOUNT)"
    return 0
  fi
  if [ -d "$JCV_ARCHIVE_BUNDLE" ]; then
    if "$JCV_HDIUTIL_BIN" attach -nobrowse "$JCV_ARCHIVE_BUNDLE"; then
      log_line "archive mounted ($JCV_ARCHIVE_MOUNT)"
    else
      log_line "archive attach failed (non-fatal): $JCV_ARCHIVE_BUNDLE"
    fi
  else
    log_line "archive bundle not found (non-fatal): $JCV_ARCHIVE_BUNDLE"
  fi
  return 0
}

report_imap_recovery_status() {
  if is_mounted "$JCV_IMAP_RECOVERY_MOUNT"; then
    log_line "jcv-imap-recovery: mounted ($JCV_IMAP_RECOVERY_MOUNT)"
    return 0
  fi
  log_line "jcv-imap-recovery: unmounted; encrypted volume requires manual mount for tw.jcv.imap-backup"
  return 1
}

run_python_helper() {
  "$JCV_PYTHON_BIN" -I - \
    "$1" \
    "$2" \
    "$3" \
    "$4" \
    "$5" \
    "$JCV_MOUNT_ENV_FILE" \
    "$JCV_MOUNT_STATE_DIR" \
    "$JCV_MOUNT_THROTTLE_SECONDS" \
    "$TELEGRAM_API_BASE" \
    "$JCV_MOUNT_HOST_LABEL" \
    "$JCV_OSASCRIPT_BIN" \
    "$JCV_MOUNT_NOW_EPOCH" \
    "$JCV_PROJECTS_MOUNT" \
    "$JCV_ARCHIVE_MOUNT" \
    "$JCV_IMAP_RECOVERY_MOUNT" \
    "$JCV_PROJECTS_BUNDLE" <<'PY'
import datetime
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import urllib.parse

ACTION = sys.argv[1]
REASON = sys.argv[2]
PROJECTS_MOUNTED = sys.argv[3] == "1"
ARCHIVE_MOUNTED = sys.argv[4] == "1"
RECOVERY_MOUNTED = sys.argv[5] == "1"
ENV_FILE = sys.argv[6]
STATE_DIR = sys.argv[7]
THROTTLE_SECONDS = int(sys.argv[8])
API_BASE = sys.argv[9]
HOST_LABEL = sys.argv[10]
OSASCRIPT_BIN = sys.argv[11]
NOW_EPOCH_RAW = sys.argv[12]
PROJECTS_MOUNT = sys.argv[13]
ARCHIVE_MOUNT = sys.argv[14]
RECOVERY_MOUNT = sys.argv[15]
PROJECTS_BUNDLE = sys.argv[16]

ISSUE_KEY = "mount:jcv-projects:failed"
IMAP_KEY = "imap_recovery_unmounted"
TELEGRAM_KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_ALERT_ENABLED")
TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*?)\s*$")
MAX_TELEGRAM_TEXT = 3900
MAX_TELEGRAM_RESPONSE = 64 * 1024


def now_epoch():
    if NOW_EPOCH_RAW:
        return int(NOW_EPOCH_RAW)
    return int(datetime.datetime.now(datetime.timezone.utc).timestamp())


def format_utc(epoch_val):
    return datetime.datetime.fromtimestamp(epoch_val, tz=datetime.timezone.utc).isoformat(timespec="seconds")


def parse_env_value(raw_val):
    val = raw_val.strip()
    if len(val) >= 2 and val[0] in ("'", '"'):
        quote = val[0]
        end = val.find(quote, 1)
        if end != -1:
            trailing = val[end + 1:].strip()
            if not trailing or trailing.startswith("#"):
                return val[1:end]
    return val.split("#", 1)[0].strip()


def read_telegram_env(env_file):
    path = Path(os.path.expanduser(env_file))
    found = {k: "" for k in TELEGRAM_KEYS}
    if not path.exists():
        return {
            "status": "missing",
            "enabled": False,
            "token": "",
            "chat_id": "",
            "env_exists": False,
            "missing_keys": list(TELEGRAM_KEYS),
        }
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {
            "status": "unreadable",
            "enabled": False,
            "token": "",
            "chat_id": "",
            "env_exists": True,
            "missing_keys": list(TELEGRAM_KEYS),
        }
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = ENV_LINE_RE.match(raw_line)
        if not match:
            continue
        key, raw_val = match.group(1), match.group(2)
        if key in found:
            found[key] = parse_env_value(raw_val)
    enabled = found["TELEGRAM_ALERT_ENABLED"].strip().lower() in TRUTHY_VALUES
    missing = [k for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not found[k]]
    return {
        "status": "ok",
        "enabled": enabled,
        "token": found["TELEGRAM_BOT_TOKEN"],
        "chat_id": found["TELEGRAM_CHAT_ID"],
        "env_exists": True,
        "missing_keys": missing,
    }


def send_telegram(api_base, token, chat_id, text, timeout=10.0):
    if not token or not chat_id:
        return {"ok": False, "error": "MISSING_CREDENTIALS"}
    parsed = urllib.parse.urlsplit(api_base)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return {"ok": False, "error": "INVALID_API_BASE"}
    if parsed.scheme == "http" and parsed.hostname not in LOOPBACK_HOSTS:
        return {"ok": False, "error": "INVALID_API_BASE"}
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return {"ok": False, "error": "INVALID_API_BASE"}
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    req_path = f"{parsed.path.rstrip('/')}/bot{token}/sendMessage"
    payload = json.dumps(
        {"chat_id": chat_id, "text": text[:MAX_TELEGRAM_TEXT], "disable_web_page_preview": True},
        ensure_ascii=False,
    ).encode("utf-8")
    conn = None
    try:
        conn = conn_cls(parsed.hostname, port, timeout=timeout)
        conn.request(
            "POST",
            req_path,
            body=payload,
            headers={"Content-Type": "application/json; charset=utf-8", "Connection": "close"},
        )
        resp = conn.getresponse()
        raw = resp.read(MAX_TELEGRAM_RESPONSE + 1)
        if len(raw) > MAX_TELEGRAM_RESPONSE:
            return {"ok": False, "error": "RESPONSE_TOO_LARGE"}
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {"ok": False, "error": f"HTTP_{resp.status}_INVALID_JSON"}
        if resp.status == 200 and isinstance(body, dict) and body.get("ok") is True:
            return {"ok": True, "status": 200}
        return {"ok": False, "error": f"HTTP_{resp.status}_API_NOT_OK"}
    except (TimeoutError, socket.timeout):
        return {"ok": False, "error": "TIMEOUT"}
    except (OSError, http.client.HTTPException):
        return {"ok": False, "error": "NETWORK_ERROR"}
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def send_osascript(title, body):
    if not OSASCRIPT_BIN or not os.path.exists(OSASCRIPT_BIN):
        return False
    try:
        res = subprocess.run(
            [
                OSASCRIPT_BIN,
                "-e",
                "on run argv",
                "-e",
                "display notification (item 1 of argv) with title (item 2 of argv) sound name \"Basso\"",
                "-e",
                "end run",
                "--",
                body[:500],
                title[:100],
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def dispatch_telegram(tg_env, text):
    if tg_env["status"] != "ok":
        return False, f"env_{tg_env['status']}"
    if not tg_env["enabled"]:
        return True, "disabled"
    if tg_env["missing_keys"]:
        return False, "missing_credentials"
    res = send_telegram(API_BASE, tg_env["token"], tg_env["chat_id"], text)
    ok = bool(res.get("ok"))
    return ok, ("sent" if ok else res.get("error", "FAILED"))


def load_state(state_path):
    default = {
        "schema": "jcv.mount-state/v1",
        "active_issues": {},
        "pending_recoveries": {},
        "volumes": {},
    }
    if not state_path.exists():
        return default
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return default
    if not isinstance(data, dict):
        return default
    return {
        "schema": "jcv.mount-state/v1",
        "active_issues": data.get("active_issues") if isinstance(data.get("active_issues"), dict) else {},
        "pending_recoveries": data.get("pending_recoveries") if isinstance(data.get("pending_recoveries"), dict) else {},
        "volumes": data.get("volumes") if isinstance(data.get("volumes"), dict) else {},
    }


def save_state(state_dir, state_path, state):
    state_dir.mkdir(parents=True, exist_ok=True)
    temp = state_dir / f".mount-state.{os.getpid()}.tmp"
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
            stream.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    finally:
        os.close(fd)
    os.chmod(str(temp), 0o600)
    os.replace(str(temp), str(state_path))


tg_env = read_telegram_env(ENV_FILE)

if ACTION == "dry-run":
    bundle_exists = os.path.isdir(PROJECTS_BUNDLE)
    report = {
        "schema": "jcv.mount-dry-run/v1",
        "host": HOST_LABEL,
        "volumes": {
            "jcv_projects": {"path": PROJECTS_MOUNT, "mounted": PROJECTS_MOUNTED, "bundle_exists": bundle_exists},
            "jcv_archive": {"path": ARCHIVE_MOUNT, "mounted": ARCHIVE_MOUNTED},
            "jcv_imap_recovery": {"path": RECOVERY_MOUNT, "mounted": RECOVERY_MOUNTED},
        },
        "telegram": {
            "env_status": tg_env["status"],
            "env_exists": tg_env["env_exists"],
            "enabled": tg_env["enabled"],
            "credentials_present": len(tg_env["missing_keys"]) == 0,
            "missing_keys": tg_env["missing_keys"],
        },
    }
    print(json.dumps(report, ensure_ascii=False))
    sys.exit(0)

epoch = now_epoch()
now_utc = format_utc(epoch)
state_dir = Path(os.path.expanduser(STATE_DIR))
state_path = state_dir / "mount-state.json"
state = load_state(state_path)
active = dict(state["active_issues"])
pending = dict(state["pending_recoveries"])

volumes_info = {
    "jcv_projects": {"path": PROJECTS_MOUNT, "mounted": PROJECTS_MOUNTED},
    "jcv_archive": {"path": ARCHIVE_MOUNT, "mounted": ARCHIVE_MOUNTED},
    "jcv_imap_recovery": {"path": RECOVERY_MOUNT, "mounted": RECOVERY_MOUNTED},
}

if ACTION not in ("ok", "failed"):
    print(f"mount-jcv-projects: unknown helper action {ACTION}", file=sys.stderr)
    sys.exit(2)


def previous_issue(key):
    return active[key] if isinstance(active.get(key), dict) else {}


def boot_session():
    if "JCV_MOUNT_BOOT_SESSION" in os.environ:
        return os.environ["JCV_MOUNT_BOOT_SESSION"]
    try:
        return subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
            stderr=subprocess.DEVNULL, text=True, timeout=5,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


# 同輪兩卷有變化時合併通知，各自保留告警與恢復狀態。
alerts = {}
recoveries = set()
messages = []
desktop = []
prev = previous_issue(ISSUE_KEY)
last = prev.get("last_notified_epoch")
if ACTION == "failed":
    pending.pop(ISSUE_KEY, None)
    if isinstance(last, int) and not isinstance(last, bool) and 0 <= epoch - last < THROTTLE_SECONDS:
        active[ISSUE_KEY].update(reason=REASON, last_seen_utc=now_utc)
        print(f"mount-jcv-projects: alert suppressed within {THROTTLE_SECONDS}s throttle window")
    else:
        alerts[ISSUE_KEY] = REASON
        reason_text = "T7 Shield 或 sparsebundle 不在" if REASON == "bundle_not_found" else "hdiutil attach 失敗"
        messages.append(f"[告警] {HOST_LABEL} 外接 SSD {PROJECTS_MOUNT} 掛載失敗 ({REASON}) @ {now_utc}\n"
                        f"- 原因：{reason_text}")
        desktop.append(f"JCV-Projects 沒掛上（{reason_text}）")
else:
    active.pop(ISSUE_KEY, None)
    if last is not None or ISSUE_KEY in pending:
        recoveries.add(ISSUE_KEY)
        messages.append(f"[恢復] {HOST_LABEL} 外接 SSD {PROJECTS_MOUNT} 已恢復掛載 @ {now_utc}\n"
                        f"- {ARCHIVE_MOUNT}: {'已掛載' if ARCHIVE_MOUNTED else '未掛載'}")
        desktop.append("JCV-Projects 已恢復掛載")

imap = previous_issue(IMAP_KEY)
if not RECOVERY_MOUNTED:
    pending.pop(IMAP_KEY, None)
    # 登入後若沒再跑過腳本，可能漏掉上次手動掛回。新開機要重新提醒。
    session = boot_session()
    if session and imap.get("boot_session") and session != imap["boot_session"]:
        active.pop(IMAP_KEY)
        imap = {}
    # 加密卷需手動解鎖。同一次未掛載即使超過 SSD 的節流時間也不重發。
    if imap.get("last_notified_epoch") is None:
        alerts[IMAP_KEY] = IMAP_KEY
        warning = "加密卷沒掛，帳本備份會停；要本人用密碼掛上"
        messages.append(f"[告警] {HOST_LABEL} {RECOVERY_MOUNT} {warning} @ {now_utc}")
        if not imap:
            desktop.append(warning)
    else:
        imap["last_seen_utc"] = now_utc
else:
    active.pop(IMAP_KEY, None)
    if imap:
        print(f"mount-jcv-projects: {RECOVERY_MOUNT} 已恢復掛載 @ {now_utc}")
        desktop.append("帳本備份加密卷已恢復掛載")
    if imap.get("last_notified_epoch") is not None or IMAP_KEY in pending:
        recoveries.add(IMAP_KEY)
        messages.append(f"[恢復] {HOST_LABEL} {RECOVERY_MOUNT} 已恢復掛載 @ {now_utc}")

tg_status = "deduped" if active else "none"
if messages:
    if IMAP_KEY not in alerts and IMAP_KEY not in recoveries:
        messages.append(f"- {RECOVERY_MOUNT}: {'已掛載' if RECOVERY_MOUNTED else '未掛載（加密卷需手動掛載供 imap-backup）'}")
    delivered, tg_status = dispatch_telegram(tg_env, "\n".join(messages))
    print(f"mount-jcv-projects: telegram={tg_status}")
    for key, reason in alerts.items():
        prev = previous_issue(key)
        active[key] = {
            "reason": reason,
            "first_seen_utc": prev.get("first_seen_utc") or now_utc,
            "last_seen_utc": now_utc,
            "last_notified_epoch": epoch if delivered else prev.get("last_notified_epoch"),
            "last_notified_utc": now_utc if delivered else prev.get("last_notified_utc"),
            "notified_count": int(prev.get("notified_count", 0) or 0) + int(delivered),
        }
    for key in recoveries:
        if delivered:
            pending.pop(key, None)
        else:
            pending.setdefault(key, {"recovered_at_utc": now_utc, "recovered_epoch": epoch})

if desktop:
    send_osascript("外接硬碟", "；".join(desktop))
if not RECOVERY_MOUNTED:
    active[IMAP_KEY]["boot_session"] = session or imap.get("boot_session")

next_state = {
    "schema": "jcv.mount-state/v1",
    "updated_at_utc": now_utc,
    "last_outcome": ACTION,
    "volumes": volumes_info,
    "active_issues": active,
    "pending_recoveries": pending,
    "telegram_status": tg_status,
}
if ACTION == "failed":
    next_state["last_reason"] = REASON
try:
    save_state(state_dir, state_path, next_state)
except OSError as exc:
    print(f"mount-jcv-projects: could not save state: {type(exc).__name__}", file=sys.stderr)
PY
}

bool_flag() {
  if "$@"; then
    printf '1'
  else
    printf '0'
  fi
}

if [ "$JCV_MOUNT_DRY_RUN" = "1" ]; then
  proj_flag="$(bool_flag is_mounted "$JCV_PROJECTS_MOUNT")"
  arch_flag="$(bool_flag is_mounted "$JCV_ARCHIVE_MOUNT")"
  rec_flag="$(bool_flag is_mounted "$JCV_IMAP_RECOVERY_MOUNT")"
  run_python_helper "dry-run" "none" "$proj_flag" "$arch_flag" "$rec_flag" || exit 1
  if [ "$proj_flag" = "1" ] || [ -d "$JCV_PROJECTS_BUNDLE" ]; then
    exit 0
  fi
  log_line "dry-run FAILED: $JCV_PROJECTS_MOUNT not mounted and $JCV_PROJECTS_BUNDLE not found" >&2
  exit 1
fi

last_reason="bundle_not_found"
attempt=1
while [ "$attempt" -le "$JCV_MOUNT_MAX_ATTEMPTS" ]; do
  if is_mounted "$JCV_PROJECTS_MOUNT"; then
    log_line "already mounted ($JCV_PROJECTS_MOUNT)"
    mount_archive
    arch_flag="$(bool_flag is_mounted "$JCV_ARCHIVE_MOUNT")"
    if report_imap_recovery_status; then
      rec_flag="1"
    else
      rec_flag="0"
    fi
    run_python_helper "ok" "none" "1" "$arch_flag" "$rec_flag" || true
    exit 0
  fi

  if [ -d "$JCV_PROJECTS_BUNDLE" ]; then
    if "$JCV_HDIUTIL_BIN" attach -nobrowse "$JCV_PROJECTS_BUNDLE" && is_mounted "$JCV_PROJECTS_MOUNT"; then
      log_line "mounted ($JCV_PROJECTS_MOUNT)"
      mount_archive
      arch_flag="$(bool_flag is_mounted "$JCV_ARCHIVE_MOUNT")"
      if report_imap_recovery_status; then
        rec_flag="1"
      else
        rec_flag="0"
      fi
      run_python_helper "ok" "none" "1" "$arch_flag" "$rec_flag" || true
      exit 0
    fi
    last_reason="attach_failed"
  else
    last_reason="bundle_not_found"
  fi

  if [ "$attempt" -lt "$JCV_MOUNT_MAX_ATTEMPTS" ] && [ "$JCV_MOUNT_SLEEP_SECONDS" != "0" ]; then
    sleep "$JCV_MOUNT_SLEEP_SECONDS"
  fi
  attempt=$((attempt + 1))
done

log_line "FAILED ($last_reason): $JCV_PROJECTS_BUNDLE not mounted after $JCV_MOUNT_MAX_ATTEMPTS attempts"
arch_flag="$(bool_flag is_mounted "$JCV_ARCHIVE_MOUNT")"
if report_imap_recovery_status; then
  rec_flag="1"
else
  rec_flag="0"
fi
run_python_helper "failed" "$last_reason" "0" "$arch_flag" "$rec_flag"
exit 1
