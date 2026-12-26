#!/usr/bin/env python3
"""Independent watchdog for prod-watch (JO-60).

Runs from internal storage (~/.local/libexec/jcv/deadman.py) via launchd every
900 seconds. Must never import prod_watch/produce_check or touch external disks.
Standard library only; compatible with Python 3.9 and 3.14.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile

TAIPEI = timezone(timedelta(hours=8))
DEFAULT_LATEST = "~/Library/Logs/jiucai-disk-watch/latest.json"
DEFAULT_STATE_DIR = "~/Library/Logs/jcv-prod-watch-deadman"
DEFAULT_ENV_FILE = "~/.config/jcv/portfolio-dashboard/portfolio-runtime.env"
DEFAULT_API_BASE = "https://api.telegram.org"
TELEGRAM_KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_ALERT_ENABLED")
TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_LATEST_BYTES = 16 * 1024 * 1024
MAX_STATE_BYTES = 1024 * 1024
MAX_TELEGRAM_TEXT = 3900
MAX_TELEGRAM_RESPONSE = 64 * 1024
SYSCTL_BIN = "/usr/sbin/sysctl"
SYSCTL_SEC_RE = re.compile(r"sec\s*=\s*(\d+)")
STATE_FILENAME = "state.json"


def _expand(raw: str) -> Path:
    return Path(os.path.expanduser(raw))


def _reject_constant(_: str) -> None:
    raise ValueError("INVALID_JSON_CONSTANT")


def _parse_env_value(raw_val: str) -> str:
    val = raw_val.strip()
    if len(val) >= 2 and val[0] in ("'", '"'):
        quote = val[0]
        end = val.find(quote, 1)
        if end != -1:
            trailing = val[end + 1 :].strip()
            if not trailing or trailing.startswith("#"):
                return val[1:end]
    return val.split("#", 1)[0].strip()


def read_telegram_env(env_file: str) -> dict:
    """Read ONLY TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_ALERT_ENABLED."""
    path = _expand(env_file)
    found = {key: "" for key in TELEGRAM_KEYS}
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {
            "status": "missing",
            "enabled": False,
            "token": "",
            "chat_id": "",
            "env_exists": False,
            "missing_keys": list(TELEGRAM_KEYS),
        }
    except OSError:
        return {
            "status": "unreadable",
            "enabled": False,
            "token": "",
            "chat_id": "",
            "env_exists": True,
            "missing_keys": list(TELEGRAM_KEYS),
        }
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return {
                    "status": "unreadable",
                    "enabled": False,
                    "token": "",
                    "chat_id": "",
                    "env_exists": True,
                    "missing_keys": list(TELEGRAM_KEYS),
                }
            lines = stream.read().splitlines()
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
        if key not in found:
            continue
        found[key] = _parse_env_value(raw_val)

    enabled = found["TELEGRAM_ALERT_ENABLED"].strip().lower() in TRUTHY_VALUES
    missing = [key for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not found[key]]
    return {
        "status": "ok",
        "enabled": enabled,
        "token": found["TELEGRAM_BOT_TOKEN"],
        "chat_id": found["TELEGRAM_CHAT_ID"],
        "env_exists": True,
        "missing_keys": missing,
    }


def send_telegram(api_base: str, token: str, chat_id: str, text: str, timeout: float = 10.0) -> dict:
    """Send one Telegram Bot API message without ever leaking token or chat_id."""
    if not token or not chat_id:
        return {"ok": False, "error": "MISSING_CREDENTIALS"}
    try:
        parsed = _parse_api_base(api_base)
    except ValueError:
        return {"ok": False, "error": "INVALID_API_BASE"}
    scheme, host, port, base_path = parsed
    conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    req_path = f"{base_path}/bot{token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": text[:MAX_TELEGRAM_TEXT],
            "disable_web_page_preview": True,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    conn = None
    try:
        conn = conn_cls(host, port, timeout=float(timeout))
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
    except (OSError, http.client.HTTPException, ValueError):
        return {"ok": False, "error": "NETWORK_ERROR"}
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def _parse_api_base(api_base: str) -> tuple:
    import urllib.parse

    parsed = urllib.parse.urlsplit(api_base)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("INVALID_API_BASE")
    if parsed.scheme == "http" and parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError("INVALID_API_BASE")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return parsed.scheme, parsed.hostname, port, parsed.path.rstrip("/")


def dispatch_telegram(tg_env: dict, api_base: str, text: str, timeout: float = 10.0) -> tuple:
    if tg_env["status"] != "ok":
        return False, f"env_{tg_env['status']}"
    if not tg_env["enabled"]:
        return False, "disabled"
    if tg_env["missing_keys"]:
        return False, "missing_credentials"
    res = send_telegram(api_base, tg_env["token"], tg_env["chat_id"], text, timeout=timeout)
    ok = bool(res.get("ok"))
    return ok, ("sent" if ok else str(res.get("error", "FAILED")))


def parse_iso_tz(value: str) -> datetime:
    if not isinstance(value, str) or len(value) < 16:
        raise ValueError("invalid timestamp")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    normalized = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), normalized)
    normalized = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", normalized)
    stamp = datetime.fromisoformat(normalized)
    if stamp.tzinfo is None:
        raise ValueError("timestamp missing timezone")
    return stamp.astimezone(timezone.utc)


def _format_taipei(dt_utc: datetime) -> str:
    return dt_utc.astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M:%S")


def _default_sysctl(key: str) -> str:
    try:
        proc = subprocess.run(
            [SYSCTL_BIN, key],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout


def _parse_sysctl_sec(output: str) -> int:
    if not isinstance(output, str):
        return 0
    match = SYSCTL_SEC_RE.search(output)
    if not match:
        return 0
    try:
        value = int(match.group(1))
    except ValueError:
        return 0
    return value if value > 0 else 0


def in_grace_period(now_utc: datetime, grace_minutes: float, sysctl_fn=None) -> tuple:
    reader = sysctl_fn or _default_sysctl
    now_ts = now_utc.timestamp()
    grace_sec = max(0.0, float(grace_minutes) * 60.0)
    if grace_sec <= 0:
        return False, ""
    for key, label in (("kern.boottime", "boot"), ("kern.waketime", "wake")):
        sec = _parse_sysctl_sec(reader(key))
        if sec <= 0:
            continue
        elapsed = now_ts - sec
        if 0 <= elapsed < grace_sec:
            return True, label
    return False, ""


def _read_regular_bytes(path: Path, max_bytes: int) -> bytes:
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= max_bytes:
            raise ValueError("invalid file")
        raw = stream.read(info.st_size)
        if len(raw) != info.st_size:
            raise ValueError("short read")
        return raw


def check_latest(
    latest_path: Path,
    now_utc: datetime,
    max_age_minutes: float = 45.0,
    future_skew_minutes: float = 5.0,
) -> dict:
    try:
        raw = _read_regular_bytes(latest_path, MAX_LATEST_BYTES)
    except FileNotFoundError:
        return {
            "healthy": False,
            "reason": "missing",
            "last_at_utc": None,
            "message": "巡檢停了，最後一次是 不明（檔案不存在）",
        }
    except (OSError, ValueError):
        return {
            "healthy": False,
            "reason": "corrupt",
            "last_at_utc": None,
            "message": "巡檢停了，最後一次是 不明（檔案損壞）",
        }
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        if not isinstance(doc, dict):
            raise ValueError("not object")
        last_utc = parse_iso_tz(doc.get("at_utc"))
        taipei_str = _format_taipei(last_utc)
        is_future = last_utc > now_utc + timedelta(minutes=future_skew_minutes)
        is_stale = now_utc - last_utc > timedelta(minutes=max_age_minutes)
    except (UnicodeDecodeError, ValueError, OverflowError, RecursionError):
        return {
            "healthy": False,
            "reason": "corrupt",
            "last_at_utc": None,
            "message": "巡檢停了，最後一次是 不明（檔案損壞）",
        }

    if is_future:
        return {
            "healthy": False,
            "reason": "future",
            "last_at_utc": last_utc.isoformat(),
            "message": f"巡檢停了，最後一次是 {taipei_str}（時間在未來，疑似損壞）",
        }
    if is_stale:
        return {
            "healthy": False,
            "reason": "stale",
            "last_at_utc": last_utc.isoformat(),
            "message": f"巡檢停了，最後一次是 {taipei_str}",
        }
    return {
        "healthy": True,
        "reason": "ok",
        "last_at_utc": last_utc.isoformat(),
        "message": f"巡檢恢復，最新一次是 {taipei_str}",
    }


def _load_state(state_path: Path) -> dict:
    try:
        raw = _read_regular_bytes(state_path, MAX_STATE_BYTES)
        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        if isinstance(data, dict) and isinstance(data.get("alerted"), bool):
            return data
    except (FileNotFoundError, OSError, UnicodeDecodeError, ValueError, RecursionError):
        pass
    return {"alerted": False}


def _save_state_atomic(state_dir: Path, state_path: Path, state: dict) -> None:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{state_path.name}-", dir=str(state_dir))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, str(state_path))
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _in_stateless_alert_window(
    now_utc: datetime,
    status: dict = None,
    max_age_minutes: float = 45.0,
) -> bool:
    """When state cannot be written, alert in the 09:00-09:14 Taipei window or on initial staleness.

    For stale latest.json (reason == 'stale'), also alert when age is within
    (max_age_minutes, max_age_minutes + 20] so a ~900s launchd schedule (which
    may drift to ~909s) never misses the initial alert even when the disk is
    full (at most 1-2 alerts).
    """
    now_tw = now_utc.astimezone(TAIPEI)
    if now_tw.hour == 9 and now_tw.minute < 15:
        return True
    if not isinstance(status, dict) or status.get("reason") != "stale":
        return False
    last_at_raw = status.get("last_at_utc")
    if not last_at_raw:
        return False
    try:
        last_utc = parse_iso_tz(last_at_raw)
    except ValueError:
        return False
    age = now_utc - last_utc
    return timedelta(minutes=max_age_minutes) < age <= timedelta(minutes=max_age_minutes + 20.0)


def run_check(
    latest_path: Path,
    state_dir: Path,
    env_file: str,
    api_base: str = DEFAULT_API_BASE,
    timeout: float = 10.0,
    max_age_minutes: float = 45.0,
    future_skew_minutes: float = 5.0,
    grace_minutes: float = 20.0,
    check_only: bool = False,
    now: datetime = None,
    sysctl_fn=None,
) -> dict:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    state_path = state_dir / STATE_FILENAME
    state = _load_state(state_path)
    status = check_latest(
        latest_path,
        now_utc,
        max_age_minutes=max_age_minutes,
        future_skew_minutes=future_skew_minutes,
    )
    grace, grace_reason = in_grace_period(now_utc, grace_minutes, sysctl_fn=sysctl_fn)

    action = "none"
    telegram_status = "none"
    next_alerted = bool(state.get("alerted", False))
    state_error = None
    can_write_state = True
    if not check_only:
        try:
            _save_state_atomic(state_dir, state_path, {"alerted": next_alerted})
        except OSError:
            can_write_state = False
            state_error = "STATE_WRITE_FAILED"

    if not status["healthy"]:
        if grace:
            action = "suppressed_grace"
        elif not can_write_state:
            if _in_stateless_alert_window(now_utc, status, max_age_minutes=max_age_minutes):
                action = "alert_stateless"
                tg_env = read_telegram_env(env_file)
                _, telegram_status = dispatch_telegram(
                    tg_env,
                    api_base,
                    status["message"] + "（狀態檔寫不進去，可能是內碟滿了）",
                    timeout=timeout,
                )
            else:
                action = "suppressed_state_error"
        elif not next_alerted:
            action = "alert"
            if check_only:
                telegram_status = "suppressed"
            else:
                tg_env = read_telegram_env(env_file)
                ok, telegram_status = dispatch_telegram(tg_env, api_base, status["message"], timeout=timeout)
                if ok:
                    next_alerted = True
    else:
        if next_alerted:
            if not can_write_state:
                action = "suppressed_state_error"
            else:
                action = "recover"
                if check_only:
                    telegram_status = "suppressed"
                else:
                    tg_env = read_telegram_env(env_file)
                    ok, telegram_status = dispatch_telegram(tg_env, api_base, status["message"], timeout=timeout)
                    if ok:
                        next_alerted = False

    if not check_only and can_write_state:
        next_state = {
            "alerted": next_alerted,
            "last_check_at_utc": now_utc.isoformat(),
            "last_reason": status["reason"],
            "last_at_utc": status["last_at_utc"],
            "last_action": action,
            "last_telegram": telegram_status,
        }
        try:
            _save_state_atomic(state_dir, state_path, next_state)
        except OSError:
            state_error = "STATE_WRITE_FAILED"

    result = {
        "schema": "jcv.prod-watch-deadman/v1",
        "checked_at_utc": now_utc.isoformat(),
        "healthy": status["healthy"],
        "reason": status["reason"],
        "last_at_utc": status["last_at_utc"],
        "grace": grace,
        "grace_reason": grace_reason or None,
        "alerted": next_alerted,
        "action": action,
        "telegram": telegram_status,
    }
    if state_error:
        result["state_error"] = state_error
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Independent watchdog for prod-watch")
    parser.add_argument("--latest", default=DEFAULT_LATEST)
    parser.add_argument("--state-dir", default=DEFAULT_STATE_DIR)
    parser.add_argument("--env-file", default=DEFAULT_ENV_FILE)
    parser.add_argument("--api-base", default=DEFAULT_API_BASE)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--max-age-minutes", type=float, default=45.0)
    parser.add_argument("--future-skew-minutes", type=float, default=5.0)
    parser.add_argument("--grace-minutes", type=float, default=20.0)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args(argv)

    result = run_check(
        latest_path=_expand(args.latest),
        state_dir=_expand(args.state_dir),
        env_file=args.env_file,
        api_base=args.api_base,
        timeout=args.timeout,
        max_age_minutes=args.max_age_minutes,
        future_skew_minutes=args.future_skew_minutes,
        grace_minutes=args.grace_minutes,
        check_only=args.check_only,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
