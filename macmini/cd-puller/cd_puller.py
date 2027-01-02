#!/usr/bin/env python3
"""Generic pull-based CD deployer for mac-mini (CD-0).

Production uses pinned Python 3.14 (`/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I`).
Standard library only, still compatible with Python 3.9.
Never installs third-party packages, never prints or hashes secrets, and never
executes shell strings (`sh -c`).
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import validate_contract as vc  # noqa: E402

GIB = 1024 ** 3
TAIPEI_TZ = timezone(timedelta(hours=8))
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*?)\s*$")
TELEGRAM_KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_ALERT_ENABLED")
TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})

GITHUB_API_DEFAULT = "https://api.github.com"
TELEGRAM_API_DEFAULT = "https://api.telegram.org"
MAX_TELEGRAM_TEXT = 3900
MAX_TELEGRAM_RESPONSE = 64 * 1024
MAX_API_RESPONSE = 2 * 1024 * 1024
CONTRACT_REL_PATH = "deploy/cd.json"
MIN_PHASE_TIMEOUT_SEC = 5
EXPORT_TIMEOUT_SEC = 600

BUILTIN_MANUAL_GATE_PATHS = (
    "deploy/cd.json",
    "macmini/cd-puller/**",
)

DEFAULT_GLOBAL_BLACKOUT_WINDOWS = (
    {
        "kind": "weekly",
        "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        "start": "22:20",
        "end": "00:20",
        "reason": "每日 22:20–00:20 夜間結算防護窗",
    },
)

BUSY_EXIT_CODE = 75
HUMAN_WAIT_EXIT_CODE = 76
WAIT_NOTIFY_THRESHOLD_SEC = 3600
MAIN_CI_POLL_INTERVAL_SEC = 300
CI_WAIT_POLL_INTERVAL_SEC = MAIN_CI_POLL_INTERVAL_SEC
PR_CI_POLL_INTERVAL_SEC = 600
PR_LOOKUP_RETRY_INTERVAL_SEC = 300
PR_EMPTY_SETTLE_SEC = 15 * 60
POST_DEPLOY_WATCH_INTERVAL_SEC = 300
POST_DEPLOY_WATCH_MAX_SEC = 24 * 3600
MAX_PENDING_NOTIFICATIONS = 20
MAX_COMMIT_SUBJECT_LINES = 5
MAX_COMMIT_SUBJECT_LEN = 80
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CHECK_RUN_CACHE_KEYS = ("id", "name", "status", "conclusion", "started_at", "completed_at")
_REDACTED_MARKER = "[REDACTED]"
_DANGLING_SECRET_PREFIX_RE = re.compile(
    r"(?i)(?:(?<![A-Za-z0-9_])(?:Authorization[ \t]*:[ \t]*|Bearer[ \t]+)|/bot)$"
)
_SECRET_PATTERN_RES = (
    (re.compile(r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9_]{20,}(?![A-Za-z0-9_])"), "[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}(?![A-Za-z0-9_])"), "[REDACTED]"),
    (re.compile(r"(/bot)\d{6,12}:[A-Za-z0-9_-]{20,}"), r"\1[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9_])\d{6,12}:AA[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"), "[REDACTED]"),
    (re.compile(r"(?i)((?<![A-Za-z0-9_])Authorization[ \t]*:[ \t]*)(?:(?!(?:／|（另注意：))[^\r\n])+"), r"\1[REDACTED]"),
    (
        re.compile(
            r"""(?i)((?<![A-Za-z0-9_])Bearer[ \t]+)(?:\[REDACTED\]|"[^"\r\n]+"|'[^'\r\n]+'|["'][\x21\x23-\x26\x28\x2a-\x2b\x2d-\x3a\x3c-\x5c\x5e-\x7c\x7e]+|[\x21\x23-\x26\x28\x2a-\x2b\x2d-\x3a\x3c-\x5c\x5e-\x7c\x7e]+)"""
        ),
        r"\1[REDACTED]",
    ),
)


class CdError(RuntimeError):
    """Base error with machine-readable code."""

    def __init__(self, code: str, detail: str = "", *, api_calls: int = 0) -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail or code
        self.api_calls = int(api_calls or 0)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso_dt(raw: str) -> datetime:
    text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError(f"timestamp missing timezone: {raw!r}")
    return dt


def expand_path(raw: str | Path) -> Path:
    return Path(os.path.expanduser(str(raw)))


def redact_secrets(text: str, secrets_list: list[str] | tuple[str, ...]) -> str:
    out = str(text or "")
    for item in secrets_list:
        if item:
            out = out.replace(item, "[REDACTED]")
    for pat, repl in _SECRET_PATTERN_RES:
        out = pat.sub(repl, out)
    return out


def _trim_check_runs(runs: list[dict]) -> list[dict]:
    trimmed: list[dict] = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        item = {key: run.get(key) for key in _CHECK_RUN_CACHE_KEYS}
        # 僅在來源提供 app 時保留 id/slug，避免改變無 app 欄位的舊快照結構。
        raw_app = run.get("app")
        if isinstance(raw_app, dict):
            app_doc: dict = {}
            app_id = raw_app.get("id")
            if app_id is not None and not isinstance(app_id, bool) and isinstance(app_id, int):
                app_doc["id"] = app_id
            app_slug = raw_app.get("slug")
            if isinstance(app_slug, str) and app_slug:
                app_doc["slug"] = app_slug
            if app_doc:
                item["app"] = app_doc
        trimmed.append(item)
    return trimmed


