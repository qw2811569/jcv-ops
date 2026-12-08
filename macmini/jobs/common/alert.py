#!/usr/bin/env python3
"""Shared alert, atomic JSON state, and strict env-file helpers for mac-mini ops jobs.

Uses Python standard library only. Never prints, logs, or hashes credential values.
"""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import secrets
import stat
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_ALERT_ENV = "~/.config/jcv-ops/alert.env"
TELEGRAM_API_DEFAULT = "https://api.telegram.org"
ALLOWED_ENV_KEYS = frozenset({
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "GITHUB_TOKEN",
    "GH_TOKEN",
})


class UnsafeEndpointError(ValueError):
    """Raised when an endpoint URL is not an approved production or loopback URL."""


class UnsafeEnvFileError(ValueError):
    """Raised when an env file fails symlink, ownership, or 0600 permission checks."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward Authorization or token-bearing URLs across redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def build_no_redirect_opener():
    """Return a URL opener that refuses HTTP redirects."""
    return urllib.request.build_opener(_NoRedirect)


def allowed_endpoint(url: str, default: str) -> str:
    """Allow only the exact default HTTPS endpoint or an explicit loopback HTTP server."""
    normalized = str(url or "").strip().rstrip("/")
    default_norm = default.strip().rstrip("/")
    if not normalized:
        return default_norm
    if normalized == default_norm:
        return normalized
    parsed = urllib.parse.urlsplit(normalized)
    if (
        parsed.scheme == "http"
        and parsed.hostname in ("127.0.0.1", "localhost")
        and not parsed.username
        and not parsed.password
    ):
        return normalized
    raise UnsafeEndpointError("only approved HTTPS endpoint or http://127.0.0.1/localhost allowed")


def redact_secrets(text: str, secrets_list: list[str] | tuple[str, ...]) -> str:
    """Replace any non-empty secret substrings in text with [REDACTED]."""
    out = str(text or "")
    for secret in secrets_list:
        if secret:
            out = out.replace(secret, "[REDACTED]")
    return out


def load_env_file(path: str | Path | None = None, *, allowed_keys: frozenset[str] = ALLOWED_ENV_KEYS) -> dict[str, str]:
    """Load whitelisted KEY=VALUE pairs from a 0600 owner-only regular file.

    Returns an empty dict if the file does not exist. Raises UnsafeEnvFileError if
    the file exists (or is a symlink) with unsafe permissions or ownership.
    """
    raw_path = os.path.expanduser(str(path or os.environ.get("JCV_OPS_ALERT_ENV") or DEFAULT_ALERT_ENV))
    target = Path(raw_path)
    if not target.is_absolute():
        raise UnsafeEnvFileError("env_file_not_absolute")
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise UnsafeEnvFileError(f"env_file_unreadable:{type(exc).__name__}") from None

    if stat.S_ISLNK(info.st_mode):
        raise UnsafeEnvFileError("env_file_symlink")
    if not stat.S_ISREG(info.st_mode):
        raise UnsafeEnvFileError("env_file_not_regular")
    if info.st_uid != os.geteuid():
        raise UnsafeEnvFileError("env_file_owner_mismatch")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise UnsafeEnvFileError(f"env_file_mode_not_0600:{oct(stat.S_IMODE(info.st_mode))}")

    fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        again = os.fstat(handle.fileno())
        if (again.st_ino, again.st_dev) != (info.st_ino, info.st_dev) or stat.S_IMODE(again.st_mode) != 0o600:
            raise UnsafeEnvFileError("env_file_changed_while_opening")
        content = handle.read(65536)

    parsed: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key not in allowed_keys:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if value:
            parsed[key] = value
    return parsed


def load_json_or_default(path: Path, default):
    """Read JSON from path, returning default if missing."""
    if path.is_symlink():
        raise ValueError(f"unsafe_symlink_state:{path}")
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write_json(path: Path, data) -> None:
    """Atomically write JSON with 0600 permissions and directory fsync."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError(f"unsafe_symlink_state:{path}")
    temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _send_telegram(token: str, chat_id: str, text: str, api_base: str, timeout: int = 10) -> tuple[str, str | None]:
    """Send a Telegram message via sendMessage. Returns (status, error_kind)."""
    base = allowed_endpoint(api_base, TELEGRAM_API_DEFAULT)
    url = f"{base}/bot{token}/sendMessage"
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text[:3900],
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    opener = build_no_redirect_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(65536)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            if resp.status == 200 and isinstance(data, dict) and data.get("ok") is True:
                return "sent", None
            return "failed", f"HTTP_{resp.status}_OK_{data.get('ok') if isinstance(data, dict) else False}"
    except urllib.error.HTTPError as exc:
        exc.close()
        return "failed", f"HTTP_{exc.code}"
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        return "failed", redact_secrets(type(exc).__name__, [token])


def resolve_runtime_secrets(env: dict[str, str] | None = None) -> tuple[dict[str, str], str | None]:
    """Merge process environment with JCV_OPS_ALERT_ENV (process env wins). Returns (merged, env_error)."""
    base_env = dict(os.environ if env is None else env)
    merged: dict[str, str] = {}
    for key in ALLOWED_ENV_KEYS:
        if base_env.get(key):
            merged[key] = base_env[key]
    env_file = base_env.get("JCV_OPS_ALERT_ENV") or DEFAULT_ALERT_ENV
    try:
        file_values = load_env_file(env_file)
    except UnsafeEnvFileError as exc:
        return merged, str(exc)
    for key, val in file_values.items():
        if key not in merged and val:
            merged[key] = val
    return merged, None


def send_alert(
    state_dir: Path,
    job: str,
    title: str,
    body: str,
    *,
    severity: str = "warning",
    env: dict[str, str] | None = None,
    now_utc: datetime | None = None,
) -> dict:
    """Persist alert to <state_dir>/alerts.jsonl and push to Telegram if configured."""
    base_env = os.environ if env is None else env
    now = now_utc or datetime.now(timezone.utc)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    secrets_map, env_error = resolve_runtime_secrets(dict(base_env))

    if base_env.get("JCV_OPS_DISABLE_TELEGRAM") == "1":
        tg_status, err_kind = "disabled", None
    elif env_error:
        tg_status, err_kind = "failed", env_error
    elif not secrets_map.get("TELEGRAM_BOT_TOKEN") or not secrets_map.get("TELEGRAM_CHAT_ID"):
        tg_status, err_kind = "disabled", "TELEGRAM_CREDENTIALS_MISSING"
    else:
        api_base = base_env.get("TELEGRAM_API_BASE") or TELEGRAM_API_DEFAULT
        try:
            tg_status, err_kind = _send_telegram(
                secrets_map["TELEGRAM_BOT_TOKEN"],
                secrets_map["TELEGRAM_CHAT_ID"],
                f"[{job}] {title}\n{body}",
                api_base=api_base,
            )
        except UnsafeEndpointError as exc:
            tg_status, err_kind = "failed", str(exc)

    event = {
        "at_utc": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "job": job,
        "severity": severity,
        "title": title,
        "body": body,
        "telegram": tg_status,
        "error_kind": err_kind,
    }
    log_path = state_dir / "alerts.jsonl"
    if log_path.is_symlink():
        raise ValueError(f"unsafe_symlink_log:{log_path}")
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError:
        raise
    return event