def _safe_truncate_prefix(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    if max_len <= 1:
        return text[:max_len]
    cut = max_len - 1
    marker_len = len(_REDACTED_MARKER)
    m_pos = text.find(_REDACTED_MARKER, max(0, cut - marker_len + 1), min(len(text), cut + marker_len - 1))
    if m_pos != -1 and m_pos < cut < m_pos + marker_len:
        cut = m_pos
    while cut > 0:
        dangling = _DANGLING_SECRET_PREFIX_RE.search(text[:cut])
        if dangling is None:
            break
        cut = len(text[: dangling.start()].rstrip(" \t"))
    return text[:cut] + "…"


def _sanitize_single_line(text: str, *, max_len: int | None = None) -> str:
    cleaned = _ANSI_ESCAPE_RE.sub("", str(text or ""))
    cleaned = "".join(
        " " if ch in ("\r", "\n", "\t") else ch
        for ch in cleaned
        if ch in ("\r", "\n", "\t") or (ord(ch) >= 32 and ord(ch) != 127 and not (0x80 <= ord(ch) <= 0x9F))
    )
    cleaned = " ".join(cleaned.split())
    if max_len is not None and len(cleaned) > max_len:
        return _safe_truncate_prefix(cleaned, max_len)
    return cleaned


def _decode_subprocess_stream(raw: object) -> str:
    if raw is None:
        return ""
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace")
    return str(raw)


def _last_non_empty_sanitized_line(
    raw: str,
    secrets_to_redact: list[str] | tuple[str, ...],
) -> str | None:
    for line in reversed(str(raw or "").splitlines()):
        sanitized = _sanitize_single_line(redact_secrets(line, secrets_to_redact))
        if sanitized:
            return sanitized
    return None


def _extract_step_last_output_line(
    step_rec: dict | None,
    secrets_to_redact: list[str] | tuple[str, ...],
    *,
    max_len: int = 200,
) -> str | None:
    if not isinstance(step_rec, dict):
        return None
    err_line = _last_non_empty_sanitized_line(step_rec.get("stderr_tail") or "", secrets_to_redact)
    out_line = _last_non_empty_sanitized_line(step_rec.get("stdout_tail") or "", secrets_to_redact)
    if not err_line and not out_line:
        return None
    if not out_line or err_line == out_line:
        return _sanitize_single_line(err_line or out_line or "", max_len=max_len)
    if not err_line:
        return _sanitize_single_line(out_line, max_len=max_len)
    sep = "／"
    avail = max_len - len(sep)
    if len(err_line) + len(out_line) <= avail:
        return f"{err_line}{sep}{out_line}"
    half = avail // 2
    other_half = avail - half
    if len(err_line) <= half:
        err_part = err_line
        out_part = _sanitize_single_line(out_line, max_len=avail - len(err_line))
    elif len(out_line) <= other_half:
        out_part = out_line
        err_part = _sanitize_single_line(err_line, max_len=avail - len(out_line))
    else:
        err_part = _sanitize_single_line(err_line, max_len=half)
        out_part = _sanitize_single_line(out_line, max_len=other_half)
    return f"{err_part}{sep}{out_part}"


def _last_step_output_line(step_rec: dict, fallback: str, secrets_to_redact: list[str]) -> str:
    last_line = _extract_step_last_output_line(step_rec, secrets_to_redact)
    if last_line is not None:
        return last_line
    return _sanitize_single_line(redact_secrets(fallback, secrets_to_redact), max_len=200)


def _truncate_detail_preserving_save_warning(cleaned_detail: str, max_len: int = 300) -> str:
    if len(cleaned_detail) <= max_len:
        return cleaned_detail
    save_marker = "（另注意：記錄存不進去："
    if save_marker not in cleaned_detail:
        return _sanitize_single_line(cleaned_detail, max_len=max_len)
    idx = cleaned_detail.rfind(save_marker)
    head = cleaned_detail[:idx]
    tail = cleaned_detail[idx:]
    if len(tail) > 200:
        safe_tail = (_safe_truncate_prefix(tail, 199) + "）") if tail.endswith("）") else _safe_truncate_prefix(tail, 200)
    else:
        safe_tail = tail
    head_budget = max(0, max_len - len(safe_tail))
    safe_head = _sanitize_single_line(head, max_len=head_budget) if head_budget > 0 else ""
    return safe_head + safe_tail


def _resolve_registry_entry(registry: dict, repo_arg: str) -> tuple[dict, str]:
    """Resolve a CLI `--repo` argument strictly by canonical registry key."""
    matches = [
        entry
        for entry in registry.get("repos", [])
        if isinstance(entry, dict) and entry.get("repo") is not None and vc.registry_entry_key(entry) == repo_arg
    ]
    if len(matches) == 1:
        return matches[0], repo_arg
    if len(matches) > 1:
        raise CdError("INVALID_REGISTRY", f"duplicate registry key: {repo_arg}")
    same_repo = [
        entry
        for entry in registry.get("repos", [])
        if isinstance(entry, dict) and entry.get("repo") == repo_arg
    ]
    if same_repo:
        avail = [vc.registry_entry_key(entry) for entry in same_repo]
        raise CdError(
            "REPO_ID_REQUIRED",
            f"repo {repo_arg} has explicit id(s); specify --repo with one of: {', '.join(avail)}",
        )
    raise CdError("REPO_NOT_FOUND", f"unknown repo in registry: {repo_arg}")


def _comp_state_for_owner(state: dict, comp_id: str, repo_key: str) -> dict | None:
    st = state["components"].get(comp_id)
    if not isinstance(st, dict):
        return None
    owner = st.get("repo")
    if owner and owner != repo_key:
        return None
    return st


def repo_display_name(repo_entry: dict) -> str:
    name = repo_entry.get("display_name")
    if isinstance(name, str) and name.strip():
        return _sanitize_single_line(name, max_len=40)
    return str(repo_entry["repo"])


def allowed_endpoint(url: str, default: str) -> str:
    normalized = str(url or "").strip().rstrip("/")
    default_norm = default.strip().rstrip("/")
    if not normalized:
        return default_norm
    if normalized == default_norm:
        return normalized
    parsed = urllib.parse.urlsplit(normalized)
    if (
        parsed.scheme == "http"
        and parsed.hostname in LOOPBACK_HOSTS
        and not parsed.username
        and not parsed.password
    ):
        return normalized
    raise CdError("UNSAFE_ENDPOINT", f"endpoint not allowed: {normalized}")


def atomic_write_json(path: Path, data: object, mode: int = 0o600) -> None:
    if path.is_symlink():
        raise CdError("UNSAFE_SYMLINK", f"refusing to write symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(str(tmp), mode)
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            tmp.unlink()
    dir_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def atomic_symlink(target_dir: Path, link_path: Path) -> None:
    """Atomically point `link_path` symlink at `target_dir` via sibling temp + os.replace."""
    link_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = link_path.with_name(f".{link_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    os.symlink(str(target_dir), str(tmp))
    try:
        os.replace(str(tmp), str(link_path))
    except BaseException:
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        raise


def load_json_object(path: Path, default: dict | None = None) -> dict:
    if path.is_symlink():
        raise CdError("UNSAFE_SYMLINK", f"refusing to read symlink: {path}")
    if not path.exists():
        if default is not None:
            return default
        raise CdError("MISSING_FILE", f"missing file: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise CdError("INVALID_JSON_ROOT", f"expected JSON object in {path}")
    return raw


def default_state() -> dict:
    return {
        "schema": "jcv.cd-state/v1",
        "updated_at_utc": None,
        "repos": {},
        "components": {},
    }


def _effective_blocked_shas(state: dict, repo_key: str, comp_id: str) -> dict:
    """合併 repo 層與元件層封鎖清單，向下相容舊 state.json。"""
    merged: dict = {}
    repo_st = (state.get("repos") or {}).get(repo_key)
    if isinstance(repo_st, dict) and isinstance(repo_st.get("blocked_shas"), dict):
        merged.update(repo_st["blocked_shas"])
    comp_st = (state.get("components") or {}).get(comp_id)
    if isinstance(comp_st, dict) and isinstance(comp_st.get("blocked_shas"), dict):
        merged.update(comp_st["blocked_shas"])
    return merged


def _strip_legacy_ci_blocked(blocked: object) -> None:
    if not isinstance(blocked, dict):
        return
    for b_sha in list(blocked.keys()):
        entry = blocked.get(b_sha)
        reason = entry.get("reason") if isinstance(entry, dict) else None
        if isinstance(reason, str) and reason.startswith("CI 未通過"):
            blocked.pop(b_sha, None)


def load_state(state_path: Path) -> dict:
    st = load_json_object(state_path, default=default_state())
    if st.get("schema") != "jcv.cd-state/v1":
        raise CdError("INVALID_STATE_SCHEMA", f"unexpected state schema: {st.get('schema')!r}")
    st.setdefault("repos", {})
    st.setdefault("components", {})
    for repo_st in st["repos"].values():
        if not isinstance(repo_st, dict):
            continue
        ci_cache = repo_st.get("ci_cache")
        if isinstance(ci_cache, dict) and isinstance(ci_cache.get("check_runs"), list):
            ci_cache["check_runs"] = _trim_check_runs(ci_cache["check_runs"])
        pr_ci_cache = repo_st.get("pr_ci_cache")
        if isinstance(pr_ci_cache, dict) and isinstance(pr_ci_cache.get("pr_check_runs"), list):
            pr_ci_cache["pr_check_runs"] = _trim_check_runs(pr_ci_cache["pr_check_runs"])
        _strip_legacy_ci_blocked(repo_st.get("blocked_shas"))
        legacy_failed_sha = repo_st.get("ci_failed_notified_sha")
        if isinstance(legacy_failed_sha, str) and SHA40_RE.fullmatch(legacy_failed_sha):
            existing_mf = repo_st.get("main_failed_checks")
            if isinstance(existing_mf, dict) and existing_mf.get("sha") == legacy_failed_sha:
                existing_mf["any"] = True
            elif not (isinstance(existing_mf, dict) and isinstance(existing_mf.get("sha"), str) and SHA40_RE.fullmatch(existing_mf["sha"])):
                repo_st["main_failed_checks"] = {
                    "sha": legacy_failed_sha,
                    "checks": [],
                    "any": True,
                }
    for comp_st in st["components"].values():
        if isinstance(comp_st, dict):
            _strip_legacy_ci_blocked(comp_st.get("blocked_shas"))
    raw_pending = st.get("pending_notifications")
    if isinstance(raw_pending, list):
        cleaned_pending = [
            item for item in raw_pending
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        st["pending_notifications"] = _trim_pending_notifications(cleaned_pending)
    elif "pending_notifications" in st:
        st["pending_notifications"] = []
    return st


# ---------------------------------------------------------------------------
# Telegram env & sender (matches prod_watch.py security rules)
# ---------------------------------------------------------------------------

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


def _strip_dot_slash(text: str) -> str:
    out = str(text)
    while out.startswith("./"):
        out = out[2:]
    return out


def read_env_keys(env_file: str | Path, keys: tuple[str, ...]) -> tuple[str, dict[str, str]]:
    """Read ONLY listed keys from a regular non-symlink env file without printing values."""
    path = expand_path(env_file)
    found = {key: "" for key in keys}
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return "missing", found
    except OSError:
        return "unreadable", found

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return "unsafe_file", found

    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            lines = stream.read(65536).splitlines()
    except (OSError, UnicodeDecodeError):
        return "unreadable", found

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = ENV_LINE_RE.match(raw_line)
        if not match:
            continue
        key, raw_val = match.group(1), match.group(2)
        if key in found:
            found[key] = _parse_env_value(raw_val)

    return "ok", found


def read_telegram_env(env_file: str | Path) -> dict:
    """Read ONLY TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_ALERT_ENABLED without printing."""
    status, found = read_env_keys(env_file, TELEGRAM_KEYS)
    if status != "ok":
        return {"status": status, "enabled": False, "token": "", "chat_id": "", "missing_keys": list(TELEGRAM_KEYS)}

    enabled = found["TELEGRAM_ALERT_ENABLED"].strip().lower() in TRUTHY_VALUES
    missing = [k for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not found[k]]
    return {
        "status": "ok",
        "enabled": enabled,
        "token": found["TELEGRAM_BOT_TOKEN"],
        "chat_id": found["TELEGRAM_CHAT_ID"],
        "missing_keys": missing,
    }


def read_github_token(registry: dict) -> str:
    """Resolve optional read-only GitHub token from registry github_env_file or process env."""
    env_file = registry.get("github_env_file")
    if env_file:
        status, found = read_env_keys(env_file, ("GITHUB_TOKEN", "GH_TOKEN"))
        if status == "ok":
            tok = found.get("GITHUB_TOKEN") or found.get("GH_TOKEN") or ""
            if tok:
                return tok
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""


def send_telegram(api_base: str, token: str, chat_id: str, text: str, timeout: float = 10.0) -> dict:
    if not token or not chat_id:
        return {"ok": False, "error": "MISSING_CREDENTIALS"}
    try:
        base = allowed_endpoint(api_base, TELEGRAM_API_DEFAULT)
    except CdError as exc:
        return {"ok": False, "error": exc.code}
    parsed = urllib.parse.urlsplit(base)
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return {"ok": False, "error": "UNSAFE_ENDPOINT"}
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    base_path = parsed.path.rstrip("/")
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
        conn = conn_cls(parsed.hostname, port, timeout=float(timeout))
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
    except (OSError, http.client.HTTPException) as exc:
        return {"ok": False, "error": redact_secrets(type(exc).__name__, [token, chat_id])}
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def dispatch_telegram(tg_cfg: dict, text: str) -> tuple[bool, str]:
    env_file = tg_cfg.get("env_file", "~/.config/jcv/portfolio-dashboard/portfolio-runtime.env")
    tg_env = read_telegram_env(env_file)
    if tg_env["status"] != "ok":
        return False, f"env_{tg_env['status']}"
    if not tg_env["enabled"]:
        return True, "disabled"
    if tg_env["missing_keys"]:
        return False, "missing_credentials"
    res = send_telegram(
        tg_cfg.get("api_base", TELEGRAM_API_DEFAULT),
        tg_env["token"],
        tg_env["chat_id"],
        text,
        timeout=float(tg_cfg.get("timeout_seconds", 10)),
    )
    ok = bool(res.get("ok"))
    return ok, ("sent" if ok else res.get("error", "FAILED"))


# ---------------------------------------------------------------------------
# Glob matching & Blackout windows (Taipei UTC+8)
# ---------------------------------------------------------------------------

def _glob_to_regex(pattern: str) -> re.Pattern:
    pat = _strip_dot_slash(pattern)
    if pat.endswith("/"):
        return re.compile("^" + re.escape(pat.rstrip("/")) + "(?:/.*)?$")
    parts: list[str] = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        if pat.startswith("**/", i):
            parts.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            parts.append(".*")
            i += 2
        elif pat[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(pat[i]))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def match_path_pattern(rel_path: str, pattern: str) -> bool:
    clean = _strip_dot_slash(rel_path)
    return _glob_to_regex(pattern).fullmatch(clean) is not None


def _normalize_weekdays(raw_weekdays: list | None) -> set[int]:
    if not raw_weekdays:
        return {0, 1, 2, 3, 4, 5, 6}
    result: set[int] = set()
    for item in raw_weekdays:
        if isinstance(item, str):
            result.add(vc.WEEKDAY_NAMES[item.lower()])
        else:
            result.add(int(item))
    return result


def _blackout_intervals_for_day(day_date, windows: list[dict]) -> list[tuple[datetime, datetime]]:
    intervals: list[tuple[datetime, datetime]] = []
    for win in windows:
        kind = win["kind"]
        if kind == "weekly":
            weekdays = _normalize_weekdays(win.get("weekdays"))
            sh, sm = (int(x) for x in win["start"].split(":"))
            eh, em = (int(x) for x in win["end"].split(":"))
            for day_offset in (-1, 0):
                d = day_date + timedelta(days=day_offset)
                if d.weekday() not in weekdays:
                    continue
                s_dt = datetime(d.year, d.month, d.day, sh, sm, tzinfo=TAIPEI_TZ)
                e_dt = datetime(d.year, d.month, d.day, eh, em, tzinfo=TAIPEI_TZ)
                if e_dt <= s_dt:
                    e_dt += timedelta(days=1)
                intervals.append((s_dt.astimezone(timezone.utc), e_dt.astimezone(timezone.utc)))
        elif kind == "hourly":
            s_min = int(win["start_minute"])
            e_min = int(win["end_minute"])
            day_start = datetime(day_date.year, day_date.month, day_date.day, tzinfo=TAIPEI_TZ)
            for hr in range(24):
                base_hr = day_start + timedelta(hours=hr)
                s_dt = base_hr + timedelta(minutes=s_min)
                e_dt = base_hr + timedelta(minutes=e_min)
                intervals.append((s_dt.astimezone(timezone.utc), e_dt.astimezone(timezone.utc)))
        elif kind == "once":
            s_dt = parse_iso_dt(win["start_iso"]).astimezone(timezone.utc)
            e_dt = parse_iso_dt(win["end_iso"]).astimezone(timezone.utc)
            intervals.append((s_dt, e_dt))
    return intervals


def non_blackout_seconds(start_utc: datetime, end_utc: datetime, windows: list[dict]) -> float:
    """Return elapsed seconds in [start_utc, end_utc) excluding blackout windows."""
    s_utc = start_utc.astimezone(timezone.utc)
    e_utc = end_utc.astimezone(timezone.utc)
    if e_utc <= s_utc:
        return 0.0
    if not windows:
        return (e_utc - s_utc).total_seconds()

    total_active = 0.0
    cur = s_utc
    while cur < e_utc:
        cur_tpe = cur.astimezone(TAIPEI_TZ)
        next_day_tpe = datetime(cur_tpe.year, cur_tpe.month, cur_tpe.day, tzinfo=TAIPEI_TZ) + timedelta(days=1)
        chunk_end = min(e_utc, next_day_tpe.astimezone(timezone.utc))
        raw_intervals = _blackout_intervals_for_day(cur_tpe.date(), windows)
        clipped: list[tuple[datetime, datetime]] = []
        for b0, b1 in raw_intervals:
            c0 = max(cur, b0)
            c1 = min(chunk_end, b1)
            if c1 > c0:
                clipped.append((c0, c1))
        clipped.sort(key=lambda pair: pair[0])
        merged: list[tuple[datetime, datetime]] = []
        for c0, c1 in clipped:
            if merged and c0 <= merged[-1][1]:
                if c1 > merged[-1][1]:
                    merged[-1] = (merged[-1][0], c1)
            else:
                merged.append((c0, c1))
        blocked = sum((c1 - c0).total_seconds() for c0, c1 in merged)
        chunk_len = (chunk_end - cur).total_seconds()
        total_active += max(0.0, chunk_len - blocked)
        cur = chunk_end
    return total_active


def _update_wait_tracker(
    holder: dict,
    *,
    sha: str,
    kind: str,
    now_utc: datetime,
    windows: list[dict],
    reason: str,
) -> tuple[bool, float]:
    """Track non-blackout wait seconds; return (should_notify_now, elapsed_sec)."""
    tracker = holder.get("wait_tracker")
    if (
        not isinstance(tracker, dict)
        or tracker.get("sha") != sha
        or not isinstance(tracker.get("last_tick_utc"), str)
    ):
        holder["wait_tracker"] = {
            "sha": sha,
            "kind": kind,
            "last_tick_utc": format_iso_utc(now_utc),
            "elapsed_sec": 0.0,
            "notified": False,
            "reason": reason,
        }
        return False, 0.0

    try:
        last_dt = parse_iso_dt(tracker["last_tick_utc"])
    except ValueError:
        last_dt = now_utc
    delta = non_blackout_seconds(last_dt, now_utc, windows)
    elapsed = float(tracker.get("elapsed_sec", 0.0) or 0.0) + delta
    tracker["kind"] = kind
    tracker["elapsed_sec"] = round(elapsed, 3)
    tracker["last_tick_utc"] = format_iso_utc(now_utc)
    tracker["reason"] = reason
    if elapsed >= WAIT_NOTIFY_THRESHOLD_SEC and not tracker.get("notified"):
        return True, elapsed
    return False, elapsed


def evaluate_blackout(now_utc: datetime, windows: list[dict], budget_sec: int) -> dict:
    """Check whether `now_utc` falls inside any window or within `budget_sec` before one."""
    now_utc = now_utc.astimezone(timezone.utc)
    now_tpe = now_utc.astimezone(TAIPEI_TZ)
    in_blackout = False
    active_reason: str | None = None
    min_until: float | None = None
    upcoming_reason: str | None = None

    for win in windows:
        kind = win["kind"]
        reason = win.get("reason") or f"{kind}_window"
        if kind == "weekly":
            weekdays = _normalize_weekdays(win.get("weekdays"))
            sh, sm = (int(x) for x in win["start"].split(":"))
            eh, em = (int(x) for x in win["end"].split(":"))
            base_date = now_tpe.date()
            for day_offset in (-1, 0, 1, 2):
                day = base_date + timedelta(days=day_offset)
                if day.weekday() not in weekdays:
                    continue
                start_dt = datetime(day.year, day.month, day.day, sh, sm, tzinfo=TAIPEI_TZ)
                end_dt = datetime(day.year, day.month, day.day, eh, em, tzinfo=TAIPEI_TZ)
                if end_dt <= start_dt:
                    end_dt += timedelta(days=1)
                if start_dt <= now_tpe < end_dt:
                    in_blackout = True
                    active_reason = reason
                    break
                if start_dt > now_tpe:
                    delta = (start_dt - now_tpe).total_seconds()
                    if min_until is None or delta < min_until:
                        min_until = delta
                        upcoming_reason = reason
        elif kind == "hourly":
            s_min = int(win["start_minute"])
            e_min = int(win["end_minute"])
            hour_base = now_tpe.replace(minute=0, second=0, microsecond=0)
            for hour_offset in (0, 1):
                base_hr = hour_base + timedelta(hours=hour_offset)
                start_dt = base_hr + timedelta(minutes=s_min)
                end_dt = base_hr + timedelta(minutes=e_min)
                if start_dt <= now_tpe < end_dt:
                    in_blackout = True
                    active_reason = reason
                    break
                if start_dt > now_tpe:
                    delta = (start_dt - now_tpe).total_seconds()
                    if min_until is None or delta < min_until:
                        min_until = delta
                        upcoming_reason = reason
        elif kind == "once":
            start_dt = parse_iso_dt(win["start_iso"]).astimezone(timezone.utc)
            end_dt = parse_iso_dt(win["end_iso"]).astimezone(timezone.utc)
            if start_dt <= now_utc < end_dt:
                in_blackout = True
                active_reason = reason
            elif start_dt > now_utc:
                delta = (start_dt - now_utc).total_seconds()
                if min_until is None or delta < min_until:
                    min_until = delta
                    upcoming_reason = reason

        if in_blackout:
            break

    if in_blackout:
        return {
            "allowed": False,
            "in_blackout": True,
            "seconds_until_blackout": 0,
            "window_reason": active_reason,
        }
    if min_until is not None and min_until <= float(budget_sec):
        return {
            "allowed": False,
            "in_blackout": False,
            "seconds_until_blackout": int(min_until),
            "window_reason": f"即將進入禁止窗（{upcoming_reason}，剩餘 {int(min_until)}s <= budget {budget_sec}s）",
        }
    return {
        "allowed": True,
        "in_blackout": False,
        "seconds_until_blackout": int(min_until) if min_until is not None else None,
        "window_reason": None,
    }


# ---------------------------------------------------------------------------
# Locks & SSD Preflight
# ---------------------------------------------------------------------------

class GlobalCdLock:
    """Non-blocking exclusive flock on `<cd_root>/cd.lock`."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fd: int | None = None

    def acquire(self) -> bool:
        if self.lock_path.is_symlink():
            raise CdError("UNSAFE_SYMLINK", f"lock path is a symlink: {self.lock_path}")
        self.lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None


def is_external_lock_busy(lock_path_str: str) -> bool:
    """Probe an external flock file without deleting or truncating it. Fail-closed on OSError."""
    path = expand_path(lock_path_str)
    try:
        if path.is_symlink():
            return True
        if not path.exists():
            return False
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return True
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def _check_ssd_mount(
    registry: dict,
    *,
    ismount_fn=os.path.ismount,
    exists_fn=os.path.exists,
) -> tuple[bool, str | None]:
    ssd_path = str(registry.get("ssd_mount_path", "/Volumes/JCV-Projects"))
    require_mounted = bool(registry.get("require_ssd_mounted", True))
    if require_mounted and (not exists_fn(ssd_path) or not ismount_fn(ssd_path)):
        return False, f"SSD 未掛載：{ssd_path}"
    if not exists_fn(ssd_path):
        return False, f"路徑不存在：{ssd_path}"
    return True, None


def _acquire_cd_lock(
    registry: dict,
    *,
    ismount_fn=os.path.ismount,
    exists_fn=os.path.exists,
) -> GlobalCdLock:
    # 先確認外接碟掛載，避免在未掛載掛載點建立目錄與鎖檔。
    ssd_ok, ssd_err = _check_ssd_mount(registry, ismount_fn=ismount_fn, exists_fn=exists_fn)
    if not ssd_ok:
        raise CdError("SSD_PREFLIGHT_FAILED", ssd_err or "SSD 未掛載")
    cd_root = Path(registry["cd_root"])
    lock = GlobalCdLock(cd_root / "cd.lock")
    if not lock.acquire():
        raise CdError("LOCK_BUSY", "cd.lock is currently held by another process")
    return lock


def check_ssd_and_space(
    registry: dict,
    *,
    ismount_fn=os.path.ismount,
    exists_fn=os.path.exists,
    statvfs_fn=os.statvfs,
) -> tuple[bool, str | None, float | None]:
    ssd_path = str(registry.get("ssd_mount_path", "/Volumes/JCV-Projects"))
    min_free_gib = float(registry.get("min_free_gib", 10.0))

    mount_ok, mount_err = _check_ssd_mount(registry, ismount_fn=ismount_fn, exists_fn=exists_fn)
    if not mount_ok:
        return False, mount_err, None
    try:
        st = statvfs_fn(ssd_path)
    except OSError as exc:
        return False, f"無法讀取磁碟空間 ({type(exc).__name__}): {ssd_path}", None
    frsize = st.f_frsize or st.f_bsize
    free_gib = round((st.f_bavail * frsize) / GIB, 2)
    if free_gib < min_free_gib:
        return False, f"可用空間不足：{free_gib:.2f} GiB < {min_free_gib:.2f} GiB ({ssd_path})", free_gib
    return True, None, free_gib


# ---------------------------------------------------------------------------
# Git Operations (Stage 1 ls-remote & Anti-tamper bare mirror)
# ---------------------------------------------------------------------------

def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def _git_auth_env(git_url: str, token: str = "") -> tuple[dict[str, str], list[str]]:
    """Build git subprocess env, injecting HTTP Authorization header via env only when token is set."""
    env = _git_env()
    redact: list[str] = []
    if token:
        parsed = urllib.parse.urlsplit(str(git_url))
        if parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in LOOPBACK_HOSTS):
            origin = f"{parsed.scheme}://{parsed.netloc}"
            basic_b64 = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = f"http.{origin}/.extraHeader"
            env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {basic_b64}"
            redact.extend([token, basic_b64])
    return env, redact


def _run_git(
    argv: list[str],
    *,
    code: str,
    timeout: int = 30,
    text: bool = True,
    env: dict[str, str] | None = None,
    redact: list[str] | None = None,
) -> subprocess.CompletedProcess:
    kwargs: dict = {
        "capture_output": True,
        "text": text,
        "env": env if env is not None else _git_env(),
        "timeout": timeout,
        "check": False,
    }
    if text:
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    try:
        return subprocess.run(argv, **kwargs)
    except subprocess.TimeoutExpired:
        raise CdError(code, f"git command timed out after {timeout}s") from None
    except OSError as exc:
        raise CdError(code, redact_secrets(f"git command OS error: {type(exc).__name__}", redact or [])) from None


def git_ls_remote(git_url: str, branch: str, timeout: int = 30, *, token: str = "") -> str:
    ref = f"refs/heads/{branch}"
    env, redact = _git_auth_env(git_url, token)
    proc = _run_git(
        ["git", "ls-remote", "--exit-code", git_url, ref],
        code="GIT_LS_REMOTE_FAILED",
        timeout=timeout,
        env=env,
        redact=redact,
    )
    if proc.returncode != 0:
        err_tail = redact_secrets(proc.stderr.strip()[:200], redact)
        detail = f"git ls-remote failed ({proc.returncode}) for {ref}"
        if err_tail:
            detail += f": {err_tail}"
        raise CdError("GIT_LS_REMOTE_FAILED", detail)
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].strip() == ref:
            sha = parts[0].strip().lower()
            if SHA40_RE.fullmatch(sha):
                return sha
    raise CdError("GIT_LS_REMOTE_MISSING_REF", f"ref {ref} not found in ls-remote output")


def _assert_mirror_integrity(mirror_dir: Path) -> None:
    if (mirror_dir / "shallow").exists():
        raise CdError("SHALLOW_MIRROR_FORBIDDEN", f"shallow clone detected in {mirror_dir}")
    if (mirror_dir / "info" / "grafts").exists():
        raise CdError("GRAFTS_FORBIDDEN", f"grafts file detected in {mirror_dir}")
    proc_shallow = _run_git(
        ["git", "-C", str(mirror_dir), "rev-parse", "--is-shallow-repository"],
        code="SHALLOW_MIRROR_FORBIDDEN",
        timeout=15,
    )
    if proc_shallow.returncode != 0 or proc_shallow.stdout.strip() != "false":
        raise CdError("SHALLOW_MIRROR_FORBIDDEN", f"mirror reported shallow: {proc_shallow.stdout.strip()!r}")
    proc_replace = _run_git(
        ["git", "-C", str(mirror_dir), "for-each-ref", "refs/replace"],
        code="REPLACE_REFS_FORBIDDEN",
        timeout=15,
    )
    if proc_replace.returncode != 0 or proc_replace.stdout.strip():
        raise CdError("REPLACE_REFS_FORBIDDEN", f"refs/replace entries forbidden in {mirror_dir}")


def ensure_bare_mirror_and_fetch(
    mirror_dir: Path,
    git_url: str,
    branch: str,
    expected_sha: str,
    timeout: int = 60,
    *,
    token: str = "",
) -> None:
    if mirror_dir.is_symlink():
        raise CdError("UNSAFE_SYMLINK", f"mirror_dir is a symlink: {mirror_dir}")
    env, redact = _git_auth_env(git_url, token)
    if not mirror_dir.exists() or not (mirror_dir / "HEAD").is_file():
        mirror_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
        init_proc = _run_git(["git", "init", "--bare", str(mirror_dir)], code="MIRROR_INIT_FAILED", timeout=30)
        if init_proc.returncode != 0:
            raise CdError("MIRROR_INIT_FAILED", redact_secrets(init_proc.stderr.strip()[:300], redact))

    _assert_mirror_integrity(mirror_dir)
    refspec = f"+refs/heads/{branch}:refs/remotes/cd/{branch}"
    fetch_proc = _run_git(
        [
            "git",
            "-C",
            str(mirror_dir),
            "-c",
            "core.hooksPath=/dev/null",
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            git_url,
            refspec,
        ],
        code="GIT_FETCH_FAILED",
        timeout=timeout,
        env=env,
        redact=redact,
    )
    if fetch_proc.returncode != 0:
        raise CdError("GIT_FETCH_FAILED", redact_secrets(fetch_proc.stderr.strip()[:300], redact))

    _assert_mirror_integrity(mirror_dir)
    rev_proc = _run_git(
        ["git", "-C", str(mirror_dir), "rev-parse", "--verify", f"{expected_sha}^{{commit}}"],
        code="FETCH_SHA_MISMATCH",
        timeout=15,
    )
    if rev_proc.returncode != 0 or rev_proc.stdout.strip().lower() != expected_sha.lower():
        raise CdError("FETCH_SHA_MISMATCH", f"expected {expected_sha}, got {rev_proc.stdout.strip()}")


def git_show_file(mirror_dir: Path, sha: str, rel_path: str, timeout: int = 15) -> bytes:
    proc = _run_git(
        ["git", "-C", str(mirror_dir), "show", f"{sha}:{rel_path}"],
        code="CONTRACT_MISSING",
        timeout=timeout,
        text=False,
    )
    if proc.returncode != 0:
        raise CdError("CONTRACT_MISSING", f"cannot read {rel_path} at {sha}")
    return proc.stdout


def git_tree_sha(mirror_dir: Path, sha: str, timeout: int = 15) -> str:
    proc = _run_git(
        ["git", "-C", str(mirror_dir), "rev-parse", "--verify", f"{sha}^{{tree}}"],
        code="GIT_TREE_FAILED",
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise CdError("GIT_TREE_FAILED", f"cannot resolve tree for {sha}")
    tree_sha = proc.stdout.strip().lower()
    if not SHA40_RE.fullmatch(tree_sha):
        raise CdError("GIT_TREE_FAILED", f"invalid tree sha for {sha}: {tree_sha!r}")
    return tree_sha


def _git_has_commit(mirror_dir: Path, rev: str, timeout: int = 15) -> bool:
    try:
        return _run_git(
            ["git", "-C", str(mirror_dir), "rev-parse", "--verify", f"{rev}^{{commit}}"],
            code="GIT_DIFF_FAILED",
            timeout=timeout,
        ).returncode == 0
    except CdError:
        return False


def git_changed_files(mirror_dir: Path, prev_sha: str | None, sha: str, timeout: int = 30) -> tuple[list[str], bool]:
    """Return (changed_paths, is_fast_forward). Empty prev_sha means initial deploy."""
    if not prev_sha:
        return [], True
    if prev_sha == sha:
        return [], True
    anc = _run_git(
        ["git", "-C", str(mirror_dir), "merge-base", "--is-ancestor", prev_sha, sha],
        code="GIT_DIFF_FAILED",
        timeout=timeout,
    )
    if anc.returncode == 1:
        return [], False
    if anc.returncode != 0:
        if _git_has_commit(mirror_dir, sha, timeout=timeout) and not _git_has_commit(mirror_dir, prev_sha, timeout=timeout):
            raise CdError("GIT_DIFF_FAILED", f"本機鏡像缺少基線版本 {prev_sha[:12]}（merge-base failed ({anc.returncode})）")
        raise CdError("GIT_DIFF_FAILED", f"merge-base failed ({anc.returncode})")
    diff = _run_git(
        ["git", "-C", str(mirror_dir), "diff", "--name-only", "-z", f"{prev_sha}..{sha}"],
        code="GIT_DIFF_FAILED",
        timeout=timeout,
        text=False,
    )
    if diff.returncode != 0:
        raise CdError("GIT_DIFF_FAILED", "git diff failed")
    paths = [item.decode("utf-8", errors="replace") for item in diff.stdout.split(b"\x00") if item]
    return paths, True


def git_commit_subjects(
    mirror_dir: Path,
    prev_sha: str | None,
    sha: str,
    secrets_to_redact: list[str],
    *,
    timeout: int = 15,
) -> list[str] | None:
    """Read first-parent commit subjects between prev_sha and sha; return None on any error."""
    if not sha or not SHA40_RE.fullmatch(sha):
        return None
    if prev_sha and SHA40_RE.fullmatch(prev_sha) and prev_sha != sha:
        argv = ["git", "-C", str(mirror_dir), "log", "--first-parent", "--format=%s", f"{prev_sha}..{sha}"]
    else:
        argv = ["git", "-C", str(mirror_dir), "log", "--first-parent", "-n", "1", "--format=%s", sha]
    try:
        proc = _run_git(argv, code="GIT_LOG_FAILED", timeout=timeout, text=False)
    except (CdError, OSError, UnicodeDecodeError):
        return None
    if proc.returncode != 0:
        return None
    raw_out = proc.stdout
    if isinstance(raw_out, bytes):
        text_out = raw_out.decode("utf-8", errors="replace")
    else:
        text_out = str(raw_out or "")
    subjects: list[str] = []
    for raw_line in text_out.splitlines():
        sanitized = _sanitize_single_line(
            redact_secrets(raw_line, secrets_to_redact),
            max_len=MAX_COMMIT_SUBJECT_LEN,
        )
        if sanitized:
            subjects.append(sanitized)
    return subjects if subjects else None


def export_clean_source(mirror_dir: Path, sha: str, dest_dir: Path, timeout: int | None = None, lock_fd: int | None = None) -> None:
    """Bound git archive and validated extraction together, including filesystem writes."""
    timeout = EXPORT_TIMEOUT_SEC if timeout is None else timeout
    argv = [
        sys.executable, "-I", "-B", "-c",
        "import sys; sys.path.insert(0, sys.argv[1]); import cd_puller; cd_puller._export_worker()",
        _HERE, str(mirror_dir), sha, str(dest_dir), str(timeout),
    ]
    try:
        popen_kw = {"pass_fds": (lock_fd,)} if lock_fd is not None else {}
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, **popen_kw) as proc:
            try:
                output, _ = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                # The worker may still be waiting for git, or blocked in tar extraction.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
                raise CdError("GIT_ARCHIVE_FAILED", f"source export timed out after {timeout}s") from None
    except OSError as exc:
        raise CdError("GIT_ARCHIVE_FAILED", f"source export OS error: {type(exc).__name__}") from None
    if proc.returncode in (-signal.SIGALRM, 124):
        try: os.killpg(proc.pid, signal.SIGKILL)
        except OSError: pass
        raise CdError("GIT_ARCHIVE_FAILED", f"source export timed out after {timeout}s")
    if proc.returncode != 0:
        if output:
            code, detail = json.loads(output)
            raise CdError(code, detail)
        raise CdError("GIT_ARCHIVE_FAILED", f"source export failed ({proc.returncode})")


def _export_worker() -> None:
    mirror, sha, dest, timeout = sys.argv[2:]
    t = max(1, int(timeout))
    def _on_alarm(*_a) -> None:
        if os.getpgrp() == os.getpid():
            signal.signal(signal.SIGALRM, signal.SIG_DFL); os.killpg(0, signal.SIGALRM)
        os._exit(124)
    signal.signal(signal.SIGALRM, _on_alarm); signal.alarm(t)
    try:
        _export_tree(Path(mirror), sha, Path(dest), t)
    except CdError as exc:
        print(json.dumps([exc.code, exc.detail]))
        raise SystemExit(1)
    except OSError as exc:
        print(json.dumps(["GIT_ARCHIVE_FAILED", f"source export OS error: {type(exc).__name__}"]))
        raise SystemExit(1)


def _export_tree(mirror_dir: Path, sha: str, dest_dir: Path, timeout: int) -> None:
    if dest_dir.exists():
        raise CdError("SOURCE_DIR_EXISTS", f"source dir already exists: {dest_dir}")
    dest_dir.mkdir(parents=True, exist_ok=False, mode=0o755)
    proc = _run_git(
        ["git", "-C", str(mirror_dir), "archive", "--format=tar", sha],
        code="GIT_ARCHIVE_FAILED",
        timeout=timeout,
        text=False,
    )
    if proc.returncode != 0:
        raise CdError("GIT_ARCHIVE_FAILED", "git archive failed")

    dest_real = Path(os.path.realpath(dest_dir))
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as archive:
        for member in archive.getmembers():
            raw_name = _strip_dot_slash(member.name)
            if not raw_name or raw_name == "pax_global_header":
                continue
            if member.name.startswith("/") or ".." in Path(raw_name).parts:
                raise CdError("UNSAFE_ARCHIVE_PATH", f"unsafe tar entry: {member.name!r}")
            if ".git" in Path(raw_name).parts:
                raise CdError("GIT_DIR_FORBIDDEN", f".git entry in archive: {member.name!r}")
            target = (dest_real / raw_name).resolve() if not member.issym() else (dest_real / raw_name)
            if not member.issym():
                try:
                    target.relative_to(dest_real)
                except ValueError:
                    raise CdError("UNSAFE_ARCHIVE_PATH", f"archive path escapes root: {member.name!r}") from None

            out_path = dest_real / raw_name
            if member.isdir():
                out_path.mkdir(parents=True, exist_ok=True, mode=0o755)
            elif member.isreg():
                out_path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                src_stream = archive.extractfile(member)
                if src_stream is None:
                    raise CdError("GIT_ARCHIVE_FAILED", f"unreadable tar member: {member.name}")
                with src_stream, out_path.open("wb") as out_stream:
                    shutil.copyfileobj(src_stream, out_stream)
                os.chmod(str(out_path), 0o755 if (member.mode & 0o111) else 0o644)
            elif member.issym():
                out_path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                resolved_link = (out_path.parent / member.linkname).resolve()
                try:
                    resolved_link.relative_to(dest_real)
                except ValueError:
                    raise CdError("UNSAFE_ARCHIVE_SYMLINK", f"symlink escapes archive: {member.name} -> {member.linkname}") from None
                if out_path.exists() or out_path.is_symlink():
                    out_path.unlink()
                os.symlink(member.linkname, str(out_path))
            else:
                raise CdError("UNSAFE_ARCHIVE_TYPE", f"unsupported archive entry type: {member.name}")


# ---------------------------------------------------------------------------
# GitHub REST API Check-Runs Client (Stage 2, with ETag)
# ---------------------------------------------------------------------------

def fetch_check_runs(
    api_base: str,
    repo: str,
    sha: str,
    *,
    token: str = "",
    cached_etag: str | None = None,
    cached_runs: list[dict] | None = None,
    timeout: float = 20.0,
) -> dict:
    base = allowed_endpoint(api_base, GITHUB_API_DEFAULT)
    opener = urllib.request.build_opener(_NoRedirect)
    all_runs: list[dict] = []
    # 多頁結果不能用 page=1 的 ETag 代表整份 check-runs，僅單頁快取才送 If-None-Match。
    can_use_etag = bool(cached_etag) and cached_runs is not None and len(cached_runs) < 100
    new_etag = cached_etag if can_use_etag else None
    api_calls = 0
    last_page = 1
    last_total = 0

    for page in range(1, 6):
        last_page = page
        url = f"{base}/repos/{repo}/commits/{sha}/check-runs?per_page=100&page={page}"
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "jcv-ops-cd-puller",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if page == 1 and can_use_etag:
            headers["If-None-Match"] = cached_etag
        req = urllib.request.Request(url, method="GET", headers=headers)
        api_calls += 1
        try:
            with opener.open(req, timeout=timeout) as resp:
                resp_etag = resp.headers.get("ETag")
                if page == 1 and resp_etag:
                    new_etag = resp_etag
                raw = resp.read(MAX_API_RESPONSE + 1)
                if len(raw) > MAX_API_RESPONSE:
                    raise CdError("GITHUB_API_RESPONSE_TOO_LARGE", "check-runs response exceeded limit", api_calls=api_calls)
                data = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code == 304 and page == 1 and can_use_etag:
                return {
                    "not_modified": True,
                    "etag": cached_etag,
                    "check_runs": cached_runs,
                    "api_calls": api_calls,
                }
            raise CdError("GITHUB_API_HTTP_ERROR", f"GitHub API HTTP {code}", api_calls=api_calls) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise CdError(
                "GITHUB_API_NETWORK_ERROR",
                redact_secrets(f"GitHub API error: {type(exc).__name__}", [token]),
                api_calls=api_calls,
            ) from None

        if not isinstance(data, dict) or not isinstance(data.get("check_runs"), list):
            raise CdError("GITHUB_API_INVALID_PAYLOAD", "missing check_runs list", api_calls=api_calls)
        runs = data["check_runs"]
        for run in runs:
            if not isinstance(run, dict):
                raise CdError("GITHUB_API_INVALID_PAYLOAD", "check_run entry must be an object", api_calls=api_calls)
            raw_id = run.get("id")
            if raw_id is not None and (isinstance(raw_id, bool) or not isinstance(raw_id, int)):
                raise CdError("GITHUB_API_INVALID_PAYLOAD", f"invalid check_run id: {raw_id!r}", api_calls=api_calls)
            for str_key in ("name", "status", "conclusion", "started_at", "completed_at"):
                sval = run.get(str_key)
                if sval is not None and not isinstance(sval, str):
                    raise CdError(
                        "GITHUB_API_INVALID_PAYLOAD",
                        f"invalid check_run {str_key}: {sval!r}",
                        api_calls=api_calls,
                    )
            raw_app = run.get("app")
            if raw_app is not None:
                if not isinstance(raw_app, dict):
                    raise CdError("GITHUB_API_INVALID_PAYLOAD", "invalid check_run app", api_calls=api_calls)
                app_id = raw_app.get("id")
                if app_id is not None and (isinstance(app_id, bool) or not isinstance(app_id, int)):
                    raise CdError("GITHUB_API_INVALID_PAYLOAD", f"invalid check_run app.id: {app_id!r}", api_calls=api_calls)
                app_slug = raw_app.get("slug")
                if app_slug is not None and not isinstance(app_slug, str):
                    raise CdError("GITHUB_API_INVALID_PAYLOAD", f"invalid check_run app.slug: {app_slug!r}", api_calls=api_calls)
        all_runs.extend(runs)
        raw_total = data.get("total_count", len(all_runs))
        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
            raise CdError(
                "GITHUB_API_INVALID_PAYLOAD",
                f"invalid total_count: {raw_total!r}",
                api_calls=api_calls,
            )
        last_total = raw_total
        if len(all_runs) >= raw_total or not runs:
            break

    if last_page > 1 or len(all_runs) >= 100 or last_total >= 100:
        new_etag = None

    return {
        "not_modified": False,
        "etag": new_etag,
        "check_runs": all_runs,
        "api_calls": api_calls,
    }


def _github_get_json(
    url: str,
    *,
    token: str = "",
    timeout: float = 20.0,
) -> tuple[object, int]:
    opener = urllib.request.build_opener(_NoRedirect)
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "jcv-ops-cd-puller",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, method="GET", headers=headers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_API_RESPONSE + 1)
            if len(raw) > MAX_API_RESPONSE:
                raise CdError("GITHUB_API_RESPONSE_TOO_LARGE", "GitHub API response exceeded limit", api_calls=1)
            data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        raise CdError("GITHUB_API_HTTP_ERROR", f"GitHub API HTTP {code}", api_calls=1) from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise CdError(
            "GITHUB_API_NETWORK_ERROR",
            redact_secrets(f"GitHub API error: {type(exc).__name__}", [token]),
            api_calls=1,
        ) from None
    return data, 1


def fetch_commit_pulls(
    api_base: str,
    repo: str,
    sha: str,
    *,
    token: str = "",
    timeout: float = 20.0,
) -> dict:
    base = allowed_endpoint(api_base, GITHUB_API_DEFAULT)
    url = f"{base}/repos/{repo}/commits/{sha}/pulls?per_page=10"
    data, api_calls = _github_get_json(url, token=token, timeout=timeout)
    if not isinstance(data, list):
        raise CdError("GITHUB_API_INVALID_PAYLOAD", "pulls response must be a list", api_calls=api_calls)
    return {"pulls": data, "api_calls": api_calls}


def fetch_git_commit_tree_sha(
    api_base: str,
    repo: str,
    commit_sha: str,
    *,
    token: str = "",
    timeout: float = 20.0,
) -> dict:
    base = allowed_endpoint(api_base, GITHUB_API_DEFAULT)
    url = f"{base}/repos/{repo}/git/commits/{commit_sha}"
    data, api_calls = _github_get_json(url, token=token, timeout=timeout)
    if not isinstance(data, dict):
        raise CdError("GITHUB_API_INVALID_PAYLOAD", "git commit response must be an object", api_calls=api_calls)
    resp_sha = data.get("sha")
    if resp_sha is not None and (not isinstance(resp_sha, str) or resp_sha.lower() != commit_sha.lower()):
        raise CdError("GITHUB_API_INVALID_PAYLOAD", "git commit sha mismatch", api_calls=api_calls)
    tree_obj = data.get("tree")
    tree_sha = tree_obj.get("sha") if isinstance(tree_obj, dict) else None
    if not isinstance(tree_sha, str) or not SHA40_RE.fullmatch(tree_sha.lower()):
        raise CdError("GITHUB_API_INVALID_PAYLOAD", "missing or invalid tree.sha", api_calls=api_calls)
    return {"tree_sha": tree_sha.lower(), "api_calls": api_calls}


def _check_run_app_key(run: dict):
    """識別 check-run 來源 app，避免不同 app 的 skipped 誤套用放寬。"""
    app = run.get("app")
    if app is None:
        return None
    if isinstance(app, dict):
        app_id = app.get("id")
        if app_id is not None and not isinstance(app_id, bool) and isinstance(app_id, int):
            return ("id", app_id)
        app_slug = app.get("slug")
        if isinstance(app_slug, str) and app_slug:
            return ("slug", app_slug)
    return ("unknown", id(run))


def _latest_check_runs_by_name(check_runs: list[dict]) -> dict[str, dict]:
    grouped: dict[str, list[dict]] = {}
    for run in check_runs:
        if not isinstance(run, dict):
            continue
        name = run.get("name")
        if not isinstance(name, str) or not name:
            continue
        raw_id = run.get("id")
        if raw_id is None:
            run_id = 0
        elif isinstance(raw_id, bool) or not isinstance(raw_id, int):
            raise CdError("GITHUB_API_INVALID_PAYLOAD", f"invalid check_run id: {raw_id!r}")
        else:
            run_id = raw_id
        copy_run = dict(run)
        copy_run["_sort_key"] = (
            run_id,
            str(run.get("completed_at") or run.get("started_at") or ""),
        )
        grouped.setdefault(name, []).append(copy_run)

    latest_by_name: dict[str, dict] = {}
    for name, items in grouped.items():
        items.sort(key=lambda item: item["_sort_key"])
        chosen = items[0]
        for nxt in items[1:]:
            # 同名且同 app 時，較晚的 skipped 不可蓋掉較早的 success。
            if (
                chosen.get("status") == "completed"
                and chosen.get("conclusion") == "success"
                and nxt.get("status") == "completed"
                and nxt.get("conclusion") == "skipped"
                and _check_run_app_key(chosen) == _check_run_app_key(nxt)
            ):
                continue
            chosen = nxt
        latest_by_name[name] = chosen
    return latest_by_name


def evaluate_required_checks(required_checks: list[str], check_runs: list[dict]) -> tuple[str, dict]:
    """Return ('GREEN'|'PENDING'|'FAILED', detail_dict)."""
    latest_by_name = _latest_check_runs_by_name(check_runs)

    missing: list[str] = []
    pending: list[str] = []
    failed: list[dict] = []
    passed: list[str] = []

    for req_name in required_checks:
        run = latest_by_name.get(req_name)
        if run is None:
            missing.append(req_name)
            continue
        status = run.get("status")
        conclusion = run.get("conclusion")
        if status != "completed":
            pending.append(req_name)
        elif conclusion == "success":
            passed.append(req_name)
        else:
            failed.append({"name": req_name, "conclusion": conclusion})

    detail = {"passed": passed, "pending": pending, "missing": missing, "failed": failed}
    if failed:
        return "FAILED", detail
    if missing or pending:
        return "PENDING", detail
    return "GREEN", detail


def evaluate_required_checks_with_pr(
    required_checks: list[str],
    main_check_runs: list[dict],
    pr_check_runs: list[dict],
) -> tuple[str, dict, list[str]]:
    """Evaluate required checks per-name; main completed always wins over PR.

    Returns (status, detail_dict, pr_accepted_check_names).
    PR failure/missing/pending never marks FAILED — it stays pending/missing on main.
    """
    main_latest = _latest_check_runs_by_name(main_check_runs)
    pr_latest = _latest_check_runs_by_name(pr_check_runs)

    missing: list[str] = []
    pending: list[str] = []
    failed: list[dict] = []
    passed: list[str] = []
    pr_accepted: list[str] = []

    for req_name in required_checks:
        main_run = main_latest.get(req_name)
        if main_run is not None and main_run.get("status") == "completed":
            conclusion = main_run.get("conclusion")
            if conclusion == "success":
                passed.append(req_name)
            else:
                failed.append({"name": req_name, "conclusion": conclusion})
            continue
        pr_run = pr_latest.get(req_name)
        if pr_run is not None and pr_run.get("status") == "completed" and pr_run.get("conclusion") == "success":
            passed.append(req_name)
            pr_accepted.append(req_name)
        elif main_run is None:
            missing.append(req_name)
        else:
            pending.append(req_name)

    detail = {"passed": passed, "pending": pending, "missing": missing, "failed": failed}
    if failed:
        return "FAILED", detail, []
    if missing or pending:
        return "PENDING", detail, pr_accepted
    return "GREEN", detail, pr_accepted


def _elapsed_since_iso(iso_raw: object, now_utc: datetime) -> float | None:
    if not isinstance(iso_raw, str) or not iso_raw:
        return None
    try:
        dt = parse_iso_dt(iso_raw)
    except ValueError:
        return None
    return (now_utc - dt).total_seconds()


def _record_main_failed_checks(repo_state: dict, sha: str, check_runs: list[dict]) -> None:
    """Record completed non-success main check names for sha (accumulates per SHA)."""
    try:
        latest = _latest_check_runs_by_name(check_runs)
    except CdError:
        return
    failed_names = {
        name
        for name, run in latest.items()
        if run.get("status") == "completed" and run.get("conclusion") != "success"
    }
    if not failed_names:
        return
    existing = repo_state.get("main_failed_checks")
    if isinstance(existing, dict) and existing.get("sha") == sha:
        prev_checks = existing.get("checks") if isinstance(existing.get("checks"), list) else []
        merged = sorted(set(x for x in prev_checks if isinstance(x, str)) | failed_names)
        repo_state["main_failed_checks"] = {
            "sha": sha,
            "checks": merged,
            "any": bool(existing.get("any")),
        }
    else:
        repo_state["main_failed_checks"] = {
            "sha": sha,
            "checks": sorted(failed_names),
            "any": False,
        }


def _has_main_failed_required_check(repo_state: dict, sha: str, required_checks: list[str]) -> bool:
    mf = repo_state.get("main_failed_checks")
    if not isinstance(mf, dict) or mf.get("sha") != sha:
        return False
    if mf.get("any") is True:
        return True
    recorded = mf.get("checks")
    if not isinstance(recorded, list) or not recorded:
        return False
    rec_set = {x for x in recorded if isinstance(x, str)}
    return any(req in rec_set for req in required_checks)


def _attach_ci_source(doc: dict, ci_source: str, ci_pr_checks: list[str] | tuple[str, ...]) -> dict:
    doc["ci_source"] = ci_source
    if ci_pr_checks:
        doc["ci_pr_checks"] = list(ci_pr_checks)
    return doc


def _resolve_pr_ci_for_sha(
    *,
    api_base: str,
    repo: str,
    branch: str,
    remote_sha: str,
    mirror_dir: Path,
    repo_state: dict,
    token: str,
    now_utc: datetime,
    dry_run: bool,
) -> tuple[int | None, list[dict] | None, int]:
    """Lookup/cache eligible merged PR and fetch fresh PR head check-runs (10m interval).

    Returns (pr_number, fresh_pr_check_runs_or_None, api_calls_spent).
    """
    api_calls = 0
    existing = repo_state.get("pr_ci_cache")
    pr_cache: dict | None = (
        dict(existing)
        if isinstance(existing, dict) and existing.get("sha") == remote_sha
        else None
    )

    def _store_cache(doc: dict) -> None:
        if not dry_run:
            repo_state["pr_ci_cache"] = doc

    if pr_cache is not None and pr_cache.get("status") == "ineligible":
        return None, None, 0

    if pr_cache is None or pr_cache.get("status") in ("error", "retry_pending"):
        first_seen_utc: str | None = (
            pr_cache.get("first_seen_utc")
            if pr_cache is not None and isinstance(pr_cache.get("first_seen_utc"), str)
            else None
        )
        if pr_cache is not None:
            elapsed = _elapsed_since_iso(pr_cache.get("checked_at_utc"), now_utc)
            if elapsed is not None and 0 <= elapsed < PR_LOOKUP_RETRY_INTERVAL_SEC:
                return None, None, 0
            if pr_cache.get("status") == "retry_pending":
                first_elapsed = _elapsed_since_iso(first_seen_utc, now_utc)
                if first_elapsed is not None and first_elapsed >= PR_EMPTY_SETTLE_SEC:
                    _store_cache({
                        "sha": remote_sha,
                        "status": "ineligible",
                        "checked_at_utc": format_iso_utc(now_utc),
                        "reason": "pr_empty_or_unmerged_settled",
                    })
                    return None, None, 0

        pr_number: int | None = None
        head_sha: str | None = None
        if (
            pr_cache is not None
            and pr_cache.get("status") == "error"
            and isinstance(pr_cache.get("pr_number"), int)
            and not isinstance(pr_cache.get("pr_number"), bool)
            and pr_cache.get("pr_number") > 0
            and isinstance(pr_cache.get("head_sha"), str)
            and SHA40_RE.fullmatch(pr_cache["head_sha"])
        ):
            pr_number = pr_cache["pr_number"]
            head_sha = pr_cache["head_sha"]

        if pr_number is None or head_sha is None:
            try:
                pulls_res = fetch_commit_pulls(api_base, repo, remote_sha, token=token)
                api_calls += pulls_res["api_calls"]
            except CdError as exc:
                api_calls += exc.api_calls
                err_doc: dict = {
                    "sha": remote_sha,
                    "status": "error",
                    "checked_at_utc": format_iso_utc(now_utc),
                    "reason": "pulls_api_error",
                }
                if first_seen_utc:
                    err_doc["first_seen_utc"] = first_seen_utc
                _store_cache(err_doc)
                return None, None, api_calls

            pulls = pulls_res["pulls"]
            if len(pulls) == 0:
                _store_cache({
                    "sha": remote_sha,
                    "status": "retry_pending",
                    "first_seen_utc": first_seen_utc or format_iso_utc(now_utc),
                    "checked_at_utc": format_iso_utc(now_utc),
                    "reason": "pr_empty",
                })
                return None, None, api_calls
            if len(pulls) != 1 or not isinstance(pulls[0], dict):
                _store_cache({
                    "sha": remote_sha,
                    "status": "ineligible",
                    "checked_at_utc": format_iso_utc(now_utc),
                    "reason": f"pr_count_{len(pulls)}",
                })
                return None, None, api_calls

            pr_obj = pulls[0]
            raw_num = pr_obj.get("number")
            merged_at = pr_obj.get("merged_at")
            merge_commit_sha = pr_obj.get("merge_commit_sha")
            base_obj = pr_obj.get("base")
            head_obj = pr_obj.get("head")
            base_ref = base_obj.get("ref") if isinstance(base_obj, dict) else None
            raw_head_sha = head_obj.get("sha") if isinstance(head_obj, dict) else None
            if base_ref != branch:
                _store_cache({
                    "sha": remote_sha,
                    "status": "ineligible",
                    "checked_at_utc": format_iso_utc(now_utc),
                    "reason": "base_ref_mismatch",
                })
                return None, None, api_calls
            if not isinstance(merged_at, str) or not merged_at.strip():
                _store_cache({
                    "sha": remote_sha,
                    "status": "retry_pending",
                    "first_seen_utc": first_seen_utc or format_iso_utc(now_utc),
                    "checked_at_utc": format_iso_utc(now_utc),
                    "reason": "pr_not_merged",
                })
                return None, None, api_calls
            if (
                not isinstance(raw_num, int)
                or isinstance(raw_num, bool)
                or raw_num <= 0
                or not isinstance(merge_commit_sha, str)
                or merge_commit_sha.lower() != remote_sha.lower()
                or not isinstance(raw_head_sha, str)
                or not SHA40_RE.fullmatch(raw_head_sha.lower())
            ):
                _store_cache({
                    "sha": remote_sha,
                    "status": "ineligible",
                    "checked_at_utc": format_iso_utc(now_utc),
                    "reason": "pr_metadata_mismatch",
                })
                return None, None, api_calls

            pr_number = raw_num
            head_sha = raw_head_sha.lower()

        try:
            local_tree_sha = git_tree_sha(mirror_dir, remote_sha)
            tree_res = fetch_git_commit_tree_sha(api_base, repo, head_sha, token=token)
            api_calls += tree_res["api_calls"]
            pr_tree_sha = tree_res["tree_sha"]
        except CdError as exc:
            api_calls += exc.api_calls
            _store_cache({
                "sha": remote_sha,
                "status": "error",
                "checked_at_utc": format_iso_utc(now_utc),
                "pr_number": pr_number,
                "head_sha": head_sha,
                "reason": "tree_lookup_error",
            })
            return None, None, api_calls

        if pr_tree_sha.lower() != local_tree_sha.lower():
            _store_cache({
                "sha": remote_sha,
                "status": "ineligible",
                "checked_at_utc": format_iso_utc(now_utc),
                "pr_number": pr_number,
                "head_sha": head_sha,
                "reason": "tree_mismatch",
            })
            return None, None, api_calls

        pr_cache = {
            "sha": remote_sha,
            "status": "matched",
            "checked_at_utc": format_iso_utc(now_utc),
            "pr_number": pr_number,
            "head_sha": head_sha,
            "tree_sha": pr_tree_sha.lower(),
            "pr_check_etag": None,
            "pr_check_runs": None,
            "pr_check_attempt_utc": None,
            "pr_check_ok": False,
        }
        _store_cache(pr_cache)

    if pr_cache.get("status") != "matched":
        return None, None, api_calls

    pr_number = pr_cache.get("pr_number")
    head_sha = pr_cache.get("head_sha")
    if (
        not isinstance(pr_number, int)
        or isinstance(pr_number, bool)
        or pr_number <= 0
        or not isinstance(head_sha, str)
        or not SHA40_RE.fullmatch(head_sha)
    ):
        return None, None, api_calls

    cached_pr_runs = pr_cache.get("pr_check_runs") if isinstance(pr_cache.get("pr_check_runs"), list) else None
    pr_elapsed = _elapsed_since_iso(pr_cache.get("pr_check_attempt_utc"), now_utc)
    pr_within_interval = (
        not dry_run
        and pr_elapsed is not None
        and 0 <= pr_elapsed < PR_CI_POLL_INTERVAL_SEC
    )
    if pr_within_interval:
        if pr_cache.get("pr_check_ok") is True and cached_pr_runs is not None:
            return pr_number, cached_pr_runs, api_calls
        return pr_number, None, api_calls

    try:
        pr_api_res = fetch_check_runs(
            api_base,
            repo,
            head_sha,
            token=token,
            cached_etag=pr_cache.get("pr_check_etag"),
            cached_runs=cached_pr_runs,
        )
        api_calls += pr_api_res["api_calls"]
        trimmed_pr_runs = _trim_check_runs(pr_api_res["check_runs"])
        pr_cache["pr_check_etag"] = pr_api_res["etag"]
        pr_cache["pr_check_runs"] = trimmed_pr_runs
        pr_cache["pr_check_attempt_utc"] = format_iso_utc(now_utc)
        pr_cache["pr_check_ok"] = True
        _store_cache(pr_cache)
        return pr_number, trimmed_pr_runs, api_calls
    except CdError as exc:
        api_calls += exc.api_calls
        pr_cache["pr_check_attempt_utc"] = format_iso_utc(now_utc)
        pr_cache["pr_check_ok"] = False
        _store_cache(pr_cache)
        return pr_number, None, api_calls


# ---------------------------------------------------------------------------
# Release Integrity, Maintenance Marker, Command Runner & Pruning
# ---------------------------------------------------------------------------

def _raise_walk_error(exc: OSError) -> None:
    raise exc


def _iter_release_files(release_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirs, filenames in os.walk(str(release_dir), followlinks=False, onerror=_raise_walk_error):
        if ".git" in dirs:
            raise CdError("GIT_DIR_FORBIDDEN", f".git directory forbidden inside {release_dir}")
        for name in filenames:
            if name == ".git":
                raise CdError("GIT_DIR_FORBIDDEN", f".git file forbidden inside {release_dir}")
            full = Path(root) / name
            if full.is_symlink():
                continue
            files.append(full)
    files.sort()
    return files


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def ensure_release_manifest_and_sums(release_dir: Path, manifest_data: dict) -> None:
    if not release_dir.is_dir() or release_dir.is_symlink():
        raise CdError("RELEASE_DIR_INVALID", f"missing release directory: {release_dir}")
    _iter_release_files(release_dir)

    manifest_path = release_dir / ".jcv-release-manifest.json"
    sums_path = release_dir / "SHA256SUMS"

    if sums_path.exists():
        # Verify pre-existing SHA256SUMS first; if manifest is absent, write it and seal its digest into SHA256SUMS.
        ok, err = verify_sha256sums(release_dir)
        if not ok:
            raise CdError("SHA256_VERIFY_FAILED", err)
        if not manifest_path.exists():
            atomic_write_json(manifest_path, manifest_data, mode=0o644)
            existing_text = sums_path.read_text(encoding="utf-8")
            prefix = existing_text if (not existing_text or existing_text.endswith("\n")) else existing_text + "\n"
            new_line = f"{_file_sha256(manifest_path)}  .jcv-release-manifest.json\n"
            tmp = release_dir / f".SHA256SUMS.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            tmp.write_text(prefix + new_line, encoding="utf-8")
            os.chmod(str(tmp), 0o644)
            os.replace(str(tmp), str(sums_path))
        return

    if not manifest_path.exists():
        atomic_write_json(manifest_path, manifest_data, mode=0o644)

    lines: list[str] = []
    for fpath in _iter_release_files(release_dir):
        rel = fpath.relative_to(release_dir).as_posix()
        if rel == "SHA256SUMS":
            continue
        lines.append(f"{_file_sha256(fpath)}  {rel}")
    tmp = release_dir / f".SHA256SUMS.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    os.chmod(str(tmp), 0o644)
    os.replace(str(tmp), str(sums_path))


def verify_sha256sums(release_dir: Path) -> tuple[bool, str]:
    sums_path = release_dir / "SHA256SUMS"
    if not sums_path.exists() or sums_path.is_symlink():
        return False, "missing SHA256SUMS"
    try:
        lines = sums_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return False, f"unreadable SHA256SUMS: {type(exc).__name__}"

    expected: dict[str, str] = {}
    for idx, line in enumerate(lines, 1):
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2 or not vc.SHA256_RE.fullmatch(parts[0]):
            return False, f"malformed SHA256SUMS line {idx}"
        expected[parts[1]] = parts[0]

    release_real = release_dir.resolve()
    for rel, exp_hash in expected.items():
        if "\x00" in rel or "\\" in rel or ".." in Path(rel).parts or rel.startswith("/"):
            return False, f"unsafe path in SHA256SUMS: {rel}"
        target = release_dir / rel
        if not target.is_file() or target.is_symlink():
            return False, f"missing release file: {rel}"
        try:
            target_real = target.resolve()
            if not target_real.is_relative_to(release_real):
                return False, f"path escapes release dir: {rel}"
        except OSError as exc:
            return False, f"unresolvable path in SHA256SUMS ({type(exc).__name__}): {rel}"
        actual = _file_sha256(target)
        if actual != exp_hash:
            return False, f"checksum mismatch: {rel}"

    try:
        actual_rels = {
            fpath.relative_to(release_dir).as_posix()
            for fpath in _iter_release_files(release_dir)
            if fpath.relative_to(release_dir).as_posix() != "SHA256SUMS"
        }
    except CdError as exc:
        return False, exc.detail
    unexpected = sorted(actual_rels - set(expected.keys()))
    if unexpected:
        return False, f"unexpected release file(s): {', '.join(unexpected[:5])}"
    return True, "ok"


def list_release_names(releases_dir: Path) -> list[str]:
    if not releases_dir.is_dir():
        return []
    names: list[str] = []
    for entry in releases_dir.iterdir():
        if entry.name.startswith("."):
            continue
        if entry.is_dir() or entry.is_symlink():
            names.append(entry.name)
    names.sort()
    return names


def _list_sha_release_entries(releases_dir: Path) -> list[tuple[float, str, Path]]:
    if not releases_dir.is_dir():
        return []
    candidates: list[tuple[float, str, Path]] = []
    for entry in releases_dir.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        if not SHA40_RE.fullmatch(entry.name):
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        candidates.append((mtime, entry.name, entry))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return candidates


def _record_deployed_sha(
    comp_state: dict,
    sha: str,
    prev_sha: str | None = None,
    releases_dir: Path | None = None,
    blocked_shas: dict | None = None,
) -> list[str]:
    """記錄成功上線過的版本，供保留版數計算；舊 state 首次升級時收錄既有非壞版目錄。"""
    existing = comp_state.get("deployed_shas")
    if isinstance(existing, list):
        history = [s for s in existing if isinstance(s, str) and SHA40_RE.fullmatch(s)]
    else:
        history = []
        blocked = blocked_shas if isinstance(blocked_shas, dict) else {}
        if releases_dir is not None and releases_dir.is_dir():
            for _mtime, entry_sha, _path in reversed(_list_sha_release_entries(releases_dir)):
                if entry_sha not in blocked and entry_sha not in history:
                    history.append(entry_sha)
        for seed in (comp_state.get("prev_sha"), prev_sha, comp_state.get("current_sha")):
            if isinstance(seed, str) and SHA40_RE.fullmatch(seed) and seed not in blocked and seed not in history:
                history.append(seed)
    if SHA40_RE.fullmatch(sha):
        history = [s for s in history if s != sha] + [sha]
    if len(history) > 50:
        history = history[-50:]
    comp_state["deployed_shas"] = history
    return history


def _component_good_shas(
    state: dict,
    repo_key: str,
    comp_id: str,
    comp_state: dict,
    releases_dir: Path,
    protected_shas: set[str],
) -> set[str]:
    """回傳可用來計入保留版數的好版集合，確保 dry-run 與實際清理一致。"""
    blocked = _effective_blocked_shas(state, repo_key, comp_id)
    raw = comp_state.get("deployed_shas")
    if isinstance(raw, list):
        good = {s for s in raw if isinstance(s, str) and SHA40_RE.fullmatch(s)}
    else:
        good = {
            entry_sha
            for _mtime, entry_sha, _path in _list_sha_release_entries(releases_dir)
            if entry_sha not in blocked
        }
        cur_sha = comp_state.get("current_sha")
        prev_sha = comp_state.get("prev_sha")
        if isinstance(cur_sha, str) and SHA40_RE.fullmatch(cur_sha):
            good.add(cur_sha)
        if isinstance(prev_sha, str) and SHA40_RE.fullmatch(prev_sha):
            good.add(prev_sha)
    good.update(protected_shas)
    return good


def _select_releases_to_prune(
    entries: list[tuple[float, str, Path]],
    keep_count: int,
    protected_shas: set[str],
    *,
    good_shas: set[str] | None = None,
) -> list[tuple[str, Path]]:
    keep = max(3, int(keep_count))
    if good_shas is None:
        kept = 0
        to_remove: list[tuple[str, Path]] = []
        for _, sha, path in entries:
            if sha in protected_shas or kept < keep:
                kept += 1
                continue
            to_remove.append((sha, path))
        return to_remove

    # 只有成功上線過的版本算進保留版數；壞版只留最新一個給人查，其餘清掉。
    effective_good = set(good_shas) | set(protected_shas)
    good_entries = [(m, sha, p) for m, sha, p in entries if sha in effective_good]
    bad_entries = [(m, sha, p) for m, sha, p in entries if sha not in effective_good]

    to_remove = []
    kept_good = 0
    for _, sha, path in good_entries:
        if sha in protected_shas:
            kept_good += 1
            continue
        if kept_good < keep:
            kept_good += 1
            continue
        to_remove.append((sha, path))
    for _, sha, path in bad_entries[1:]:
        to_remove.append((sha, path))
    return to_remove


def plan_prune_releases(
    releases_dir: Path,
    keep_count: int,
    protected_shas: set[str],
    *,
    incoming_sha: str | None = None,
    good_shas: set[str] | None = None,
) -> list[str]:
    entries = _list_sha_release_entries(releases_dir)
    if incoming_sha and SHA40_RE.fullmatch(incoming_sha) and all(sha != incoming_sha for _, sha, _ in entries):
        entries = [(float("inf"), incoming_sha, releases_dir / incoming_sha)] + entries
    return [sha for sha, _ in _select_releases_to_prune(entries, keep_count, protected_shas, good_shas=good_shas)]


def prune_old_releases(
    releases_dir: Path,
    keep_count: int,
    protected_shas: set[str],
    *,
    good_shas: set[str] | None = None,
) -> tuple[list[str], list[dict]]:
    entries = _list_sha_release_entries(releases_dir)
    removed: list[str] = []
    prune_errors: list[dict] = []
    for sha, path in _select_releases_to_prune(entries, keep_count, protected_shas, good_shas=good_shas):
        try:
            shutil.rmtree(str(path), ignore_errors=False)
            removed.append(sha)
        except OSError as exc:
            prune_errors.append({"sha": sha, "error": type(exc).__name__})
    return removed, prune_errors


def render_argv(raw_argv: list[str], bindings: dict[str, str], *, label: str) -> list[str]:
    err = vc.validate_argv_command(raw_argv, label=label)
    if err:
        raise CdError("UNSAFE_COMMAND", "; ".join(err))
    rendered: list[str] = []
    for token in raw_argv:
        out = token
        for key, val in bindings.items():
            out = out.replace("{" + key + "}", val)
        for forbidden in vc.FORBIDDEN_SHELL_TOKENS:
            if forbidden in out:
                raise CdError("UNSAFE_RENDERED_ARG", f"forbidden token {forbidden!r} in rendered arg")
        rendered.append(out)
    return rendered


def run_step_commands(
    commands: list[list[str]],
    bindings: dict[str, str],
    *,
    phase: str,
    cwd: Path,
    timeout_sec: int,
    secrets_to_redact: list[str],
) -> tuple[bool, list[dict], str]:
    results: list[dict] = []
    deadline = time.monotonic() + max(MIN_PHASE_TIMEOUT_SEC, int(timeout_sec))
    for idx, raw_cmd in enumerate(commands):
        argv = render_argv(raw_cmd, bindings, label=f"{phase}[{idx}]")
        redacted_argv = [redact_secrets(a, secrets_to_redact) for a in argv]
        remaining = max(1.0, deadline - time.monotonic())
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd),
                capture_output=True,
                text=False,
                timeout=remaining,
                check=False,
            )
            dur = round(time.monotonic() - t0, 3)
            out_text = _decode_subprocess_stream(proc.stdout)
            err_text = _decode_subprocess_stream(proc.stderr)
            rec = {
                "phase": phase,
                "index": idx,
                "argv": redacted_argv,
                "returncode": proc.returncode,
                "duration_sec": dur,
                "stdout_tail": redact_secrets(out_text, secrets_to_redact)[-800:],
                "stderr_tail": redact_secrets(err_text, secrets_to_redact)[-800:],
            }
            results.append(rec)
            if proc.returncode != 0:
                return False, results, f"{phase}[{idx}] exited with {proc.returncode}"
        except subprocess.TimeoutExpired as exc:
            dur = round(time.monotonic() - t0, 3)
            out_text = _decode_subprocess_stream(getattr(exc, "stdout", None))
            err_text = _decode_subprocess_stream(getattr(exc, "stderr", None))
            results.append({
                "phase": phase,
                "index": idx,
                "argv": redacted_argv,
                "returncode": None,
                "duration_sec": dur,
                "error": "TIMEOUT",
                "stdout_tail": redact_secrets(out_text, secrets_to_redact)[-800:],
                "stderr_tail": redact_secrets(err_text, secrets_to_redact)[-800:],
            })
            return False, results, f"{phase}[{idx}] timed out"
        except OSError as exc:
            dur = round(time.monotonic() - t0, 3)
            results.append({
                "phase": phase,
                "index": idx,
                "argv": redacted_argv,
                "returncode": None,
                "duration_sec": dur,
                "error": type(exc).__name__,
            })
            return False, results, f"{phase}[{idx}] OS error: {type(exc).__name__}"
    return True, results, "ok"


def write_maintenance_marker(cd_root: Path, component_id: str, sha: str, now_utc: datetime) -> Path:
    mdir = cd_root / "maintenance"
    mdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    mpath = mdir / f"{component_id}.json"
    atomic_write_json(
        mpath,
        {
            "schema": "jcv.cd-maintenance/v1",
            "component": component_id,
            "sha": sha,
            "started_at_utc": format_iso_utc(now_utc),
            "expires_at_utc": format_iso_utc(now_utc + timedelta(minutes=5)),
        },
        mode=0o600,
    )
    return mpath


def remove_maintenance_marker(marker_path: Path | None) -> None:
    if marker_path is not None and marker_path.exists() and not marker_path.is_symlink():
        try:
            marker_path.unlink()
        except OSError:
            pass


def _clear_reconciled_marker(cd_root: Path, component: str, sha: str) -> None:
    path = cd_root / "maintenance" / f"{component}.json"
    if path.parent.is_symlink() or not path.is_file():
        return
    try:
        marker = load_json_object(path)
    except (OSError, CdError, ValueError):
        return
    if marker.get("component") == component and marker.get("sha") == sha:
        remove_maintenance_marker(path)


# ---------------------------------------------------------------------------
# Notifications & Receipts
# ---------------------------------------------------------------------------

def write_receipt(cd_root: Path, now_utc: datetime, receipt_data: dict) -> str:
    receipts_dir = cd_root / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = now_utc.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    comp = (
        receipt_data.get("component")
        or receipt_data.get("registry_id")
        or receipt_data.get("repo", "unknown").replace("/", "_")
    )
    short_sha = (receipt_data.get("sha") or "none")[:12]
    fname = f"{stamp}-{comp}-{short_sha}-{secrets.token_hex(3)}.json"
    path = receipts_dir / fname
    atomic_write_json(path, receipt_data, mode=0o600)
    return str(path)


def _redact_obj(obj: object, secrets_to_redact: list[str] | tuple[str, ...]) -> object:
    if isinstance(obj, str):
        return redact_secrets(obj, secrets_to_redact)
    if isinstance(obj, list):
        return [_redact_obj(item, secrets_to_redact) for item in obj]
    if isinstance(obj, tuple):
        return [_redact_obj(item, secrets_to_redact) for item in obj]
    if isinstance(obj, dict):
        return {k: _redact_obj(v, secrets_to_redact) for k, v in obj.items()}
    return obj


def _is_timeout_error(exc: CdError) -> bool:
    return exc.code.endswith("_TIMEOUT") or "timed out" in str(exc.detail or "").lower()


def _safe_write_receipt(
    cd_root: Path,
    now_utc: datetime,
    receipt_data: dict,
    *,
    secrets_to_redact: list[str] | tuple[str, ...] = (),
    registry_id: str | None = None,
) -> str | None:
    if registry_id:
        doc = dict(receipt_data)
        doc["registry_id"] = registry_id
    else:
        doc = receipt_data
    safe_doc = _redact_obj(doc, secrets_to_redact) if secrets_to_redact else doc
    try:
        return write_receipt(cd_root, now_utc, safe_doc)
    except (OSError, CdError) as exc:
        print(
            json.dumps(
                {"ok": False, "status": "RECEIPT_WRITE_FAILED", "detail": redact_secrets(str(exc), secrets_to_redact)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return None


def _clear_state_save_alert_marker(cd_root: Path) -> None:
    marker_path = cd_root / "receipts" / "state-save-alert.json"
    try:
        if not marker_path.exists() or "pending_text" in load_json_object(marker_path):
            return
        marker_path.unlink()
    except (OSError, ValueError, CdError):
        pass


_SUCCESS_KINDS = ("DEPLOYED", "RECONCILED")
_RETRY_NOTICE = "（上一則可能已送到）\n"


def _trim_pending_notifications(pending: list[dict]) -> list[dict]:
    excess = len(pending) - MAX_PENDING_NOTIFICATIONS
    if excess <= 0:
        return pending
    successes = [i for i, item in enumerate(pending) if item.get("kind") in _SUCCESS_KINDS]
    drop = set(successes[:excess])
    return [item for i, item in enumerate(pending) if i not in drop][-MAX_PENDING_NOTIFICATIONS:]


def _enqueue_pending_notification(
    state: dict,
    *,
    repo: str,
    sha: str | None,
    kind: str,
    text: str,
    now_utc: datetime,
    secrets_to_redact: list[str] | tuple[str, ...] = (),
    component: str | None = None,
    immediate: bool = False,
) -> dict:
    _remove_pending_notification(state, repo=repo, sha=sha, kind=kind, component=component)
    item = {
        "repo": repo,
        "sha": str(sha or ""),
        "kind": kind,
        "text": redact_secrets(text, secrets_to_redact),
        "queued_at_utc": format_iso_utc(now_utc),
    }
    if component:
        item["component"] = component
    pending = state.setdefault("pending_notifications", [])
    # A transient success must not evict an alert from a full queue.
    if not immediate or kind not in _SUCCESS_KINDS:
        pending.append(item)
        state["pending_notifications"] = _trim_pending_notifications(pending)
    return item


def _remove_pending_notification(
    state: dict, *, repo: str, sha: str | None, kind: str, component: str | None = None,
) -> bool:
    pending = state.get("pending_notifications")
    if not isinstance(pending, list):
        return False
    safe_sha = str(sha or "")
    kept = [
        item for item in pending
        if not (
            isinstance(item, dict)
            and item.get("repo") == repo
            and item.get("sha") == safe_sha
            and item.get("kind") == kind
            and item.get("component") == component
        )
    ]
    if len(kept) == len(pending):
        return False
    state["pending_notifications"] = kept
    return True


def _dispatch_state_save_failed_alert(
    *,
    cd_root: Path,
    tg_cfg: dict,
    now_utc: datetime,
    text: str | None = None,
    rate_limit: bool = True,
) -> tuple[bool, str]:
    # state.json itself is unavailable. Keep this alert in its own receipt.
    marker_path = cd_root / "receipts" / "state-save-alert.json"
    try:
        marker = load_json_object(marker_path, default={})
    except (OSError, ValueError, CdError):
        marker = {}
    pending = marker.get("pending_text")
    if isinstance(pending, str):
        text = (_RETRY_NOTICE if marker.get("unconfirmed") else "") + pending
    elif marker or text is None:
        return True, "dedup_marker_exists"
    else:
        marker = {"pending_text": text}
    marker["unconfirmed"] = True
    try:
        atomic_write_json(marker_path, marker)
    except (OSError, CdError):
        if rate_limit and now_utc.astimezone(timezone.utc).minute >= 5:
            return False, "rate_limited_hourly"
    ok, status = dispatch_telegram(tg_cfg, text)
    try:
        if ok:
            atomic_write_json(marker_path, {"alerted_at_utc": format_iso_utc(now_utc)})
        else:
            marker.pop("unconfirmed", None)
            atomic_write_json(marker_path, marker)
    except (OSError, CdError):
        pass
    return ok, status


def _clean_stg_path(raw: object) -> Path | None:
    norm = vc._lexical_posix_norm(raw) if isinstance(raw, str) and raw else None
    return Path(str(norm)) if (norm is not None and norm != vc.PurePosixPath("/")) else None


def _safe_stg_dir(p: Path) -> tuple[bool, str]:
    try: st = os.lstat(str(p))
    except OSError as exc: return False, f"無法讀取 ({type(exc).__name__})"
    mode = stat.S_IMODE(st.st_mode)
    return (not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and mode == 0o700), f"symlink/非目錄/擁有者/權限 0{mode:03o}"


def _resolve_staging_parent(cd_root: Path, repo_entry: dict, *, statvfs_fn=os.statvfs) -> tuple[Path, str | None]:
    default_parent, cfg_root = cd_root / "staging", _clean_stg_path(repo_entry.get("staging_root"))
    if cfg_root is None: return default_parent, None
    try:
        if not os.path.lexists(str(cfg_root)): cfg_root.parent.mkdir(parents=True, exist_ok=True, mode=0o700); os.mkdir(str(cfg_root), 0o700); os.chmod(str(cfg_root), 0o700)
        if not (chk := _safe_stg_dir(cfg_root))[0]: return default_parent, f"staging_root 檢查未過（{chk[1]}），退回預設：{cfg_root}"
        vfs = statvfs_fn(str(cfg_root)); free_gib = (vfs.f_bavail * (vfs.f_frsize or vfs.f_bsize)) / GIB
    except OSError as exc: return default_parent, f"staging_root 無法建立或讀取 ({type(exc).__name__})，退回預設：{cfg_root}"
    return (cfg_root, None) if free_gib > (mf := float(repo_entry.get("staging_min_free_gib", 15.0))) else (default_parent, f"staging_root 可用空間不足：{free_gib:.2f} GiB <= {mf:.2f} GiB，退回預設：{cfg_root}")


def _sweep_finalized_staging(cd_root: Path, repo_entry: dict, repo_key: str, state: dict, mirror_dir: Path, known_rts: dict[str, Path] | None = None) -> list[str]:
    def_stg, cfg_stg = cd_root / "staging", _clean_stg_path(repo_entry.get("staging_root"))
    scan_dirs = [] if (cd_root / "tx").is_symlink() else [d for d in dict.fromkeys((def_stg, cfg_stg)) if d and ((not d.is_symlink() and d.is_dir()) if d == def_stg else _safe_stg_dir(d)[0])]
    r_st, comps, rts, loaded, errs = ((state.get("repos") or {}).get(repo_key) or {}), (state.get("components") or {}), dict(known_rts or {}), bool(known_rts), []
    blocked = r_st.get("blocked_shas") if isinstance(r_st, dict) and isinstance(r_st.get("blocked_shas"), dict) else {}
    b12 = {s[:12] for s in blocked if isinstance(s, str) and SHA40_RE.fullmatch(s)}
    for sd in (scan_dirs if comps and isinstance(comps, dict) else ()):
        try: items = sorted(sd.iterdir())
        except OSError as exc: errs.append(f"無法掃描暫存目錄 ({type(exc).__name__})：{sd}"); continue
        for e in items:
            cs = comps.get(m.group(1)) if (m := re.fullmatch(r"(.+)-([0-9a-f]{12})-[0-9a-f]{8}", e.name)) else None
            cur_sha, cur_ok = (cs.get("current_sha") if isinstance(cs, dict) else None), (isinstance(cs, dict) and isinstance(cs.get("current_sha"), str) and bool(SHA40_RE.fullmatch(cs["current_sha"])))
            comp_blk = cs.get("blocked_shas") if isinstance(cs, dict) and isinstance(cs.get("blocked_shas"), dict) else {}
            comp_b12 = {s[:12] for s in comp_blk if isinstance(s, str) and SHA40_RE.fullmatch(s)}
            if not isinstance(cs, dict) or cs.get("repo") != repo_key or os.path.lexists(_prep_tx_path(cd_root, repo_entry, m.group(1))) or (cur_sha is not None and not cur_ok) or (m.group(2) not in b12 and m.group(2) not in comp_b12 and not (cur_ok and m.group(2) == cur_sha[:12])): continue
            try: est = os.lstat(str(e))
            except OSError: continue
            if not stat.S_ISDIR(est.st_mode) or est.st_uid != os.getuid(): continue
            if not loaded:
                loaded, allowed = True, list(repo_entry.get("allowed_runtime_roots") or [])
                for sh in dict.fromkeys(s for s in (r_st.get("last_completed_sha"), r_st.get("ci_green_sha"), *(c.get("current_sha") for c in comps.values() if isinstance(c, dict)), *blocked) if mirror_dir.is_dir() and isinstance(s, str) and SHA40_RE.fullmatch(s)):
                    try: doc = json.loads(git_show_file(mirror_dir, sh, CONTRACT_REL_PATH).decode("utf-8"))
                    except (CdError, UnicodeDecodeError, ValueError): continue
                    for cp in (doc.get("components") if isinstance(doc, dict) and isinstance(doc.get("components"), list) else ()):
                        if isinstance(cp, dict) and isinstance(cp.get("id"), str) and cp["id"] not in rts and isinstance(cp.get("runtime_root"), str) and vc.is_path_within_prefixes(cp["runtime_root"], allowed, resolve_symlinks=True): rts[cp["id"]] = Path(cp["runtime_root"])
            lk, ls, _ = _inspect_live_current(rts[m.group(1)]) if m.group(1) in rts else ("MISSING", None, None)
            if ((cur_ok and lk == "SHA" and ls == cur_sha) or (not cur_ok and lk == "ABSENT")) and not (res := _cleanup_staging_dir(e))[0]: errs.append(res[1])
    return errs


def _cleanup_staging_dir(staging_root: Path) -> tuple[bool, str]:
    if staging_root.parent.is_symlink() or staging_root.is_symlink():
        return False, f"暫存目標或父資料夾是捷徑，拒絕刪除：{staging_root}"
    if not staging_root.exists():
        return True, "ok"
    try:
        shutil.rmtree(str(staging_root), ignore_errors=False)
    except OSError as exc:
        return False, f"無法刪除暫存資料夾 ({type(exc).__name__})：{staging_root}"
    if staging_root.exists() or staging_root.is_symlink():
        return False, f"刪除後暫存資料夾仍存在：{staging_root}"
    return True, "ok"


def _prep_tx_path(cd_root: Path, repo_entry: dict, component_id: str) -> Path:
    raw_key = repo_entry.get("id") if isinstance(repo_entry.get("id"), str) and repo_entry.get("id") else repo_entry["repo"]
    return cd_root / "tx" / f"{re.sub(r'[^A-Za-z0-9._-]', '_', raw_key)}__{component_id}.json"


def _write_prep_tx(tx_path: Path, doc: dict) -> None:
    if tx_path.parent.is_symlink() or tx_path.is_symlink():
        raise CdError("UNSAFE_SYMLINK", f"tx path or parent is a symlink: {tx_path}")
    tx_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_json(tx_path, doc, mode=0o600)


def _unlink_prep_tx(tx_path: Path) -> tuple[bool, str]:
    if tx_path.parent.is_symlink() or tx_path.is_symlink():
        return False, f"打包紀錄路徑是捷徑：{tx_path}"
    try:
        tx_path.unlink()
    except FileNotFoundError:
        return True, "ok"
    except OSError as exc:
        return False, f"無法刪除打包紀錄 ({type(exc).__name__})：{tx_path}"
    return True, "ok"


def _try_cleanup_prep_tx(cd_root: Path, repo_entry: dict, comp_id: str, runtime_root: Path, cur_link: Path, prev_sha: str | None, prev_release_dir: Path | None, blocked_shas: dict) -> tuple[str, str | None]:
    tx_path = _prep_tx_path(cd_root, repo_entry, comp_id)
    if tx_path.parent.is_symlink() or tx_path.is_symlink(): return "REFUSED", None
    try: doc = load_json_object(tx_path)
    except FileNotFoundError: return "NONE", None
    except CdError as exc: return ("NONE" if exc.code == "MISSING_FILE" else "REFUSED"), None
    except (OSError, UnicodeDecodeError, ValueError): return "REFUSED", None
    entry_id = repo_entry.get("id") if isinstance(repo_entry.get("id"), str) and repo_entry.get("id") else None
    tx_sha, tx_prev, tx_stg = doc.get("sha"), doc.get("prev_sha"), doc.get("staging_name")
    tx_sha_opt = tx_sha if (isinstance(tx_sha, str) and SHA40_RE.fullmatch(tx_sha)) else None
    if (
        doc.get("schema") != "jcv.cd-prepare-tx/v1" or doc.get("repo") != repo_entry["repo"] or doc.get("registry_id") != entry_id
        or doc.get("component") != comp_id or tx_sha_opt is None or tx_sha_opt in blocked_shas
        or not (tx_prev is None or (isinstance(tx_prev, str) and SHA40_RE.fullmatch(tx_prev))) or tx_prev != prev_sha
        or not isinstance(tx_stg, str) or not re.fullmatch(rf"{re.escape(comp_id)}-{re.escape(tx_sha_opt[:12])}-[0-9a-f]{{8}}", tx_stg)
        or not isinstance(doc.get("started_at_utc"), str) or not doc.get("started_at_utc")
    ):
        return "REFUSED", tx_sha_opt
    releases_dir, tx_rel_dir, stg_parent = runtime_root / "releases", runtime_root / "releases" / tx_sha_opt, cd_root / "staging"
    tx_stg_parent, allowed_stg = (stg_parent if "staging_root" not in doc else _clean_stg_path(doc["staging_root"])), ({stg_parent} | ({p} if (p := _clean_stg_path(repo_entry.get("staging_root"))) is not None else set()))
    if tx_stg_parent is None or tx_stg_parent not in allowed_stg: return "REFUSED", tx_sha_opt
    tx_stg_dir, old_rel_dir = tx_stg_parent / tx_stg, stg_parent / f"{tx_stg}.old-release"
    if any(p.is_symlink() for p in (runtime_root, releases_dir, tx_rel_dir, stg_parent, tx_stg_parent, tx_stg_dir, old_rel_dir)): return "REFUSED", tx_sha_opt
    if tx_stg_parent != stg_parent and os.path.lexists(str(tx_stg_parent)) and not _safe_stg_dir(tx_stg_parent)[0]: return "REFUSED", tx_sha_opt
    def _cur_is_prev() -> bool:
        lk, ls, _ = _inspect_live_current(runtime_root)
        return (tx_prev is None and lk == "ABSENT") or (tx_prev is not None and lk == "SHA" and ls == tx_prev)
    if not _cur_is_prev(): return "REFUSED", tx_sha_opt
    if tx_rel_dir.exists():
        if old_rel_dir.exists() or (prev_release_dir is not None and (prev_release_dir.exists() or prev_release_dir.is_symlink()) and os.path.realpath(prev_release_dir) == os.path.realpath(tx_rel_dir)): return "REFUSED", tx_sha_opt
        try: stg_parent.mkdir(parents=True, exist_ok=True, mode=0o755); os.rename(str(tx_rel_dir), str(old_rel_dir))
        except OSError: return "REFUSED", tx_sha_opt
        if not _cur_is_prev():
            try: os.rename(str(old_rel_dir), str(tx_rel_dir))
            except OSError: pass
            return "REFUSED", tx_sha_opt
        if not _cleanup_release_dir(old_rel_dir, cur_link, prev_release_dir)[0]: return "REFUSED", tx_sha_opt
    elif old_rel_dir.exists() and (not _cur_is_prev() or not _cleanup_release_dir(old_rel_dir, cur_link, prev_release_dir)[0]):
        return "REFUSED", tx_sha_opt
    if not _cur_is_prev() or not _cleanup_staging_dir(tx_stg_dir)[0] or not _unlink_prep_tx(tx_path)[0]:
        return "REFUSED", tx_sha_opt
    return "CLEANED", tx_sha_opt


def _known_repo_blackout_windows(mirror_dir: Path, repo_state: dict, sha: str | None) -> list[dict]:
    windows = list(DEFAULT_GLOBAL_BLACKOUT_WINDOWS)
    if not mirror_dir.is_dir():
        return windows
    for cand in (sha, repo_state.get("ci_green_sha"), repo_state.get("last_completed_sha")):
        if not cand or not isinstance(cand, str) or not SHA40_RE.fullmatch(cand):
            continue
        try:
            raw = git_show_file(mirror_dir, cand, CONTRACT_REL_PATH)
            doc = json.loads(raw.decode("utf-8"))
        except (CdError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        repo_bws = doc.get("blackout_windows")
        if isinstance(repo_bws, list):
            for win in repo_bws:
                if isinstance(win, dict) and vc.validate_blackout_window(win, label="cached") == []:
                    windows.append(win)
        comps = doc.get("components")
        if isinstance(comps, list) and len(comps) == 1 and isinstance(comps[0], dict):
            comp_bws = comps[0].get("blackout_windows")
            if isinstance(comp_bws, list):
                for win in comp_bws:
                    if isinstance(win, dict) and vc.validate_blackout_window(win, label="cached_comp") == []:
                        windows.append(win)
        break
    return windows


def _record_github_unreachable(
    repo_state: dict,
    *,
    repo: str,
    display_name: str,
    sha: str | None,
    prev_sha: str | None,
    stage: str,
    error_detail: str,
    now_utc: datetime,
    windows: list[dict],
    cd_root: Path,
    notify,
    secrets_to_redact: list[str],
    dry_run: bool,
    registry_id: str | None = None,
) -> None:
    if dry_run:
        return
    clean_err = _sanitize_single_line(redact_secrets(error_detail, secrets_to_redact), max_len=240)
    tracker = repo_state.get("github_wait_tracker")
    if not isinstance(tracker, dict) or not isinstance(tracker.get("last_tick_utc"), str):
        repo_state["github_wait_tracker"] = {
            "sha": sha,
            "last_tick_utc": format_iso_utc(now_utc),
            "elapsed_sec": 0.0,
            "notified": False,
            "last_stage": stage,
            "last_error": clean_err,
        }
        return
    try:
        last_dt = parse_iso_dt(tracker["last_tick_utc"])
    except ValueError:
        last_dt = now_utc
    delta = non_blackout_seconds(last_dt, now_utc, windows)
    elapsed = float(tracker.get("elapsed_sec", 0.0) or 0.0) + delta
    tracker["sha"] = sha
    tracker["last_tick_utc"] = format_iso_utc(now_utc)
    tracker["elapsed_sec"] = round(elapsed, 3)
    tracker["last_stage"] = stage
    tracker["last_error"] = clean_err
    if elapsed >= WAIT_NOTIFY_THRESHOLD_SEC and not tracker.get("notified"):
        detail_msg = f"{stage}：{clean_err}"
        rpath = _safe_write_receipt(
            cd_root,
            now_utc,
            {
                "schema": "jcv.cd-receipt/v1",
                "at_utc": format_iso_utc(now_utc),
                "repo": repo,
                "sha": sha,
                "prev_sha": prev_sha,
                "outcome": "GITHUB_UNREACHABLE",
                "stage": stage,
                "elapsed_sec": round(elapsed, 1),
                "detail": detail_msg,
            },
            secrets_to_redact=secrets_to_redact,
            registry_id=registry_id,
        )
        text = format_cd_telegram(
            outcome="GITHUB_UNREACHABLE",
            repo=repo,
            display_name=display_name,
            component="*",
            sha=sha or "",
            prev_sha=prev_sha,
            detail=detail_msg,
            receipt_path=rpath,
            commit_subjects=None,
            secrets_to_redact=secrets_to_redact,
        )
        tracker["notified"] = True
        notify(registry_id or repo, sha, "GITHUB_UNREACHABLE", text)


def format_cd_telegram(
    *,
    outcome: str,
    repo: str,
    component: str,
    sha: str,
    prev_sha: str | None,
    detail: str,
    receipt_path: str | None,
    natural_acceptance: list[str] | None = None,
    display_name: str | None = None,
    commit_subjects: list[str] | None = None,
    secrets_to_redact: list[str] | tuple[str, ...] = (),
    already_deployed: bool = False,
) -> str:
    del natural_acceptance  # Retained in receipts only, omitted from Telegram messages.
    label = _sanitize_single_line(display_name, max_len=40) if display_name and display_name.strip() else repo
    short_sha = sha[:12] if sha else "無"
    short_prev = prev_sha[:12] if prev_sha else "無"
    safe_detail = _truncate_detail_preserving_save_warning(
        _sanitize_single_line(redact_secrets(detail, secrets_to_redact)),
        max_len=300,
    )

    if outcome == "DEPLOYED":
        lines = [f"{label} 裝好了"]
    elif outcome == "DEPLOYED_STATE_SAVE_FAILED":
        lines = [f"{label} 裝好了，但記錄存不進去，要人看"]
    elif outcome == "RECONCILED":
        lines = [f"{label} 正式機已是這版且健檢正常，已補上記錄，未重裝"]
    elif outcome == "STATE_MISMATCH":
        lines = [f"{label} 正式機現在的版本跟記錄不一樣，先停，等人看"]
    elif outcome == "LEFTOVER_RELEASE_DIR":
        lines = [f"{label} 有殘留的版本資料夾，要人看"]
    elif outcome == "LEFTOVER_STAGING_DIR":
        lines = [f"{label} 有殘留的暫存資料夾，要人看"]
    elif outcome == "GITHUB_UNREACHABLE":
        lines = [f"{label} 連不到 GitHub，有新版也裝不了"]
    elif outcome == "STATE_SAVE_FAILED":
        lines = [f"{label} 記錄存不進去，本輪暫停換版，要人看"]
    elif outcome == "CONTRACT_INVALID":
        lines = [f"{label} 的 deploy/cd.json 有問題，這版沒裝"]
    elif outcome == "PATH_OUT_OF_BOUNDS":
        lines = [f"{label} 的路徑超出允許範圍，這版沒裝"]
    elif outcome == "ROLLED_BACK":
        lines = [f"{label} 沒裝成，已自動退回前一版，現在照舊能用"]
    elif outcome == "ROLLED_BACK_AND_PAUSED":
        lines = [f"{label} 連兩次沒裝成，已自動退回前一版並先停，等人看"]
    elif outcome == "PAUSED":
        lines = [f"{label} 連兩次沒裝成，先停，等人看"]
    elif outcome == "ROLLBACK_FAILED":
        lines = [f"{label} 沒裝成，也沒退回前一版，已先停，請立刻看"]
    elif outcome == "MANUAL_GATE":
        lines = [f"{label} 這版需要人看，先沒裝"]
    elif outcome == "WAIT_HUMAN":
        lines = [f"{label} 這版要人看過才裝"]
    elif outcome == "CI_FAILED":
        if already_deployed:
            lines = [f"{label} 主線檢查沒過，這版已經先裝好了，沒有自動退回"]
        else:
            lines = [f"{label} 主線檢查沒過，這版沒裝"]
    elif outcome == "WAIT_TOO_LONG":
        lines = [f"{label} 這版等超過 60 分鐘還沒裝"]
    else:
        lines = [f"{label} 沒裝成（還沒切換，現在照舊能用）"]

    if commit_subjects:
        lines.append("這次改了什麼：")
        for subj in commit_subjects[:MAX_COMMIT_SUBJECT_LINES]:
            clean_subj = _sanitize_single_line(
                redact_secrets(subj, secrets_to_redact),
                max_len=MAX_COMMIT_SUBJECT_LEN,
            )
            lines.append(f"- {clean_subj}")
        extra = len(commit_subjects) - MAX_COMMIT_SUBJECT_LINES
        if extra > 0:
            lines.append(f"還有 {extra} 筆")
    else:
        lines.append("這次改了什麼：讀不到")

    if outcome in ("WAIT_TOO_LONG", "WAIT_HUMAN"):
        if safe_detail:
            lines.append(f"目前在等：{safe_detail}")
    elif outcome != "DEPLOYED" and safe_detail:
        lines.append(f"原因：{safe_detail}")

    if outcome in ("ROLLED_BACK_AND_PAUSED", "ROLLBACK_FAILED", "PAUSED"):
        lines.append(f"解除停用指令：cd_puller.py unpause --component {component}")

    lines.append(f"版號：{short_sha}（前一版：{short_prev}）")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Core Orchestration
# ---------------------------------------------------------------------------

def _secret_values_for_redaction(registry: dict, github_token: str = "") -> list[str]:
    tg_cfg = registry.get("telegram", {})
    vals: list[str] = []
    env_file = tg_cfg.get("env_file")
    if env_file:
        tg_env = read_telegram_env(env_file)
        if tg_env.get("token"):
            vals.append(tg_env["token"])
        if tg_env.get("chat_id"):
            vals.append(tg_env["chat_id"])
    if github_token:
        vals.append(github_token)
        vals.append(base64.b64encode(f"x-access-token:{github_token}".encode("utf-8")).decode("ascii"))
    return vals


def _make_bindings(
    repo: str,
    branch: str,
    comp_id: str,
    sha: str,
    prev_sha: str | None,
    runtime_root: Path,
    source_dir: Path,
    release_dir: Path,
    prev_release_dir: Path | None,
) -> dict[str, str]:
    return {
        "sha": sha,
        "prev_sha": prev_sha or "",
        "release_dir": str(release_dir),
        "prev_release_dir": str(prev_release_dir) if prev_release_dir else "",
        "runtime_root": str(runtime_root),
        "source_dir": str(source_dir),
        "component_id": comp_id,
        "current_link": str(runtime_root / "current"),
        "repo": repo,
        "release_branch": branch,
    }


def _bump_failure(
    comp_state: dict,
    sha: str,
    reason: str,
    now_utc: datetime,
    *,
    secrets_to_redact: list[str] | tuple[str, ...] = (),
) -> tuple[bool, str]:
    failures = int(comp_state.get("consecutive_failures", 0) or 0) + 1
    comp_state["consecutive_failures"] = failures
    comp_state["last_failed_sha"] = sha
    comp_state["last_failure_reason"] = redact_secrets(reason, secrets_to_redact)
    if failures >= 2:
        comp_state["paused"] = True
        comp_state["pause_reason"] = "CONSECUTIVE_FAILURES"
        comp_state["paused_at_utc"] = format_iso_utc(now_utc)
        return True, "PAUSED"
    return False, "FAILED"


def _current_points_to_dir(cur_link: Path, target_dir: Path | None) -> bool:
    if target_dir is None or not cur_link.is_symlink():
        return False
    try:
        if not cur_link.exists() or not cur_link.is_dir():
            return False
        return os.path.realpath(cur_link) == os.path.realpath(target_dir)
    except OSError:
        return False


def _inspect_live_current(runtime_root: Path) -> tuple[str, str | None, Path | None]:
    cur_link = runtime_root / "current"
    if not cur_link.is_symlink() and not cur_link.exists():
        return "ABSENT", None, None
    if not cur_link.is_symlink():
        return "NOT_SYMLINK", None, None
    try:
        if not cur_link.exists():
            return "BROKEN_SYMLINK", None, None
        resolved = Path(os.path.realpath(cur_link))
        releases_real = Path(os.path.realpath(runtime_root / "releases"))
        if resolved.is_dir() and resolved.parent == releases_real and SHA40_RE.fullmatch(resolved.name):
            return "SHA", resolved.name, resolved
        return "OTHER", None, resolved
    except OSError:
        return "BROKEN_SYMLINK", None, None


def _cleanup_release_dir(
    release_dir: Path,
    cur_link: Path,
    prev_release_dir: Path | None,
) -> tuple[bool, str]:
    """Delete a non-live, non-prev release directory and verify it is gone."""
    if release_dir.parent.is_symlink() or release_dir.is_symlink():
        return False, f"目標或父資料夾是捷徑，拒絕刪除：{release_dir}"
    if not release_dir.exists():
        return True, "ok"
    try:
        target_real = os.path.realpath(release_dir)
    except OSError as exc:
        return False, f"無法解析目標路徑 ({type(exc).__name__})：{release_dir}"
    if cur_link.is_symlink() or cur_link.exists():
        try:
            if os.path.realpath(cur_link) == target_real:
                return False, f"目標是現行使用中版本，拒絕刪除：{release_dir}"
        except OSError:
            pass
    if prev_release_dir is not None and (prev_release_dir.exists() or prev_release_dir.is_symlink()):
        try:
            if os.path.realpath(prev_release_dir) == target_real:
                return False, f"目標是前一版，拒絕刪除：{release_dir}"
        except OSError:
            pass
    try:
        shutil.rmtree(str(release_dir), ignore_errors=False)
    except OSError as exc:
        return False, f"無法刪除版本資料夾 ({type(exc).__name__})：{release_dir}"
    if release_dir.exists() or release_dir.is_symlink():
        return False, f"刪除後資料夾仍存在：{release_dir}"
    return True, "ok"


def _check_post_deploy_ci_watch(
    *,
    api_base: str,
    repo: str,
    repo_key: str,
    display_name: str,
    remote_sha: str,
    mirror_dir: Path,
    repo_state: dict,
    token: str,
    now_utc: datetime,
    cd_root: Path,
    notify,
    secrets_to_redact: list[str],
    registry_id: str | None = None,
) -> tuple[dict | None, int]:
    """Continue watching main required checks after a PR-accelerated deploy."""
    watch = repo_state.get("post_deploy_ci_watch")
    if not isinstance(watch, dict) or watch.get("sha") != remote_sha:
        return None, 0
    pr_num = watch.get("pr_number")
    ci_source = f"pr:{pr_num}" if isinstance(pr_num, int) and not isinstance(pr_num, bool) else "pr"
    started_elapsed = _elapsed_since_iso(watch.get("started_at_utc"), now_utc)
    if started_elapsed is not None and started_elapsed >= POST_DEPLOY_WATCH_MAX_SEC:
        repo_state.pop("post_deploy_ci_watch", None)
        return {
            "status": "EXPIRED_24H",
            "ci_source": ci_source,
            "elapsed_sec": round(started_elapsed, 1),
        }, 0
    last_elapsed = _elapsed_since_iso(watch.get("last_checked_utc"), now_utc)
    if last_elapsed is not None and 0 <= last_elapsed < POST_DEPLOY_WATCH_INTERVAL_SEC:
        return None, 0

    watch["last_checked_utc"] = format_iso_utc(now_utc)
    cache = repo_state.get("ci_cache", {})
    cache_matches = isinstance(cache, dict) and cache.get("sha") == remote_sha and isinstance(cache.get("check_runs"), list)
    cached_etag = cache.get("etag") if cache_matches else None
    cached_runs = cache.get("check_runs") if cache_matches else None
    try:
        api_res = fetch_check_runs(
            api_base,
            repo,
            remote_sha,
            token=token,
            cached_etag=cached_etag,
            cached_runs=cached_runs,
        )
    except CdError as exc:
        return {"status": "CHECK_ERROR", "ci_source": ci_source, "detail": exc.code}, exc.api_calls

    api_calls = api_res["api_calls"]
    trimmed_runs = _trim_check_runs(api_res["check_runs"])
    repo_state["ci_cache"] = {
        "sha": remote_sha,
        "etag": api_res["etag"],
        "check_runs": trimmed_runs,
    }
    _record_main_failed_checks(repo_state, remote_sha, trimmed_runs)
    req_checks = watch.get("required_checks")
    if not isinstance(req_checks, list) or not req_checks:
        repo_state.pop("post_deploy_ci_watch", None)
        return {"status": "SKIPPED_NO_CHECKS", "ci_source": ci_source}, api_calls

    try:
        w_status, w_detail = evaluate_required_checks(req_checks, trimmed_runs)
    except CdError as exc:
        return {"status": "CHECK_ERROR", "ci_source": ci_source, "detail": exc.code}, api_calls

    if w_status == "GREEN":
        repo_state.pop("post_deploy_ci_watch", None)
        return {"status": "GREEN", "ci_source": ci_source}, api_calls
    if w_status == "FAILED":
        if repo_state.get("ci_green_sha") == remote_sha:
            repo_state["ci_green_sha"] = None
        all_main_done = (not w_detail.get("pending") and not w_detail.get("missing"))
        if not watch.get("notified") and repo_state.get("post_deploy_ci_failed_notified_sha") != remote_sha:
            failed_names = [
                f"{item.get('name')} ({item.get('conclusion')})"
                for item in w_detail.get("failed", [])
                if isinstance(item, dict)
            ]
            reason = "未通過檢查：" + (", ".join(failed_names) if failed_names else str(w_detail.get("failed")))
            prev_for_msg = watch.get("prev_sha")
            receipt_doc = {
                "schema": "jcv.cd-receipt/v1",
                "at_utc": format_iso_utc(now_utc),
                "repo": repo,
                "sha": remote_sha,
                "prev_sha": prev_for_msg,
                "outcome": "CI_FAILED",
                "already_deployed": True,
                "detail": f"{reason}；這版已經先裝好了，沒有自動退回",
            }
            _attach_ci_source(receipt_doc, ci_source, watch.get("pr_accepted_checks") or [])
            rpath = _safe_write_receipt(
                cd_root,
                now_utc,
                receipt_doc,
                secrets_to_redact=secrets_to_redact,
                registry_id=registry_id,
            )
            subjects = (
                git_commit_subjects(mirror_dir, prev_for_msg, remote_sha, secrets_to_redact)
                if mirror_dir.is_dir()
                else None
            )
            tg_text = format_cd_telegram(
                outcome="CI_FAILED",
                repo=repo,
                display_name=display_name,
                component="*",
                sha=remote_sha,
                prev_sha=prev_for_msg,
                detail=reason,
                receipt_path=rpath,
                commit_subjects=subjects,
                secrets_to_redact=secrets_to_redact,
                already_deployed=True,
            )
            watch["notified"] = True
            repo_state["post_deploy_ci_failed_notified_sha"] = remote_sha
            repo_state["ci_failed_notified_sha"] = remote_sha
            if all_main_done:
                repo_state.pop("post_deploy_ci_watch", None)
            notify(repo_key, remote_sha, "POST_DEPLOY_CI_FAILED", tg_text)
        elif all_main_done:
            repo_state.pop("post_deploy_ci_watch", None)
        return {
            "status": "CI_FAILED",
            "ci_source": ci_source,
            "detail": w_detail,
            "notified": bool(watch.get("notified")),
        }, api_calls
    return {"status": "PENDING", "ci_source": ci_source, "detail": w_detail}, api_calls


def _deploy_component(
    *,
    notify,
    cd_root: Path,
    mirror_dir: Path,
    repo_entry: dict,
    contract: dict,
    comp: dict,
    sha: str,
    state: dict,
    now_utc: datetime,
    now_is_pinned: bool,
    budget_sec: int,
    dry_run: bool,
    secrets_to_redact: list[str],
    contract_sha256: str | None = None,
    mark_repo_completed: bool = False,
    ci_source: str = "main",
    ci_pr_checks: list[str] | tuple[str, ...] = (),
    pr_number: int | None = None,
    lock_fd: int | None = None, statvfs_fn=os.statvfs, staging_notes: list[str] | None = None,
) -> dict:
    def _live_now() -> datetime:
        return now_utc if now_is_pinned else utc_now().astimezone(timezone.utc)

    repo = repo_entry["repo"]
    repo_key = vc.registry_entry_key(repo_entry)
    entry_id = repo_entry.get("id") if isinstance(repo_entry.get("id"), str) and repo_entry.get("id") else None
    display_name = repo_display_name(repo_entry)
    branch = repo_entry["release_branch"]
    comp_id = comp["id"]
    existing_comp = state["components"].get(comp_id)
    if existing_comp is not None and existing_comp.get("repo") and existing_comp.get("repo") != repo_key:
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "status": "COMPONENT_ID_COLLISION",
            "detail": f"元件 ID {comp_id} 已被 {existing_comp.get('repo')} 佔用",
            "mutated": False,
        }
    comp_state = state["components"].setdefault(
        comp_id,
        {
            "repo": repo_key,
            "current_sha": None,
            "prev_sha": None,
            "consecutive_failures": 0,
            "paused": False,
            "pause_reason": None,
            "paused_at_utc": None,
            "last_receipt": None,
        },
    )

    comp_blocked = comp_state.get("blocked_shas")
    if isinstance(comp_blocked, dict) and sha in comp_blocked:
        blk_entry = comp_blocked[sha]
        blk_reason = blk_entry.get("reason") if isinstance(blk_entry, dict) else None
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "status": "BLOCKED_SHA",
            "detail": blk_reason or "component sha blocked",
            "mutated": False,
        }

    if comp_state.get("paused"):
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "status": "PAUSED_CIRCUIT_OPEN",
            "detail": comp_state.get("pause_reason") or "circuit breaker open",
            "mutated": False,
        }

    if comp.get("requires_human") is True:
        reason = f"元件 {comp_id} 設為 requires_human=true，需人工執行"
        if not dry_run and comp_state.get("manual_gate_notified_sha") != sha:
            rpath = _safe_write_receipt(
                cd_root,
                now_utc,
                {
                    "schema": "jcv.cd-receipt/v1",
                    "at_utc": format_iso_utc(now_utc),
                    "repo": repo,
                    "release_branch": branch,
                    "component": comp_id,
                    "sha": sha,
                    "prev_sha": comp_state.get("current_sha"),
                    "outcome": "MANUAL_GATE",
                    "detail": reason,
                },
                secrets_to_redact=secrets_to_redact,
                registry_id=entry_id,
            )
            comp_state["last_receipt"] = rpath
            text = format_cd_telegram(
                outcome="MANUAL_GATE",
                repo=repo,
                display_name=display_name,
                component=comp_id,
                sha=sha,
                prev_sha=comp_state.get("current_sha"),
                detail=reason,
                receipt_path=rpath,
                commit_subjects=git_commit_subjects(
                    mirror_dir, comp_state.get("current_sha"), sha, secrets_to_redact
                ),
                secrets_to_redact=secrets_to_redact,
            )
            comp_state["manual_gate_notified_sha"] = sha
            notify(repo_key, sha, "MANUAL_GATE", text, component=comp_id)
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "status": "MANUAL_GATE",
            "detail": reason,
            "mutated": False,
        }

    runtime_root = Path(comp["runtime_root"])
    allowed_roots = repo_entry.get("allowed_runtime_roots", [])
    if not vc.is_path_within_prefixes(str(runtime_root), allowed_roots, resolve_symlinks=True):
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "status": "PATH_OUT_OF_BOUNDS",
            "detail": f"runtime_root {runtime_root} 超出白名單 {allowed_roots}",
            "mutated": False,
        }

    effective_budget = min(int(comp["budget_sec"]), int(budget_sec))
    windows = list(DEFAULT_GLOBAL_BLACKOUT_WINDOWS)
    windows.extend(contract.get("blackout_windows", []))
    windows.extend(comp.get("blackout_windows", []))
    bw = evaluate_blackout(now_utc, windows, effective_budget)
    if not bw["allowed"]:
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "status": "WAIT_WINDOW",
            "detail": bw["window_reason"],
            "mutated": False,
        }

    for lock_file in comp.get("lock_files", []):
        if is_external_lock_busy(lock_file):
            return {
                "repo": repo,
                "component": comp_id,
                "sha": sha,
                "status": "WAIT_BUSY",
                "detail": f"外部鎖定忙碌中：{lock_file}",
                "mutated": False,
            }

    cur_link = runtime_root / "current"
    prev_sha = comp_state.get("current_sha")
    prev_release_dir = (runtime_root / "releases" / prev_sha) if prev_sha else None
    release_dir = runtime_root / "releases" / sha

    def _notify_leftover_release_once(detail_msg: str) -> None:
        if dry_run or comp_state.get("leftover_release_notified_sha") == sha:
            return
        rpath = _safe_write_receipt(
            cd_root,
            now_utc,
            {
                "schema": "jcv.cd-receipt/v1",
                "at_utc": format_iso_utc(now_utc),
                "repo": repo,
                "release_branch": branch,
                "component": comp_id,
                "sha": sha,
                "prev_sha": prev_sha,
                "outcome": "LEFTOVER_RELEASE_DIR",
                "detail": detail_msg,
            },
            secrets_to_redact=secrets_to_redact,
            registry_id=entry_id,
        )
        comp_state["last_receipt"] = rpath
        text = format_cd_telegram(
            outcome="LEFTOVER_RELEASE_DIR",
            repo=repo,
            display_name=display_name,
            component=comp_id,
            sha=sha,
            prev_sha=prev_sha,
            detail=detail_msg,
            receipt_path=rpath,
            commit_subjects=git_commit_subjects(mirror_dir, prev_sha, sha, secrets_to_redact),
            secrets_to_redact=secrets_to_redact,
        )
        comp_state["leftover_release_notified_sha"] = sha
        notify(repo_key, sha, "LEFTOVER_RELEASE_DIR", text, component=comp_id)

    def _notify_leftover_staging_once(detail_msg: str) -> None:
        if dry_run or comp_state.get("leftover_staging_notified_sha") == sha:
            return
        safe_detail = redact_secrets(detail_msg, secrets_to_redact)
        rpath = _safe_write_receipt(
            cd_root,
            now_utc,
            {
                "schema": "jcv.cd-receipt/v1",
                "at_utc": format_iso_utc(now_utc),
                "repo": repo,
                "release_branch": branch,
                "component": comp_id,
                "sha": sha,
                "prev_sha": prev_sha,
                "outcome": "LEFTOVER_STAGING_DIR",
                "detail": safe_detail,
            },
            secrets_to_redact=secrets_to_redact,
            registry_id=entry_id,
        )
        comp_state["last_receipt"] = rpath
        tg_text = format_cd_telegram(
            outcome="LEFTOVER_STAGING_DIR",
            repo=repo,
            display_name=display_name,
            component=comp_id,
            sha=sha,
            prev_sha=prev_sha,
            detail=safe_detail,
            receipt_path=rpath,
            commit_subjects=git_commit_subjects(mirror_dir, prev_sha, sha, secrets_to_redact),
            secrets_to_redact=secrets_to_redact,
        )
        comp_state["leftover_staging_notified_sha"] = sha
        notify(repo_key, sha, "LEFTOVER_STAGING_DIR", tg_text, component=comp_id)

    # Reconcile live `current` against recorded `current_sha` before deploying.
    def _state_mismatch(mismatch_reason: str, mismatch_tg_detail: str) -> dict:
        if not dry_run and comp_state.get("state_mismatch_notified_sha") != sha:
            rpath = _safe_write_receipt(
                cd_root, now_utc,
                {
                    "schema": "jcv.cd-receipt/v1", "at_utc": format_iso_utc(now_utc),
                    "repo": repo, "release_branch": branch, "component": comp_id,
                    "sha": sha, "prev_sha": prev_sha, "outcome": "STATE_MISMATCH", "detail": mismatch_reason,
                },
                secrets_to_redact=secrets_to_redact, registry_id=entry_id,
            )
            comp_state["last_receipt"] = rpath
            text = format_cd_telegram(
                outcome="STATE_MISMATCH", repo=repo, display_name=display_name, component=comp_id,
                sha=sha, prev_sha=prev_sha, detail=mismatch_tg_detail, receipt_path=rpath,
                commit_subjects=git_commit_subjects(mirror_dir, prev_sha, sha, secrets_to_redact),
                secrets_to_redact=secrets_to_redact,
            )
            comp_state["state_mismatch_notified_sha"] = sha
            notify(repo_key, sha, "STATE_MISMATCH", text, component=comp_id)
        return {"repo": repo, "component": comp_id, "sha": sha, "prev_sha": prev_sha, "status": "STATE_MISMATCH", "detail": mismatch_reason, "mutated": False}

    live_kind, live_sha, live_dir = _inspect_live_current(runtime_root)
    state_matches_live = (
        (prev_sha is None and live_kind == "ABSENT")
        or (prev_sha is not None and live_kind == "SHA" and live_sha == prev_sha)
    )
    if state_matches_live:
        if not dry_run:
            comp_state.pop("state_mismatch_notified_sha", None)
    else:
        if live_kind == "SHA" and live_sha == sha and live_dir is not None:
            if dry_run:
                return _attach_ci_source({
                    "repo": repo,
                    "component": comp_id,
                    "sha": sha,
                    "prev_sha": prev_sha,
                    "status": "WOULD_RECONCILE",
                    "detail": f"正式機 current 已指向 {sha[:12]}，預計健檢後補上記錄（dry-run 未執行）",
                    "mutated": False,
                }, ci_source, ci_pr_checks)
            rec_bindings = _make_bindings(
                repo, branch, comp_id, sha, prev_sha, runtime_root, live_dir, live_dir, prev_release_dir
            )
            rec_hc_ok, rec_hc_steps, rec_hc_err = run_step_commands(
                comp["healthcheck"],
                rec_bindings,
                phase="reconcile_healthcheck",
                cwd=live_dir,
                timeout_sec=min(60, max(MIN_PHASE_TIMEOUT_SEC, effective_budget)),
                secrets_to_redact=secrets_to_redact,
            )
            if rec_hc_ok:
                comp_state["prev_sha"] = prev_sha
                comp_state["current_sha"] = sha
                _record_deployed_sha(
                    comp_state,
                    sha,
                    prev_sha=prev_sha,
                    releases_dir=runtime_root / "releases",
                    blocked_shas=_effective_blocked_shas(state, repo_key, comp_id),
                )
                comp_state["consecutive_failures"] = 0
                comp_state["paused"] = False
                comp_state["pause_reason"] = None
                comp_state["paused_at_utc"] = None
                comp_state.pop("wait_tracker", None)
                comp_state.pop("wait_human_notified_sha", None)
                comp_state.pop("leftover_release_notified_sha", None)
                comp_state.pop("leftover_staging", None)
                comp_state.pop("leftover_staging_notified_sha", None)
                comp_state.pop("state_mismatch_notified_sha", None)
                comp_state.pop("pre_activate_timeouts", None)
                repo_st_rec = state["repos"].setdefault(repo_key, {})
                repo_st_rec.pop("wait_tracker", None)
                if contract_sha256:
                    repo_st_rec["approved_contract_sha256"] = contract_sha256
                if mark_repo_completed:
                    repo_st_rec["last_completed_sha"] = sha
                    repo_st_rec.pop("approved_gate_sha", None)
                    repo_st_rec.pop("pr_ci_cache", None)
                    repo_st_rec.pop("ci_poll", None)
                    repo_st_rec.pop("ci_poll_throttle", None)
                if ci_pr_checks:
                    existing_w = repo_st_rec.get("post_deploy_ci_watch")
                    started_utc = (
                        existing_w.get("started_at_utc")
                        if isinstance(existing_w, dict) and existing_w.get("sha") == sha and existing_w.get("started_at_utc")
                        else format_iso_utc(now_utc)
                    )
                    repo_st_rec["post_deploy_ci_watch"] = {
                        "sha": sha,
                        "prev_sha": prev_sha,
                        "pr_number": pr_number,
                        "required_checks": list(contract.get("required_checks", [])),
                        "pr_accepted_checks": list(ci_pr_checks),
                        "started_at_utc": started_utc,
                        "last_checked_utc": format_iso_utc(now_utc),
                        "notified": bool(isinstance(existing_w, dict) and existing_w.get("sha") == sha and existing_w.get("notified")),
                    }
                rec_receipt_doc = {
                    "schema": "jcv.cd-receipt/v1",
                    "at_utc": format_iso_utc(now_utc),
                    "repo": repo,
                    "release_branch": branch,
                    "component": comp_id,
                    "sha": sha,
                    "prev_sha": prev_sha,
                    "outcome": "RECONCILED",
                    "detail": "current 已指向目標版本且健檢通過，補上記錄未重裝",
                    "steps": rec_hc_steps,
                }
                _attach_ci_source(rec_receipt_doc, ci_source, ci_pr_checks)
                rpath = _safe_write_receipt(
                    cd_root,
                    now_utc,
                    rec_receipt_doc,
                    secrets_to_redact=secrets_to_redact,
                    registry_id=entry_id,
                )
                comp_state["last_receipt"] = rpath
                commit_subjects = git_commit_subjects(mirror_dir, prev_sha, sha, secrets_to_redact)
                rec_tg_text = format_cd_telegram(
                    outcome="RECONCILED",
                    repo=repo,
                    display_name=display_name,
                    component=comp_id,
                    sha=sha,
                    prev_sha=prev_sha,
                    detail="正式機已是這版且健檢過關，未重裝",
                    receipt_path=rpath,
                    commit_subjects=commit_subjects,
                    secrets_to_redact=secrets_to_redact,
                )
                def _rec_save_alert(err: str) -> str:
                    return format_cd_telegram(
                        outcome="DEPLOYED_STATE_SAVE_FAILED",
                        repo=repo,
                        display_name=display_name,
                        component=comp_id,
                        sha=sha,
                        prev_sha=prev_sha,
                        detail=f"{display_name} 已經裝好 {sha[:12]}，記錄沒存到：{err}",
                        receipt_path=rpath,
                        commit_subjects=commit_subjects,
                        secrets_to_redact=secrets_to_redact,
                    )

                (save_ok, save_err), (tg_ok, tg_status) = notify(
                    repo_key, sha, "RECONCILED", rec_tg_text, component=comp_id, alert_text_fn=_rec_save_alert,
                )
                if save_ok:
                    rec_errs = _sweep_finalized_staging(cd_root, repo_entry, repo_key, state, mirror_dir, {comp_id: runtime_root})
                    return _attach_ci_source({
                        "repo": repo,
                        "component": comp_id,
                        "sha": sha,
                        "prev_sha": prev_sha,
                        "status": "RECONCILED",
                        "receipt_path": rpath,
                        "telegram": {"ok": tg_ok, "status": tg_status},
                        "mutated": True,
                        **({"staging_cleanup_error": "；".join(rec_errs)} if rec_errs else {}),
                    }, ci_source, ci_pr_checks)
                return _attach_ci_source({
                    "repo": repo,
                    "component": comp_id,
                    "sha": sha,
                    "prev_sha": prev_sha,
                    "status": "STATE_SAVE_FAILED",
                    "detail": save_err,
                    "receipt_path": rpath,
                    "mutated": True,
                }, ci_source, ci_pr_checks)
            rec_last_line = _extract_step_last_output_line(rec_hc_steps[-1] if rec_hc_steps else None, secrets_to_redact)
            mismatch_reason = f"正式機 current 已指向目標版 {sha[:12]} 但健檢未過：{rec_hc_err}"
            if rec_last_line:
                mismatch_tg_detail = f"{mismatch_reason}：{rec_last_line}"
            else:
                mismatch_tg_detail = mismatch_reason
        else:
            live_desc = live_sha[:12] if (live_kind == "SHA" and live_sha) else (str(live_dir) if live_dir else live_kind)
            prev_desc = prev_sha[:12] if prev_sha else "無"
            mismatch_reason = f"記錄版本是 {prev_desc}，但正式機 current 實際是 {live_desc}"
            mismatch_tg_detail = mismatch_reason

        return _state_mismatch(mismatch_reason, mismatch_tg_detail)

    tx_status, old_tx_sha = ("NONE", None) if dry_run else _try_cleanup_prep_tx(cd_root, repo_entry, comp_id, runtime_root, cur_link, prev_sha, prev_release_dir, _effective_blocked_shas(state, repo_key, comp_id))
    if not dry_run and (post := _inspect_live_current(runtime_root)) != (live_kind, live_sha, live_dir):
        post_desc = post[1][:12] if (post[0] == "SHA" and post[1]) else (str(post[2]) if post[2] else post[0])
        msg = f"記錄版本是 {prev_sha[:12] if prev_sha else '無'}，但正式機 current 實際是 {post_desc}"
        return _state_mismatch(msg, msg)

    if release_dir.exists() or release_dir.is_symlink():
        detail_msg = f"不可變目錄已存在，拒絕覆寫：{release_dir}"
        _notify_leftover_release_once(detail_msg)
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "status": "RELEASE_EXISTS_REFUSED",
            "detail": detail_msg,
            "mutated": False,
        }

    if dry_run:
        protected_dry = {sha}
        if prev_sha:
            protected_dry.add(prev_sha)
        would_prune = plan_prune_releases(
            runtime_root / "releases",
            comp.get("keep_releases", 3),
            protected_dry,
            incoming_sha=sha,
            good_shas=_component_good_shas(
                state,
                repo_key,
                comp_id,
                comp_state,
                runtime_root / "releases",
                protected_dry,
            ),
        )
        return _attach_ci_source({
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "prev_sha": prev_sha,
            "runtime_root": str(runtime_root),
            "release_dir": str(release_dir),
            "would_prune": would_prune,
            "status": "WOULD_DEPLOY",
            "detail": f"預計將 {comp_id} 切換至 {sha[:12]}（dry-run 未執行任何修改）",
            "mutated": False,
        }, ci_source, ci_pr_checks)

    staging_parent, staging_fallback = _resolve_staging_parent(cd_root, repo_entry, statvfs_fn=statvfs_fn)
    if staging_fallback and staging_notes is not None: staging_notes.append(staging_fallback)
    staging_root = staging_parent / f"{comp_id}-{sha[:12]}-{secrets.token_hex(4)}"
    source_dir = staging_root / "source"
    bindings = _make_bindings(
        repo, branch, comp_id, sha, prev_sha, runtime_root, source_dir, release_dir, prev_release_dir
    )
    all_steps: list[dict] = []
    deploy_deadline = None
    prep_tx_path = _prep_tx_path(cd_root, repo_entry, comp_id)
    prep_tx_active = False
    release_cleanup_failed = False

    def _cleanup_pre_activate_release() -> tuple[bool, str]:
        nonlocal release_cleanup_failed
        ok, err = _cleanup_release_dir(release_dir, cur_link, prev_release_dir)
        if not ok:
            release_cleanup_failed = True
        return ok, err

    @contextmanager
    def _timed_step(phase: str):
        start = time.monotonic()
        try:
            yield
        finally:
            all_steps.append({
                "phase": phase,
                "index": 0,
                "duration_sec": round(time.monotonic() - start, 3),
            })

    def _finalize_failure(
        outcome: str,
        detail: str,
        *,
        mark_blocked: bool = True,
        failed_steps: tuple[dict | None, ...] = (),
    ) -> dict:
        state["repos"].setdefault(repo_key, {}).pop("wait_tracker", None)
        comp_state.pop("wait_tracker", None)
        comp_state.pop("pre_activate_timeouts", None)
        safe_detail = redact_secrets(detail, secrets_to_redact)
        step_last_line: str | None = None
        for st_rec in failed_steps:
            cand_line = _extract_step_last_output_line(st_rec, secrets_to_redact)
            if cand_line:
                step_last_line = cand_line
                break
        tg_detail = f"{safe_detail}：{step_last_line}" if step_last_line else safe_detail
        if mark_blocked:
            # 元件自身失敗只封鎖該元件的 SHA，避免連坐同 repo 其他健康元件與看守。
            comp_state.setdefault("blocked_shas", {})[sha] = {
                "reason": safe_detail,
                "at_utc": format_iso_utc(_live_now()),
            }
        receipt_doc = {
            "schema": "jcv.cd-receipt/v1",
            "at_utc": format_iso_utc(_live_now()),
            "repo": repo,
            "release_branch": branch,
            "component": comp_id,
            "sha": sha,
            "prev_sha": prev_sha,
            "outcome": outcome,
            "detail": safe_detail,
            "consecutive_failures": comp_state.get("consecutive_failures", 0),
            "paused": comp_state.get("paused", False),
            "deploy_budget_started_after_export": deploy_deadline is not None,
            "steps": all_steps,
        }
        _attach_ci_source(receipt_doc, ci_source, ci_pr_checks)
        receipt_path = _safe_write_receipt(
            cd_root,
            now_utc,
            receipt_doc,
            secrets_to_redact=secrets_to_redact,
            registry_id=entry_id,
        )
        comp_state["last_receipt"] = receipt_path
        commit_subjects = git_commit_subjects(mirror_dir, prev_sha, sha, secrets_to_redact)
        tg_text = format_cd_telegram(
            outcome=outcome,
            repo=repo,
            display_name=display_name,
            component=comp_id,
            sha=sha,
            prev_sha=prev_sha,
            detail=tg_detail,
            receipt_path=receipt_path,
            commit_subjects=commit_subjects,
            secrets_to_redact=secrets_to_redact,
        )
        def _fail_save_alert(err: str) -> str:
            return format_cd_telegram(
                outcome=outcome,
                repo=repo,
                display_name=display_name,
                component=comp_id,
                sha=sha,
                prev_sha=prev_sha,
                detail=f"{tg_detail}（另注意：記錄存不進去：{err}）",
                receipt_path=receipt_path,
                commit_subjects=commit_subjects,
                secrets_to_redact=secrets_to_redact,
            )

        (save_ok, save_err), (tg_ok, tg_status) = notify(
            repo_key, sha, outcome, tg_text, component=comp_id, alert_text_fn=_fail_save_alert,
        )
        msg_detail = safe_detail if save_ok else f"{safe_detail}（另注意：記錄存不進去：{save_err}）"
        if save_ok:
            return _attach_ci_source({
                "repo": repo,
                "component": comp_id,
                "sha": sha,
                "prev_sha": prev_sha,
                "status": outcome,
                "detail": msg_detail,
                "paused": comp_state.get("paused", False),
                "consecutive_failures": comp_state.get("consecutive_failures", 0),
                "receipt_path": receipt_path,
                "telegram": {"ok": tg_ok, "status": tg_status},
                "mutated": True,
            }, ci_source, ci_pr_checks)
        return _attach_ci_source({
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "prev_sha": prev_sha,
            "status": "STATE_SAVE_FAILED",
            "detail": msg_detail,
            "paused": comp_state.get("paused", False),
            "consecutive_failures": comp_state.get("consecutive_failures", 0),
            "receipt_path": receipt_path,
            "mutated": True,
        }, ci_source, ci_pr_checks)

    def _return_wait_busy(step_rec: dict, fallback_msg: str) -> dict:
        clean_ok, clean_err = _cleanup_pre_activate_release()
        detail = _last_step_output_line(step_rec, fallback_msg, secrets_to_redact)
        if not clean_ok:
            full_err = f"{detail}；清理殘留資料夾失敗：{clean_err}"
            _notify_leftover_release_once(full_err)
            return {
                "repo": repo,
                "component": comp_id,
                "sha": sha,
                "prev_sha": prev_sha,
                "status": "RELEASE_CLEANUP_FAILED",
                "detail": full_err,
                "mutated": False,
            }
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "prev_sha": prev_sha,
            "status": "WAIT_BUSY",
            "detail": detail,
            "mutated": False,
        }

    def _return_wait_human(step_rec: dict, fallback_msg: str) -> dict:
        clean_ok, clean_err = _cleanup_pre_activate_release()
        state["repos"].setdefault(repo_key, {}).pop("wait_tracker", None)
        comp_state.pop("wait_tracker", None)
        detail = _last_step_output_line(step_rec, fallback_msg, secrets_to_redact)
        if not clean_ok:
            full_err = f"{detail}；清理殘留資料夾失敗：{clean_err}"
            _notify_leftover_release_once(full_err)
            return {
                "repo": repo,
                "component": comp_id,
                "sha": sha,
                "prev_sha": prev_sha,
                "status": "RELEASE_CLEANUP_FAILED",
                "detail": full_err,
                "mutated": False,
            }
        if comp_state.get("wait_human_notified_sha") != sha:
            rpath = _safe_write_receipt(
                cd_root,
                now_utc,
                {
                    "schema": "jcv.cd-receipt/v1",
                    "at_utc": format_iso_utc(now_utc),
                    "repo": repo,
                    "release_branch": branch,
                    "component": comp_id,
                    "sha": sha,
                    "prev_sha": prev_sha,
                    "outcome": "WAIT_HUMAN",
                    "detail": detail,
                },
                secrets_to_redact=secrets_to_redact,
                registry_id=entry_id,
            )
            comp_state["last_receipt"] = rpath
            text = format_cd_telegram(
                outcome="WAIT_HUMAN",
                repo=repo,
                display_name=display_name,
                component=comp_id,
                sha=sha,
                prev_sha=prev_sha,
                detail=detail,
                receipt_path=rpath,
                commit_subjects=git_commit_subjects(mirror_dir, prev_sha, sha, secrets_to_redact),
                secrets_to_redact=secrets_to_redact,
            )
            comp_state["wait_human_notified_sha"] = sha
            notify(repo_key, sha, "WAIT_HUMAN", text, component=comp_id)
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "prev_sha": prev_sha,
            "status": "WAIT_HUMAN",
            "detail": detail,
            "mutated": False,
        }

    def _handle_pre_activate_timeout(
        outcome_on_fail: str,
        detail_msg: str,
        *,
        failed_step: dict | None = None,
    ) -> dict:
        tracker = comp_state.get("pre_activate_timeouts")
        if isinstance(tracker, dict) and tracker.get("sha") == sha:
            count = int(tracker.get("count", 0) or 0) + 1
        else:
            count = 1
        clean_ok, clean_err = _cleanup_pre_activate_release()
        if count < 3:
            comp_state["pre_activate_timeouts"] = {"sha": sha, "count": count}
            if not clean_ok:
                full_err = f"{detail_msg}；清理殘留資料夾失敗：{clean_err}"
                _notify_leftover_release_once(full_err)
                return {
                    "repo": repo,
                    "component": comp_id,
                    "sha": sha,
                    "prev_sha": prev_sha,
                    "status": "RELEASE_CLEANUP_FAILED",
                    "detail": full_err,
                    "mutated": False,
                }
            return {
                "repo": repo,
                "component": comp_id,
                "sha": sha,
                "prev_sha": prev_sha,
                "status": "WAIT_BUSY",
                "detail": f"{detail_msg}（第 {count}/3 次逾時，稍後重試）",
                "mutated": False,
            }
        comp_state.pop("pre_activate_timeouts", None)
        fail_detail = detail_msg if clean_ok else f"{detail_msg}；清理殘留資料夾失敗：{clean_err}"
        paused_now, _ = _bump_failure(comp_state, sha, fail_detail, now_utc, secrets_to_redact=secrets_to_redact)
        return _finalize_failure(
            "PAUSED" if paused_now else outcome_on_fail,
            fail_detail,
            mark_blocked=True,
            failed_steps=(failed_step,) if failed_step is not None else (),
        )

    recorded_leftover = comp_state.get("leftover_staging")
    existing_leftover_path: Path | None = None
    if isinstance(recorded_leftover, dict) and recorded_leftover.get("sha") == sha:
        rec_p = recorded_leftover.get("path")
        if isinstance(rec_p, str) and rec_p:
            cand_p = Path(rec_p)
            if cand_p.exists() or cand_p.is_symlink():
                existing_leftover_path = cand_p
    if existing_leftover_path is None:
        prefix = f"{comp_id}-{sha[:12]}-"
        for scan_dir in dict.fromkeys((staging_parent, cd_root / "staging")):
            if not scan_dir.is_dir() or scan_dir.is_symlink(): continue
            try: staging_entries = sorted(scan_dir.iterdir())
            except FileNotFoundError: continue
            except OSError as exc:
                err_msg = redact_secrets(f"無法掃描暫存目錄 ({type(exc).__name__}): {exc}", secrets_to_redact)
                paused_now, _ = _bump_failure(comp_state, sha, err_msg, now_utc, secrets_to_redact=secrets_to_redact)
                return _finalize_failure("PAUSED" if paused_now else "PREPARE_FAILED", err_msg)
            existing_leftover_path = next((e for e in staging_entries if e.name.startswith(prefix)), None)
            if existing_leftover_path is not None: break
    if existing_leftover_path is not None:
        leftover_msg = f"暫存資料夾殘留未清乾淨，拒絕建立新副本：{existing_leftover_path}"
        comp_state["leftover_staging"] = {"sha": sha, "path": str(existing_leftover_path)}
        _notify_leftover_staging_once(leftover_msg)
        return {
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "prev_sha": prev_sha,
            "status": "STAGING_CLEANUP_FAILED",
            "detail": leftover_msg,
            "mutated": False,
        }
    if isinstance(recorded_leftover, dict):
        comp_state.pop("leftover_staging", None)
        comp_state.pop("leftover_staging_notified_sha", None)

    try:
        try:
            if (cd_root / "staging").is_symlink() or staging_parent.is_symlink() or (runtime_root / "releases").is_symlink():
                raise OSError("staging or releases parent is a symlink")
            if tx_status == "REFUSED" and old_tx_sha != sha:
                stale_p = prep_tx_path.with_name(f"{prep_tx_path.name}.stale-{old_tx_sha[:12] if (isinstance(old_tx_sha, str) and SHA40_RE.fullmatch(old_tx_sha)) else 'bad'}")
                if prep_tx_path.parent.is_symlink() or prep_tx_path.is_symlink() or stale_p.is_symlink(): raise OSError(f"tx or stale path is a symlink: {prep_tx_path}")
                os.replace(str(prep_tx_path), str(stale_p))
            _write_prep_tx(prep_tx_path, {
                "schema": "jcv.cd-prepare-tx/v1", "repo": repo, "registry_id": entry_id, "component": comp_id,
                "sha": sha, "prev_sha": prev_sha, "staging_name": staging_root.name, "staging_root": str(staging_parent), "started_at_utc": format_iso_utc(now_utc),
            })
            prep_tx_active = True
            if staging_parent != cd_root / "staging": staging_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            staging_root.mkdir(parents=True, exist_ok=True, mode=0o755)
            (runtime_root / "releases").mkdir(parents=True, exist_ok=True, mode=0o755)
        except (OSError, CdError) as exc:
            err_msg = redact_secrets(f"建立暫存、版本資料夾或打包紀錄失敗 ({type(exc).__name__}): {exc}", secrets_to_redact)
            clean_ok, clean_err = _cleanup_pre_activate_release()
            fail_detail = err_msg if clean_ok else f"{err_msg}；清理殘留資料夾失敗：{clean_err}"
            paused_now, _ = _bump_failure(comp_state, sha, fail_detail, now_utc, secrets_to_redact=secrets_to_redact)
            return _finalize_failure("PAUSED" if paused_now else "PREPARE_FAILED", fail_detail)
        # Export clean source first so {source_dir} is available during preflight and prepare_release
        try:
            with _timed_step("export_clean_source"):
                export_clean_source(mirror_dir, sha, source_dir, None, lock_fd)
        except (CdError, OSError) as exc:
            if isinstance(exc, CdError) and _is_timeout_error(exc):
                clean_ok, clean_err = _cleanup_pre_activate_release()
                if not clean_ok:
                    full_err = f"{exc.detail}；清理殘留資料夾失敗：{clean_err}"
                    _notify_leftover_release_once(full_err)
                    return {
                        "repo": repo,
                        "component": comp_id,
                        "sha": sha,
                        "prev_sha": prev_sha,
                        "status": "RELEASE_CLEANUP_FAILED",
                        "detail": full_err,
                        "mutated": False,
                    }
                return {
                    "repo": repo,
                    "component": comp_id,
                    "sha": sha,
                    "prev_sha": prev_sha,
                    "status": "WAIT_BUSY",
                    "detail": redact_secrets(exc.detail, secrets_to_redact),
                    "mutated": False,
                }
            raw_err = exc.detail if isinstance(exc, CdError) else f"source export OS error ({type(exc).__name__}): {exc}"
            clean_ok, clean_err = _cleanup_pre_activate_release()
            fail_detail = raw_err if clean_ok else f"{raw_err}；清理殘留資料夾失敗：{clean_err}"
            paused_now, _ = _bump_failure(comp_state, sha, fail_detail, now_utc, secrets_to_redact=secrets_to_redact)
            return _finalize_failure("PAUSED" if paused_now else "PREPARE_FAILED", fail_detail)

        post_export_now = _live_now()
        bw = evaluate_blackout(post_export_now, windows, effective_budget)
        if not bw["allowed"]:
            return {
                "repo": repo,
                "component": comp_id,
                "sha": sha,
                "status": "WAIT_WINDOW",
                "detail": bw["window_reason"],
                "mutated": False,
            }

        deploy_deadline = time.monotonic() + effective_budget

        def _rem_sec(cap: int | None = None) -> int:
            rem = max(MIN_PHASE_TIMEOUT_SEC, int(deploy_deadline - time.monotonic()))
            return min(cap, rem) if cap is not None else rem

        # Phase 1: preflight
        if comp.get("preflight"):
            ok, pre_steps, err_msg = run_step_commands(
                comp["preflight"],
                bindings,
                phase="preflight",
                cwd=runtime_root,
                timeout_sec=min(60, max(MIN_PHASE_TIMEOUT_SEC, effective_budget)),
                secrets_to_redact=secrets_to_redact,
            )
            all_steps.extend(pre_steps)
            if not ok:
                last_step = pre_steps[-1] if pre_steps else {}
                if last_step.get("returncode") == BUSY_EXIT_CODE:
                    return _return_wait_busy(last_step, err_msg)
                if last_step.get("returncode") == HUMAN_WAIT_EXIT_CODE:
                    return _return_wait_human(last_step, err_msg)
                if last_step.get("error") == "TIMEOUT":
                    return _handle_pre_activate_timeout("PREFLIGHT_FAILED", err_msg, failed_step=last_step)
                paused_now, _ = _bump_failure(comp_state, sha, err_msg, now_utc, secrets_to_redact=secrets_to_redact)
                return _finalize_failure(
                    "PAUSED" if paused_now else "PREFLIGHT_FAILED",
                    err_msg,
                    failed_steps=(last_step,),
                )

        # Phase 2: prepare_release
        ok, prep_steps, err_msg = run_step_commands(
            comp["prepare_release"],
            bindings,
            phase="prepare_release",
            cwd=source_dir,
            timeout_sec=_rem_sec(),
            secrets_to_redact=secrets_to_redact,
        )
        all_steps.extend(prep_steps)
        if not ok:
            last_step = prep_steps[-1] if prep_steps else {}
            if last_step.get("returncode") == BUSY_EXIT_CODE:
                return _return_wait_busy(last_step, err_msg)
            if last_step.get("returncode") == HUMAN_WAIT_EXIT_CODE:
                return _return_wait_human(last_step, err_msg)
            if last_step.get("error") == "TIMEOUT":
                return _handle_pre_activate_timeout("PREPARE_FAILED", err_msg, failed_step=last_step)
            clean_ok, clean_err = _cleanup_pre_activate_release()
            fail_detail = err_msg if clean_ok else f"{err_msg}；清理殘留資料夾失敗：{clean_err}"
            paused_now, _ = _bump_failure(comp_state, sha, fail_detail, now_utc, secrets_to_redact=secrets_to_redact)
            return _finalize_failure(
                "PAUSED" if paused_now else "PREPARE_FAILED",
                fail_detail,
                failed_steps=(last_step,),
            )

        # Ensure release manifest + SHA256SUMS + verify before activate
        try:
            with _timed_step("ensure_release_manifest_and_sums"):
                ensure_release_manifest_and_sums(
                    release_dir,
                    {
                        "schema": "jcv.release-manifest/v1",
                        "repo": repo,
                        "release_branch": branch,
                        "component": comp_id,
                        "sha": sha,
                        "built_at_utc": format_iso_utc(_live_now()),
                    },
                )
                sum_ok, sum_err = verify_sha256sums(release_dir)
                if not sum_ok:
                    raise CdError("SHA256_VERIFY_FAILED", sum_err)
        except (CdError, OSError) as exc:
            outcome_on_err = "VERIFY_FAILED" if isinstance(exc, CdError) else "PREPARE_FAILED"
            raw_err = exc.detail if isinstance(exc, CdError) else f"產生版本清單失敗 ({type(exc).__name__}): {exc}"
            clean_ok, clean_err = _cleanup_pre_activate_release()
            fail_detail = raw_err if clean_ok else f"{raw_err}；清理殘留資料夾失敗：{clean_err}"
            paused_now, _ = _bump_failure(comp_state, sha, fail_detail, _live_now(), secrets_to_redact=secrets_to_redact)
            return _finalize_failure("PAUSED" if paused_now else outcome_on_err, fail_detail)

        # Re-check remaining budget and blackout margin right before activate
        rem_before_act = deploy_deadline - time.monotonic()
        if rem_before_act <= 0:
            return _handle_pre_activate_timeout("BUDGET_EXCEEDED", "換版時間預算耗盡，已中止於切換前")

        pre_act_now = _live_now()
        bw_check = evaluate_blackout(pre_act_now, windows, max(MIN_PHASE_TIMEOUT_SEC, int(rem_before_act)))
        if not bw_check["allowed"]:
            clean_ok, clean_err = _cleanup_pre_activate_release()
            if not clean_ok:
                full_err = f"{bw_check['window_reason']}；清理殘留資料夾失敗：{clean_err}"
                _notify_leftover_release_once(full_err)
                return {
                    "repo": repo,
                    "component": comp_id,
                    "sha": sha,
                    "prev_sha": prev_sha,
                    "status": "RELEASE_CLEANUP_FAILED",
                    "detail": full_err,
                    "mutated": False,
                }
            return {
                "repo": repo,
                "component": comp_id,
                "sha": sha,
                "status": "WAIT_WINDOW",
                "detail": bw_check["window_reason"],
                "mutated": False,
            }

        # Phase 3: maintenance marker + activate + healthcheck
        marker_path = None
        if comp.get("maintenance_marker", True):
            try:
                # 建置可能耗時數分鐘，維護標記效期須從實際寫入當下起算。
                marker_path = write_maintenance_marker(cd_root, comp_id, sha, _live_now())
            except (CdError, OSError) as exc:
                raw_err = exc.detail if isinstance(exc, CdError) else f"寫入維護標記失敗 ({type(exc).__name__}): {exc}"
                clean_ok, clean_err = _cleanup_pre_activate_release()
                fail_detail = raw_err if clean_ok else f"{raw_err}；清理殘留資料夾失敗：{clean_err}"
                paused_now, _ = _bump_failure(comp_state, sha, fail_detail, _live_now(), secrets_to_redact=secrets_to_redact)
                return _finalize_failure("PAUSED" if paused_now else "PREPARE_FAILED", fail_detail)

        tx_rm_ok, tx_rm_err = _unlink_prep_tx(prep_tx_path)
        if not tx_rm_ok:
            remove_maintenance_marker(marker_path)
            clean_ok, clean_err = _cleanup_pre_activate_release()
            fail_detail = tx_rm_err if clean_ok else f"{tx_rm_err}；清理殘留資料夾失敗：{clean_err}"
            paused_now, _ = _bump_failure(comp_state, sha, fail_detail, _live_now(), secrets_to_redact=secrets_to_redact)
            return _finalize_failure("PAUSED" if paused_now else "PREPARE_FAILED", fail_detail)
        prep_tx_active = False

        try:
            act_ok, act_steps, act_err = run_step_commands(
                comp["activate"],
                bindings,
                phase="activate",
                cwd=release_dir,
                timeout_sec=_rem_sec(),
                secrets_to_redact=secrets_to_redact,
            )
            all_steps.extend(act_steps)

            hc_ok = False
            hc_err = ""
            hc_steps: list[dict] = []
            if act_ok:
                hc_ok, hc_steps, hc_err = run_step_commands(
                    comp["healthcheck"],
                    bindings,
                    phase="healthcheck",
                    cwd=release_dir,
                    timeout_sec=_rem_sec(60),
                    secrets_to_redact=secrets_to_redact,
                )
                all_steps.extend(hc_steps)

            if not act_ok or not hc_ok:
                fail_reason = act_err if not act_ok else hc_err
                last_act_step = act_steps[-1] if (not act_ok and act_steps) else {}
                primary_failed_step = (
                    act_steps[-1]
                    if (not act_ok and act_steps)
                    else (hc_steps[-1] if hc_steps else None)
                )
                act_returned_busy = (not act_ok) and (last_act_step.get("returncode") == BUSY_EXIT_CODE)
                has_prev = bool(prev_sha and prev_release_dir and prev_release_dir.is_dir())
                if not has_prev:
                    comp_state["consecutive_failures"] = int(comp_state.get("consecutive_failures", 0) or 0) + 1
                    comp_state["paused"] = True
                    comp_state["pause_reason"] = "ROLLBACK_UNAVAILABLE"
                    comp_state["paused_at_utc"] = format_iso_utc(_live_now())
                    return _finalize_failure(
                        "ROLLBACK_FAILED",
                        f"{fail_reason}（無前版可回退）",
                        failed_steps=(primary_failed_step,),
                    )

                if act_returned_busy:
                    if _current_points_to_dir(cur_link, prev_release_dir):
                        prev_bindings_busy = _make_bindings(
                            repo,
                            branch,
                            comp_id,
                            prev_sha,
                            prev_sha,
                            runtime_root,
                            source_dir,
                            prev_release_dir,
                            prev_release_dir,
                        )
                        busy_hc_ok, busy_hc_steps, _ = run_step_commands(
                            comp["healthcheck"],
                            prev_bindings_busy,
                            phase="busy_prev_healthcheck",
                            cwd=prev_release_dir,
                            timeout_sec=min(60, effective_budget),
                            secrets_to_redact=secrets_to_redact,
                        )
                        all_steps.extend(busy_hc_steps)
                        if busy_hc_ok:
                            return _return_wait_busy(last_act_step, fail_reason)

                rb_ok, rb_steps, rb_err = run_step_commands(
                    comp["rollback"],
                    bindings,
                    phase="rollback",
                    cwd=prev_release_dir,
                    timeout_sec=max(60, effective_budget),
                    secrets_to_redact=secrets_to_redact,
                )
                all_steps.extend(rb_steps)

                post_hc_ok = False
                post_hc_err = ""
                post_hc_steps: list[dict] = []
                if rb_ok:
                    prev_bindings = _make_bindings(
                        repo,
                        branch,
                        comp_id,
                        prev_sha,
                        prev_sha,
                        runtime_root,
                        source_dir,
                        prev_release_dir,
                        prev_release_dir,
                    )
                    post_hc_ok, post_hc_steps, post_hc_err = run_step_commands(
                        comp["healthcheck"],
                        prev_bindings,
                        phase="rollback_healthcheck",
                        cwd=prev_release_dir,
                        timeout_sec=min(60, effective_budget),
                        secrets_to_redact=secrets_to_redact,
                    )
                    all_steps.extend(post_hc_steps)

                if not rb_ok or not post_hc_ok:
                    rb_fail_detail = rb_err if not rb_ok else f"回退後健康檢查仍失敗：{post_hc_err}"
                    rb_failed_step = (
                        rb_steps[-1]
                        if (not rb_ok and rb_steps)
                        else (post_hc_steps[-1] if post_hc_steps else None)
                    )
                    comp_state["consecutive_failures"] = int(comp_state.get("consecutive_failures", 0) or 0) + 1
                    comp_state["paused"] = True
                    comp_state["pause_reason"] = "ROLLBACK_FAILED"
                    comp_state["paused_at_utc"] = format_iso_utc(_live_now())
                    return _finalize_failure(
                        "ROLLBACK_FAILED",
                        f"{fail_reason}; {rb_fail_detail}",
                        failed_steps=(rb_failed_step,),
                    )

                paused_now, _ = _bump_failure(comp_state, sha, fail_reason, _live_now(), secrets_to_redact=secrets_to_redact)
                outcome = "ROLLED_BACK_AND_PAUSED" if paused_now else "ROLLED_BACK"
                return _finalize_failure(outcome, fail_reason, failed_steps=(primary_failed_step,))
        finally:
            remove_maintenance_marker(marker_path)

        # Success path: update state and persist BEFORE sending success notification.
        deploy_done_now = _live_now()
        comp_state["prev_sha"] = prev_sha
        comp_state["current_sha"] = sha
        _record_deployed_sha(
            comp_state,
            sha,
            prev_sha=prev_sha,
            releases_dir=runtime_root / "releases",
            blocked_shas=_effective_blocked_shas(state, repo_key, comp_id),
        )
        comp_state["consecutive_failures"] = 0
        comp_state["paused"] = False
        comp_state["pause_reason"] = None
        comp_state["paused_at_utc"] = None
        comp_state.pop("wait_tracker", None)
        comp_state.pop("wait_human_notified_sha", None)
        comp_state.pop("leftover_release_notified_sha", None)
        comp_state.pop("leftover_staging", None)
        comp_state.pop("leftover_staging_notified_sha", None)
        comp_state.pop("state_mismatch_notified_sha", None)
        comp_state.pop("pre_activate_timeouts", None)
        repo_st_ok = state["repos"].setdefault(repo_key, {})
        repo_st_ok.pop("wait_tracker", None)
        if contract_sha256:
            repo_st_ok["approved_contract_sha256"] = contract_sha256
        if mark_repo_completed:
            repo_st_ok["last_completed_sha"] = sha
            repo_st_ok.pop("approved_gate_sha", None)
            repo_st_ok.pop("pr_ci_cache", None)
            repo_st_ok.pop("ci_poll", None)
            repo_st_ok.pop("ci_poll_throttle", None)
        if ci_pr_checks:
            existing_w = repo_st_ok.get("post_deploy_ci_watch")
            started_utc = (
                existing_w.get("started_at_utc")
                if isinstance(existing_w, dict) and existing_w.get("sha") == sha and existing_w.get("started_at_utc")
                else format_iso_utc(deploy_done_now)
            )
            repo_st_ok["post_deploy_ci_watch"] = {
                "sha": sha,
                "prev_sha": prev_sha,
                "pr_number": pr_number,
                "required_checks": list(contract.get("required_checks", [])),
                "pr_accepted_checks": list(ci_pr_checks),
                "started_at_utc": started_utc,
                "last_checked_utc": format_iso_utc(deploy_done_now),
                "notified": bool(isinstance(existing_w, dict) and existing_w.get("sha") == sha and existing_w.get("notified")),
            }

        protected = {sha}
        if prev_sha:
            protected.add(prev_sha)
        releases_before_prune = list_release_names(runtime_root / "releases")
        pruned, prune_errors = prune_old_releases(
            runtime_root / "releases",
            comp.get("keep_releases", 3),
            protected,
            good_shas=_component_good_shas(
                state,
                repo_key,
                comp_id,
                comp_state,
                runtime_root / "releases",
                protected,
            ),
        )

        receipt_doc = {
            "schema": "jcv.cd-receipt/v1",
            "at_utc": format_iso_utc(deploy_done_now),
            "repo": repo,
            "release_branch": branch,
            "component": comp_id,
            "sha": sha,
            "prev_sha": prev_sha,
            "outcome": "DEPLOYED",
            "releases_before_prune": releases_before_prune,
            "pruned_releases": pruned,
            "natural_acceptance": comp.get("natural_acceptance", []),
            "deploy_budget_started_after_export": True,
            "steps": all_steps,
        }
        _attach_ci_source(receipt_doc, ci_source, ci_pr_checks)
        if prune_errors:
            receipt_doc["prune_errors"] = prune_errors
        receipt_path = _safe_write_receipt(
            cd_root,
            deploy_done_now,
            receipt_doc,
            secrets_to_redact=secrets_to_redact,
            registry_id=entry_id,
        )
        comp_state["last_receipt"] = receipt_path

        commit_subjects = git_commit_subjects(mirror_dir, prev_sha, sha, secrets_to_redact)
        tg_text = format_cd_telegram(
            outcome="DEPLOYED",
            repo=repo,
            display_name=display_name,
            component=comp_id,
            sha=sha,
            prev_sha=prev_sha,
            detail="ok",
            receipt_path=receipt_path,
            natural_acceptance=comp.get("natural_acceptance", []),
            commit_subjects=commit_subjects,
            secrets_to_redact=secrets_to_redact,
        )
        def _deploy_save_alert(err: str) -> str:
            return format_cd_telegram(
                outcome="DEPLOYED_STATE_SAVE_FAILED",
                repo=repo,
                display_name=display_name,
                component=comp_id,
                sha=sha,
                prev_sha=prev_sha,
                detail=f"{display_name} 已經裝好 {sha[:12]}，記錄沒存到：{err}",
                receipt_path=receipt_path,
                commit_subjects=commit_subjects,
                secrets_to_redact=secrets_to_redact,
            )

        (save_ok, save_err), (tg_ok, tg_status) = notify(
            repo_key, sha, "DEPLOYED", tg_text, component=comp_id, alert_text_fn=_deploy_save_alert,
        )
        if not save_ok:
            return _attach_ci_source({
                "repo": repo,
                "component": comp_id,
                "sha": sha,
                "prev_sha": prev_sha,
                "status": "STATE_SAVE_FAILED",
                "detail": save_err,
                "pruned_releases": pruned,
                "receipt_path": receipt_path,
                "mutated": True,
            }, ci_source, ci_pr_checks)

        return _attach_ci_source({
            "repo": repo,
            "component": comp_id,
            "sha": sha,
            "prev_sha": prev_sha,
            "status": "DEPLOYED",
            "pruned_releases": pruned,
            "receipt_path": receipt_path,
            "telegram": {"ok": tg_ok, "status": tg_status},
            "mutated": True,
        }, ci_source, ci_pr_checks)
    finally:
        st_clean_ok, st_clean_err = _cleanup_staging_dir(staging_root)
        if not st_clean_ok:
            comp_state["leftover_staging"] = {"sha": sha, "path": str(staging_root)}
            _notify_leftover_staging_once(st_clean_err)
        if prep_tx_active and st_clean_ok and not release_cleanup_failed:
            _unlink_prep_tx(prep_tx_path)


def run_once(
    registry: dict,
    *,
    now_utc: datetime | None = None,
    dry_run: bool = False,
    budget_sec: int = 240,
    statvfs_fn=os.statvfs,
    ismount_fn=os.path.ismount,
    exists_fn=os.path.exists,
) -> dict:
    now_is_pinned = now_utc is not None
    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)

    def _live_now() -> datetime:
        return now_utc if now_is_pinned else utc_now().astimezone(timezone.utc)
    reg_errors = vc.validate_registry(registry)
    if reg_errors:
        return {
            "schema": "jcv.cd-run/v1",
            "at_utc": format_iso_utc(now_utc),
            "dry_run": dry_run,
            "ok": False,
            "status": "INVALID_REGISTRY",
            "errors": reg_errors,
            "api_calls": 0,
            "repos": [],
        }

    cd_root = Path(registry["cd_root"])
    state_path = cd_root / "state.json"
    # 先檢查外接碟掛載與空間，未掛載前絕不建立 cd_root 或 cd.lock。
    ssd_ok, ssd_err, free_gib = check_ssd_and_space(
        registry, ismount_fn=ismount_fn, exists_fn=exists_fn, statvfs_fn=statvfs_fn
    )
    if not ssd_ok:
        return {
            "schema": "jcv.cd-run/v1",
            "at_utc": format_iso_utc(now_utc),
            "dry_run": dry_run,
            "ok": False,
            "status": "SSD_PREFLIGHT_FAILED",
            "detail": ssd_err,
            "free_gib": free_gib,
            "api_calls": 0,
            "repos": [],
        }

    lock = GlobalCdLock(cd_root / "cd.lock")
    lock_acquired = False
    if not dry_run:
        if not lock.acquire():
            return {
                "schema": "jcv.cd-run/v1",
                "at_utc": format_iso_utc(now_utc),
                "dry_run": dry_run,
                "ok": True,
                "status": "LOCK_BUSY",
                "api_calls": 0,
                "repos": [],
            }
        lock_acquired = True

    state: dict | None = None
    state_save_attempted = False
    dryrun_tmp_dir: tempfile.TemporaryDirectory | None = None
    try:
        state = load_state(state_path)
        state_save_failed = False
        state_save_error = ""

        github_token = read_github_token(registry)
        secrets_to_redact = _secret_values_for_redaction(registry, github_token)
        api_base = registry.get("github_api_base", GITHUB_API_DEFAULT)
        tg_cfg = registry.get("telegram", {})

        def _save_state_now(*, touch_updated_at: bool = True, alert_text_fn=None, report=True) -> tuple[bool, str]:
            nonlocal state_save_attempted, state_save_failed, state_save_error
            if dry_run:
                return True, "dry_run"
            state_save_attempted = True
            try:
                if touch_updated_at:
                    state["updated_at_utc"] = format_iso_utc(now_utc)
                atomic_write_json(state_path, state, mode=0o600)
                return True, "ok"
            except (OSError, CdError) as exc:
                state_save_failed = True
                state_save_error = redact_secrets(f"failed to save state.json: {exc}", secrets_to_redact)
                print(json.dumps({"ok": False, "status": "STATE_SAVE_FAILED", "detail": state_save_error}, ensure_ascii=False), file=sys.stderr)
                if not report:
                    return False, state_save_error
                alert_text = (
                    alert_text_fn(state_save_error)
                    if alert_text_fn is not None
                    else format_cd_telegram(
                        outcome="STATE_SAVE_FAILED",
                        repo="cd-puller",
                        display_name="自動換版引擎",
                        component="*",
                        sha="",
                        prev_sha=None,
                        detail=state_save_error,
                        receipt_path=None,
                        commit_subjects=None,
                        secrets_to_redact=secrets_to_redact,
                    )
                )
                _dispatch_state_save_failed_alert(
                    cd_root=cd_root,
                    tg_cfg=tg_cfg,
                    now_utc=now_utc,
                    text=alert_text,
                    rate_limit=alert_text_fn is None,
                )
                return False, state_save_error

        def _deliver(item: dict, *, alert_text_fn=None, fresh=False):
            # Success has a receipt. Alerts must survive a kill even inside dispatch.
            success = item.get("kind") in _SUCCESS_KINDS
            pending = state["pending_notifications"]
            remaining = [p for p in pending if p is not item]
            text = redact_secrets(item["text"], secrets_to_redact)
            if success:
                if state_save_failed:
                    return (False, state_save_error), (False, "not_sent")
                state["pending_notifications"] = remaining
            else:
                if item.get("unconfirmed"):
                    text = _RETRY_NOTICE + text
                item["unconfirmed"] = True

            if state_save_failed:
                saved = (False, state_save_error)
            else:
                saved = _save_state_now(alert_text_fn=alert_text_fn, report=success or alert_text_fn is None)
            if not saved[0]:
                # Only a new alert risks being lost. Backlogged items can wait for storage.
                if success or not fresh:
                    state["pending_notifications"] = pending
                    return saved, (False, "not_sent")
                if alert_text_fn:
                    text = alert_text_fn(saved[1])
            if fresh and item["kind"] == "RECONCILED":
                _clear_reconciled_marker(cd_root, item["component"], item["sha"])

            sent = dispatch_telegram(tg_cfg, text)
            if sent[0]:
                state["pending_notifications"] = remaining
            else:
                item.pop("unconfirmed", None)
                if success and fresh:
                    pending.append(item)
                state["pending_notifications"] = _trim_pending_notifications(pending)
            if saved[0]:
                _save_state_now()
            return saved, sent

        def _notify(repo_key, sha, kind, text, *, component=None, alert_text_fn=None):
            item = _enqueue_pending_notification(
                state, repo=repo_key, sha=sha, kind=kind, text=text, component=component,
                now_utc=now_utc, secrets_to_redact=secrets_to_redact, immediate=True,
            )
            return _deliver(item, alert_text_fn=alert_text_fn, fresh=True)

        # Stop before draining the queue if the preflight or a retry cannot be saved.
        if not dry_run:
            pre_ok, _ = _save_state_now(touch_updated_at=False)
            if pre_ok:
                _dispatch_state_save_failed_alert(cd_root=cd_root, tg_cfg=tg_cfg, now_utc=now_utc)
                for item in list(state.get("pending_notifications", [])):
                    _deliver(item)
                    if state_save_failed:
                        break
            if state_save_failed:
                return {
                    "schema": "jcv.cd-run/v1",
                    "at_utc": format_iso_utc(now_utc),
                    "dry_run": dry_run,
                    "ok": False,
                    "status": "STATE_SAVE_FAILED",
                    "detail": state_save_error,
                    "free_gib": free_gib,
                    "api_calls": 0,
                    "repos": [],
                }

        if dry_run:
            dryrun_tmp_dir = tempfile.TemporaryDirectory(prefix="cd-dryrun-mirrors-")

        def _handle_repo_wait_busy(
            repo_st: dict,
            *,
            repo_name: str,
            disp_name: str,
            sha: str,
            prev_sha: str | None,
            detail: str,
            windows: list[dict],
            mirror_dir_arg: Path,
            registry_id: str | None = None,
        ) -> str:
            safe_detail = redact_secrets(detail, secrets_to_redact)
            if not dry_run:
                wait_desc = f"等待系統空閒（{safe_detail}）"
                should_notify, elapsed_sec = _update_wait_tracker(
                    repo_st,
                    sha=sha,
                    kind="WAIT_BUSY",
                    now_utc=now_utc,
                    windows=windows,
                    reason=wait_desc,
                )
                if should_notify:
                    rpath = _safe_write_receipt(
                        cd_root,
                        now_utc,
                        {
                            "schema": "jcv.cd-receipt/v1",
                            "at_utc": format_iso_utc(now_utc),
                            "repo": repo_name,
                            "sha": sha,
                            "prev_sha": prev_sha,
                            "outcome": "WAIT_TOO_LONG",
                            "wait_kind": "WAIT_BUSY",
                            "elapsed_sec": round(elapsed_sec, 1),
                            "detail": wait_desc,
                        },
                        secrets_to_redact=secrets_to_redact,
                        registry_id=registry_id,
                    )
                    text = format_cd_telegram(
                        outcome="WAIT_TOO_LONG",
                        repo=repo_name,
                        display_name=disp_name,
                        component="*",
                        sha=sha,
                        prev_sha=prev_sha,
                        detail=wait_desc,
                        receipt_path=rpath,
                        commit_subjects=git_commit_subjects(mirror_dir_arg, prev_sha, sha, secrets_to_redact),
                        secrets_to_redact=secrets_to_redact,
                    )
                    repo_st["wait_tracker"]["notified"] = True
                    _notify(registry_id or repo_name, sha, "WAIT_TOO_LONG", text)
            return safe_detail

        def _block_invalid_contract(
            repo_st: dict,
            *,
            repo_name: str,
            repo_key: str,
            disp_name: str,
            sha: str,
            status: str,
            detail: str,
            mirror_dir_arg: Path,
            registry_id: str | None = None,
        ) -> None:
            safe_detail = redact_secrets(detail, secrets_to_redact)
            if dry_run:
                return
            repo_st.pop("wait_tracker", None)
            repo_st.pop("ci_poll", None)
            repo_st.pop("ci_poll_throttle", None)
            repo_st.setdefault("blocked_shas", {})[sha] = {
                "reason": safe_detail,
                "at_utc": format_iso_utc(now_utc),
            }
            prev_for_msg = repo_st.get("last_completed_sha")
            rpath = _safe_write_receipt(
                cd_root,
                now_utc,
                {
                    "schema": "jcv.cd-receipt/v1",
                    "at_utc": format_iso_utc(now_utc),
                    "repo": repo_name,
                    "sha": sha,
                    "prev_sha": prev_for_msg,
                    "outcome": status,
                    "detail": safe_detail,
                },
                secrets_to_redact=secrets_to_redact,
                registry_id=registry_id,
            )
            tg_text = format_cd_telegram(
                outcome=status,
                repo=repo_name,
                display_name=disp_name,
                component="*",
                sha=sha,
                prev_sha=prev_for_msg,
                detail=safe_detail,
                receipt_path=rpath,
                commit_subjects=git_commit_subjects(mirror_dir_arg, prev_for_msg, sha, secrets_to_redact),
                secrets_to_redact=secrets_to_redact,
            )
            def _contract_save_alert(err: str) -> str:
                return format_cd_telegram(
                    outcome=status,
                    repo=repo_name,
                    display_name=disp_name,
                    component="*",
                    sha=sha,
                    prev_sha=prev_for_msg,
                    detail=f"{safe_detail}（另注意：記錄存不進去：{err}）",
                    receipt_path=rpath,
                    commit_subjects=None,
                    secrets_to_redact=secrets_to_redact,
                )

            _notify(repo_key, sha, status, tg_text, alert_text_fn=_contract_save_alert)

        def _record_manual_gate(
            repo_name: str,
            repo_st: dict,
            sha: str,
            reason: str,
            *,
            display_name: str | None = None,
            mirror_dir: Path | None = None,
            prev_sha: str | None = None,
            gate_kind: str = "PATH",
            contract_sha256: str | None = None,
            registry_id: str | None = None,
        ) -> None:
            if dry_run:
                return
            safe_reason = redact_secrets(reason, secrets_to_redact)
            rpath = _safe_write_receipt(
                cd_root,
                now_utc,
                {
                    "schema": "jcv.cd-receipt/v1",
                    "at_utc": format_iso_utc(now_utc),
                    "repo": repo_name,
                    "sha": sha,
                    "outcome": "MANUAL_GATE",
                    "detail": safe_reason,
                },
                secrets_to_redact=secrets_to_redact,
                registry_id=registry_id,
            )
            subjects = (
                git_commit_subjects(mirror_dir, prev_sha, sha, secrets_to_redact)
                if mirror_dir is not None
                else None
            )
            text = format_cd_telegram(
                outcome="MANUAL_GATE",
                repo=repo_name,
                display_name=display_name,
                component="*",
                sha=sha,
                prev_sha=prev_sha,
                detail=safe_reason,
                receipt_path=rpath,
                commit_subjects=subjects,
                secrets_to_redact=secrets_to_redact,
            )
            entry: dict = {
                "reason": safe_reason,
                "gate_kind": gate_kind,
                "at_utc": format_iso_utc(now_utc),
                "notified": True,
            }
            if contract_sha256:
                entry["contract_sha256"] = contract_sha256
            repo_st.setdefault("manual_gate_shas", {})[sha] = entry
            _notify(registry_id or repo_name, sha, "MANUAL_GATE", text)

        def _handle_git_diff_failed(
            repo_st: dict,
            *,
            repo_name: str,
            disp_name: str,
            sha: str,
            prev_sha: str | None,
            exc: CdError,
            windows: list[dict],
            mirror_dir_arg: Path,
            registry_id: str | None = None,
        ) -> dict:
            if _is_timeout_error(exc):
                safe_detail = _handle_repo_wait_busy(
                    repo_st,
                    repo_name=repo_name,
                    disp_name=disp_name,
                    sha=sha,
                    prev_sha=prev_sha,
                    detail=exc.detail,
                    windows=windows,
                    mirror_dir_arg=mirror_dir_arg,
                    registry_id=registry_id,
                )
                return {"repo": repo_name, "sha": sha, "status": "WAIT_BUSY", "detail": safe_detail}
            if dry_run:
                return {"repo": repo_name, "sha": sha, "status": exc.code, "detail": exc.detail}
            # 同一原因連續三輪失敗才升級通知，避免短暫鏡像問題洗版。
            tracker = repo_st.get("git_diff_fail_tracker")
            if isinstance(tracker, dict) and tracker.get("sha") == sha and tracker.get("reason") == exc.detail:
                count = int(tracker.get("count", 0) or 0) + 1
                notified = bool(tracker.get("notified"))
            else:
                count = 1
                notified = False
            repo_st["git_diff_fail_tracker"] = {
                "sha": sha,
                "reason": exc.detail,
                "count": count,
                "notified": notified,
                "last_seen_utc": format_iso_utc(now_utc),
            }
            if count >= 3 and not notified:
                repo_st["git_diff_fail_tracker"]["notified"] = True
                reason = f"連續 {count} 輪無法比對歷史：{exc.detail}"
                _record_manual_gate(
                    repo_name,
                    repo_st,
                    sha,
                    reason,
                    display_name=disp_name,
                    mirror_dir=mirror_dir_arg,
                    prev_sha=prev_sha,
                    gate_kind="NON_FF",
                    registry_id=registry_id,
                )
                return {"repo": repo_name, "sha": sha, "status": "MANUAL_GATE", "detail": reason}
            return {"repo": repo_name, "sha": sha, "status": exc.code, "detail": exc.detail}

        total_api_calls = 0
        deployed_one_this_tick = False
        repo_reports: list[dict] = []

        for repo_entry in registry.get("repos", []):
            if state_save_failed:
                break
            if not repo_entry.get("enabled", True):
                continue
            repo = repo_entry["repo"]
            repo_key = vc.registry_entry_key(repo_entry)
            entry_id = repo_entry.get("id") if isinstance(repo_entry.get("id"), str) and repo_entry.get("id") else None
            display_name = repo_display_name(repo_entry)
            branch = repo_entry["release_branch"]
            git_url = repo_entry["git_url"]

            def _append_repo_report(report: dict) -> None:
                if entry_id or sweep_errs:
                    report_doc = dict(report)
                    if entry_id: report_doc["id"] = entry_id
                    if sweep_errs: report_doc["staging_cleanup_error"] = "；".join(sweep_errs)
                else:
                    report_doc = report
                repo_reports.append(report_doc)

            repo_state = state["repos"].setdefault(
                repo_key,
                {
                    "last_completed_sha": None,
                    "ci_green_sha": None,
                    "approved_contract_sha256": None,
                    "ci_cache": {},
                    "blocked_shas": {},
                    "manual_gate_shas": {},
                },
            )

            # Stage 1: git ls-remote (0 API calls)
            mirror_slug = repo.replace("/", "__") + ".git"
            if dry_run and dryrun_tmp_dir is not None:
                mirror_dir = Path(dryrun_tmp_dir.name) / mirror_slug
            else:
                mirror_dir = cd_root / "mirrors" / mirror_slug
            sweep_errs = [] if dry_run else _sweep_finalized_staging(cd_root, repo_entry, repo_key, state, mirror_dir)
            try:
                remote_sha = git_ls_remote(git_url, branch, token=github_token)
            except CdError as exc:
                _record_github_unreachable(
                    repo_state,
                    repo=repo,
                    display_name=display_name,
                    sha=None,
                    prev_sha=repo_state.get("last_completed_sha"),
                    stage="git ls-remote",
                    error_detail=exc.detail,
                    now_utc=now_utc,
                    windows=_known_repo_blackout_windows(mirror_dir, repo_state, None),
                    cd_root=cd_root,
                    notify=_notify,
                    secrets_to_redact=secrets_to_redact,
                    dry_run=dry_run,
                    registry_id=entry_id,
                )
                _append_repo_report({"repo": repo, "status": exc.code, "detail": exc.detail})
                continue

            if not dry_run:
                old_watch = repo_state.get("post_deploy_ci_watch")
                if isinstance(old_watch, dict) and old_watch.get("sha") != remote_sha:
                    repo_state.pop("post_deploy_ci_watch", None)
                old_pr_cache = repo_state.get("pr_ci_cache")
                if isinstance(old_pr_cache, dict) and old_pr_cache.get("sha") != remote_sha:
                    repo_state.pop("pr_ci_cache", None)
                old_poll = repo_state.get("ci_poll")
                if isinstance(old_poll, dict) and old_poll.get("sha") != remote_sha:
                    repo_state.pop("ci_poll", None)
                old_throttle = repo_state.get("ci_poll_throttle")
                if isinstance(old_throttle, dict) and old_throttle.get("sha") != remote_sha:
                    repo_state.pop("ci_poll_throttle", None)
                old_mf = repo_state.get("main_failed_checks")
                if isinstance(old_mf, dict) and old_mf.get("sha") != remote_sha:
                    repo_state.pop("main_failed_checks", None)
                old_diff_tracker = repo_state.get("git_diff_fail_tracker")
                if isinstance(old_diff_tracker, dict) and old_diff_tracker.get("sha") != remote_sha:
                    repo_state.pop("git_diff_fail_tracker", None)
                if repo_state.get("main_ci_ever_failed_sha") not in (None, remote_sha):
                    repo_state.pop("main_ci_ever_failed_sha", None)
                if repo_state.get("post_deploy_ci_failed_notified_sha") not in (None, remote_sha):
                    repo_state.pop("post_deploy_ci_failed_notified_sha", None)

            if repo_state.get("last_completed_sha") == remote_sha:
                no_change_report: dict = {"repo": repo, "sha": remote_sha, "status": "NO_CHANGE"}
                if not dry_run:
                    repo_state.pop("wait_tracker", None)
                    repo_state.pop("github_wait_tracker", None)
                    repo_state.pop("ci_poll", None)
                    repo_state.pop("ci_poll_throttle", None)
                    repo_state.pop("pr_ci_cache", None)
                    repo_state.pop("git_diff_fail_tracker", None)
                    for c_st in state["components"].values():
                        if isinstance(c_st, dict) and c_st.get("repo") == repo_key:
                            c_st.pop("wait_tracker", None)
                    watch_info, watch_api_calls = _check_post_deploy_ci_watch(
                        api_base=api_base,
                        repo=repo,
                        repo_key=repo_key,
                        display_name=display_name,
                        remote_sha=remote_sha,
                        mirror_dir=mirror_dir,
                        repo_state=repo_state,
                        token=github_token,
                        now_utc=now_utc,
                        cd_root=cd_root,
                        notify=_notify,
                        secrets_to_redact=secrets_to_redact,
                        registry_id=entry_id,
                    )
                    total_api_calls += watch_api_calls
                    if watch_info is not None:
                        no_change_report["post_deploy_ci"] = watch_info
                _append_repo_report(no_change_report)
                continue

            if remote_sha in repo_state.get("blocked_shas", {}):
                blocked_report: dict = {
                    "repo": repo,
                    "sha": remote_sha,
                    "status": "BLOCKED_SHA",
                    "detail": repo_state["blocked_shas"][remote_sha].get("reason"),
                }
                if not dry_run:
                    repo_state.pop("github_wait_tracker", None)
                    # 封鎖期間仍須繼續看守已靠 PR 借燈裝上之版本的主線 CI。
                    watch_info, watch_api_calls = _check_post_deploy_ci_watch(
                        api_base=api_base,
                        repo=repo,
                        repo_key=repo_key,
                        display_name=display_name,
                        remote_sha=remote_sha,
                        mirror_dir=mirror_dir,
                        repo_state=repo_state,
                        token=github_token,
                        now_utc=now_utc,
                        cd_root=cd_root,
                        notify=_notify,
                        secrets_to_redact=secrets_to_redact,
                        registry_id=entry_id,
                    )
                    total_api_calls += watch_api_calls
                    if watch_info is not None:
                        blocked_report["post_deploy_ci"] = watch_info
                _append_repo_report(blocked_report)
                continue

            # 所有元件皆已完成或封鎖時直接回報 BLOCKED_SHA，並照常執行看守。
            if mirror_dir.is_dir() and _git_has_commit(mirror_dir, remote_sha):
                try:
                    cached_contract = json.loads(git_show_file(mirror_dir, remote_sha, CONTRACT_REL_PATH).decode("utf-8"))
                except (CdError, UnicodeDecodeError, ValueError):
                    cached_contract = None
                cached_comps = cached_contract.get("components") if isinstance(cached_contract, dict) else None
                if isinstance(cached_comps, list) and cached_comps:
                    all_terminal = True
                    blocked_reasons: list[str] = []
                    for c_doc in cached_comps:
                        if not isinstance(c_doc, dict) or not isinstance(c_doc.get("id"), str):
                            all_terminal = False
                            break
                        c_owned = _comp_state_for_owner(state, c_doc["id"], repo_key)
                        if not isinstance(c_owned, dict):
                            all_terminal = False
                            break
                        if c_owned.get("current_sha") == remote_sha:
                            continue
                        c_blk = c_owned.get("blocked_shas")
                        if isinstance(c_blk, dict) and remote_sha in c_blk:
                            b_ent = c_blk[remote_sha]
                            blocked_reasons.append(f"{c_doc['id']}: {b_ent.get('reason') if isinstance(b_ent, dict) else 'blocked'}")
                            continue
                        all_terminal = False
                        break
                    if all_terminal and blocked_reasons:
                        comp_blocked_report: dict = {
                            "repo": repo,
                            "sha": remote_sha,
                            "status": "BLOCKED_SHA",
                            "detail": "; ".join(blocked_reasons),
                        }
                        if not dry_run:
                            repo_state.pop("github_wait_tracker", None)
                            watch_info, watch_api_calls = _check_post_deploy_ci_watch(
                                api_base=api_base,
                                repo=repo,
                                repo_key=repo_key,
                                display_name=display_name,
                                remote_sha=remote_sha,
                                mirror_dir=mirror_dir,
                                repo_state=repo_state,
                                token=github_token,
                                now_utc=now_utc,
                                cd_root=cd_root,
                                notify=_notify,
                                secrets_to_redact=secrets_to_redact,
                                registry_id=entry_id,
                            )
                            total_api_calls += watch_api_calls
                            if watch_info is not None:
                                comp_blocked_report["post_deploy_ci"] = watch_info
                        _append_repo_report(comp_blocked_report)
                        continue

            if remote_sha in repo_state.get("manual_gate_shas", {}):
                mg = repo_state["manual_gate_shas"][remote_sha]
                if (
                    mg.get("gate_kind") == "CONTRACT_CHANGED"
                    and repo_entry.get("approved_contract_sha256")
                    and repo_entry.get("approved_contract_sha256") == mg.get("contract_sha256")
                ):
                    if not dry_run:
                        repo_state["manual_gate_shas"].pop(remote_sha, None)
                else:
                    if not dry_run:
                        repo_state.pop("github_wait_tracker", None)
                    if not dry_run and mg.get("notified") is False:
                        mirror_dir_mg = cd_root / "mirrors" / (repo.replace("/", "__") + ".git")
                        prev_mg = repo_state.get("last_completed_sha")
                        text = format_cd_telegram(
                            outcome="MANUAL_GATE",
                            repo=repo,
                            display_name=display_name,
                            component="*",
                            sha=remote_sha,
                            prev_sha=prev_mg,
                            detail=str(mg.get("reason") or ""),
                            receipt_path=None,
                            commit_subjects=git_commit_subjects(mirror_dir_mg, prev_mg, remote_sha, secrets_to_redact) if mirror_dir_mg.is_dir() else None,
                            secrets_to_redact=secrets_to_redact,
                        )
                        mg["notified"] = True
                        _notify(repo_key, remote_sha, "MANUAL_GATE", text)
                    _append_repo_report({
                        "repo": repo,
                        "sha": remote_sha,
                        "status": "MANUAL_GATE",
                        "detail": mg.get("reason"),
                    })
                    continue

            # Stage 2: Check-runs via GitHub REST API — max once per 5 minutes (success or failure,
            # with or without cache). Only a fresh successful fetch can authorize deployment or clear
            # github_wait_tracker.
            cache = repo_state.get("ci_cache", {})
            cache_matches_sha = cache.get("sha") == remote_sha and isinstance(cache.get("check_runs"), list)
            cached_etag = cache.get("etag") if cache_matches_sha else None
            cached_runs = cache.get("check_runs") if cache_matches_sha else None
            ci_poll = repo_state.get("ci_poll")
            poll_matches_sha = isinstance(ci_poll, dict) and ci_poll.get("sha") == remote_sha
            stage_now = _live_now()
            poll_elapsed = (
                _elapsed_since_iso(ci_poll.get("last_attempt_utc"), stage_now)
                if poll_matches_sha
                else None
            )
            main_within_interval = (
                not dry_run
                and poll_matches_sha
                and poll_elapsed is not None
                and 0 <= poll_elapsed < MAIN_CI_POLL_INTERVAL_SEC
            )
            main_fetched_this_tick = False
            if main_within_interval:
                if ci_poll.get("last_ok") is True and cache_matches_sha:
                    check_runs = cached_runs
                else:
                    last_err_code = str(ci_poll.get("last_error_code") or "GITHUB_API_HTTP_ERROR")
                    last_err_detail = str(ci_poll.get("last_error") or "GitHub API error")
                    _record_github_unreachable(
                        repo_state,
                        repo=repo,
                        display_name=display_name,
                        sha=remote_sha,
                        prev_sha=repo_state.get("last_completed_sha"),
                        stage="GitHub 檢查 API",
                        error_detail=last_err_detail,
                        now_utc=now_utc,
                        windows=_known_repo_blackout_windows(mirror_dir, repo_state, remote_sha),
                        cd_root=cd_root,
                        notify=_notify,
                        secrets_to_redact=secrets_to_redact,
                        dry_run=dry_run,
                        registry_id=entry_id,
                    )
                    _append_repo_report({"repo": repo, "sha": remote_sha, "status": last_err_code, "detail": last_err_detail})
                    continue
            else:
                try:
                    api_res = fetch_check_runs(
                        api_base,
                        repo,
                        remote_sha,
                        token=github_token,
                        cached_etag=cached_etag,
                        cached_runs=cached_runs,
                    )
                    total_api_calls += api_res["api_calls"]
                except CdError as exc:
                    total_api_calls += exc.api_calls
                    safe_err = redact_secrets(exc.detail, secrets_to_redact)
                    if not dry_run:
                        repo_state["ci_poll"] = {
                            "sha": remote_sha,
                            "last_attempt_utc": format_iso_utc(stage_now),
                            "last_ok": False,
                            "last_error_code": exc.code,
                            "last_error": safe_err,
                        }
                    _record_github_unreachable(
                        repo_state,
                        repo=repo,
                        display_name=display_name,
                        sha=remote_sha,
                        prev_sha=repo_state.get("last_completed_sha"),
                        stage="GitHub 檢查 API",
                        error_detail=safe_err,
                        now_utc=now_utc,
                        windows=_known_repo_blackout_windows(mirror_dir, repo_state, remote_sha),
                        cd_root=cd_root,
                        notify=_notify,
                        secrets_to_redact=secrets_to_redact,
                        dry_run=dry_run,
                        registry_id=entry_id,
                    )
                    _append_repo_report({"repo": repo, "sha": remote_sha, "status": exc.code, "detail": safe_err})
                    continue

                trimmed_runs = _trim_check_runs(api_res["check_runs"])
                if not dry_run:
                    repo_state["ci_cache"] = {
                        "sha": remote_sha,
                        "etag": api_res["etag"],
                        "check_runs": trimmed_runs,
                    }
                    repo_state["ci_poll"] = {
                        "sha": remote_sha,
                        "last_attempt_utc": format_iso_utc(stage_now),
                        "last_ok": True,
                    }
                    _record_main_failed_checks(repo_state, remote_sha, trimmed_runs)
                check_runs = trimmed_runs
                main_fetched_this_tick = True

            # Fetch into bare mirror (isolated temp mirror during --dry-run)
            try:
                ensure_bare_mirror_and_fetch(mirror_dir, git_url, branch, remote_sha, token=github_token)
            except CdError as exc:
                _record_github_unreachable(
                    repo_state,
                    repo=repo,
                    display_name=display_name,
                    sha=remote_sha,
                    prev_sha=repo_state.get("last_completed_sha"),
                    stage="git fetch",
                    error_detail=exc.detail,
                    now_utc=now_utc,
                    windows=_known_repo_blackout_windows(mirror_dir, repo_state, remote_sha),
                    cd_root=cd_root,
                    notify=_notify,
                    secrets_to_redact=secrets_to_redact,
                    dry_run=dry_run,
                    registry_id=entry_id,
                )
                # Transient git fetch/mirror failure must NOT permanently block valid SHAs.
                _append_repo_report({"repo": repo, "sha": remote_sha, "status": exc.code, "detail": exc.detail})
                continue

            if not dry_run and main_fetched_this_tick:
                repo_state.pop("github_wait_tracker", None)

            try:
                contract_bytes = git_show_file(mirror_dir, remote_sha, CONTRACT_REL_PATH)
                contract_sha256 = hashlib.sha256(contract_bytes).hexdigest()
                contract = json.loads(contract_bytes.decode("utf-8"))
            except (CdError, UnicodeDecodeError, ValueError) as exc:
                if isinstance(exc, CdError) and _is_timeout_error(exc):
                    safe_detail = _handle_repo_wait_busy(
                        repo_state,
                        repo_name=repo,
                        disp_name=display_name,
                        sha=remote_sha,
                        prev_sha=repo_state.get("last_completed_sha"),
                        detail=exc.detail,
                        windows=_known_repo_blackout_windows(mirror_dir, repo_state, remote_sha),
                        mirror_dir_arg=mirror_dir,
                        registry_id=entry_id,
                    )
                    _append_repo_report({"repo": repo, "sha": remote_sha, "status": "WAIT_BUSY", "detail": safe_detail})
                    continue
                detail = exc.detail if isinstance(exc, CdError) else f"契約檔解析失敗: {exc}"
                _block_invalid_contract(
                    repo_state,
                    repo_name=repo,
                    repo_key=repo_key,
                    disp_name=display_name,
                    sha=remote_sha,
                    status="CONTRACT_INVALID",
                    detail=detail,
                    mirror_dir_arg=mirror_dir,
                    registry_id=entry_id,
                )
                _append_repo_report({"repo": repo, "sha": remote_sha, "status": "CONTRACT_INVALID", "detail": redact_secrets(detail, secrets_to_redact)})
                if state_save_failed:
                    break
                continue

            contract_errors = vc.validate_contract(
                contract,
                registry=registry,
                check_filesystem=True,
                expected_repo=repo,
                expected_branch=branch,
            )
            if contract_errors:
                detail = "; ".join(contract_errors)
                status = "PATH_OUT_OF_BOUNDS" if "allowed_runtime_roots" in detail or "allowed_lock_roots" in detail else "CONTRACT_INVALID"
                _block_invalid_contract(
                    repo_state,
                    repo_name=repo,
                    repo_key=repo_key,
                    disp_name=display_name,
                    sha=remote_sha,
                    status=status,
                    detail=detail,
                    mirror_dir_arg=mirror_dir,
                    registry_id=entry_id,
                )
                _append_repo_report({"repo": repo, "sha": remote_sha, "status": status, "detail": redact_secrets(detail, secrets_to_redact)})
                if state_save_failed:
                    break
                continue

            # Verify required_checks on exact SHA (per-check fallback to matching merged PR when main is pending/missing
            # and main has never failed on this SHA).
            try:
                ci_status, ci_detail = evaluate_required_checks(contract["required_checks"], check_runs)
            except CdError as exc:
                _append_repo_report({"repo": repo, "sha": remote_sha, "status": exc.code, "detail": exc.detail})
                continue
            ci_source = "main"
            ci_pr_checks: list[str] = []
            matched_pr_number: int | None = None
            main_ever_failed = _has_main_failed_required_check(repo_state, remote_sha, contract["required_checks"])
            if ci_status == "PENDING" and not main_ever_failed:
                matched_pr_number, pr_runs, pr_api_calls = _resolve_pr_ci_for_sha(
                    api_base=api_base,
                    repo=repo,
                    branch=branch,
                    remote_sha=remote_sha,
                    mirror_dir=mirror_dir,
                    repo_state=repo_state,
                    token=github_token,
                    now_utc=_live_now(),
                    dry_run=dry_run,
                )
                total_api_calls += pr_api_calls
                if matched_pr_number is not None and pr_runs is not None:
                    try:
                        ci_status, ci_detail, ci_pr_checks = evaluate_required_checks_with_pr(
                            contract["required_checks"],
                            check_runs,
                            pr_runs,
                        )
                    except CdError as exc:
                        _append_repo_report({"repo": repo, "sha": remote_sha, "status": exc.code, "detail": exc.detail})
                        continue
                    if ci_pr_checks:
                        ci_source = f"pr:{matched_pr_number}"

            repo_windows = list(DEFAULT_GLOBAL_BLACKOUT_WINDOWS)
            repo_windows.extend(contract.get("blackout_windows", []))
            if ci_status == "PENDING":
                if not dry_run:
                    # Include blackout windows of components that would match this commit.
                    for cand_comp in contract["components"]:
                        cand_state = _comp_state_for_owner(state, cand_comp["id"], repo_key)
                        cand_cur = cand_state.get("current_sha") if cand_state else None
                        if cand_cur == remote_sha:
                            continue
                        if not cand_cur:
                            repo_windows.extend(cand_comp.get("blackout_windows", []))
                            continue
                        try:
                            cand_changed, cand_ff = git_changed_files(mirror_dir, cand_cur, remote_sha)
                        except CdError:
                            continue
                        if cand_ff and any(match_path_pattern(p, pat) for p in cand_changed for pat in cand_comp["path_filters"]):
                            repo_windows.extend(cand_comp.get("blackout_windows", []))
                    waiting_names = list(ci_detail.get("pending") or []) + list(ci_detail.get("missing") or [])
                    wait_desc = "等待主線檢查通過：" + (", ".join(waiting_names) if waiting_names else "未知檢查")
                    should_notify, elapsed_sec = _update_wait_tracker(
                        repo_state,
                        sha=remote_sha,
                        kind="WAIT_CI",
                        now_utc=now_utc,
                        windows=repo_windows,
                        reason=wait_desc,
                    )
                    if should_notify:
                        prev_for_msg = repo_state.get("last_completed_sha")
                        rpath = _safe_write_receipt(cd_root, now_utc, {
                            "schema": "jcv.cd-receipt/v1",
                            "at_utc": format_iso_utc(now_utc),
                            "repo": repo,
                            "sha": remote_sha,
                            "prev_sha": prev_for_msg,
                            "outcome": "WAIT_TOO_LONG",
                            "wait_kind": "WAIT_CI",
                            "elapsed_sec": round(elapsed_sec, 1),
                            "detail": wait_desc,
                        }, secrets_to_redact=secrets_to_redact, registry_id=entry_id)
                        text = format_cd_telegram(
                            outcome="WAIT_TOO_LONG",
                            repo=repo,
                            display_name=display_name,
                            component="*",
                            sha=remote_sha,
                            prev_sha=prev_for_msg,
                            detail=wait_desc,
                            receipt_path=rpath,
                            commit_subjects=git_commit_subjects(mirror_dir, prev_for_msg, remote_sha, secrets_to_redact),
                            secrets_to_redact=secrets_to_redact,
                        )
                        repo_state["wait_tracker"]["notified"] = True
                        _notify(repo_key, remote_sha, "WAIT_TOO_LONG", text)
                _append_repo_report(_attach_ci_source({
                    "repo": repo,
                    "sha": remote_sha,
                    "status": "WAIT_CI",
                    "detail": ci_detail,
                }, ci_source, ci_pr_checks))
                continue
            if ci_status == "FAILED":
                failed_names = [
                    f"{item.get('name')} ({item.get('conclusion')})"
                    for item in ci_detail.get("failed", [])
                    if isinstance(item, dict)
                ]
                reason = "未通過檢查：" + (", ".join(failed_names) if failed_names else str(ci_detail.get("failed")))
                if not dry_run:
                    _record_main_failed_checks(repo_state, remote_sha, check_runs)
                    repo_state.pop("pr_ci_cache", None)
                    if repo_state.get("ci_green_sha") == remote_sha:
                        repo_state["ci_green_sha"] = None
                    repo_state.pop("wait_tracker", None)
                    deployed_comp_ids = [
                        c["id"]
                        for c in contract["components"]
                        if (_comp_state_for_owner(state, c["id"], repo_key) or {}).get("current_sha") == remote_sha
                    ]
                    watch_for_sha = repo_state.get("post_deploy_ci_watch")
                    watch_matches = isinstance(watch_for_sha, dict) and watch_for_sha.get("sha") == remote_sha
                    partial_deployed = watch_matches or bool(deployed_comp_ids)
                    all_main_done = (not ci_detail.get("pending") and not ci_detail.get("missing"))
                    if partial_deployed:
                        already_notified = (
                            (watch_matches and bool(watch_for_sha.get("notified")))
                            or repo_state.get("post_deploy_ci_failed_notified_sha") == remote_sha
                        )
                        if not already_notified:
                            uninstalled_comp_ids: list[str] = []
                            for cand_comp in contract["components"]:
                                if cand_comp["id"] in deployed_comp_ids:
                                    continue
                                cand_st = _comp_state_for_owner(state, cand_comp["id"], repo_key)
                                cand_cur = cand_st.get("current_sha") if cand_st else None
                                if not cand_cur:
                                    uninstalled_comp_ids.append(cand_comp["id"])
                                    continue
                                try:
                                    c_changed, c_ff = git_changed_files(mirror_dir, cand_cur, remote_sha)
                                except CdError:
                                    uninstalled_comp_ids.append(cand_comp["id"])
                                    continue
                                if (not c_ff) or any(match_path_pattern(p, pat) for p in c_changed for pat in cand_comp["path_filters"]):
                                    uninstalled_comp_ids.append(cand_comp["id"])
                            uninstalled_suffix = (
                                f"；尚未安裝的元件停在舊版：{', '.join(uninstalled_comp_ids)}"
                                if uninstalled_comp_ids
                                else ""
                            )
                            tg_reason = reason + uninstalled_suffix
                            prev_for_msg = watch_for_sha.get("prev_sha") if watch_matches else repo_state.get("last_completed_sha")
                            if watch_matches:
                                pr_w_num = watch_for_sha.get("pr_number")
                                w_src = f"pr:{pr_w_num}" if isinstance(pr_w_num, int) and not isinstance(pr_w_num, bool) else "pr"
                                w_pr_checks = watch_for_sha.get("pr_accepted_checks") or []
                            else:
                                w_src = ci_source
                                w_pr_checks = ci_pr_checks
                            ci_fail_receipt = {
                                "schema": "jcv.cd-receipt/v1",
                                "at_utc": format_iso_utc(now_utc),
                                "repo": repo,
                                "sha": remote_sha,
                                "prev_sha": prev_for_msg,
                                "outcome": "CI_FAILED",
                                "already_deployed": True,
                                "detail": f"{reason}；這版已經先裝好了，沒有自動退回{uninstalled_suffix}",
                            }
                            if uninstalled_comp_ids:
                                ci_fail_receipt["uninstalled_components"] = uninstalled_comp_ids
                            _attach_ci_source(ci_fail_receipt, w_src, w_pr_checks)
                            rpath = _safe_write_receipt(
                                cd_root,
                                now_utc,
                                ci_fail_receipt,
                                secrets_to_redact=secrets_to_redact,
                                registry_id=entry_id,
                            )
                            tg_text = format_cd_telegram(
                                outcome="CI_FAILED",
                                repo=repo,
                                display_name=display_name,
                                component="*",
                                sha=remote_sha,
                                prev_sha=prev_for_msg,
                                detail=tg_reason,
                                receipt_path=rpath,
                                commit_subjects=git_commit_subjects(mirror_dir, prev_for_msg, remote_sha, secrets_to_redact),
                                secrets_to_redact=secrets_to_redact,
                                already_deployed=True,
                            )
                            repo_state["post_deploy_ci_failed_notified_sha"] = remote_sha
                            repo_state["ci_failed_notified_sha"] = remote_sha
                            if watch_matches:
                                watch_for_sha["notified"] = True
                                if all_main_done:
                                    repo_state.pop("post_deploy_ci_watch", None)
                            _notify(repo_key, remote_sha, "POST_DEPLOY_CI_FAILED", tg_text)
                        elif watch_matches and all_main_done:
                            repo_state.pop("post_deploy_ci_watch", None)
                    elif repo_state.get("ci_failed_notified_sha") != remote_sha:
                        prev_for_msg = repo_state.get("last_completed_sha")
                        ci_fail_receipt = {
                            "schema": "jcv.cd-receipt/v1",
                            "at_utc": format_iso_utc(now_utc),
                            "repo": repo,
                            "sha": remote_sha,
                            "prev_sha": prev_for_msg,
                            "outcome": "CI_FAILED",
                            "detail": reason,
                        }
                        _attach_ci_source(ci_fail_receipt, ci_source, ci_pr_checks)
                        rpath = _safe_write_receipt(
                            cd_root,
                            now_utc,
                            ci_fail_receipt,
                            secrets_to_redact=secrets_to_redact,
                            registry_id=entry_id,
                        )
                        text = format_cd_telegram(
                            outcome="CI_FAILED",
                            repo=repo,
                            display_name=display_name,
                            component="*",
                            sha=remote_sha,
                            prev_sha=prev_for_msg,
                            detail=reason,
                            receipt_path=rpath,
                            commit_subjects=git_commit_subjects(mirror_dir, prev_for_msg, remote_sha, secrets_to_redact),
                            secrets_to_redact=secrets_to_redact,
                            already_deployed=False,
                        )
                        repo_state["ci_failed_notified_sha"] = remote_sha
                        _notify(repo_key, remote_sha, "CI_FAILED", text)
                _append_repo_report(_attach_ci_source({
                    "repo": repo,
                    "sha": remote_sha,
                    "status": "CI_FAILED",
                    "detail": ci_detail,
                }, ci_source, ci_pr_checks))
                continue

            if not dry_run:
                repo_state["ci_green_sha"] = remote_sha
                if ci_source == "main":
                    repo_state.pop("pr_ci_cache", None)
                    old_watch = repo_state.get("post_deploy_ci_watch")
                    if isinstance(old_watch, dict) and old_watch.get("sha") == remote_sha:
                        repo_state.pop("post_deploy_ci_watch", None)
                else:
                    # PR 借燈期間若主線仍未綠且看守超過 24 小時，清掉過期看守。
                    old_watch = repo_state.get("post_deploy_ci_watch")
                    if isinstance(old_watch, dict) and old_watch.get("sha") == remote_sha:
                        w_elapsed = _elapsed_since_iso(old_watch.get("started_at_utc"), now_utc)
                        if w_elapsed is not None and w_elapsed >= POST_DEPLOY_WATCH_MAX_SEC:
                            repo_state.pop("post_deploy_ci_watch", None)

            # Check contract approval hash & manual_gate_paths
            approved_hash = repo_entry.get("approved_contract_sha256") or repo_state.get("approved_contract_sha256")
            if approved_hash and contract_sha256 != approved_hash:
                reason = f"deploy/cd.json 契約內容變更（新 SHA-256={contract_sha256[:12]}），須人工核准"
                _record_manual_gate(
                    repo,
                    repo_state,
                    remote_sha,
                    reason,
                    display_name=display_name,
                    mirror_dir=mirror_dir,
                    prev_sha=repo_state.get("last_completed_sha"),
                    gate_kind="CONTRACT_CHANGED",
                    contract_sha256=contract_sha256,
                    registry_id=entry_id,
                )
                _append_repo_report({"repo": repo, "sha": remote_sha, "status": "MANUAL_GATE", "detail": reason})
                continue

            # Determine baseline SHA for repo-level manual gate & fast-forward check
            comp_shas_prev = []
            for c in contract["components"]:
                c_owned = _comp_state_for_owner(state, c["id"], repo_key)
                c_sha = c_owned.get("current_sha") if c_owned else None
                if c_sha and c_sha != remote_sha:
                    comp_shas_prev.append(c_sha)
            baseline_sha = (
                repo_state.get("approved_gate_sha")
                or repo_state.get("last_completed_sha")
                or (comp_shas_prev[0] if comp_shas_prev else None)
            )
            try:
                changed_paths, is_ff = git_changed_files(mirror_dir, baseline_sha, remote_sha)
            except CdError as exc:
                _append_repo_report(
                    _handle_git_diff_failed(
                        repo_state,
                        repo_name=repo,
                        disp_name=display_name,
                        sha=remote_sha,
                        prev_sha=baseline_sha,
                        exc=exc,
                        windows=repo_windows,
                        mirror_dir_arg=mirror_dir,
                        registry_id=entry_id,
                    )
                )
                continue

            if not dry_run:
                repo_state.pop("git_diff_fail_tracker", None)

            if not is_ff:
                reason = f"非快轉歷史（{str(baseline_sha)[:12]} 不是 {remote_sha[:12]} 祖先），須人工介入"
                _record_manual_gate(
                    repo,
                    repo_state,
                    remote_sha,
                    reason,
                    display_name=display_name,
                    mirror_dir=mirror_dir,
                    prev_sha=baseline_sha,
                    gate_kind="NON_FF",
                    registry_id=entry_id,
                )
                _append_repo_report({"repo": repo, "sha": remote_sha, "status": "MANUAL_GATE", "detail": reason})
                continue

            # Check manual gate paths (contract's + built-in cd.json & cd-puller)
            gate_patterns = list(BUILTIN_MANUAL_GATE_PATHS) + list(contract.get("manual_gate_paths", []))
            hit_gates: list[str] = []
            for p in changed_paths:
                for pat in gate_patterns:
                    if match_path_pattern(p, pat):
                        if p == CONTRACT_REL_PATH and approved_hash and contract_sha256 == approved_hash:
                            continue
                        hit_gates.append(p)
                        break

            if hit_gates:
                reason = f"命中人工閘門路徑：{', '.join(hit_gates[:5])}"
                _record_manual_gate(
                    repo,
                    repo_state,
                    remote_sha,
                    reason,
                    display_name=display_name,
                    mirror_dir=mirror_dir,
                    prev_sha=baseline_sha,
                    gate_kind="PATH",
                    registry_id=entry_id,
                )
                _append_repo_report({"repo": repo, "sha": remote_sha, "status": "MANUAL_GATE", "detail": reason})
                continue

            # Select matching components not yet at remote_sha using each component's own baseline
            matching_comps: list[dict] = []
            non_ff_comp_err: str | None = None
            diff_err: CdError | None = None
            for comp in contract["components"]:
                raw_c_st = state["components"].get(comp["id"])
                if isinstance(raw_c_st, dict) and raw_c_st.get("repo") and raw_c_st.get("repo") != repo_key:
                    matching_comps.append(comp)
                    continue
                comp_cur = raw_c_st.get("current_sha") if isinstance(raw_c_st, dict) else None
                if comp_cur == remote_sha:
                    continue
                notified_sha = raw_c_st.get("manual_gate_notified_sha") if isinstance(raw_c_st, dict) else None
                if comp.get("requires_human") is True and notified_sha == remote_sha:
                    matching_comps.append(comp)
                    continue
                comp_base = comp_cur or (
                    (notified_sha or baseline_sha) if comp.get("requires_human") is True else None
                )
                if not comp_base:
                    matching_comps.append(comp)
                    continue
                try:
                    comp_changed, comp_ff = git_changed_files(mirror_dir, comp_base, remote_sha)
                except CdError as exc:
                    if repo_state.get("approved_gate_sha") and not _git_has_commit(mirror_dir, comp_base):
                        matching_comps.append(comp)
                        continue
                    diff_err = exc
                    break
                if not comp_ff:
                    if repo_state.get("approved_gate_sha"):
                        matching_comps.append(comp)
                        continue
                    non_ff_comp_err = f"元件 {comp['id']} 非快轉歷史（{comp_base[:12]} -> {remote_sha[:12]}）"
                    break
                if any(match_path_pattern(p, pat) for p in comp_changed for pat in comp["path_filters"]):
                    matching_comps.append(comp)

            if diff_err is not None:
                _append_repo_report(
                    _handle_git_diff_failed(
                        repo_state,
                        repo_name=repo,
                        disp_name=display_name,
                        sha=remote_sha,
                        prev_sha=baseline_sha,
                        exc=diff_err,
                        windows=repo_windows,
                        mirror_dir_arg=mirror_dir,
                        registry_id=entry_id,
                    )
                )
                continue

            if not dry_run:
                repo_state.pop("git_diff_fail_tracker", None)

            if non_ff_comp_err:
                _record_manual_gate(
                    repo,
                    repo_state,
                    remote_sha,
                    non_ff_comp_err,
                    display_name=display_name,
                    mirror_dir=mirror_dir,
                    prev_sha=baseline_sha,
                    gate_kind="NON_FF",
                    registry_id=entry_id,
                )
                _append_repo_report({"repo": repo, "sha": remote_sha, "status": "MANUAL_GATE", "detail": non_ff_comp_err})
                continue

            if not matching_comps:
                if not dry_run:
                    repo_state["last_completed_sha"] = remote_sha
                    repo_state.pop("approved_gate_sha", None)
                    repo_state.pop("wait_tracker", None)
                    repo_state.pop("pr_ci_cache", None)
                    repo_state.pop("ci_poll", None)
                    repo_state.pop("ci_poll_throttle", None)
                    for c_st in state["components"].values():
                        if isinstance(c_st, dict) and c_st.get("repo") == repo_key:
                            c_st.pop("wait_tracker", None)
                    repo_state["approved_contract_sha256"] = contract_sha256
                _append_repo_report(_attach_ci_source({
                    "repo": repo,
                    "sha": remote_sha,
                    "status": "NO_MATCHING_COMPONENTS",
                }, ci_source, ci_pr_checks))
                continue

            if deployed_one_this_tick:
                _append_repo_report(_attach_ci_source({
                    "repo": repo,
                    "sha": remote_sha,
                    "status": "DEFERRED_SINGLE_COMPONENT_LIMIT",
                    "pending_components": [c["id"] for c in matching_comps],
                }, ci_source, ci_pr_checks))
                continue

            non_mutating_skip_statuses = {
                "BLOCKED_SHA",
                "MANUAL_GATE",
                "PAUSED_CIRCUIT_OPEN",
                "WAIT_WINDOW",
                "WAIT_BUSY",
                "WAIT_HUMAN",
                "RELEASE_EXISTS_REFUSED",
                "RELEASE_CLEANUP_FAILED",
                "STAGING_CLEANUP_FAILED",
                "STATE_MISMATCH",
                "PATH_OUT_OF_BOUNDS",
                "COMPONENT_ID_COLLISION",
            }
            skipped_reports: list[dict] = []
            handled_report: dict | None = None
            raw_repo_wt = repo_state.get("wait_tracker")
            # 保留同版 WAIT_CI 累計時間，供轉為 WAIT_BUSY 的元件接續計算 60 分鐘告警。
            ci_wait_seed = (
                dict(raw_repo_wt)
                if (
                    not dry_run
                    and isinstance(raw_repo_wt, dict)
                    and raw_repo_wt.get("sha") == remote_sha
                    and raw_repo_wt.get("kind") == "WAIT_CI"
                )
                else None
            )
            for idx, target_comp in enumerate(matching_comps):
                if not dry_run:
                    fresh_now = _live_now()
                    ci_poll_now = repo_state.get("ci_poll")
                    main_age = (
                        _elapsed_since_iso(ci_poll_now.get("last_attempt_utc"), fresh_now)
                        if isinstance(ci_poll_now, dict)
                        and ci_poll_now.get("sha") == remote_sha
                        and ci_poll_now.get("last_ok") is True
                        else None
                    )
                    main_fresh = main_age is not None and 0 <= main_age < MAIN_CI_POLL_INTERVAL_SEC
                    pr_fresh = True
                    if ci_pr_checks:
                        pr_cache_now = repo_state.get("pr_ci_cache")
                        pr_age = (
                            _elapsed_since_iso(pr_cache_now.get("pr_check_attempt_utc"), fresh_now)
                            if isinstance(pr_cache_now, dict)
                            and pr_cache_now.get("sha") == remote_sha
                            and pr_cache_now.get("status") == "matched"
                            and pr_cache_now.get("pr_check_ok") is True
                            else None
                        )
                        pr_fresh = pr_age is not None and 0 <= pr_age < PR_CI_POLL_INTERVAL_SEC
                    if not main_fresh or not pr_fresh:
                        handled_report = {
                            "repo": repo,
                            "sha": remote_sha,
                            "status": "WAIT_CI",
                            "detail": "檢查結果在換版前已過期，等下一輪重查",
                        }
                        break
                mark_repo_done = (len(matching_comps) == 1 and not skipped_reports)
                comp_res = _deploy_component(
                    notify=_notify,
                    cd_root=cd_root,
                    mirror_dir=mirror_dir,
                    repo_entry=repo_entry,
                    contract=contract,
                    comp=target_comp,
                    sha=remote_sha,
                    state=state,
                    now_utc=now_utc,
                    now_is_pinned=now_is_pinned,
                    budget_sec=budget_sec,
                    dry_run=dry_run,
                    secrets_to_redact=secrets_to_redact,
                    contract_sha256=contract_sha256,
                    mark_repo_completed=mark_repo_done,
                    ci_source=ci_source,
                    ci_pr_checks=ci_pr_checks,
                    pr_number=matched_pr_number,
                    lock_fd=lock._fd, statvfs_fn=statvfs_fn, staging_notes=(staging_notes := []),
                )
                if staging_notes: comp_res["staging_fallback"] = staging_notes[-1]
                if not dry_run and comp_res["status"] == "WAIT_BUSY":
                    c_state = state["components"].setdefault(target_comp["id"], {"repo": repo_key})
                    comp_windows = list(DEFAULT_GLOBAL_BLACKOUT_WINDOWS)
                    comp_windows.extend(contract.get("blackout_windows", []))
                    comp_windows.extend(target_comp.get("blackout_windows", []))
                    busy_detail = str(comp_res.get("detail") or "系統忙碌中")
                    wait_desc = f"等待系統空閒（{busy_detail}）"
                    cur_c_wt = c_state.get("wait_tracker")
                    if ci_wait_seed is not None and (
                        not isinstance(cur_c_wt, dict) or cur_c_wt.get("sha") != remote_sha
                    ):
                        c_state["wait_tracker"] = dict(ci_wait_seed)
                    # 多元件等待計時改存元件層，避免同輪其他元件的 skip 狀態清掉。
                    should_notify, elapsed_sec = _update_wait_tracker(
                        c_state,
                        sha=remote_sha,
                        kind="WAIT_BUSY",
                        now_utc=now_utc,
                        windows=comp_windows,
                        reason=wait_desc,
                    )
                    if should_notify:
                        prev_for_msg = c_state.get("current_sha") if isinstance(c_state, dict) else repo_state.get("last_completed_sha")
                        rpath = _safe_write_receipt(cd_root, now_utc, {
                            "schema": "jcv.cd-receipt/v1",
                            "at_utc": format_iso_utc(now_utc),
                            "repo": repo,
                            "component": target_comp["id"],
                            "sha": remote_sha,
                            "prev_sha": prev_for_msg,
                            "outcome": "WAIT_TOO_LONG",
                            "wait_kind": "WAIT_BUSY",
                            "elapsed_sec": round(elapsed_sec, 1),
                            "detail": wait_desc,
                        }, secrets_to_redact=secrets_to_redact, registry_id=entry_id)
                        c_state["last_receipt"] = rpath
                        text = format_cd_telegram(
                            outcome="WAIT_TOO_LONG",
                            repo=repo,
                            display_name=display_name,
                            component=target_comp["id"],
                            sha=remote_sha,
                            prev_sha=prev_for_msg,
                            detail=wait_desc,
                            receipt_path=rpath,
                            commit_subjects=git_commit_subjects(mirror_dir, prev_for_msg, remote_sha, secrets_to_redact),
                            secrets_to_redact=secrets_to_redact,
                        )
                        c_state["wait_tracker"]["notified"] = True
                        _notify(repo_key, remote_sha, "WAIT_TOO_LONG", text, component=target_comp["id"])
                elif not dry_run and comp_res["status"] != "WAIT_WINDOW":
                    c_state = state["components"].get(target_comp["id"])
                    if isinstance(c_state, dict):
                        c_state.pop("wait_tracker", None)
                if not state_save_failed and comp_res["status"] in non_mutating_skip_statuses and idx + 1 < len(matching_comps):
                    skipped_reports.append(comp_res)
                    continue
                handled_report = comp_res
                break

            assert handled_report is not None
            if not dry_run and ci_wait_seed is not None:
                repo_state.pop("wait_tracker", None)
            if skipped_reports:
                handled_report["skipped_components"] = skipped_reports
            _attach_ci_source(handled_report, ci_source, ci_pr_checks)
            if handled_report["status"] in ("DEPLOYED", "RECONCILED"):
                deployed_one_this_tick = True
                repo_state["approved_contract_sha256"] = contract_sha256
                if len(matching_comps) == 1 and not skipped_reports:
                    repo_state["last_completed_sha"] = remote_sha
                    repo_state.pop("approved_gate_sha", None)
            elif dry_run and handled_report["status"] in ("WOULD_DEPLOY", "WOULD_RECONCILE"):
                deployed_one_this_tick = True
            _append_repo_report(handled_report)
            if state_save_failed:
                break

        if not dry_run:
            if not state_save_failed:
                final_ok, _ = _save_state_now()
                if final_ok:
                    _clear_state_save_alert_marker(cd_root)
            if state_save_failed:
                return {
                    "schema": "jcv.cd-run/v1",
                    "at_utc": format_iso_utc(now_utc),
                    "dry_run": dry_run,
                    "ok": False,
                    "status": "STATE_SAVE_FAILED",
                    "detail": state_save_error,
                    "free_gib": free_gib,
                    "api_calls": total_api_calls,
                    "repos": repo_reports,
                }

        return {
            "schema": "jcv.cd-run/v1",
            "at_utc": format_iso_utc(now_utc),
            "dry_run": dry_run,
            "ok": True,
            "free_gib": free_gib,
            "api_calls": total_api_calls,
            "repos": repo_reports,
        }
    finally:
        if dryrun_tmp_dir is not None:
            dryrun_tmp_dir.cleanup()
        if not dry_run and state is not None and not state_save_attempted:
            try:
                state["updated_at_utc"] = format_iso_utc(now_utc)
                atomic_write_json(state_path, state, mode=0o600)
            except (OSError, CdError):
                pass
        if not dry_run and lock_acquired:
            lock.release()


def unpause_component(registry: dict, component_id: str, now_utc: datetime | None = None) -> dict:
    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
    cd_root = Path(registry["cd_root"])
    state_path = cd_root / "state.json"
    lock = _acquire_cd_lock(registry)
    try:
        state = load_state(state_path)
        comp_state = state["components"].get(component_id)
        if not comp_state:
            raise CdError("COMPONENT_NOT_FOUND", f"unknown component: {component_id}")
        was_paused = bool(comp_state.get("paused"))
        comp_state["paused"] = False
        comp_state["pause_reason"] = None
        comp_state["paused_at_utc"] = None
        comp_state["consecutive_failures"] = 0
        state["updated_at_utc"] = format_iso_utc(now_utc)
        atomic_write_json(state_path, state, mode=0o600)
        return {
            "schema": "jcv.cd-unpause/v1",
            "component": component_id,
            "was_paused": was_paused,
            "paused": False,
            "at_utc": format_iso_utc(now_utc),
        }
    finally:
        lock.release()


def unblock_sha(
    registry: dict,
    sha_hex: str,
    *,
    repo: str | None = None,
    component_id: str | None = None,
    reason: str | None = None,
    now_utc: datetime | None = None,
) -> dict:
    """人工指定完整 40 碼解除元件或 repo 層封鎖，並寫下 UNBLOCKED 收據。"""
    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
    if not isinstance(sha_hex, str) or not SHA40_RE.fullmatch(sha_hex):
        raise CdError("INVALID_SHA", "sha must be 40-char lowercase hex")
    if not component_id and not repo:
        raise CdError("INVALID_ARGS", "必須指定 --component 或 --repo")

    cd_root = Path(registry["cd_root"])
    state_path = cd_root / "state.json"
    lock = _acquire_cd_lock(registry)
    try:
        state = load_state(state_path)
        note = _sanitize_single_line(reason, max_len=240) if reason else "人工解除封鎖"
        if component_id:
            comp_state = state["components"].get(component_id)
            if not isinstance(comp_state, dict):
                raise CdError("COMPONENT_NOT_FOUND", f"unknown component: {component_id}")
            owner_key = comp_state.get("repo") or ""
            real_repo = owner_key
            entry_id = None
            if repo:
                entry, req_key = _resolve_registry_entry(registry, repo)
                if owner_key and owner_key != req_key:
                    raise CdError("COMPONENT_OWNER_MISMATCH", f"元件 {component_id} 屬於 {owner_key}，不是 {req_key}")
                real_repo = entry["repo"]
                entry_id = entry.get("id") if isinstance(entry.get("id"), str) and entry.get("id") else None
            elif owner_key:
                for item in registry.get("repos", []):
                    if isinstance(item, dict) and vc.registry_entry_key(item) == owner_key:
                        real_repo = item["repo"]
                        entry_id = item.get("id") if isinstance(item.get("id"), str) and item.get("id") else None
                        break
            comp_blocked = comp_state.get("blocked_shas")
            if not isinstance(comp_blocked, dict) or sha_hex not in comp_blocked:
                raise CdError("SHA_NOT_BLOCKED", f"元件 {component_id} 未封鎖 {sha_hex[:12]}")
            prev_entry = comp_blocked.pop(sha_hex)
            receipt_doc = {
                "schema": "jcv.cd-receipt/v1",
                "at_utc": format_iso_utc(now_utc),
                "repo": real_repo,
                "component": component_id,
                "scope": "component",
                "sha": sha_hex,
                "outcome": "UNBLOCKED",
                "previous_block_reason": prev_entry.get("reason") if isinstance(prev_entry, dict) else None,
                "previous_blocked_at_utc": prev_entry.get("at_utc") if isinstance(prev_entry, dict) else None,
                "detail": note,
            }
            if entry_id:
                receipt_doc["registry_id"] = entry_id
            receipt_path = write_receipt(cd_root, now_utc, receipt_doc)
            comp_state["last_receipt"] = receipt_path
            state["updated_at_utc"] = format_iso_utc(now_utc)
            atomic_write_json(state_path, state, mode=0o600)
            return {
                "schema": "jcv.cd-unblock/v1",
                "scope": "component",
                "repo": real_repo,
                "component": component_id,
                "sha": sha_hex,
                "receipt_path": receipt_path,
                "at_utc": format_iso_utc(now_utc),
            }

        entry, repo_key = _resolve_registry_entry(registry, repo)
        real_repo = entry["repo"]
        entry_id = entry.get("id") if isinstance(entry.get("id"), str) and entry.get("id") else None
        repo_state = state["repos"].get(repo_key)
        repo_blocked = repo_state.get("blocked_shas") if isinstance(repo_state, dict) else None
        if not isinstance(repo_blocked, dict) or sha_hex not in repo_blocked:
            raise CdError("SHA_NOT_BLOCKED", f"repo {repo_key} 未封鎖 {sha_hex[:12]}")
        prev_entry = repo_blocked.pop(sha_hex)
        receipt_doc = {
            "schema": "jcv.cd-receipt/v1",
            "at_utc": format_iso_utc(now_utc),
            "repo": real_repo,
            "scope": "repo",
            "sha": sha_hex,
            "outcome": "UNBLOCKED",
            "previous_block_reason": prev_entry.get("reason") if isinstance(prev_entry, dict) else None,
            "previous_blocked_at_utc": prev_entry.get("at_utc") if isinstance(prev_entry, dict) else None,
            "detail": note,
        }
        if entry_id:
            receipt_doc["registry_id"] = entry_id
        receipt_path = write_receipt(cd_root, now_utc, receipt_doc)
        state["updated_at_utc"] = format_iso_utc(now_utc)
        atomic_write_json(state_path, state, mode=0o600)
        res = {
            "schema": "jcv.cd-unblock/v1",
            "scope": "repo",
            "repo": real_repo,
            "sha": sha_hex,
            "receipt_path": receipt_path,
            "at_utc": format_iso_utc(now_utc),
        }
        if entry_id:
            res["id"] = entry_id
        return res
    finally:
        lock.release()


def approve_contract(registry: dict, repo: str, sha256_hex: str, now_utc: datetime | None = None) -> dict:
    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
    if not vc.SHA256_RE.fullmatch(sha256_hex):
        raise CdError("INVALID_SHA256", "sha256 must be 64-char lowercase hex")
    entry, repo_key = _resolve_registry_entry(registry, repo)
    real_repo = entry["repo"]
    entry_id = entry.get("id") if isinstance(entry.get("id"), str) and entry.get("id") else None
    if entry.get("approved_contract_sha256") and entry["approved_contract_sha256"] != sha256_hex:
        raise CdError(
            "PINNED_IN_REGISTRY",
            f"registry.json pins approved_contract_sha256 for {repo_key}; update registry.json instead",
        )
    cd_root = Path(registry["cd_root"])
    state_path = cd_root / "state.json"
    lock = _acquire_cd_lock(registry)
    try:
        state = load_state(state_path)
        repo_state = state["repos"].setdefault(repo_key, {})
        repo_state["approved_contract_sha256"] = sha256_hex
        repo_state.pop("manual_gate_shas", None)
        state["updated_at_utc"] = format_iso_utc(now_utc)
        atomic_write_json(state_path, state, mode=0o600)
        res = {
            "schema": "jcv.cd-approve-contract/v1",
            "repo": real_repo,
            "approved_contract_sha256": sha256_hex,
            "at_utc": format_iso_utc(now_utc),
        }
        if entry_id:
            res["id"] = entry_id
        return res
    finally:
        lock.release()


def approve_gate(registry: dict, repo: str, sha_hex: str, now_utc: datetime | None = None) -> dict:
    """Advance repo gate baseline SHA after manual review of gated paths or non-FF history."""
    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
    if not SHA40_RE.fullmatch(sha_hex):
        raise CdError("INVALID_SHA", "sha must be 40-char lowercase hex")
    entry, repo_key = _resolve_registry_entry(registry, repo)
    real_repo = entry["repo"]
    entry_id = entry.get("id") if isinstance(entry.get("id"), str) and entry.get("id") else None
    branch = entry["release_branch"]
    branch_ref = f"refs/remotes/cd/{branch}"
    cd_root = Path(registry["cd_root"])
    mirror_dir = cd_root / "mirrors" / (real_repo.replace("/", "__") + ".git")
    same_repo_entries = [
        item for item in registry.get("repos", []) if isinstance(item, dict) and item.get("repo") == real_repo
    ]
    avail_desc = ", ".join(
        f"{vc.registry_entry_key(item)} ({item.get('release_branch')})" for item in same_repo_entries
    )
    state_path = cd_root / "state.json"
    lock = _acquire_cd_lock(registry)
    try:
        if mirror_dir.is_symlink():
            raise CdError("UNSAFE_SYMLINK", f"mirror_dir is a symlink: {mirror_dir}")
        if not mirror_dir.is_dir():
            raise CdError(
                "GATE_SHA_NOT_IN_MIRROR",
                f"本機鏡像尚未建立或未抓到 {sha_hex[:12]}，請等下一輪再核准（{real_repo} 登記項目：{avail_desc}）",
            )

        def _has_commit(rev: str) -> bool:
            return _run_git(
                ["git", "-C", str(mirror_dir), "rev-parse", "--verify", f"{rev}^{{commit}}"],
                code="GATE_SHA_NOT_IN_MIRROR",
                timeout=15,
            ).returncode == 0

        def _check_mirror() -> tuple[bool, bool]:
            _assert_mirror_integrity(mirror_dir)
            return _has_commit(branch_ref), _has_commit(sha_hex)

        missing_sha = f"本機鏡像尚未抓到版本 {sha_hex[:12]}，請等下一輪再核准（{real_repo} 登記項目：{avail_desc}）"
        has_branch, has_sha = _check_mirror()
        if not has_branch or not has_sha:
            try:
                ensure_bare_mirror_and_fetch(
                    mirror_dir, entry["git_url"], branch, sha_hex, token=read_github_token(registry)
                )
            except CdError as exc:
                if exc.code == "GIT_FETCH_FAILED":
                    raise CdError("GIT_FETCH_FAILED", f"無法抓取 {real_repo} 分支 {branch}，請稍後重試") from None
                if exc.code == "FETCH_SHA_MISMATCH":
                    raise CdError("GATE_SHA_NOT_IN_MIRROR", missing_sha) from None
                raise
            has_branch, has_sha = _check_mirror()
        if not has_branch:
            raise CdError(
                "GATE_SHA_NOT_IN_MIRROR",
                f"本機鏡像尚未抓到分支 {branch}（{branch_ref}），請等下一輪再核准（{real_repo} 登記項目：{avail_desc}）",
            )
        if not has_sha:
            raise CdError("GATE_SHA_NOT_IN_MIRROR", missing_sha)
        anc_proc = _run_git(
            ["git", "-C", str(mirror_dir), "merge-base", "--is-ancestor", sha_hex, branch_ref],
            code="GIT_DIFF_FAILED",
            timeout=15,
        )
        if anc_proc.returncode == 1:
            raise CdError(
                "GATE_SHA_NOT_ON_BRANCH",
                f"版本 {sha_hex[:12]} 不在 {repo_key} 登記的分支 {branch}（{branch_ref}）上，已拒絕寫入；{real_repo} 登記項目（id）：{avail_desc}",
            )
        if anc_proc.returncode != 0:
            raise CdError("GIT_DIFF_FAILED", f"無法驗證 {sha_hex[:12]} 是否位於 {branch_ref} ({anc_proc.returncode})")

        state = load_state(state_path)
        repo_state = state["repos"].setdefault(repo_key, {})
        repo_state["approved_gate_sha"] = sha_hex
        repo_state.pop("manual_gate_shas", None)
        repo_state.pop("git_diff_fail_tracker", None)
        state["updated_at_utc"] = format_iso_utc(now_utc)
        atomic_write_json(state_path, state, mode=0o600)
        res = {
            "schema": "jcv.cd-approve-gate/v1",
            "repo": real_repo,
            "approved_gate_sha": sha_hex,
            "at_utc": format_iso_utc(now_utc),
        }
        if entry_id:
            res["id"] = entry_id
        return res
    finally:
        lock.release()


def _backup_state_file(state_path: Path, now_utc: datetime) -> str | None:
    if not state_path.exists():
        return None
    if state_path.is_symlink() or not state_path.is_file():
        raise CdError("UNSAFE_SYMLINK", f"refusing to backup non-regular state file: {state_path}")
    stamp = now_utc.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = state_path.with_name(f"state.json.pre-adopt.{stamp}")
    if backup_path.exists() or backup_path.is_symlink():
        backup_path = state_path.with_name(f"state.json.pre-adopt.{stamp}-{secrets.token_hex(3)}")
    raw_bytes = state_path.read_bytes()
    fd = os.open(
        str(backup_path),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(str(backup_path), 0o600)
    except BaseException:
        if backup_path.exists() or backup_path.is_symlink():
            backup_path.unlink()
        raise
    dir_fd = os.open(str(state_path.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    return str(backup_path)


def _locate_adopt_current(
    allowed_roots: list[str],
    component_id: str,
    runtime_root_arg: str | None,
) -> tuple[Path, Path]:
    if runtime_root_arg:
        if not vc.is_path_within_prefixes(runtime_root_arg, allowed_roots, resolve_symlinks=True):
            raise CdError("PATH_OUT_OF_BOUNDS", f"runtime_root {runtime_root_arg} 超出白名單 {allowed_roots}")
        rt = Path(runtime_root_arg)
        cur = rt / "current"
        if not cur.exists() and not cur.is_symlink():
            raise CdError("CURRENT_NOT_FOUND", f"找不到 current：{cur}")
        return rt, cur

    candidates: list[tuple[Path, Path]] = []
    seen: set[str] = set()
    for raw_root in allowed_roots:
        base = Path(raw_root)
        for rt in (base, base / component_id):
            cur = rt / "current"
            key = str(cur)
            if key in seen:
                continue
            seen.add(key)
            if cur.exists() or cur.is_symlink():
                candidates.append((rt, cur))
    if not candidates:
        raise CdError("CURRENT_NOT_FOUND", f"在 allowed_runtime_roots 內找不到 current（元件 {component_id}）")
    if len(candidates) > 1:
        found = ", ".join(str(c) for _, c in candidates)
        raise CdError("AMBIGUOUS_CURRENT", f"找到多個 current，請用 --runtime-root 指定：{found}")
    return candidates[0]


def _longest_matching_prefix_len(target_real: Path, allowed_prefixes: list[str]) -> int:
    best = -1
    for raw_prefix in allowed_prefixes:
        norm_prefix = vc._lexical_posix_norm(raw_prefix)
        if norm_prefix is None:
            continue
        real_prefix = vc._resolve_with_existing_ancestor(Path(str(norm_prefix)))
        if target_real == real_prefix or target_real.is_relative_to(real_prefix):
            plen = len(real_prefix.parts)
            if plen > best:
                best = plen
    return best


def _check_more_specific_sibling_root(
    registry: dict,
    repo_entry: dict,
    repo_key: str,
    target_real: Path,
    target_label: str,
) -> None:
    del repo_key
    self_best = _longest_matching_prefix_len(target_real, repo_entry.get("allowed_runtime_roots", []))
    best_len = self_best
    best_keys: list[str] = []
    for other in registry.get("repos", []):
        if other is repo_entry or not isinstance(other, dict):
            continue
        if other.get("repo") != repo_entry.get("repo"):
            continue
        other_best = _longest_matching_prefix_len(target_real, other.get("allowed_runtime_roots", []))
        if other_best > best_len:
            best_len = other_best
            best_keys = [vc.registry_entry_key(other)]
        elif other_best == best_len and other_best > self_best:
            best_keys.append(vc.registry_entry_key(other))
    if best_keys:
        raise CdError(
            "MORE_SPECIFIC_REGISTRY_ENTRY",
            f"{target_label} 落在同庫更精確的登記項白名單內，請改用 --repo {', '.join(best_keys)}",
        )


def adopt_component(
    registry: dict,
    *,
    repo: str,
    component_id: str,
    sha: str,
    apply: bool = False,
    only_component: bool = False,
    replace_from: str | None = None,
    runtime_root: str | None = None,
    now_utc: datetime | None = None,
) -> dict:
    """Safely register an already-deployed component into state.json."""
    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
    reg_errors = vc.validate_registry(registry)
    if reg_errors:
        raise CdError("INVALID_REGISTRY", "; ".join(reg_errors))
    if not SHA40_RE.fullmatch(sha):
        raise CdError("INVALID_SHA", "sha must be 40-char lowercase hex")
    if replace_from is not None and not SHA40_RE.fullmatch(replace_from):
        raise CdError("INVALID_SHA", "replace_from must be 40-char lowercase hex")
    if not vc.COMPONENT_ID_RE.fullmatch(component_id):
        raise CdError("INVALID_COMPONENT_ID", f"invalid component id: {component_id!r}")

    repo_entry, repo_key = _resolve_registry_entry(registry, repo)
    real_repo = repo_entry["repo"]
    entry_id = repo_entry.get("id") if isinstance(repo_entry.get("id"), str) and repo_entry.get("id") else None
    if repo_entry.get("enabled", True) is not False:
        raise CdError("REPO_ENABLED", f"repo {repo_key} 的 enabled 必須為 false 才能執行 adopt")

    cd_root = Path(registry["cd_root"])
    state_path = cd_root / "state.json"
    lock = _acquire_cd_lock(registry)
    try:
        allowed_roots = repo_entry.get("allowed_runtime_roots", [])
        rt_dir, cur_link = _locate_adopt_current(allowed_roots, component_id, runtime_root)
        _check_more_specific_sibling_root(
            registry,
            repo_entry,
            repo_key,
            Path(os.path.realpath(rt_dir)),
            f"runtime_root {rt_dir}",
        )
        if not cur_link.is_symlink():
            raise CdError("CURRENT_NOT_SYMLINK", f"current 不是捷徑：{cur_link}")

        raw_target = os.readlink(str(cur_link))
        direct_target = Path(raw_target) if os.path.isabs(raw_target) else (cur_link.parent / raw_target)
        # Do not follow symlinks at target or its parent directory.
        try:
            target_lstat = os.lstat(str(direct_target))
        except FileNotFoundError:
            raise CdError("RELEASE_DIR_INVALID", f"目標資料夾不存在：{direct_target}") from None
        except OSError as exc:
            raise CdError("RELEASE_DIR_INVALID", f"無法讀取目標資料夾 ({type(exc).__name__})：{direct_target}") from None
        if stat.S_ISLNK(target_lstat.st_mode):
            raise CdError("UNSAFE_SYMLINK", f"releases/{sha} 本身是捷徑，拒絕登記：{direct_target}")
        if not stat.S_ISDIR(target_lstat.st_mode):
            raise CdError("RELEASE_DIR_INVALID", f"目標不是資料夾：{direct_target}")
        if direct_target.parent.is_symlink():
            raise CdError("UNSAFE_SYMLINK", f"releases 上層目錄是捷徑，拒絕登記：{direct_target.parent}")

        resolved_target = Path(os.path.realpath(cur_link))
        allowed_real = [os.path.realpath(p) for p in allowed_roots]
        in_allowed = any(
            resolved_target == Path(base) or resolved_target.is_relative_to(Path(base))
            for base in allowed_real
        )
        if not in_allowed:
            raise CdError("PATH_OUT_OF_BOUNDS", f"current 指向 {resolved_target} 超出白名單 {allowed_roots}")
        _check_more_specific_sibling_root(
            registry,
            repo_entry,
            repo_key,
            resolved_target,
            f"current 指向 {resolved_target}",
        )

        if direct_target.name != sha or direct_target.parent.name != "releases":
            raise CdError("INVALID_RELEASE_TARGET", f"current 必須指向 .../releases/{sha}，目前是 {direct_target}")
        if resolved_target.name != sha or resolved_target.parent.name != "releases":
            raise CdError("INVALID_RELEASE_TARGET", f"current 解析後必須是 .../releases/{sha}，目前是 {resolved_target}")

        state = load_state(state_path)
        existing = state["components"].get(component_id)
        replacing = False
        if existing is not None:
            owner = existing.get("repo")
            if owner and owner != repo_key:
                raise CdError("COMPONENT_ID_COLLISION", f"元件名 {component_id} 已被 {owner} 使用")
            existing_sha = existing.get("current_sha")
            if replace_from is None:
                if existing_sha == sha:
                    res = {
                        "schema": "jcv.cd-adopt/v1",
                        "status": "ALREADY_ADOPTED",
                        "message": "已經登記",
                        "repo": real_repo,
                        "component": component_id,
                        "sha": sha,
                        "changed": False,
                        "applied": False,
                        "at_utc": format_iso_utc(now_utc),
                    }
                    if entry_id:
                        res["id"] = entry_id
                    return res
                if existing_sha is not None:
                    raise CdError(
                        "COMPONENT_ALREADY_REGISTERED",
                        f"元件 {component_id} 目前已登記 {existing_sha}（要求 {sha}）；要更正請加 --replace-from {existing_sha}",
                    )
            else:
                if existing_sha is None:
                    raise CdError(
                        "REPLACE_FROM_MISMATCH",
                        f"元件 {component_id} 尚未登記，無法使用 --replace-from {replace_from}",
                    )
                if existing_sha != replace_from:
                    raise CdError(
                        "REPLACE_FROM_MISMATCH",
                        f"元件 {component_id} 目前登記的是 {existing_sha}，與 --replace-from {replace_from} 不符",
                    )
                if existing_sha == sha:
                    res = {
                        "schema": "jcv.cd-adopt/v1",
                        "status": "ALREADY_ADOPTED",
                        "message": "已經登記",
                        "repo": real_repo,
                        "component": component_id,
                        "sha": sha,
                        "changed": False,
                        "applied": False,
                        "at_utc": format_iso_utc(now_utc),
                    }
                    if entry_id:
                        res["id"] = entry_id
                    return res
                replacing = True
        elif replace_from is not None:
            raise CdError(
                "REPLACE_FROM_MISMATCH",
                f"元件 {component_id} 尚未登記，無法使用 --replace-from {replace_from}",
            )

        plan = {
            "schema": "jcv.cd-adopt/v1",
            "repo": real_repo,
            "component": component_id,
            "sha": sha,
            "runtime_root": str(rt_dir),
            "current_link": str(cur_link),
            "release_dir": str(resolved_target),
            "only_component": bool(only_component),
            "set_last_completed_sha": bool(only_component),
            "replace_from": replace_from,
            "at_utc": format_iso_utc(now_utc),
        }
        if entry_id:
            plan["id"] = entry_id
        if not apply:
            plan["status"] = "WOULD_ADOPT"
            plan["applied"] = False
            plan["changed"] = False
            return plan

        backup_path = _backup_state_file(state_path, now_utc)
        comp_state = state["components"].setdefault(
            component_id,
            {
                "repo": repo_key,
                "current_sha": None,
                "prev_sha": None,
                "consecutive_failures": 0,
                "paused": False,
                "pause_reason": None,
                "paused_at_utc": None,
                "last_receipt": None,
            },
        )
        comp_state["repo"] = repo_key
        comp_state["current_sha"] = sha
        # 首次接手時把現有好版一起記下，否則下次自動清理會把它們當壞版刪掉。
        _record_deployed_sha(
            comp_state,
            sha,
            releases_dir=rt_dir / "releases",
            blocked_shas=_effective_blocked_shas(state, repo_key, component_id),
        )
        comp_blocked = comp_state.get("blocked_shas")
        if isinstance(comp_blocked, dict):
            comp_blocked.pop(sha, None)
        if replacing:
            comp_state["prev_sha"] = None
            comp_state["consecutive_failures"] = 0
            comp_state["paused"] = False
            comp_state["pause_reason"] = None
            comp_state["paused_at_utc"] = None
            comp_state.pop("wait_tracker", None)
            comp_state.pop("wait_human_notified_sha", None)
            comp_state.pop("leftover_release_notified_sha", None)
            comp_state.pop("state_mismatch_notified_sha", None)
            comp_state.pop("pre_activate_timeouts", None)
        if only_component:
            repo_state = state["repos"].setdefault(
                repo_key,
                {
                    "last_completed_sha": None,
                    "ci_green_sha": None,
                    "approved_contract_sha256": None,
                    "ci_cache": {},
                    "blocked_shas": {},
                    "manual_gate_shas": {},
                },
            )
            repo_state["last_completed_sha"] = sha
            if replacing:
                repo_state.pop("wait_tracker", None)
        state["updated_at_utc"] = format_iso_utc(now_utc)
        atomic_write_json(state_path, state, mode=0o600)
        plan["status"] = "ADOPTED"
        plan["applied"] = True
        plan["changed"] = True
        plan["backup_path"] = backup_path
        return plan
    finally:
        lock.release()


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    subcommands = {"run", "unpause", "unblock", "approve-contract", "approve-gate", "adopt", "status", "validate", "atomic-link"}
    if not args_list or (args_list[0] not in subcommands and args_list[0] not in ("-h", "--help")):
        args_list = ["run"] + args_list

    parser = argparse.ArgumentParser(description="mac-mini pull-based CD deployer")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Poll enabled repos and deploy at most one component")
    p_run.add_argument("--registry", default="/Volumes/JCV-Projects/runtime/_cd/registry.json")
    p_run.add_argument("--dry-run", action="store_true", help="Probe and validate only; mutate nothing")
    p_run.add_argument("--budget-sec", type=int, default=240)
    p_run.add_argument("--now", help="Override UTC ISO timestamp (for testing)")

    p_unpause = sub.add_parser("unpause", help="Reset circuit breaker for a paused component")
    p_unpause.add_argument("--component", required=True)
    p_unpause.add_argument("--registry", default="/Volumes/JCV-Projects/runtime/_cd/registry.json")

    p_unblock = sub.add_parser("unblock", help="Unblock a 40-hex commit SHA for a component or repo")
    p_unblock.add_argument("--sha", required=True)
    p_unblock.add_argument("--component")
    p_unblock.add_argument("--repo")
    p_unblock.add_argument("--reason")
    p_unblock.add_argument("--registry", default="/Volumes/JCV-Projects/runtime/_cd/registry.json")

    p_approve = sub.add_parser("approve-contract", help="Approve a modified deploy/cd.json SHA-256")
    p_approve.add_argument("--repo", required=True)
    p_approve.add_argument("--sha256", required=True)
    p_approve.add_argument("--registry", default="/Volumes/JCV-Projects/runtime/_cd/registry.json")

    p_gate = sub.add_parser("approve-gate", help="Approve a manual-gate baseline commit SHA (40 hex)")
    p_gate.add_argument("--repo", required=True)
    p_gate.add_argument("--sha", required=True)
    p_gate.add_argument("--registry", default="/Volumes/JCV-Projects/runtime/_cd/registry.json")

    p_adopt = sub.add_parser("adopt", help="Safely register an already-deployed component into state.json")
    p_adopt.add_argument("--repo", required=True)
    p_adopt.add_argument("--component", required=True)
    p_adopt.add_argument("--sha", required=True)
    p_adopt.add_argument("--runtime-root")
    p_adopt.add_argument("--replace-from", help="Replace existing current_sha only when it matches this 40-hex SHA")
    p_adopt.add_argument("--only-component", action="store_true", help="Also set repos[R].last_completed_sha = sha")
    p_adopt.add_argument("--apply", action="store_true", help="Actually backup and write state.json")
    p_adopt.add_argument("--registry", default="/Volumes/JCV-Projects/runtime/_cd/registry.json")

    p_status = sub.add_parser("status", help="Print current CD state.json summary")
    p_status.add_argument("--registry", default="/Volumes/JCV-Projects/runtime/_cd/registry.json")

    p_val = sub.add_parser("validate", help="Validate a deploy/cd.json contract")
    p_val.add_argument("contract")
    p_val.add_argument("--registry")
    p_val.add_argument("--check-fs", action="store_true")

    p_link = sub.add_parser("atomic-link", help="Atomically point a symlink to a target directory")
    p_link.add_argument("--target", required=True)
    p_link.add_argument("--link", required=True)

    args = parser.parse_args(args_list)

    if args.command == "validate":
        val_argv = [args.contract, "--json"]
        if args.registry:
            val_argv.extend(["--registry", args.registry])
        if args.check_fs:
            val_argv.append("--check-fs")
        return vc.main(val_argv)

    if args.command == "atomic-link":
        atomic_symlink(Path(args.target), Path(args.link))
        print(json.dumps({"ok": True, "link": args.link, "target": args.target}, ensure_ascii=False))
        return 0

    try:
        registry = load_json_object(Path(args.registry))
    except (CdError, OSError, UnicodeDecodeError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    if args.command == "status":
        try:
            cd_root = Path(registry["cd_root"])
            st = load_state(cd_root / "state.json")
            print(json.dumps(st, ensure_ascii=False, indent=2))
            return 0
        except (CdError, KeyError, OSError, UnicodeDecodeError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 1

    if args.command == "unpause":
        try:
            res = unpause_component(registry, args.component)
            print(json.dumps(res, ensure_ascii=False))
            return 0
        except CdError as exc:
            print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
            return 1

    if args.command == "unblock":
        try:
            res = unblock_sha(
                registry,
                args.sha,
                repo=args.repo,
                component_id=args.component,
                reason=args.reason,
            )
            print(json.dumps(res, ensure_ascii=False))
            return 0
        except CdError as exc:
            print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
            return 1

    if args.command == "approve-contract":
        try:
            res = approve_contract(registry, args.repo, args.sha256)
            print(json.dumps(res, ensure_ascii=False))
            return 0
        except CdError as exc:
            print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
            return 1

    if args.command == "approve-gate":
        try:
            res = approve_gate(registry, args.repo, args.sha)
            print(json.dumps(res, ensure_ascii=False))
            return 0
        except CdError as exc:
            print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
            return 1

    if args.command == "adopt":
        try:
            res = adopt_component(
                registry,
                repo=args.repo,
                component_id=args.component,
                sha=args.sha,
                apply=args.apply,
                only_component=args.only_component,
                replace_from=args.replace_from,
                runtime_root=args.runtime_root,
            )
            print(json.dumps(res, ensure_ascii=False))
            return 0
        except CdError as exc:
            print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
            return 1

    try:
        now_dt = parse_iso_dt(args.now) if args.now else None
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    result = run_once(registry, now_utc=now_dt, dry_run=args.dry_run, budget_sec=args.budget_sec)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok", False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
