#!/usr/bin/env python3
"""mac-mini production health watcher with Telegram and desktop alerts.

Designed to replace mac-disk-watch.py on the existing 900s com.jiucai.mac-disk-watch
LaunchAgent without adding new schedules or third-party dependencies.
Production uses pinned Python 3.14 (`/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I`).
Standard library only, still compatible with Python 3.9.
"""

import argparse
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import errno
import fcntl
from fnmatch import fnmatch
import hashlib
import http.client
import json
import math
import mmap
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse

def _default_config_path(script_path=None):
    script_dir = Path(script_path or __file__).resolve().parent
    sibling = script_dir / "config.json"
    if sibling.exists():
        return sibling
    if script_dir.parent.name == "releases":
        external = script_dir.parent.parent / "config.json"
        if external.exists():
            return external
    return sibling


MIB = 1024 ** 2
GIB = 1024 ** 3
WORKER_SCRIPT = os.path.realpath(__file__)
DEFAULT_CONFIG_PATH = _default_config_path(WORKER_SCRIPT)
MAX_ATTEMPT_FILES = 8192
IMAP_ATTEMPT_CACHE = "imap-attempts-v1.json"
MAX_LAUNCH_FILES = 8192
MAX_TELEGRAM_TEXT = 3900
MAX_TELEGRAM_PARTS = 5
MAX_TELEGRAM_RESPONSE = 64 * 1024
HYGIENE_REPO_MARKERS = frozenset({".git", "node_modules", ".venv", "package.json"})
HYGIENE_STATE_SCHEMA = "jcv.prod-watch-hygiene/v1"
MAX_HYGIENE_ERRORS = 20
SCAN_GRACE_SECONDS = 2
CACHE_SCAN_SECONDS = 60
IMAP_SCAN_SECONDS = 120
SCAN_DENY = (
    "~/Library/CloudStorage", "~/Library/Mobile Documents", "~/Desktop", "~/Documents", "~/Downloads",
    "~/Library/Containers", "~/Library/Group Containers", "~/Library/Mail", "~/Library/Messages",
)
AUTO_CLEAN_ALLOW = (
    "~/.npm", "~/.bun", "~/.cache", "~/Library/Caches", "/private/tmp/claude-501",
    "/Volumes/JCV-Projects/app/.worktrees", "/Volumes/JCV-Projects/cache/codebase-memory-mcp",
    "/Volumes/JCV-Projects/cache/tmp",
)
AUTO_CLEAN_DENY = (
    "~/Library/Application Support", "~/Pictures", "~/Documents", "~/Desktop", "~/Downloads",
    "~/Movies", "~/Music", "~/.claude", "~/.codex", "~/.ssh", "~/.config", "/Volumes/JCV-Projects/runtime",
)
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
AUTO_CLEAN_GUARD = ContextVar("auto_clean_guard", default=None)
auto_clean_hook_installed = False
DEFAULT_HYGIENE_THROTTLE_SECONDS = 86400.0
WORKER_STUCK_STATE_SCHEMA = "jcv.prod-watch-worker-stuck/v1"
TAIPEI_TZ = timezone(timedelta(hours=8))
HC_ALLOWED_VERBS = frozenset({"ls", "get", "send", "server status"})
ALLOWED_COORDINATOR_AGENTS = frozenset({"claude-code", "codex", "antigravity"})
ALLOWED_COORDINATOR_STATUS_STATES = frozenset({"idle", "working", "done"})
ALLOWED_COORDINATOR_FG_NAMES = frozenset({"claude", "codex", "agy"})
SEMVER_FG_NAME_RE = re.compile(r"^\d+\.\d+\.\d+$")
SHELL_PROCESS_NAMES = frozenset(
    {"zsh", "bash", "sh", "fish", "nu", "tcsh", "csh", "ksh", "dash", "pwsh", "powershell"}
)
HC_LS_GET_TIMEOUT_SECONDS = 10.0
HC_SEND_TIMEOUT_SECONDS = 90.0
WORKER_STUCK_DETECT_BUDGET_SECONDS = 30.0
WORKER_STUCK_TOTAL_BUDGET_SECONDS = 180.0
WORKER_STUCK_CONSECUTIVE_FAIL_THRESHOLD = 4
WORKER_STUCK_MAX_PARENT_HOPS = 5
WORKER_STUCK_MAX_EVENTS = 500
WORKER_STUCK_MAX_ERRORS = 20
HC_ADDR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
HC_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
HC_TASK_LABEL_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}(?:#[A-Za-z0-9._-]{1,32})?$")
HC_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
HC_TICKET_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
HC_KIND_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
TELEGRAM_KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_ALERT_ENABLED")
TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
ATTEMPT_RE = re.compile(r"^([a-f0-9-]{36})-(start|finish|busy)\.json$")
REASON_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
TOP_LEVEL_KV_RE = re.compile(r"^\t([a-z ]+) = (.+)$")
INT_PREFIX_RE = re.compile(r"^(-?\d+)(?:\b|:|$)")
ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*?)\s*$")

TRACKED_BYTES = (
    "codex_sessions_bytes",
    "claude_vm_bytes",
    "claude_diff_bytes",
    "claude_projects_bytes",
    "claude_app_cache_bytes",
    "chrome_cache_bytes",
    "vscode_agent_cache_bytes",
    "huggingface_cache_bytes",
    "codex_runtime_cache_bytes",
    "notion_update_cache_bytes",
    "codex_thread_index_bytes",
    "vscode_extensions_bytes",
    "claude_cli_versions_bytes",
    "private_tmp_bytes",
)


def expand_path(raw):
    return Path(os.path.expanduser(str(raw)))


def utc_now():
    return datetime.now(timezone.utc)


def parse_iso_utc(raw):
    if not isinstance(raw, str) or not raw:
        return None
    text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def format_iso_utc(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def load_config(path):
    raw = Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("config root must be an object")
    return data


def read_regular_json(path, max_bytes=2 * 1024 * 1024):
    """Read a regular non-symlink JSON file without following symlinks."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        if info.st_size > max_bytes:
            raise ValueError("file too large")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("file exceeded limit")
        return json.loads(raw.decode("utf-8"))
    finally:
        os.close(fd)


class _ScanFailed(Exception):
    """A scan worker failed before returning its final report."""

    def __init__(self, message, timed_out=False, partial=None):
        super().__init__(message)
        self.timed_out = timed_out
        self.partial = partial or {}


# A single fixed-size slot, not a log of all visited paths. Only the isolated
# worker writes here. The parent consults it only if the final result is lost.
_SCAN_SLOT_BYTES = 32768
_scan_slot = None


def _checkpoint(value):
    if _scan_slot is not None:
        data = json.dumps(value).encode("ascii")
        _scan_slot[:1] = b"\0"
        if len(data) < _SCAN_SLOT_BYTES:
            _scan_slot[:len(data) + 1] = data + b"\0"


def _partial_scan(slot):
    if slot is not None:
        try:
            return json.loads(slot[:].split(b"\0", 1)[0])
        except ValueError:
            pass  # Killed before the first checkpoint or during its update.
    return {}


def _run_scan(fn, seconds, **args):
    """Only the parent owns the watch state. Never wait indefinitely, even after SIGKILL."""
    # Injected clocks and filesystem doubles are process-local. Never silently
    # substitute real disk operations (especially for auto-clean) for those.
    for key, default in (("monotonic_fn", time.monotonic), ("statvfs_fn", os.statvfs),
                         ("ismount_fn", os.path.ismount)):
        if args.pop(key, default) is not default:
            raise ValueError(f"cannot send {key} to a scan subprocess")
    args["now"] = args["now"].isoformat()
    if args.get("state_dir") is not None:
        args["state_dir"] = str(args["state_dir"])
    if "deadline" in args:
        # A monotonic clock need not have the same epoch across Python 3.9
        # processes on macOS. Transfer the remaining duration instead.
        args["deadline"] = max(0, seconds)
    payload = json.dumps(args).encode("ascii")
    try:
        if fn in (sample_caches, _growth_watch, _scan_repo_roots, _temp_pass, _auto_clean, _band_scan):
            with tempfile.TemporaryFile() as shared:
                shared.write(bytes(_SCAN_SLOT_BYTES))
                shared.flush()
                with mmap.mmap(shared.fileno(), _SCAN_SLOT_BYTES) as slot:
                    return _communicate_scan(fn, seconds, payload, shared.fileno(), slot)
        return _communicate_scan(fn, seconds, payload)
    except OSError as exc:
        raise _ScanFailed(f"{fn.__name__}: {type(exc).__name__}") from exc


def _communicate_scan(fn, seconds, payload, fd=None, slot=None):
    proc = subprocess.Popen(
        [sys.executable, "-I", WORKER_SCRIPT, "--scan-worker", fn.__name__, str(fd)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, pass_fds=() if fd is None else (fd,),
    )
    try:
        output, _ = proc.communicate(payload, timeout=max(0, seconds) + SCAN_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        proc.kill()
        # Popen.__exit__ and subprocess.run would wait indefinitely for
        # the syscall to return if the kernel cannot deliver SIGKILL yet.
        try:
            proc.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            pass
        raise _ScanFailed(f"{fn.__name__}: hard timeout", True, _partial_scan(slot)) from None
    finally:
        proc.stdin.close()
        proc.stdout.close()
    if proc.returncode:
        raise _ScanFailed(f"{fn.__name__}: exit {proc.returncode}", partial=_partial_scan(slot))
    response = json.loads(output)
    if "error" in response:
        if fn in (_scan_repo_roots, _temp_pass):
            raise ValueError(response["error"])
        raise _ScanFailed(response["error"], partial=_partial_scan(slot))
    return response["result"]


def _scan_worker(name, fd):
    global _scan_slot
    if fd != "None":
        _scan_slot = mmap.mmap(int(fd), _SCAN_SLOT_BYTES)
    scans = (sample_caches, check_imap, _produce_scan, _band_scan, _feed_offload_scan, _auto_clean, _scan_repo_roots, _temp_pass, _growth_watch)
    fn = next(scan for scan in scans if scan.__name__ == name)
    args = json.load(sys.stdin)
    args["now"] = datetime.fromisoformat(args["now"])
    if args.get("state_dir") is not None:
        args["state_dir"] = Path(args["state_dir"])
    if "deadline" in args:
        args["deadline"] += time.monotonic()
    try:
        result = fn(**args)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError) as exc:
        # Configuration errors must reach the existing immediate alert path.
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
    else:
        print(json.dumps({"result": result}))


def allocated_bytes(path, deny=None):
    """Count allocated blocks, without following symlinks or reading contents."""
    if deny is not None and deny.skip(path):
        return 0
    try:
        info = path.lstat()
    except OSError:
        return 0
    if stat.S_ISLNK(info.st_mode):
        return 0
    if not stat.S_ISDIR(info.st_mode):
        return info.st_blocks * 512
    total = info.st_blocks * 512
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                total += allocated_bytes(Path(entry.path), deny)
    except OSError:
        pass
    return total


def usable_bytes(value):
    return isinstance(value, int) and not isinstance(value, bool)


def usable_sample(row):
    if not isinstance(row, dict):
        return False
    at_utc, free = row.get("at_utc"), row.get("free_bytes")
    if not isinstance(at_utc, str) or not usable_bytes(free):
        return False
    return parse_iso_utc(at_utc) is not None


def read_history(log_path):
    rows, skipped = [], []
    if not log_path.exists():
        return rows, skipped
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return rows, [f"{log_path}: unreadable"]
    for number, line in enumerate(lines, 1):
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if usable_sample(row):
            rows.append(row)
        else:
            skipped.append(f"{log_path}:{number}")
    return rows, skipped


def read_previous_sample(state_path):
    if not state_path.exists():
        return None, None
    try:
        row = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None, f"{state_path}: unreadable"
    if not usable_sample(row):
        return None, f"{state_path}: unusable"
    return row, None


def append_sample(log_path, row):
    with log_path.open("ab+") as output:
        end = output.seek(0, os.SEEK_END)
        if end:
            output.seek(end - 1)
            if output.read(1) != b"\n":
                output.write(b"\n")
        output.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))


def trend(current, history):
    now = parse_iso_utc(current["at_utc"])
    if now is None:
        return {"status": "no_24h_baseline", "current": current}
    candidates = []
    for row in history:
        row_dt = parse_iso_utc(row["at_utc"])
        if row_dt is not None and 0 <= (now - row_dt).total_seconds() <= 86400:
            candidates.append(row)
    if not candidates:
        return {"status": "no_24h_baseline", "current": current}
    baseline = min(
        candidates,
        key=lambda row: (
            -sum(usable_bytes(row.get(key)) for key in TRACKED_BYTES),
            row["at_utc"],
        ),
    )
    return {
        "status": "observed",
        "baseline_at_utc": baseline["at_utc"],
        "current_at_utc": current["at_utc"],
        "available_delta_bytes": current["free_bytes"] - baseline["free_bytes"],
        "baseline_missing_fields": [
            key
            for key in TRACKED_BYTES
            if usable_bytes(current.get(key)) and not usable_bytes(baseline.get(key))
        ],
        "tracked_allocated_delta_bytes": {
            key: current[key] - baseline[key]
            for key in TRACKED_BYTES
            if usable_bytes(current.get(key)) and usable_bytes(baseline.get(key))
        },
        "note": "分類目錄增減不等於可用空間變化的完整歸因；快取汰換和 APFS 另計。",
    }


def compute_statvfs_metrics(st):
    frsize = st.f_frsize or st.f_bsize
    total_bytes = st.f_blocks * frsize
    used_bytes = max(0, (st.f_blocks - st.f_bfree) * frsize)
    avail_bytes = st.f_bavail * frsize
    denom = used_bytes + avail_bytes
    used_pct = round((used_bytes / denom) * 100.0, 2) if denom > 0 else 100.0
    return {
        "total_bytes": total_bytes,
        "used_bytes": used_bytes,
        "avail_bytes": avail_bytes,
        "used_pct": used_pct,
    }


def sample_caches(now=None, primary_metrics=None, include_system_caches=True, hygiene=None):
    now = now or utc_now()
    home = Path.home()
    row = {
        "at_utc": format_iso_utc(now),
        "free_bytes": primary_metrics["avail_bytes"] if primary_metrics else 0,
        "used_bytes": primary_metrics["used_bytes"] if primary_metrics else 0,
        "total_bytes": primary_metrics["total_bytes"] if primary_metrics else 0,
        "used_pct": primary_metrics["used_pct"] if primary_metrics else 0.0,
    }
    if not include_system_caches:
        return row
    try:
        deny = _ScanDeny(hygiene, row)
    except (ValueError, AttributeError):
        # check_hygiene reports invalid policy. Keep volume metrics without walking caches.
        row["cache_error"] = "invalid scan policy"
        return row
    sources = {
        "codex_sessions_bytes": (home / ".codex/sessions",),
        "claude_vm_bytes": (home / "Library/Application Support/Claude/vm_bundles",),
        "claude_diff_bytes": (Path("/private/tmp/claude-501/bash-edit-diff"),),
        "claude_projects_bytes": (home / ".claude/projects",),
        "claude_app_cache_bytes": (home / "Library/Application Support/Claude/Cache",),
        "chrome_cache_bytes": (home / "Library/Caches/Google/Chrome",),
        "vscode_agent_cache_bytes": (home / "Library/Application Support/Code/agent-host/sdk-cache",),
        "huggingface_cache_bytes": (home / ".cache/huggingface",),
        "codex_runtime_cache_bytes": (home / ".cache/codex-runtimes",),
        "notion_update_cache_bytes": (home / "Library/Caches/notion.id.ShipIt", home / "Library/Caches/notion-updater"),
        "codex_thread_index_bytes": (home / ".codex/thread_history_1.sqlite",),
        "vscode_extensions_bytes": (home / ".vscode-server/extensions",),
        "claude_cli_versions_bytes": (home / ".local/share/claude/versions",),
        "private_tmp_bytes": (Path("/private/tmp"),),
    }
    for name, paths in sources.items():
        row[name] = sum(allocated_bytes(path, deny) for path in paths)
        _checkpoint(row)
    return row


def _cache_sample(now, primary_metrics, config):
    if not config.get("disk", {}).get("track_caches", True):
        return sample_caches(now, primary_metrics, include_system_caches=False)
    try:
        return _run_scan(sample_caches, CACHE_SCAN_SECONDS, now=now, primary_metrics=primary_metrics,
                         hygiene=config.get("hygiene"))
    except _ScanFailed as exc:
        row = sample_caches(now, primary_metrics, include_system_caches=False)
        row.update(exc.partial)
        row["cache_error"] = str(exc)
        return row


def _normalize_path(raw):
    return os.path.normpath(os.path.abspath(os.path.expanduser(str(raw))))


def _path_matches_prefix(path_str, prefix_str):
    if prefix_str == os.sep:
        return path_str.startswith(os.sep)
    return path_str == prefix_str or path_str.startswith(prefix_str + os.sep)


def _is_allowed_path(path_str, allow_prefixes):
    return any(_path_matches_prefix(path_str, prefix) for prefix in allow_prefixes)


def _scan_key(path):
    key = str(path).casefold().removeprefix("/system/volumes/data/").lstrip("/")
    if sys.platform == "darwin" and key.partition("/")[0] in ("tmp", "var", "etc"):
        return "private/" + key
    return key


class _ScanDeny:
    """Match without resolving/statting a blocked path, including macOS Data aliases."""

    def __init__(self, hygiene, report):
        extra = _require_hygiene_list(hygiene or {}, "scan_deny")
        paths = [expand_path(p) for p in SCAN_DENY] + [_absolute_path(p) for p in extra]
        self.paths = {_scan_key(p): str(p) for p in paths}
        self.report = report
        self.deferred = ()

    def unavailable(self, path):
        return bool(self.deferred) and _growth_ignored(path, self.deferred)

    def skip(self, path, protect_tree=False):
        key = _scan_key(path)
        blocked = False
        for base, name in self.paths.items():
            if (not base or _path_matches_prefix(key, base)
                    or (protect_tree and (not key or _path_matches_prefix(base, key)))):
                skipped = self.report.setdefault("skipped_paths", [])
                if name not in skipped:
                    skipped.append(name)
                blocked = True
        return blocked


def _format_size_bytes(num_bytes):
    if num_bytes >= GIB:
        return f"{num_bytes / GIB:.2f} GiB"
    return f"{num_bytes / MIB:.1f} MiB"


def _slugify_temp_root(cfg_entry):
    raw_name = cfg_entry.get("name")
    if isinstance(raw_name, str) and raw_name.strip():
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_name.strip()).strip("-")
        if slug:
            return slug[:48]
    norm_path = _normalize_path(cfg_entry.get("path", ""))
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", norm_path).strip("-")
    if not slug:
        return "root-" + hashlib.sha256(norm_path.encode("utf-8")).hexdigest()[:8]
    if len(slug) <= 48:
        return slug
    parts = [p for p in Path(norm_path).parts if p not in ("", os.sep)]
    tail = "-".join(parts[-2:]) if parts else "root"
    tail_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", tail).strip("-") or "root"
    digest = hashlib.sha256(norm_path.encode("utf-8")).hexdigest()[:6]
    return f"{tail_slug[:40]}-{digest}"


def _is_known_expired(until_raw, now):
    if not isinstance(until_raw, str) or not until_raw.strip():
        return True
    text = until_raw.strip()
    now_utc = now.astimezone(timezone.utc)
    if len(text) == 10 and text[4:5] == "-" and text[7:8] == "-":
        try:
            until_date = date.fromisoformat(text)
        except ValueError:
            return True
        return now_utc.date() > until_date
    dt = parse_iso_utc(text)
    if dt is None:
        return True
    return now_utc > dt


def _record_hygiene_error(errors, path_str, exc):
    if len(errors) < MAX_HYGIENE_ERRORS:
        errors.append(f"{path_str}: {type(exc).__name__}")


def _hygiene_config_hash(hygiene_cfg):
    payload = json.dumps(hygiene_cfg, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _require_hygiene_list(hygiene_cfg, key):
    if key not in hygiene_cfg:
        return []
    val = hygiene_cfg[key]
    if not isinstance(val, list):
        raise ValueError(f"hygiene.{key} must be a list")
    return val


def _issues_from_active(prev_active_issues, exclude_keys=("hygiene:scan_stale", "hygiene:config_error", "hygiene:auto_clean")):
    out = []
    if not isinstance(prev_active_issues, dict):
        return out
    for key in sorted(prev_active_issues.keys()):
        if not isinstance(key, str) or not key.startswith("hygiene:") or key in exclude_keys or key.startswith("hygiene:auto_clean:"):
            continue
        info = prev_active_issues.get(key)
        if isinstance(info, dict):
            summary = info.get("last_summary")
            out.append(
                make_issue(
                    key,
                    "hygiene",
                    summary if isinstance(summary, str) and summary else key,
                    "carried from active_issues",
                )
            )
    return out


def _scan_repo_roots(hygiene_cfg, now, deadline, monotonic_fn=time.monotonic):
    report = {}
    deny = _ScanDeny(hygiene_cfg, report)
    repo_roots = _require_hygiene_list(hygiene_cfg, "repo_roots")
    allow_raw = _require_hygiene_list(hygiene_cfg, "repo_allow")
    known_raw = _require_hygiene_list(hygiene_cfg, "repo_known")

    allow_prefixes = tuple(sorted({_normalize_path(p) for p in allow_raw if isinstance(p, str) and p.strip()}))
    known_entries = []
    for item in known_raw:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        known_entries.append({
            "path": _normalize_path(item["path"]),
            "until": item.get("until", ""),
            "reason": str(item.get("reason", "")),
        })
    known_entries.sort(key=lambda entry: -len(entry["path"]))

    visited_rem_depth = {}
    seen_hits = {}
    errors = []
    error_count = 0
    timed_out = False
    roots_scanned = 0

    timeout_root = None
    for root_spec in repo_roots:
        timeout_root = root_spec.get("path") if isinstance(root_spec, dict) else None
        if monotonic_fn() >= deadline:
            timed_out = True
            break
        if not isinstance(root_spec, dict) or not root_spec.get("path"):
            continue
        root_norm = _normalize_path(root_spec["path"])
        max_depth = max(0, int(root_spec.get("max_depth", root_spec.get("depth", 2))))
        if deny.skip(root_norm) or _is_allowed_path(root_norm, allow_prefixes):
            continue
        try:
            _checkpoint({"path": root_norm})
            st_root = os.lstat(root_norm)
        except FileNotFoundError:
            continue
        except OSError as exc:
            error_count += 1
            _record_hygiene_error(errors, root_norm, exc)
            continue
        if stat.S_ISLNK(st_root.st_mode) or not stat.S_ISDIR(st_root.st_mode):
            continue
        root_dev = st_root.st_dev
        roots_scanned += 1

        stack = [(root_norm, 0)]
        while stack:
            if monotonic_fn() >= deadline:
                timed_out = True
                break
            cur_dir, depth = stack.pop()
            rem = max_depth - depth
            if visited_rem_depth.get(cur_dir, -1) >= rem:
                continue
            if _is_allowed_path(cur_dir, allow_prefixes):
                continue
            visited_rem_depth[cur_dir] = rem

            found_markers = set()
            subdirs = []
            try:
                _checkpoint({"path": cur_dir})
                with os.scandir(cur_dir) as it:
                    for entry in it:
                        if monotonic_fn() >= deadline:
                            timed_out = True
                            break
                        if deny.skip(entry.path):
                            continue
                        is_marker = entry.name in HYGIENE_REPO_MARKERS
                        if not is_marker and depth >= max_depth:
                            continue
                        try:
                            _checkpoint({"path": entry.path})
                            est = entry.stat(follow_symlinks=False)
                        except OSError as exc:
                            error_count += 1
                            _record_hygiene_error(errors, entry.path, exc)
                            continue
                        finally:
                            _checkpoint({"path": cur_dir})
                        if stat.S_ISLNK(est.st_mode):
                            continue
                        if is_marker:
                            found_markers.add(entry.name)
                        if depth < max_depth and stat.S_ISDIR(est.st_mode) and est.st_dev == root_dev and not is_marker:
                            child_norm = os.path.normpath(entry.path)
                            if not _is_allowed_path(child_norm, allow_prefixes):
                                subdirs.append(child_norm)
            except OSError as exc:
                error_count += 1
                _record_hygiene_error(errors, cur_dir, exc)
                continue

            if timed_out:
                break
            if found_markers:
                seen_hits[cur_dir] = sorted(found_markers)
                continue
            if depth < max_depth and subdirs:
                for sd in sorted(subdirs, reverse=True):
                    stack.append((sd, depth + 1))

        if timed_out:
            break

    known_report = []
    unexpected_hits = []
    for hit_path in sorted(seen_hits.keys()):
        markers = seen_hits[hit_path]
        matched_known = None
        for k_entry in known_entries:
            if _path_matches_prefix(hit_path, k_entry["path"]):
                matched_known = k_entry
                break
        if matched_known is not None:
            expired = _is_known_expired(matched_known["until"], now)
            known_report.append({
                "path": hit_path,
                "markers": markers,
                "until": matched_known["until"],
                "reason": matched_known["reason"],
                "expired": expired,
            })
            if expired:
                unexpected_hits.append({
                    "path": hit_path,
                    "markers": markers,
                    "known_expired": True,
                    "until": matched_known["until"],
                })
        else:
            unexpected_hits.append({
                "path": hit_path,
                "markers": markers,
                "known_expired": False,
            })

    issues = []
    if unexpected_hits:
        shown = []
        for item in unexpected_hits[:5]:
            tag = f" [已過期 {item['until']}]" if item["known_expired"] else ""
            shown.append(f"{item['path']}{tag}")
        tail = f" (+{len(unexpected_hits) - 5})" if len(unexpected_hits) > 5 else ""
        detail_lines = []
        for item in unexpected_hits:
            markers_s = ",".join(item["markers"])
            exp_note = f", known_expired_until={item['until']}" if item["known_expired"] else ""
            detail_lines.append(f"{item['path']} ({markers_s}{exp_note})")
        issues.append(
            make_issue(
                "hygiene:internal_repos",
                "hygiene",
                f"內碟發現 {len(unexpected_hits)} 個未列管 repo/runtime 目錄: {', '.join(shown)}{tail}",
                "; ".join(detail_lines),
            )
        )

    return {
        **report,
        "roots_scanned": roots_scanned,
        "unexpected": unexpected_hits,
        "known": known_report,
        "error_count": error_count,
        "errors": errors,
        "timed_out": timed_out,
        "timeout_root": timeout_root if timed_out else None,
    }, issues


def _temp_entries(path, frame, check_time):
    # scandir order may change between runs. Store only the last finished
    # name at each depth, never a path to open from the state file.
    after = frame.get("after", "")
    pending = []
    _checkpoint({"path": str(path)})
    with os.scandir(path) as entries:
        for entry in entries:
            check_time()
            if entry.name > after:
                pending.append(entry)
    pending.sort(key=lambda e: e.name)
    for entry in pending:
        check_time()
        yield entry
        frame["after"] = entry.name


class _TempItemChanged(Exception):
    """A saved frame no longer identifies the same subtree."""


def _measure_temp_item(entry, info, cutoff, progress, check_time, deny):
    """Resume a depth-first walk, including within a single large directory."""
    identity = [entry.name, info.st_dev, info.st_ino, info.st_mtime_ns]
    item = progress.get("item", {})
    if item.get("identity") != identity:
        item = progress["item"] = {
            "identity": identity, "bytes": info.st_blocks * 512, "mtime": info.st_mtime,
            "links": [], "frames": [{}], "error_count": 0, "errors": [],
        }
    frames = item["frames"]
    links = set(item["links"])
    stack = [(entry.path, _temp_entries(entry.path, frames[0], check_time))]

    def record(path, exc):
        item["error_count"] += 1
        _record_hygiene_error(item["errors"], path, exc)

    while stack:
        path, children = stack[-1]
        try:
            child = next(children, None)
        except TimeoutError:
            raise
        except OSError as exc:
            record(path, exc)
            child = None
        if child is None:
            if len(frames) > len(stack):
                raise _TempItemChanged
            stack.pop()
            del frames[len(stack):]
            continue
        if deny.skip(child.path):
            return None  # Cannot certify the whole item is idle.
        try:
            _checkpoint({"path": child.path})
            st = child.stat(follow_symlinks=False)
        except OSError as exc:
            record(child.path, exc)
            continue
        if not stat.S_ISLNK(st.st_mode) and st.st_dev == info.st_dev and st.st_mtime >= cutoff:
            return None
        depth = len(stack)
        if depth < len(frames) and (
            not stat.S_ISDIR(st.st_mode) or st.st_dev != info.st_dev
            or frames[depth]["identity"] != [child.name, st.st_ino, st.st_mtime_ns]
        ):
            raise _TempItemChanged
        if stat.S_ISLNK(st.st_mode) or st.st_dev != info.st_dev:
            continue
        item["mtime"] = max(item["mtime"], st.st_mtime)
        if stat.S_ISDIR(st.st_mode):
            if depth == len(frames):
                frames.append({"identity": [child.name, st.st_ino, st.st_mtime_ns]})
                item["bytes"] += st.st_blocks * 512
            stack.append((child.path, _temp_entries(child.path, frames[depth], check_time)))
        else:
            if st.st_nlink > 1:
                if st.st_ino in links:
                    continue
                links.add(st.st_ino)
                item["links"].append(st.st_ino)
            item["bytes"] += st.st_blocks * 512
    return item


def _scan_temp_roots(hygiene_cfg, now, deadline, monotonic_fn=time.monotonic, progress=None):
    if progress is None:
        progress = {}

    def check_time():
        _check_deadline(monotonic_fn, deadline)

    report = {}
    deny = _ScanDeny(hygiene_cfg, report)
    temp_roots = _require_hygiene_list(hygiene_cfg, "temp_roots")
    now_ts = now.timestamp()
    roots_report = []
    issues = []
    errors = progress.get("errors", [])
    error_count = progress.get("error_count", 0)
    timed_out = False

    for index, spec in enumerate(temp_roots):
        if not isinstance(spec, dict) or not spec.get("path"):
            continue
        root_norm = _normalize_path(spec["path"])
        if deny.skip(root_norm):
            continue
        if monotonic_fn() >= deadline:
            timed_out = True
            break
        min_idle_hours = float(spec.get("min_idle_hours", 48))
        min_mib = float(spec.get("min_mib", 200))
        excludes = tuple(str(x) for x in spec.get("exclude", []) if isinstance(x, str) and x)
        slug = _slugify_temp_root(spec)
        min_idle_seconds = min_idle_hours * 3600.0
        cutoff_mtime = now_ts - min_idle_seconds
        min_bytes = int(round(min_mib * MIB))

        try:
            _checkpoint({"path": root_norm})
            st_root = os.lstat(root_norm)
        except FileNotFoundError:
            roots_report.append({
                "name": slug,
                "path": root_norm,
                "exists": False,
                "matched_count": 0,
                "total_bytes": 0,
                "top5": [],
            })
            continue
        except OSError as exc:
            error_count += 1
            _record_hygiene_error(errors, root_norm, exc)
            roots_report.append({
                "name": slug,
                "path": root_norm,
                "exists": True,
                "error": type(exc).__name__,
                "matched_count": 0,
                "total_bytes": 0,
                "top5": [],
            })
            continue

        if stat.S_ISLNK(st_root.st_mode) or not stat.S_ISDIR(st_root.st_mode):
            roots_report.append({
                "name": slug,
                "path": root_norm,
                "exists": False,
                "matched_count": 0,
                "total_bytes": 0,
                "top5": [],
            })
            continue

        root_dev = st_root.st_dev
        identity = [root_norm, root_dev, st_root.st_ino]
        cursor = progress.get(str(index), {})
        if cursor.get("identity") != identity:
            cursor = progress[str(index)] = {"identity": identity, "matched": []}
        matched_items = cursor["matched"]
        try:
            for entry in _temp_entries(root_norm, cursor, check_time):
                if deny.skip(entry.path) or entry.name.startswith(excludes):
                    continue
                try:
                    _checkpoint({"path": entry.path})
                    st = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(st.st_mode) or st.st_dev != root_dev or st.st_mtime >= cutoff_mtime:
                        continue
                    total_bytes, max_mtime = st.st_blocks * 512, st.st_mtime
                    if stat.S_ISDIR(st.st_mode):
                        try:
                            item = _measure_temp_item(entry, st, cutoff_mtime, cursor, check_time, deny)
                        except _TempItemChanged:
                            # The saved subtotal belongs to an older tree.
                            cursor.pop("item", None)
                            item = _measure_temp_item(entry, st, cutoff_mtime, cursor, check_time, deny)
                        cursor.pop("item", None)
                        if item is None:
                            continue
                        error_count += item["error_count"]
                        errors.extend(item["errors"][:MAX_HYGIENE_ERRORS - len(errors)])
                        total_bytes, max_mtime = item["bytes"], item["mtime"]
                except TimeoutError:
                    raise
                except OSError as exc:
                    error_count += 1
                    _record_hygiene_error(errors, entry.path, exc)
                    continue
                if (now_ts - max_mtime) > min_idle_seconds and total_bytes >= min_bytes:
                    matched_items.append({
                        "name": entry.name,
                        "allocated_bytes": total_bytes,
                        "mib": round(total_bytes / MIB, 1),
                        "idle_hours": round((now_ts - max_mtime) / 3600.0, 1),
                    })
        except TimeoutError:
            timed_out = True
        except OSError as exc:
            error_count += 1
            _record_hygiene_error(errors, root_norm, exc)
            progress.pop(str(index), None)
            roots_report.append({
                "name": slug,
                "path": root_norm,
                "exists": True,
                "error": type(exc).__name__,
                "matched_count": 0,
                "total_bytes": 0,
                "top5": [],
            })
            continue

        if timed_out:
            roots_report.append({
                "name": slug,
                "path": root_norm,
                "exists": True,
                "timed_out": True,
                "matched_count": len(matched_items),
                "total_bytes": sum(item["allocated_bytes"] for item in matched_items),
                "top5": [],
            })
            break

        matched_items.sort(key=lambda item: (-item["allocated_bytes"], item["name"]))
        root_total_bytes = sum(item["allocated_bytes"] for item in matched_items)
        top5 = matched_items[:5]
        roots_report.append({
            "name": slug,
            "path": root_norm,
            "exists": True,
            "matched_count": len(matched_items),
            "total_bytes": root_total_bytes,
            "top5": top5,
        })

        if matched_items:
            top_text = ", ".join(
                f"{item['name']} ({_format_size_bytes(item['allocated_bytes'])})"
                for item in top5
            )
            detail_items = ", ".join(
                f"{item['name']}={_format_size_bytes(item['allocated_bytes'])}@{item['idle_hours']}h"
                for item in top5
            )
            if slug == "worker-tmpdir":
                summary = f"施工暫存 {len(matched_items)} 項（共 {_format_size_bytes(root_total_bytes)}）"
            else:
                summary = (f"暫存目錄 {root_norm} 有 {len(matched_items)} 項閒置逾 {min_idle_hours:g}h"
                           f"（共 {_format_size_bytes(root_total_bytes)}）; 最大: {top_text}")
            issues.append(
                make_issue(
                    f"hygiene:stale_temp:{slug}",
                    "hygiene",
                    summary,
                    f"root={root_norm}, min_idle_hours={min_idle_hours:g}, min_mib={min_mib:g}, total={_format_size_bytes(root_total_bytes)}, top5=[{detail_items}]",
                )
            )

    # Keep errors alongside the cursor. Finish visiting the other items,
    # but never certify a pass that skipped an unreadable entry.
    if timed_out and error_count:
        progress.update(error_count=error_count, errors=errors)
    return {
        **report,
        "roots": roots_report,
        "error_count": error_count,
        "errors": errors,
        "timed_out": timed_out,
        "timeout_root": root_norm if timed_out else None,
    }, issues


def load_hygiene_state(path):
    if not path.exists():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None, f"{path}: unreadable"
    if not isinstance(data, dict) or data.get("schema") != HYGIENE_STATE_SCHEMA:
        return None, f"{path}: invalid"
    return data, None


def save_hygiene_state(path, state):
    _save_json_state(path, state, indent=2)


def _save_json_state(path, state, indent=None):
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(state, ensure_ascii=False, indent=indent) + "\n")
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _valid_issue_list(raw):
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("key"), str) and isinstance(item.get("summary"), str):
            out.append({
                "key": item["key"],
                "category": str(item.get("category", "hygiene")),
                "summary": item["summary"],
                "detail": str(item.get("detail", "")),
            })
    return out


def _valid_last_notified_map(raw):
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, val in raw.items():
        if isinstance(key, str) and key.startswith("hygiene:") and isinstance(val, str):
            if parse_iso_utc(val) is not None:
                out[key] = val
    return out


def _seed_hygiene_notified_from_active(prev_active_issues):
    if not isinstance(prev_active_issues, dict):
        return {}
    out = {}
    for key, info in prev_active_issues.items():
        if isinstance(key, str) and key.startswith("hygiene:") and isinstance(info, dict):
            raw_ts = info.get("last_notified_utc")
            if isinstance(raw_ts, str) and parse_iso_utc(raw_ts) is not None:
                out[key] = raw_ts
    return out


def _merge_last_notified_maps(base_map, extra_map):
    merged = dict(base_map or {})
    for key, raw_ts in (extra_map or {}).items():
        dt_new = parse_iso_utc(raw_ts)
        if dt_new is None:
            continue
        dt_old = parse_iso_utc(merged.get(key))
        if dt_old is None or dt_new > dt_old:
            merged[key] = raw_ts
    return merged


def _prune_last_notified_map(notified_map, now, keep_seconds):
    out = {}
    for key, raw_ts in (notified_map or {}).items():
        dt = parse_iso_utc(raw_ts)
        if dt is None:
            continue
        if (now - dt).total_seconds() <= keep_seconds:
            out[key] = raw_ts
    return out


def _parse_hygiene_throttle_seconds(hygiene_cfg, strict=True):
    if not isinstance(hygiene_cfg, dict):
        return DEFAULT_HYGIENE_THROTTLE_SECONDS
    raw = hygiene_cfg.get("throttle_seconds", DEFAULT_HYGIENE_THROTTLE_SECONDS)
    if isinstance(raw, bool):
        if strict:
            raise ValueError("hygiene.throttle_seconds must be a number")
        return DEFAULT_HYGIENE_THROTTLE_SECONDS
    try:
        val = float(raw)
    except (TypeError, ValueError):
        if strict:
            raise ValueError("hygiene.throttle_seconds must be a number") from None
        return DEFAULT_HYGIENE_THROTTLE_SECONDS
    if val < 0:
        if strict:
            raise ValueError("hygiene.throttle_seconds must be non-negative")
        return DEFAULT_HYGIENE_THROTTLE_SECONDS
    return val


def _absolute_path(raw):
    if not isinstance(raw, str) or not raw or "\0" in raw:
        raise ValueError("path must be a non-empty string")
    path = expand_path(raw)
    if path.anchor != "/" or ".." in path.parts:
        raise ValueError("path must be absolute and cannot contain '..'")
    return path


@contextmanager
def _open_directory(path, create=False):
    """Resolve every component without following symlinks."""
    fd = os.open("/", DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _nonnegative_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("expected a finite non-negative number")
    return value


def _auto_clean_rules(cfg, deny):
    rules, errors = [], []
    seen = set()
    raw_rules = cfg.get("rules", [])
    if not isinstance(raw_rules, list):
        return rules, ["rules: config_error (expected a list)"]
    for index, spec in enumerate(raw_rules):
        name = f"rules[{index}]"
        try:
            if not isinstance(spec, dict):
                raise ValueError("expected an object")
            rule_name = spec.get("name")
            if not isinstance(rule_name, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", rule_name):
                raise ValueError("invalid rule name")
            name = rule_name
            path = _absolute_path(spec.get("path"))
            if deny.skip(path):
                continue
            if (
                path in (Path("/"), Path.home())
                or _is_allowed_path(str(path), [str(expand_path(p)) for p in AUTO_CLEAN_DENY])
                or not _is_allowed_path(str(path), [str(expand_path(p)) for p in AUTO_CLEAN_ALLOW])
            ):
                raise ValueError("path outside the cleanup allowlist")
            kind = spec.get("kind")
            if kind not in ("cache_children", "stale_children", "worktree_tmp"):
                raise ValueError("unknown rule kind")
            patterns = spec.get("include", [])
            if kind == "stale_children" and (
                not isinstance(patterns, list) or not patterns
                or any(not isinstance(pattern, str) or not pattern for pattern in patterns)
            ):
                raise ValueError("stale_children requires include patterns")
            idle_hours = _nonnegative_number(spec.get("min_idle_hours"))
            mtime_depth = spec.get("mtime_depth")
            if "mtime_depth" in spec and (type(mtime_depth) is not int or mtime_depth < 0):
                raise ValueError("mtime_depth must be a non-negative integer")
            if name in seen:
                raise ValueError("duplicate rule name")
        except (ValueError, OverflowError) as exc:
            errors.append(f"{name}: config_error ({exc})")
            continue
        seen.add(name)
        rules.append({"name": name, "path": path, "kind": kind, "include": patterns,
                      "idle_hours": idle_hours, "mtime_depth": mtime_depth})
    return rules, errors


def _rule_matches(rule, parts):
    if not parts:
        return False
    if rule["kind"] == "worktree_tmp":
        return len(parts) >= 2 and parts[1] == ".tmp"
    if rule["kind"] == "stale_children":
        return any(fnmatch(parts[0], pattern) for pattern in rule["include"])
    return True


def _check_deadline(monotonic_fn, deadline):
    if monotonic_fn() >= deadline:
        raise TimeoutError("hygiene time limit")


def _clean_candidates(rule, root_fd, check_time, record, deny):
    with os.scandir(root_fd) as entries:
        for entry in entries:
            check_time()
            if deny.skip(rule["path"] / entry.name):
                continue
            if rule["kind"] != "worktree_tmp":
                if _rule_matches(rule, (entry.name,)):
                    yield rule["path"], root_fd, entry.name
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            path = rule["path"] / entry.name
            try:
                with _open_worktree(root_fd, entry.name) as parent_fd:
                    yield path, parent_fd, ".tmp"
            except FileNotFoundError:
                continue
            except OSError as exc:
                record(path, exc)


@contextmanager
def _open_worktree(root_fd, name):
    fd = os.open(name, DIR_FLAGS, dir_fd=root_fd)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_dev != os.fstat(root_fd).st_dev:
            raise PermissionError("worktree ownership or filesystem differs")
        yield fd
    finally:
        os.close(fd)


def _clean_item(parent_fd, name, cutoff, dev, check_time, mtime_depth=None):
    """Return a verified deletion manifest, or None for a recent item."""
    entries = {}
    inodes = set()
    total = 0

    def visit(fd, parent, leaf, depth):
        nonlocal total
        check_time()
        info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        if info.st_uid != os.getuid():
            raise PermissionError("entry is owned by another user")
        if info.st_dev != dev:
            raise PermissionError("entry is on another filesystem")
        if (mtime_depth is None or depth <= mtime_depth) and info.st_mtime >= cutoff:
            return False
        entries[(parent.st_dev, parent.st_ino, leaf)] = info
        inode = (info.st_dev, info.st_ino)
        if inode not in inodes:
            inodes.add(inode)
            total += info.st_blocks * 512
        if not stat.S_ISDIR(info.st_mode):
            return True
        if depth >= 200:
            raise OSError("directory nesting exceeds inspection limit")
        child_fd = os.open(leaf, DIR_FLAGS, dir_fd=fd)
        try:
            child_dir = os.fstat(child_fd)
            if not os.path.samestat(info, child_dir):
                raise OSError("directory changed during inspection")
            with os.scandir(child_fd) as children:
                return all(visit(child_fd, child_dir, child.name, depth + 1) for child in children)
        finally:
            os.close(child_fd)

    return (entries, total) if visit(parent_fd, os.fstat(parent_fd), name, 0) else None


def _guard_clean_removal(event, args):
    """Check each rmtree mutation against the inspected inodes and deadline."""
    if event == "prod_watch.auto_clean_probe":
        args[0].append(True)
        return
    guard = AUTO_CLEAN_GUARD.get()
    if guard is None or event not in ("os.remove", "os.rmdir"):
        return
    entries, check_time, progress = guard
    check_time()
    leaf, fd = args
    parent = os.fstat(fd) if fd >= 0 else os.stat(".")
    expected = entries.get((parent.st_dev, parent.st_ino, leaf))
    try:
        current = os.stat(leaf, dir_fd=fd if fd >= 0 else None, follow_symlinks=False)
    except OSError as exc:
        raise PermissionError("entry became unreadable after cleanup inspection") from exc
    if (
        expected is None or not os.path.samestat(expected, current)
        or current.st_uid != os.getuid() or current.st_mode != expected.st_mode
        or (not stat.S_ISDIR(current.st_mode) and current.st_mtime_ns != expected.st_mtime_ns)
    ):
        raise PermissionError("entry changed after cleanup inspection")
    progress.append(current.st_blocks * 512 if current.st_nlink <= 1 or stat.S_ISDIR(current.st_mode) else 0)


def _delete_clean_item(parent_fd, name, entries, check_time, progress):
    global auto_clean_hook_installed
    if not auto_clean_hook_installed:
        sys.addaudithook(_guard_clean_removal)
        active = []
        sys.audit("prod_watch.auto_clean_probe", active)
        if not active:
            raise PermissionError("could not install deletion guard")
        auto_clean_hook_installed = True
    parent = os.fstat(parent_fd)
    expected = entries[(parent.st_dev, parent.st_ino, name)]
    current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if not os.path.samestat(current, expected) or current.st_mtime_ns != expected.st_mtime_ns:
        raise OSError("candidate changed after inspection")

    def onerror(operation, path, exc_info):
        error = exc_info[1]
        if progress and operation in (os.unlink, os.rmdir) and error.filename is not None:
            progress.pop()
        raise error

    token = AUTO_CLEAN_GUARD.set((entries, check_time, progress))
    try:
        if stat.S_ISDIR(expected.st_mode):
            # Python 3.9 rmtree has no dir_fd parameter. Anchor it to the open parent.
            cwd = os.open(".", DIR_FLAGS)
            try:
                os.fchdir(parent_fd)
                shutil.rmtree(name, onerror=onerror)
            finally:
                os.fchdir(cwd)
                os.close(cwd)
        else:
            try:
                os.unlink(name, dir_fd=parent_fd)
            except OSError as exc:
                onerror(os.unlink, name, (type(exc), exc, exc.__traceback__))
    finally:
        AUTO_CLEAN_GUARD.reset(token)


@contextmanager
def _auto_clean_receipt(path):
    if not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError("shutil.rmtree lacks symlink attack protection")
    if not path.name or _is_allowed_path(str(path), [str(expand_path(p)) for p in AUTO_CLEAN_DENY]):
        raise ValueError("receipt path is protected")
    with _open_directory(path.parent, create=True) as parent_fd:
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.name, flags, 0o600, dir_fd=parent_fd)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise PermissionError("receipt is not a private regular file")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8", closefd=False) as stream:
                yield stream
        finally:
            os.close(fd)


def _clean_rule(rule, report, now, check_time, select_item, deferred, trigger_dev, deny):
    errors = report["errors"]
    path = rule["path"]

    def record(item, exc):
        report["error_count"] += 1
        if len(errors) < MAX_HYGIENE_ERRORS:
            errors.append(f"{item}: {exc.strerror or str(exc) or type(exc).__name__}")

    try:
        _checkpoint({"rule": rule["name"], "path": str(path)})
        root = path.lstat()
        if not stat.S_ISDIR(root.st_mode) or root.st_uid != os.getuid():
            raise PermissionError("rule root must be a real directory owned by the current user")
        if root.st_dev != trigger_dev:
            report["skipped"] = "rule root is on another filesystem than the trigger volume"
            return False
        with _open_directory(path) as root_fd:
            if not os.path.samestat(root, os.fstat(root_fd)):
                raise PermissionError("rule root changed during inspection")
            cutoff = now.timestamp() - rule["idle_hours"] * 3600
            for parent, fd, leaf in _clean_candidates(rule, root_fd, check_time, record, deny):
                item = parent / leaf
                # rmtree would also remove excluded descendants. Reject the entire candidate.
                if deny.skip(item, protect_tree=True) or str(item) in deferred:
                    continue
                _checkpoint({"rule": rule["name"], "path": str(item)})
                try:
                    if rule["kind"] == "worktree_tmp":
                        info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
                        if not stat.S_ISDIR(info.st_mode):
                            continue
                    candidate = _clean_item(fd, leaf, cutoff, trigger_dev, check_time, rule["mtime_depth"])
                    if candidate is not None and select_item(item, fd, candidate):
                        return True
                except FileNotFoundError:
                    continue
                except TimeoutError:
                    deferred.add(str(item))
                    raise
                except OSError as exc:
                    record(item, exc)
                finally:
                    _checkpoint({"rule": rule["name"], "path": str(path)})
    except FileNotFoundError:
        pass
    except TimeoutError:
        raise
    except OSError as exc:
        record(path, exc)
    return False


def _read_auto_clean_state(path, signature):
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise OSError("auto-clean-state.json is not a regular file")
        saved = read_regular_json(path)
    except FileNotFoundError:
        return {}, {}
    if not isinstance(saved, dict) or not isinstance(saved.get("last_clean_at"), dict):
        raise ValueError("invalid last_clean_at")
    cooldowns = saved["last_clean_at"]
    if any(parse_iso_utc(stamp) is None for stamp in cooldowns.values()):
        raise ValueError("invalid cooldown timestamp")
    deferred = saved.get("deferred", {}) if saved.get("rules_hash") == signature else {}
    if not isinstance(deferred, dict) or any(
        not isinstance(paths, list) or any(not isinstance(item, str) for item in paths)
        for paths in deferred.values()
    ):
        raise ValueError("invalid deferred paths")
    return cooldowns, {name: set(paths) for name, paths in deferred.items()}


def _auto_clean(config, state_dir, now, monotonic_fn=time.monotonic, statvfs_fn=os.statvfs,
                ismount_fn=os.path.ismount, plan=False, blocked=None, extra_cfg=None):
    hygiene = config.get("hygiene") or {}
    cfg = hygiene.get("auto_clean") if extra_cfg is None else extra_cfg
    tag = cfg.get("name") if extra_cfg is not None and isinstance(cfg, dict) else None
    valid_tag = isinstance(tag, str) and bool(re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", tag))
    suffix = "" if extra_cfg is None else f":{tag if valid_tag else 'extra'}"
    state_name = f"auto-clean-state-{tag}.json" if extra_cfg is not None and valid_tag else "auto-clean-state.json"
    report = {"enabled": False, "dry_run": False, "timed_out": False, "rules": [], "errors": [], "error_count": 0}
    if plan:
        report["candidates"] = []
    issues = []
    if hygiene.get("enabled") is False or cfg is None or (isinstance(cfg, dict) and cfg.get("enabled") is False):
        return (report if plan else None), issues

    config_errors = []
    low = 0
    volume = None
    report["enabled"] = True
    try:
        if extra_cfg is not None and not valid_tag:
            raise ValueError("auto_clean_extra entry requires a valid name")
        if not isinstance(cfg, dict) or type(cfg.get("enabled")) is not bool or type(cfg.get("dry_run", False)) is not bool:
            raise ValueError("auto_clean requires boolean enabled and dry_run")
        if not shutil.rmtree.avoids_symlink_attacks:
            raise ValueError("shutil.rmtree lacks symlink attack protection")
        max_seconds = _nonnegative_number(cfg.get("max_seconds", 20))
        deny = _ScanDeny(hygiene, report)
        rules, config_errors = _auto_clean_rules(cfg, deny)
        report["dry_run"] = cfg.get("dry_run", False)
        trigger = cfg.get("trigger", {})
        if not isinstance(trigger, dict):
            raise ValueError("trigger must be an object")
        volumes = [v for v in config.get("disk", {}).get("volumes", []) if v.get("name") == trigger.get("volume")]
        if len(volumes) != 1:
            raise ValueError("trigger.volume must match exactly one disk volume")
        volume = volumes[0]
        volume_path = _absolute_path(volume.get("path"))
        if not plan:
            low = _nonnegative_number(trigger.get("free_below_gib"))
            stop = _nonnegative_number(trigger.get("stop_at_free_gib"))
            if stop < low:
                raise ValueError("stop_at_free_gib must be at least free_below_gib")
            receipt_path = _absolute_path(cfg.get("receipts"))
    except (ValueError, OverflowError) as exc:
        rules = []
        config_errors.append(f"auto_clean: config_error ({exc})")

    started = monotonic_fn()

    def scan(trigger_dev, receipt=None):
        deadline = started + max_seconds

        def check_time():
            _check_deadline(monotonic_fn, deadline)

        cooldown_path = state_dir / state_name if not plan else None
        cooldowns = {}
        deferred = {}
        signature = _hygiene_config_hash({"rules": cfg["rules"]}) if rules else None

        def save_runtime_state():
            state_dir.mkdir(parents=True, exist_ok=True)
            save_hygiene_state(cooldown_path, {
                "last_clean_at": cooldowns,
                "rules_hash": signature,
                "deferred": {name: sorted(paths) for name, paths in deferred.items() if paths},
            })

        if receipt is not None:
            try:
                cooldowns, deferred = _read_auto_clean_state(cooldown_path, signature)
            except (ValueError, OverflowError, RecursionError) as exc:
                suffix = now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + secrets.token_hex(4)
                backup = cooldown_path.with_name(f"{cooldown_path.name}.corrupt-{suffix}")
                # Preserve the original inode before atomically replacing the state.
                os.link(cooldown_path, backup, follow_symlinks=False)
                report["errors"].append(f"{backup.name}: quarantined invalid auto-clean state ({exc})")
                report["error_count"] += 1
                # Lost timestamps cannot prove that a rule is outside its cooldown.
                cooldowns = {rule["name"]: now.isoformat() for rule in rules}
                save_runtime_state()

        largest = []
        attempted = set()
        had_deferred = any(deferred.values())
        try:
            for rule in rules:
                check_time()
                name = rule["name"]
                row = {"name": name, "items": 0, "mib": 0.0, "error_count": 0, "errors": []}
                report["rules"].append(row)
                if blocked and blocked.get("rule") == name:
                    if blocked.get("path") == str(rule["path"]):
                        row["skipped"] = "previous hard timeout"
                        continue
                    deferred.setdefault(name, set()).add(blocked["path"])
                last = parse_iso_utc(cooldowns.get(name))
                if not report["dry_run"] and last is not None and now < last + timedelta(hours=1):
                    row["skipped"] = "cooldown"
                    continue

                def select_item(path, fd, candidate):
                    entries, size = candidate
                    check_time()
                    if plan:
                        report["candidates"].append({"rule": name, "path": str(path), "bytes": size})
                    elif not report["dry_run"]:
                        if name not in attempted:
                            # Reserve the hour before the first mutation, including on a failed/aborted run.
                            cooldowns[name] = (now + timedelta(seconds=max(0, deadline - started))).isoformat()
                            save_runtime_state()
                            attempted.add(name)
                        progress = []
                        try:
                            with _open_directory(path.parent) as current_parent:
                                if not os.path.samestat(os.fstat(fd), os.fstat(current_parent)):
                                    raise OSError("candidate parent moved")
                            _delete_clean_item(fd, path.name, entries, check_time, progress)
                        except OSError:
                            if progress:
                                row["partial_items"] = row.get("partial_items", 0) + 1
                                row["mib"] += sum(progress) / MIB
                                largest.append({"path": str(path), "bytes": sum(progress)})
                                report["free_after_gib"] = remeasure(trigger_dev)
                            raise
                        row["mib"] += sum(progress) / MIB
                        size = sum(progress)
                    else:
                        row["mib"] += size / MIB
                    row["items"] += 1
                    if not plan:
                        largest.append({"path": str(path), "bytes": size})
                    if receipt is not None:
                        report["free_after_gib"] = remeasure(trigger_dev)
                        return report["free_after_gib"] >= stop
                    return False

                if _clean_rule(rule, row, now, check_time, select_item, deferred.setdefault(name, set()), trigger_dev, deny):
                    break
        except TimeoutError:
            report["timed_out"] = True
        else:
            deferred.clear()
        finally:
            if receipt is not None and largest:
                receipt_row = {
                    "at_utc": format_iso_utc(now),
                    "dry_run": report["dry_run"],
                    "free_before_gib": report["free_before_gib"],
                    "free_after_gib": report["free_after_gib"],
                    "rules": [{k: v for k, v in row.items() if k != "errors"} for row in report["rules"]],
                    "top5": sorted(largest, key=lambda item: (-item["bytes"], item["path"]))[:5],
                }
                receipt.write(json.dumps(receipt_row, ensure_ascii=True) + "\n")
                receipt.flush()
            if receipt is not None and (attempted or had_deferred or any(deferred.values())):
                for name in attempted:
                    cooldowns[name] = (now + timedelta(seconds=max(0, monotonic_fn() - started))).isoformat()
                save_runtime_state()

    def trigger_device():
        if volume.get("require_mounted") and not ismount_fn(str(volume_path)):
            raise OSError("trigger volume is not mounted")
        return volume_path.stat().st_dev

    def free_gib():
        return compute_statvfs_metrics(statvfs_fn(str(volume_path)))["avail_bytes"] / GIB

    def remeasure(trigger_dev):
        try:
            if trigger_device() != trigger_dev:
                raise OSError("trigger volume changed filesystems")
            return free_gib()
        except OSError as exc:
            report["free_after_gib"] = None
            raise ValueError(f"cannot remeasure free space: {exc}") from exc

    try:
        if plan and rules:
            scan(trigger_device())
        elif rules or (not plan and not config_errors):
            trigger_dev = trigger_device()
            report["free_before_gib"] = report["free_after_gib"] = free_gib()
            if report["free_before_gib"] < low and rules:
                with _auto_clean_receipt(receipt_path) as receipt:
                    scan(trigger_dev, receipt)
    except (OSError, ValueError) as exc:
        report["errors"].append(f"auto_clean: {type(exc).__name__}: {exc}")
        report["error_count"] += 1

    runtime_errors = (report["errors"] + [
        msg for row in report["rules"] for msg in row["errors"]
    ])[:MAX_HYGIENE_ERRORS]
    report["error_count"] += len(config_errors) + sum(row["error_count"] for row in report["rules"])
    report["errors"] = (config_errors + runtime_errors)[:MAX_HYGIENE_ERRORS]
    if not plan:
        vol_label = "內碟" if extra_cfg is None or not volume or volume.get("name") == "data" else f"磁碟 {volume['name']}"
        if runtime_errors:
            issues.append(make_issue(f"hygiene:auto_clean_error{suffix}", "hygiene",
                                     f"自動清執行錯誤：{runtime_errors[0]}", "；".join(runtime_errors)))
        if config_errors:
            issues.append(make_issue(f"hygiene:auto_clean_config_error{suffix}", "hygiene",
                                     "自動清設定錯誤", "；".join(config_errors)))
        rows = [row for row in report["rules"] if row["items"] or row.get("partial_items")]
        if rows and not report["dry_run"]:
            sizes = "、".join(f"{row['name']} {row['mib'] / 1024:.1f}" for row in rows)
            total = sum(row["mib"] for row in rows) / 1024
            after = report["free_after_gib"]
            ending = f"現在剩 {after:.1f} GiB" if after is not None else "清理後無法讀取剩餘空間"
            issue = make_issue(
                f"hygiene:auto_clean{suffix}", "hygiene",
                f"{vol_label}剩 {report['free_before_gib']:.1f} GiB，自動清掉 {total:.1f} GiB（{sizes}），{ending}",
                "清理大小按已分配區塊估計。實際可用空間以 statvfs 為準。",
            )
            issue["severity"] = "info"
            issues.append(issue)
        after = report.get("free_after_gib")
        if not report["dry_run"] and after is not None and after < low:
            issues.append(make_issue(
                f"hygiene:auto_clean_insufficient{suffix}", "hygiene",
                f"自動清檢查後，{vol_label}可用空間仍只有 {report['free_after_gib']:.1f} GiB（門檻 {low:g} GiB）",
                "等待下一輪可清理項目或人工處理。",
            ))
    return report, issues


def _clean_pass(config, state_dir, now, monotonic_fn=time.monotonic, statvfs_fn=os.statvfs,
                ismount_fn=os.path.ismount, plan=False, blocked=None, extra_cfg=None):
    cfg = (config.get("hygiene") or {}).get("auto_clean") if extra_cfg is None else extra_cfg
    tag = cfg.get("name") if extra_cfg is not None and isinstance(cfg, dict) else None
    suffix = f":{tag}" if isinstance(tag, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", tag) else (":extra" if extra_cfg is not None else "")
    try:
        seconds = _nonnegative_number(cfg.get("max_seconds", 20))
    except (AttributeError, ValueError, OverflowError):
        seconds = 0  # Let _auto_clean report the existing config error.
    try:
        return _run_scan(_auto_clean, seconds, config=config, state_dir=state_dir, now=now,
                         monotonic_fn=monotonic_fn, statvfs_fn=statvfs_fn, ismount_fn=ismount_fn,
                         plan=plan, blocked=blocked, extra_cfg=extra_cfg)
    except _ScanFailed as exc:
        report = {"timed_out": exc.timed_out, "errors": [str(exc)], "error_count": 1, "rules": []}
        if exc.timed_out and exc.partial.get("rule") and exc.partial.get("path"):
            report["blocked"] = exc.partial
        if plan:
            return dict(report, candidates=[]), []
        return report, [make_issue(f"hygiene:auto_clean_error{suffix}", "hygiene", "自動清未完成", str(exc))]


def _clean_extra_passes(config, state_dir, now, monotonic_fn=time.monotonic, statvfs_fn=os.statvfs,
                        ismount_fn=os.path.ismount, plan=False, blocked_map=None):
    hygiene = config.get("hygiene") or {}
    raw = hygiene.get("auto_clean_extra")
    if raw is None or hygiene.get("enabled") is False:
        return None, []
    if not isinstance(raw, list):
        msg = "auto_clean_extra: config_error (expected a list)"
        return [{"enabled": True, "timed_out": False, "errors": [msg], "error_count": 1, "rules": []}], (
            [] if plan else [make_issue("hygiene:auto_clean_config_error:extra", "hygiene", "自動清設定錯誤", msg)]
        )
    reports, issues, seen = [], [], set()
    for item in raw:
        name = item.get("name") if isinstance(item, dict) else None
        valid_name = isinstance(name, str) and bool(re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", name))
        if valid_name and name in seen:
            msg = f"auto_clean_extra:{name}: config_error (duplicate name)"
            reports.append({"name": name, "enabled": True, "timed_out": False, "errors": [msg], "error_count": 1, "rules": []})
            if not plan:
                issues.append(make_issue(f"hygiene:auto_clean_config_error:{name}", "hygiene", "自動清設定錯誤", msg))
            continue
        if valid_name:
            seen.add(name)
        rep, iss = _clean_pass(config, state_dir, now, monotonic_fn, statvfs_fn, ismount_fn,
                               plan=plan, blocked=(blocked_map or {}).get(name) if valid_name else None, extra_cfg=item)
        if rep is not None:
            if valid_name:
                rep["name"] = name
            reports.append(rep)
        issues.extend(iss)
    return reports, issues


def _growth_ignored(path, ignores):
    key = _scan_key(path)
    return any(not base or key == base or key.startswith(base + "/") for base in ignores)


def _growth_inputs(cfg, auto_cfg, report, deny):
    ignores = [_scan_key(expand_path(path)) for path in AUTO_CLEAN_DENY]
    ignores.extend(_scan_key(_absolute_path(item["path"])) for item in cfg.get("ignore", []))
    roots = {}
    for spec in cfg.get("roots", []):
        path = _absolute_path(spec["path"])
        depth = spec["depth"]
        if type(depth) is not int or depth < 1:
            raise ValueError("growth root depth must be a positive integer")
        if deny.skip(path) or deny.unavailable(path) or _growth_ignored(path, ignores):
            continue
        try:
            _checkpoint({"path": str(path)})
            with _open_directory(path) as fd:
                roots[path] = (depth, os.fstat(fd).st_dev)
        except OSError as exc:
            _record_hygiene_error(report["errors"], str(path), exc)
    rules = []
    if isinstance(auto_cfg, dict) and auto_cfg.get("enabled") is True and shutil.rmtree.avoids_symlink_attacks:
        validated, _ = _auto_clean_rules(auto_cfg, deny)
        for rule in validated:
            if deny.unavailable(rule["path"]):
                continue
            try:
                _checkpoint({"path": str(rule["path"])})
                with _open_directory(rule["path"]) as fd:
                    if os.fstat(fd).st_uid == os.getuid():
                        rules.append(rule)
            except OSError:
                continue
    return roots, ignores, rules


def _growth_covered_by_rule(path, info, rules):
    for rule in rules:
        if rule["path"] not in path.parents:
            continue
        parts = path.relative_to(rule["path"]).parts
        if rule["kind"] == "worktree_tmp" and len(parts) == 2 and not stat.S_ISDIR(info.st_mode):
            continue
        if _rule_matches(rule, parts):
            return True
    return False


def _growth_timestamp(timestamp):
    return format_iso_utc(datetime.fromtimestamp(timestamp, timezone.utc))


def _growth_sample(path, frame, info, state, now, window, threshold):
    name = str(path)
    rows = state["samples"].setdefault(name, [])
    size = frame["bytes"]
    rows.append([format_iso_utc(now), size])
    recent = [row for row in rows if now - window <= parse_iso_utc(row[0]) <= now]
    alerts = state["alerts"]
    if len(recent) < 2 or size - recent[0][1] < threshold:
        alerts.pop(name, None)
        return
    growth = size - recent[0][1]
    began = next((right[0] for left, right in zip(recent, recent[1:]) if right[1] - left[1] > 100 * MIB), None)
    try:
        owner = pwd.getpwuid(info.st_uid).pw_name
    except KeyError:
        owner = str(info.st_uid)
    birth = getattr(info, "st_birthtime", None)
    created = _growth_timestamp(birth) if birth is not None else "無資料"
    clues = "、".join(
        f"{child}（{_format_size_bytes(child_size)}，修改 {_growth_timestamp(mtime)}）"
        for child_size, child, mtime in frame["top3"]
    ) or "無"
    digest = hashlib.sha256(os.fsencode(path)).hexdigest()[:16]
    slug = f"{_slugify_temp_root({'path': name})}-{digest}"
    summary = (
        f"{name} 現在 {_format_size_bytes(size)}，{window.total_seconds() / 3600:g} 小時內增加 "
        f"{_format_size_bytes(growth)}。擁有者 {owner}，建立 {created}，"
        f"開始成長 {began or '未觀測到單次增加超過 100 MiB'}。最大子項目 {clues}"
    )
    alerts[name] = {
        **make_issue(f"hygiene:growth:{slug}", "hygiene", summary, summary),
        "growth_path": name,
        "growth_bytes": growth,
    }


def _growth_scan(roots, ignores, rules, state, now, window, threshold, check_time, report, deny):
    """Queue first-level directories separately and keep the unfinished stack in state."""
    progress = state["progress"]
    scan_roots = progress["roots"]
    pending = progress["pending"]
    frames = progress["stack"]

    def measure(path, fd, index, dev):
        check_time()
        info = os.fstat(fd)
        identity = [info.st_dev, info.st_ino]
        if index:
            identity.append(info.st_mtime_ns)
        if index == len(frames) or frames[index]["identity"] != identity or frames[index]["path"] != str(path):
            del frames[index:]
            frames.append({
                "path": str(path), "identity": identity, "bytes": info.st_blocks * 512,
                "done": [], "top3": [], "incomplete": False,
            })
        frame = frames[index]
        done = set(frame["done"])

        def add_child(name, child_size, mtime):
            frame["bytes"] += child_size
            if child_size:
                frame["top3"] = sorted(
                    frame["top3"] + [[child_size, name, mtime]], key=lambda item: (-item[0], item[1])
                )[:3]

        with os.scandir(fd) as entries:
            for entry in entries:
                if entry.name in done:
                    continue
                child = path / entry.name
                if deny.unavailable(child):
                    frame["incomplete"] = True
                    continue
                if deny.skip(child) or _growth_ignored(child, ignores):
                    continue
                check_time()
                try:
                    _checkpoint({"path": str(child)})
                    child_info = entry.stat(follow_symlinks=False)
                    if (
                        child_info.st_dev == dev and not stat.S_ISLNK(child_info.st_mode)
                        and not _growth_covered_by_rule(child, child_info, rules)
                    ):
                        if stat.S_ISDIR(child_info.st_mode):
                            child_fd = os.open(entry.name, DIR_FLAGS, dir_fd=fd)
                            try:
                                if not os.path.samestat(child_info, os.fstat(child_fd)):
                                    raise OSError("growth directory changed during scan")
                                blocks, incomplete = measure(child, child_fd, index + 1, dev)
                            finally:
                                os.close(child_fd)
                            frame["incomplete"] |= incomplete
                        else:
                            blocks = child_info.st_blocks * 512
                        add_child(entry.name, blocks, child_info.st_mtime)
                except TimeoutError:
                    raise
                except OSError as exc:
                    frame["incomplete"] = True
                    _record_hygiene_error(report["errors"], str(child), exc)
                    del frames[index + 1:]
                finally:
                    _checkpoint({"path": str(path)})
                frame["done"].append(entry.name)
        if not frame["incomplete"] and any(
            root in path.parents and 1 <= len(path.relative_to(root).parts) <= depth and root_dev == dev
            for root, (depth, root_dev) in roots.items()
        ):
            _growth_sample(path, frame, info, state, now, window, threshold)
            report["sampled"] += 1
        del frames[index:]
        return frame["bytes"], frame["incomplete"]

    def discover(path, fd, dev):
        seen = set(progress["seen"])
        with os.scandir(fd) as entries:
            for entry in entries:
                child = path / entry.name
                if deny.skip(child) or deny.unavailable(child) or entry.name in seen or _growth_ignored(child, ignores):
                    continue
                check_time()
                try:
                    _checkpoint({"path": str(child)})
                    info = entry.stat(follow_symlinks=False)
                    if info.st_dev == dev and stat.S_ISDIR(info.st_mode) and not _growth_covered_by_rule(child, info, rules):
                        pending.append([str(child), dev])
                except OSError as exc:
                    _record_hygiene_error(report["errors"], str(child), exc)
                finally:
                    _checkpoint({"path": str(path)})
                progress["seen"].append(entry.name)

    while scan_roots:
        check_time()
        path = Path(scan_roots[0])
        if deny.skip(path) or path not in roots:
            scan_roots.pop(0)
            progress["seen"].clear()
            continue
        try:
            _checkpoint({"path": str(path)})
            with _open_directory(path) as fd:
                info = os.fstat(fd)
                if path in roots and info.st_dev == roots[path][1] and not _growth_covered_by_rule(path, info, rules):
                    discover(path, fd, info.st_dev)
        except TimeoutError:
            raise
        except OSError as exc:
            _record_hygiene_error(report["errors"], str(path), exc)
        scan_roots.pop(0)
        progress["seen"].clear()

    while pending:
        check_time()
        name, dev = pending[0]
        path = Path(name)
        try:
            if not deny.skip(path) and not deny.unavailable(path) and not _growth_ignored(path, ignores):
                _checkpoint({"path": str(path)})
                with _open_directory(path) as fd:
                    info = os.fstat(fd)
                    if info.st_dev == dev and not _growth_covered_by_rule(path, info, rules):
                        measure(path, fd, 0, dev)
        except TimeoutError:
            raise
        except OSError as exc:
            _record_hygiene_error(report["errors"], str(path), exc)
        pending.pop(0)
        frames.clear()


def _deepest_growth_issues(alerts):
    deepest = []
    covered_parents = set()
    for name in sorted(alerts, key=lambda name: len(Path(name).parts), reverse=True):
        path = Path(name)
        if path not in covered_parents:
            deepest.append(alerts[name])
            covered_parents.update(path.parents)
    return deepest


def _growth_watch(hygiene, prior, now, deadline, monotonic_fn=time.monotonic, start_scan=False, failure=None):
    cfg = hygiene.get("growth_watch")
    if not cfg or (isinstance(cfg, dict) and cfg.get("enabled") is False):
        return None, [], None

    report = {"sampled": 0, "pending": False, "errors": []}
    prior_alerts = {}
    try:
        auto_cfg = hygiene.get("auto_clean")
        deny = _ScanDeny(hygiene, report)
        # Old totals and alert clues may contain paths now excluded by policy.
        signature = _hygiene_config_hash({
            "growth": cfg, "auto_clean": auto_cfg, "deny": AUTO_CLEAN_DENY, "scan_deny": deny.paths, "scan_version": 3,
        })
        state = prior if isinstance(prior, dict) and prior.get("config_hash") == signature else {}
        prior_alerts = state.get("alerts", {})
        window = timedelta(hours=_nonnegative_number(cfg.get("window_hours", 24)))
        threshold = _nonnegative_number(cfg.get("alert_growth_gib", 1)) * GIB
        samples = {}
        alerts = dict(prior_alerts)
        for path, rows in state.get("samples", {}).items():
            rows = [row for row in rows if parse_iso_utc(row[0]) and now - timedelta(days=7) <= parse_iso_utc(row[0]) <= now]
            if rows:
                samples[path] = rows
            if not rows or parse_iso_utc(rows[-1][0]) < now - window:
                alerts.pop(path, None)
        progress = deepcopy(state.get("progress"))
        retry = state.get("retry", False)
        failures = state.get("worker_failures", 0)
        # The alert spans schedules, but each scheduled pass gets a fresh
        # retry budget even when the same provider remains unavailable.
        attempts = 0 if start_scan else state.get("pass_failures", 0)
        deferred = list(state.get("deferred", []))
        state = {"config_hash": signature, "samples": samples, "alerts": alerts, "progress": progress}

        if failure is not None:
            # This branch runs in the parent: prune stale alerts above, never
            # touch the filesystem below. Allow one retry for a transient hang.
            failures += 1
            attempts += 1
            path = failure.partial.get("path")
            report["errors"].append(str(failure))
            if path:
                report["last_path"] = path
            if failures >= 2 and path and path not in deferred:
                deferred.append(path)
            state["retry"] = report["pending"] = attempts < 6
        elif start_scan or retry or (progress is not None and attempts < 6):
            if start_scan and deferred:
                # Recheck deferred paths on the next scheduled pass. Discard
                # any partial totals accumulated while they were excluded.
                deferred = []
                progress = state["progress"] = None
            deny.deferred = tuple(_scan_key(p) for p in deferred)
            roots, ignores, rules = _growth_inputs(cfg, auto_cfg, report, deny)
            if progress is None:
                paths = [
                    str(path) for path, (_, dev) in roots.items()
                    if not any(parent in roots and roots[parent][1] == dev for parent in path.parents)
                ]
                progress = {"roots": paths, "seen": [], "pending": [], "stack": []}
                state["progress"] = progress
            try:
                _growth_scan(
                    roots, ignores, rules, state, now, window, threshold,
                    lambda: _check_deadline(monotonic_fn, deadline), report, deny,
                )
            except TimeoutError:
                report["pending"] = True
            else:
                state["progress"] = None

            if not deferred:
                failures = 0

        issues = _deepest_growth_issues(alerts)
        if failures:
            state["pass_failures"] = report["pass_failures"] = attempts
            state["worker_failures"] = report["worker_failures"] = failures
            state["deferred"] = report["deferred"] = deferred
            if failures >= 2:
                issues.append(make_issue("hygiene:growth_scan_error", "hygiene",
                                         "目錄成長巡檢連續未完成", f"worker failures={failures}"))
        return report, issues, state
    except (AttributeError, KeyError, OSError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        report["errors"].append(f"growth_watch: {type(exc).__name__}: {exc}")
        return report, _deepest_growth_issues(prior_alerts) if isinstance(prior_alerts, dict) else [], prior


def _temp_pass(hygiene_cfg, now, deadline, progress, monotonic_fn=time.monotonic):
    try:
        report, issues = _scan_temp_roots(
            hygiene_cfg, now, deadline, monotonic_fn=monotonic_fn, progress=progress,
        )
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
        if not progress:
            raise
        # A malformed checkpoint must not wedge all future attempts.
        progress = {}
        report, issues = _scan_temp_roots(
            hygiene_cfg, now, deadline, monotonic_fn=monotonic_fn, progress=progress,
        )
    return report, issues, progress if report["timed_out"] else {}


def check_hygiene(
    config, state_dir, now, check_only=False, monotonic_fn=time.monotonic, prev_active_issues=None,
    statvfs_fn=os.statvfs, ismount_fn=os.path.ismount,
):
    if "hygiene" not in config or config["hygiene"] is None:
        return None, [], None, []
    hygiene_cfg = config["hygiene"]
    if not isinstance(hygiene_cfg, dict):
        raise ValueError("hygiene must be an object")
    if hygiene_cfg.get("enabled") is False:
        return None, [], None, []

    _ScanDeny(hygiene_cfg, {})  # Validate additions before cleanup or cached results.
    interval_hours = max(0.0, float(hygiene_cfg.get("interval_hours", 6)))
    interval_seconds = interval_hours * 3600.0
    max_seconds = max(0.0, float(hygiene_cfg.get("max_seconds", 60)))
    if not math.isfinite(max_seconds):
        raise ValueError("hygiene.max_seconds must be finite")
    hygiene_throttle = _parse_hygiene_throttle_seconds(hygiene_cfg, strict=True)
    notified_keep_seconds = max(hygiene_throttle, DEFAULT_HYGIENE_THROTTLE_SECONDS) * 2.0
    stale_limit_seconds = 2.0 * interval_seconds
    cfg_hash = _hygiene_config_hash({"config": hygiene_cfg, "scan_deny": SCAN_DENY})

    state_path = state_dir / "hygiene-state.json"
    prev_state, prev_err = load_hygiene_state(state_path)
    skipped = [prev_err] if prev_err else []
    now_iso = format_iso_utc(now)

    if prev_state is not None:
        prev_complete_issues = _valid_issue_list(prev_state.get("last_complete_issues"))
        preserved_notified = _valid_last_notified_map(prev_state.get("last_notified_by_key"))
    else:
        prev_complete_issues = _issues_from_active(prev_active_issues)
        preserved_notified = _seed_hygiene_notified_from_active(prev_active_issues)
    preserved_notified = _prune_last_notified_map(preserved_notified, now, notified_keep_seconds)
    prev_complete_at = prev_state.get("last_complete_at_utc") if prev_state else None
    prev_first_incomplete = prev_state.get("first_incomplete_at_utc") if prev_state else None
    same_config = not check_only and prev_state is not None and prev_state.get("config_hash") == cfg_hash
    # Retries must not move the regular six-hour cadence (including growth).
    scheduled_at = None
    if same_config:
        scheduled_at = parse_iso_utc(prev_state.get("last_scheduled_at_utc") or prev_state.get("last_attempt_at_utc"))
    scheduled = scheduled_at is None or not 0 <= (now - scheduled_at).total_seconds() < interval_seconds
    scheduled_iso = now_iso if scheduled else format_iso_utc(scheduled_at)
    retry_timeout = same_config and prev_state.get("last_timed_out") is True
    stalled = prev_state.get("stalled_timeouts", 0) if retry_timeout else 0
    if type(stalled) is not int or stalled < 0:
        stalled = 0
    prev_complete_issues = [
        issue for issue in prev_complete_issues
        if not issue["key"].startswith(("hygiene:auto_clean", "hygiene:growth:", "hygiene:growth_scan_error"))
    ]

    auto_report, auto_issues = None, []
    if not check_only and hygiene_cfg.get("auto_clean"):
        blocked = prev_state.get("auto_blocked") if same_config else None
        auto_report, auto_issues = _clean_pass(
            config, state_dir, now, monotonic_fn, statvfs_fn, ismount_fn, blocked=blocked,
        )
    extra_reports, extra_issues = None, []
    if not check_only and hygiene_cfg.get("auto_clean_extra") is not None:
        extra_blocked = prev_state.get("auto_blocked_extra") if same_config else None
        extra_reports, extra_issues = _clean_extra_passes(
            config, state_dir, now, monotonic_fn, statvfs_fn, ismount_fn, blocked_map=extra_blocked,
        )
        auto_issues.extend(extra_issues)
    start_mono = monotonic_fn() if hygiene_cfg.get("growth_watch") else None
    previous_growth = (prev_state or {}).get("growth_watch")
    growth_limit = start_mono + max_seconds if start_mono is not None else None

    def finish(report, issues, state):
        growth_report, growth_issues, growth_state = None, [], None
        if hygiene_cfg.get("growth_watch"):
            limit = growth_limit
            try:
                growth_report, growth_issues, growth_state = _run_scan(
                    _growth_watch, limit - time.monotonic(), hygiene=hygiene_cfg, prior=previous_growth,
                    now=now, deadline=limit, monotonic_fn=monotonic_fn, start_scan=scheduled,
                )
            except _ScanFailed as exc:
                growth_report, growth_issues, growth_state = _growth_watch(
                    hygiene_cfg, previous_growth, now, limit, start_scan=scheduled, failure=exc,
                )
        if not check_only and (
            state is not None or growth_state != previous_growth or (growth_report or {}).get("pending")
        ):
            if state is None:
                state = dict(prev_state)
            if growth_state is None:
                state.pop("growth_watch", None)
            else:
                state["growth_watch"] = growth_state
        # Remember a killed cleaner for one tick without rewriting its
        # separately locked cooldown/receipt state from the parent.
        if not check_only and (auto_report or {}).get("blocked") != (prev_state or {}).get("auto_blocked"):
            if state is None:
                state = dict(prev_state)
            if (auto_report or {}).get("blocked"):
                state["auto_blocked"] = auto_report["blocked"]
            else:
                state.pop("auto_blocked", None)
        new_extra_blocked = {r["name"]: r["blocked"] for r in (extra_reports or []) if r.get("name") and r.get("blocked")}
        if not check_only and new_extra_blocked != ((prev_state or {}).get("auto_blocked_extra") or {}):
            state = dict(prev_state) if state is None else state
            if new_extra_blocked:
                state["auto_blocked_extra"] = new_extra_blocked
            else:
                state.pop("auto_blocked_extra", None)
        for issue in auto_issues:
            if issue["key"] == "hygiene:auto_clean_insufficient" or issue["key"].startswith("hygiene:auto_clean_insufficient:"):
                sources = "；".join(
                    f"{item['growth_path']} +{_format_size_bytes(item['growth_bytes'])}" for item in growth_issues[:3] if "growth_path" in item
                )
                issue["summary"] += f"。成長來源｜{sources or '目前無達門檻的白名單外樣本'}"
        report = dict(report)
        if auto_report is not None:
            report["auto_clean"] = auto_report
        if extra_reports is not None:
            report["auto_clean_extra"] = extra_reports
        if growth_report is not None:
            report["growth_watch"] = growth_report
        return report, issues + auto_issues + growth_issues, state, skipped

    # Back off to scheduled ticks after six timeouts with no cursor movement.
    if not scheduled and (not retry_timeout or stalled >= 6):
        prev_incomplete = prev_state.get("last_status") != "complete"
        issues = list(prev_complete_issues)
        stale_anchor = parse_iso_utc(prev_complete_at) or parse_iso_utc(prev_first_incomplete)
        if prev_incomplete and stale_anchor is not None and (now - stale_anchor).total_seconds() > stale_limit_seconds:
            stale_hours = round((now - stale_anchor).total_seconds() / 3600.0, 1)
            prev_errors = prev_state.get("last_errors") if isinstance(prev_state.get("last_errors"), list) else []
            first_reason = prev_errors[0] if prev_errors else ("timeout" if prev_state.get("last_timed_out") else "unknown")
            issues.append(
                make_issue(
                    "hygiene:scan_stale",
                    "hygiene",
                    f"內碟整潔掃描已超過 {stale_hours:.1f}h 未完整成功（上限 {2 * interval_hours:g}h；原因: {first_reason}）",
                    f"last_complete_at_utc={prev_complete_at}, first_incomplete_at_utc={prev_first_incomplete}, reason={first_reason}",
                )
            )
        cached_report = dict(prev_state.get("last_report")) if isinstance(prev_state.get("last_report"), dict) else {}
        cached_report["cached"] = True
        cached_report["incomplete"] = prev_incomplete
        cached_report["checked_at_utc"] = prev_state.get("last_attempt_at_utc")
        return finish(cached_report, issues, None)

    if start_mono is None:
        start_mono = monotonic_fn()
    deadline = start_mono + max_seconds
    try:
        repo_report, repo_issues = _run_scan(
            _scan_repo_roots, deadline - time.monotonic(), hygiene_cfg=hygiene_cfg, now=now,
            deadline=deadline, monotonic_fn=monotonic_fn,
        )
    except _ScanFailed as exc:
        repo_report = {"roots_scanned": 0, "known": [], "unexpected": [], "timed_out": exc.timed_out,
                       "timeout_root": "repo_roots", "errors": [str(exc)], "error_count": 1}
        repo_issues = []
        if exc.timed_out:
            repo_report["timeout_root"] = exc.partial.get("path", "repo_roots")
            # The original budget was consumed in a single syscall. Keep
            # the remaining inspections bounded and able to make progress.
            deadline = growth_limit = monotonic_fn() + max_seconds
    # A retry uses a tick that formerly belonged to pending growth work.
    # Share the remaining budget so neither scan can starve the other.
    temp_deadline = deadline
    if retry_timeout and isinstance(previous_growth, dict) and previous_growth.get("progress") is not None:
        temp_deadline = min(deadline, (monotonic_fn() + deadline) / 2)
    # Leave room for the last stat and reporting before the shared deadline.
    temp_deadline -= min(0.1, max_seconds / 100)
    saved = prev_state.get("temp_progress") if retry_timeout else None
    temp_progress = saved if isinstance(saved, dict) else {}
    try:
        temp_report, temp_issues, temp_progress = _run_scan(
            _temp_pass, temp_deadline - time.monotonic(), hygiene_cfg=hygiene_cfg, now=now,
            deadline=temp_deadline, monotonic_fn=monotonic_fn, progress=deepcopy(temp_progress),
        )
    except _ScanFailed as exc:
        temp_report = {"roots": [], "timed_out": exc.timed_out, "timeout_root": "temp_roots",
                       "errors": [str(exc)], "error_count": 1}
        temp_issues = []
        if exc.timed_out:
            temp_report["timeout_root"] = exc.partial.get("path", "temp_roots")
            growth_limit = monotonic_fn() + max_seconds
    elapsed_seconds = round(max(0.0, monotonic_fn() - start_mono), 3)

    timed_out = bool(repo_report["timed_out"] or temp_report["timed_out"])
    timeout_root = repo_report["timeout_root"] if repo_report["timed_out"] else temp_report["timeout_root"]
    previous_count = prev_state.get("consecutive_timeouts", 1) if retry_timeout else 0
    if type(previous_count) is not int or previous_count < 0:
        previous_count = 0
    total_error_count = repo_report["error_count"] + temp_report["error_count"]
    all_errors = (repo_report["errors"] + temp_report["errors"])[:MAX_HYGIENE_ERRORS]
    incomplete = timed_out or total_error_count > 0

    report = {
        "cached": False,
        "incomplete": incomplete,
        "timed_out": timed_out,
        "elapsed_seconds": elapsed_seconds,
        "last_path": timeout_root,
        "checked_at_utc": now_iso,
        "last_complete_at_utc": prev_complete_at if incomplete else now_iso,
        "error_count": total_error_count,
        "errors": all_errors,
        "skipped_paths": sorted(set(repo_report.get("skipped_paths", []) + temp_report.get("skipped_paths", []))),
        "repos": {
            "roots_scanned": repo_report["roots_scanned"],
            "unexpected": repo_report["unexpected"],
            "known": repo_report["known"],
        },
        "temp": {
            "roots": temp_report["roots"],
        },
    }

    if not incomplete:
        scan_issues = repo_issues + temp_issues
        next_state = {
            "schema": HYGIENE_STATE_SCHEMA,
            "config_hash": cfg_hash,
            "last_attempt_at_utc": now_iso,
            "last_scheduled_at_utc": scheduled_iso,
            "last_complete_at_utc": now_iso,
            "first_incomplete_at_utc": None,
            "last_status": "complete",
            "last_timed_out": False,
            "last_timeout_root": None,
            "consecutive_timeouts": 0,
            "last_errors": [],
            "last_complete_issues": scan_issues,
            "last_notified_by_key": preserved_notified,
            "last_report": report,
        }
        return finish(report, scan_issues, None if check_only else next_state)

    first_incomplete_at = prev_first_incomplete if (prev_complete_at is None and prev_first_incomplete) else (
        None if prev_complete_at is not None else now_iso
    )
    stale_anchor = parse_iso_utc(prev_complete_at) or parse_iso_utc(first_incomplete_at) or now
    merged_map = {item["key"]: item for item in prev_complete_issues}
    for item in repo_issues + temp_issues:
        merged_map[item["key"]] = item
    carried_issues = [merged_map[key] for key in sorted(merged_map.keys())]
    returned_issues = list(carried_issues)
    if (now - stale_anchor).total_seconds() > stale_limit_seconds:
        stale_hours = round((now - stale_anchor).total_seconds() / 3600.0, 1)
        first_reason = all_errors[0] if all_errors else ("timeout" if timed_out else "unknown")
        returned_issues.append(
            make_issue(
                "hygiene:scan_stale",
                "hygiene",
                f"內碟整潔掃描已超過 {stale_hours:.1f}h 未完整成功（上限 {2 * interval_hours:g}h；原因: {first_reason}）",
                f"last_complete_at_utc={prev_complete_at}, first_incomplete_at_utc={first_incomplete_at}, timed_out={timed_out}, errors={total_error_count}, first_error={first_reason}",
            )
        )

    next_state = {
        "schema": HYGIENE_STATE_SCHEMA,
        "config_hash": cfg_hash,
        "last_attempt_at_utc": now_iso,
        "last_scheduled_at_utc": scheduled_iso,
        "last_complete_at_utc": prev_complete_at,
        "first_incomplete_at_utc": first_incomplete_at,
        "last_status": "incomplete",
        "last_timed_out": timed_out,
        "last_timeout_root": timeout_root,
        "consecutive_timeouts": previous_count + 1 if timed_out else 0,
        "stalled_timeouts": stalled + 1 if timed_out and temp_progress == (saved or {}) else 0,
        "last_errors": all_errors,
        "last_complete_issues": carried_issues,
        "last_notified_by_key": preserved_notified,
        "last_report": report,
    }
    if temp_report["timed_out"]:
        next_state["temp_progress"] = temp_progress
    return finish(report, returned_issues, None if check_only else next_state)


def make_issue(key, category, summary, detail):
    return {
        "key": key,
        "category": category,
        "summary": summary,
        "detail": detail,
    }


def check_disk(
    config,
    prev_sample,
    history,
    now,
    statvfs_fn=os.statvfs,
    ismount_fn=os.path.ismount,
    exists_fn=os.path.exists,
    sample_caches_fn=sample_caches,
):
    disk_cfg = config.get("disk", {})
    volumes_cfg = disk_cfg.get("volumes", [])
    issues = []
    volumes_report = []
    primary_metrics = None
    previous_free = (prev_sample or {}).get("free_bytes_by_volume", {})
    if not isinstance(previous_free, dict):
        previous_free = {}
    if prev_sample and "free_bytes_by_volume" not in prev_sample:
        # Legacy samples only recorded the internal disk.
        previous_free = {"data": prev_sample["free_bytes"]}

    for idx, vol in enumerate(volumes_cfg):
        name = vol["name"]
        path = vol["path"]
        require_mounted = bool(vol.get("require_mounted", False))
        entry = {"name": name, "path": path, "mounted": True}

        if require_mounted and (not exists_fn(path) or not ismount_fn(path)):
            entry["mounted"] = False
            volumes_report.append(entry)
            issues.append(
                make_issue(
                    f"disk:{name}:unmounted",
                    "disk",
                    f"磁碟 {name}（{path}）未掛載",
                    f"必要磁碟卷 {path} 未掛載",
                )
            )
            continue

        try:
            st = statvfs_fn(path)
        except OSError as exc:
            entry["mounted"] = False
            entry["error"] = type(exc).__name__
            volumes_report.append(entry)
            issues.append(
                make_issue(
                    f"disk:{name}:stat_failed",
                    "disk",
                    f"磁碟 {name}（{path}）無法讀取狀態",
                    f"statvfs 失敗: {type(exc).__name__}",
                )
            )
            continue

        metrics = compute_statvfs_metrics(st)
        if idx == 0 or name == "data":
            primary_metrics = metrics
        avail_gib = round(metrics["avail_bytes"] / GIB, 2)
        used_pct = metrics["used_pct"]
        entry.update(
            {
                "avail_gib": avail_gib,
                "used_pct": used_pct,
                "used_bytes": metrics["used_bytes"],
                "avail_bytes": metrics["avail_bytes"],
                "total_bytes": metrics["total_bytes"],
            }
        )
        volumes_report.append(entry)

        warn_pct = vol.get("warn_pct")
        if warn_pct is not None and used_pct >= float(warn_pct):
            issues.append(
                make_issue(
                    f"disk:{name}:high_usage",
                    "disk",
                    f"磁碟 {name} 使用率 {used_pct:.1f}% 達上限（會擋 Herdr 開工）",
                    f"{path} Herdr 使用率 used/(used+avail) = {used_pct:.2f}% >= {warn_pct}%，剩餘 {avail_gib:.1f} GiB",
                )
            )

        low_gib = vol.get("low_gib")
        if low_gib is not None and metrics["avail_bytes"] < float(low_gib) * GIB:
            summary = f"磁碟 {name} 可用空間只剩 {avail_gib:.1f} GiB"
            if name == "jcv-projects":
                summary += "，CD 低於 10 GiB 會停"
            issues.append(
                make_issue(
                    f"disk:{name}:low_space",
                    "disk",
                    summary,
                    f"{path} 可用 {avail_gib:.1f} GiB < {low_gib} GiB",
                )
            )

        drop_gib = vol.get("drop_gib")
        if drop_gib is not None and usable_bytes(previous_free.get(name)):
            drop = previous_free[name] - metrics["avail_bytes"]
            if drop >= float(drop_gib) * GIB:
                prev_dt = parse_iso_utc(prev_sample["at_utc"])
                elapsed_s = (now - prev_dt).total_seconds() if prev_dt else 999999
                window = "15 分鐘內" if elapsed_s <= 20 * 60 else "自上次採樣後"
                issues.append(
                    make_issue(
                        f"disk:{name}:sudden_drop",
                        "disk",
                        f"磁碟 {name} {window}可用空間驟減 {drop / GIB:.1f} GiB",
                        f"{path} {window}可用空間減少 {drop / GIB:.2f} GiB（剩 {avail_gib:.1f} GiB）",
                    )
                )

    if sample_caches_fn is sample_caches:
        current_sample = _cache_sample(now, primary_metrics, config)
    else:
        current_sample = sample_caches_fn(now=now, primary_metrics=primary_metrics)
    current_sample["free_bytes_by_volume"] = {
        v["name"]: v["avail_bytes"] for v in volumes_report if "avail_bytes" in v
    }
    if current_sample.get("cache_error"):
        issues.append(make_issue("disk:cache_scan_error", "disk", "快取取樣未完成", current_sample["cache_error"]))
    growth_info = None
    codex_growth_gib = disk_cfg.get("codex_growth_gib")
    if codex_growth_gib is not None and primary_metrics is not None:
        try:
            growth_info = trend(current_sample, history)
        except Exception as exc:  # noqa: BLE001
            growth_info = {"status": "error", "error": type(exc).__name__}
        if isinstance(growth_info, dict) and growth_info.get("status") == "observed":
            inc = growth_info["tracked_allocated_delta_bytes"].get("codex_sessions_bytes", 0)
            if inc >= float(codex_growth_gib) * GIB:
                issues.append(
                    make_issue(
                        "disk:data:codex_growth",
                        "disk",
                        f"Codex 對話紀錄近 24 小時增加 {inc / GIB:.1f} GiB",
                        f"codex_sessions_bytes 24h delta = +{inc / GIB:.2f} GiB",
                    )
                )

    return {
        "volumes": volumes_report,
        "sample": current_sample,
        "trend": growth_info,
    }, issues


def parse_launchctl_list(text):
    entries = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) != 3:
            parts = line.split(None, 2)
        if len(parts) != 3:
            continue
        pid_str, status_str, label = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if label == "Label" and pid_str == "PID":
            continue
        pid = None
        if pid_str != "-":
            try:
                pid = int(pid_str)
            except ValueError:
                pid = None
        status = None
        if status_str != "-":
            try:
                status = int(status_str)
            except ValueError:
                status = None
        entries[label] = {"pid": pid, "status": status}
    return entries


def parse_launchctl_print(text):
    parsed = {}
    for line in text.splitlines():
        match = TOP_LEVEL_KV_RE.match(line)
        if not match:
            continue
        key, val = match.group(1).strip(), match.group(2).strip()
        parsed[key] = val

    state = parsed.get("state")
    runs = None
    if "runs" in parsed:
        try:
            runs = int(parsed["runs"])
        except ValueError:
            runs = None
    pid = None
    if "pid" in parsed:
        try:
            pid = int(parsed["pid"])
        except ValueError:
            pid = None

    has_last_exit = "last exit code" in parsed
    last_exit_code = None
    if has_last_exit:
        raw_exit = parsed["last exit code"]
        if raw_exit != "(never exited)":
            m = INT_PREFIX_RE.match(raw_exit)
            if m:
                last_exit_code = int(m.group(1))
    return {
        "state": state,
        "runs": runs,
        "pid": pid,
        "has_last_exit": has_last_exit,
        "last_exit_code": last_exit_code,
    }


def _default_run_cmd(argv, timeout):
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=timeout)


def _collect_measurement_failures(
    prev_active,
    disk_report,
    launchd_report,
    http_report,
    imap_report,
    hygiene_report,
    ws_plan,
    ws_issues,
):
    """將本輪所有「量不到」的巡檢來源統一收斂，避免發出誤恢復或清掉舊告警。"""
    unmeasured = set()
    sources = []

    def add_source(name):
        if name not in sources:
            sources.append(name)

    prev_keys = prev_active if isinstance(prev_active, dict) else {}

    for vol in (disk_report or {}).get("volumes") or []:
        name = vol.get("name")
        if not name:
            continue
        if not vol.get("mounted", True) or vol.get("error"):
            add_source(f"disk:{name}")
            unmeasured.update((
                f"disk:{name}:high_usage",
                f"disk:{name}:low_space",
                f"disk:{name}:sudden_drop",
            ))
            if name == "data":
                unmeasured.add("disk:data:codex_growth")

    sample = (disk_report or {}).get("sample") or {}
    if sample.get("cache_error") and "codex_sessions_bytes" not in sample:
        add_source("disk:cache")
        unmeasured.add("disk:data:codex_growth")
    if isinstance((disk_report or {}).get("trend"), dict) and disk_report["trend"].get("status") == "error":
        add_source("disk:trend")
        unmeasured.add("disk:data:codex_growth")

    if isinstance(launchd_report, dict):
        if launchd_report.get("ok") is False and launchd_report.get("error"):
            add_source("launchd")
            unmeasured.update(
                k for k in prev_keys if k.startswith("launchd:") and k != "launchd:command_failed"
            )
        for label in launchd_report.get("print_failed") or []:
            add_source(f"launchd:{label}")
            unmeasured.add(f"launchd:{label}:restart_loop")

    for svc in http_report or []:
        if not isinstance(svc, dict):
            continue
        name = svc.get("name")
        probes = svc.get("probes") or []
        if not name:
            continue
        if any(isinstance(p, dict) and p.get("error") for p in probes) or (svc.get("ok") is False and not probes):
            add_source(f"http:{name}")
            unmeasured.add(f"http:{name}")

    if isinstance(imap_report, dict):
        if imap_report.get("error"):
            add_source("imap")
            unmeasured.update(k for k in prev_keys if k.startswith("imap:") and k != "imap:scan_error")
        if imap_report.get("skipped_paths"):
            # 設定檔刻意跳過的路徑不算「量不到」，但舊告警先留著避免誤送恢復。
            unmeasured.update(k for k in prev_keys if k.startswith("imap:producer:"))
        unreadable = imap_report.get("unreadable") or []
        if unreadable:
            add_source("imap:" + ",".join(unreadable))
            unmeasured.update(
                k for k in prev_keys
                if k.startswith("imap:producer:") and k != "imap:producer:read_error"
            )

    if isinstance(hygiene_report, dict):
        hyg_finding_prefixes = (
            "hygiene:unexpected_repo:",
            "hygiene:known_repo_expired:",
            "hygiene:stale_temp:",
            "hygiene:growth:",
            "hygiene:auto_clean_insufficient",
        )
        if hygiene_report.get("incomplete"):
            add_source("hygiene")
            unmeasured.update(k for k in prev_keys if k.startswith(hyg_finding_prefixes))
        auto_clean = hygiene_report.get("auto_clean") or {}
        if auto_clean.get("timed_out") or (auto_clean.get("error_count") or 0) > 0:
            add_source("hygiene:auto_clean")
            unmeasured.add("hygiene:auto_clean_insufficient")
        for extra in hygiene_report.get("auto_clean_extra") or []:
            if not isinstance(extra, dict) or not extra.get("name"):
                continue
            if extra.get("timed_out") or (extra.get("error_count") or 0) > 0:
                add_source(f"hygiene:auto_clean:{extra['name']}")
                unmeasured.add(f"hygiene:auto_clean_insufficient:{extra['name']}")
        growth_watch = hygiene_report.get("growth_watch") or {}
        if growth_watch.get("pending") or growth_watch.get("errors"):
            # 分批掃描掃到一半是正常進度：舊告警先留著，但不算「量不到」。
            if growth_watch.get("errors"):
                add_source("hygiene:growth")
            unmeasured.update(k for k in prev_keys if k.startswith("hygiene:growth:"))

    ws_incomplete = (
        (ws_plan is None and any(i.get("key") == "worker_stuck:check_failed" for i in (ws_issues or [])))
        or (isinstance(ws_plan, dict) and (ws_plan.get("report") or {}).get("incomplete"))
    )
    if ws_incomplete:
        add_source("worker_stuck")
        unmeasured.update(k for k in prev_keys if k.startswith("worker_stuck:"))

    return unmeasured, sources


def check_launchd(config, prev_keepalive_runs, uid=None, run_cmd=None):
    launchd_cfg = config.get("launchd", {})
    services_cfg = launchd_cfg.get("services", [])
    if not services_cfg:
        return {"ok": True, "services": {}}, [], {}

    run_cmd = run_cmd or _default_run_cmd
    uid = os.getuid() if uid is None else uid
    restart_thresh = int(launchd_cfg.get("restart_delta_threshold", 2))
    prev_runs_map = prev_keepalive_runs if isinstance(prev_keepalive_runs, dict) else {}

    try:
        res = run_cmd(["/bin/launchctl", "list"], 10)
    except (OSError, subprocess.SubprocessError) as exc:
        issue = make_issue(
            "launchd:command_failed",
            "launchd",
            "無法執行 launchctl list",
            f"launchctl list 失敗: {type(exc).__name__}",
        )
        return {"ok": False, "error": type(exc).__name__, "services": {}}, [issue], dict(prev_runs_map)

    if res.returncode != 0:
        issue = make_issue(
            "launchd:command_failed",
            "launchd",
            f"launchctl list 回傳非零狀態 ({res.returncode})",
            f"launchctl list exit={res.returncode}",
        )
        return {"ok": False, "error": f"exit_{res.returncode}", "services": {}}, [issue], dict(prev_runs_map)

    listed = parse_launchctl_list(res.stdout)
    issues = []
    services_report = {}
    new_runs_map = {}
    print_failed = []

    for svc in services_cfg:
        label = svc["label"]
        kind = svc["kind"]
        group = svc.get("group", "")
        if label not in listed:
            services_report[label] = {
                "kind": kind,
                "group": group,
                "loaded": False,
                "pid": None,
                "state": None,
                "runs": None,
                "last_exit_code": None,
                "ok": False,
            }
            issues.append(
                make_issue(
                    f"launchd:{label}:not_loaded",
                    "launchd",
                    f"服務 {label} 未載入 launchd",
                    f"launchctl list 找不到 {label}（group={group}）",
                )
            )
            continue

        list_info = listed[label]
        print_info = None
        try:
            pres = run_cmd(["/bin/launchctl", "print", f"gui/{uid}/{label}"], 5)
            if pres.returncode == 0:
                print_info = parse_launchctl_print(pres.stdout)
            else:
                print_failed.append(label)
        except (OSError, subprocess.SubprocessError):
            print_info = None
            print_failed.append(label)

        pid = print_info["pid"] if (print_info and print_info["pid"] is not None) else list_info["pid"]
        state = print_info["state"] if print_info else None
        runs = print_info["runs"] if print_info else None
        if print_info and print_info["has_last_exit"]:
            last_exit = print_info["last_exit_code"]
        else:
            last_exit = list_info["status"]

        svc_ok = True
        runs_delta = 0

        if kind == "keep_alive":
            alive = pid is not None and pid > 0 and (state is None or state == "running")
            if runs is not None:
                new_runs_map[label] = runs
                prev_r = prev_runs_map.get(label)
                if isinstance(prev_r, int) and runs >= prev_r:
                    runs_delta = runs - prev_r
            if not alive:
                svc_ok = False
                issues.append(
                    make_issue(
                        f"launchd:{label}:not_running",
                        "launchd",
                        f"常駐服務 {label} 未存活",
                        f"state={state or 'unknown'}, pid={pid}, last_exit={last_exit}, runs={runs}",
                    )
                )
            allowed_restart = set(svc.get("allowed_restart_exit_codes", [0, -15, 15]))
            is_crash_restart = runs_delta >= 1 and last_exit is not None and last_exit not in allowed_restart
            if runs_delta >= restart_thresh or is_crash_restart:
                svc_ok = False
                issues.append(
                    make_issue(
                        f"launchd:{label}:restart_loop",
                        "launchd",
                        f"常駐服務 {label} 異常重啟 (+{runs_delta} 次)",
                        f"runs_delta={runs_delta}, runs={runs}, last_exit={last_exit}, state={state}",
                    )
                )
        else:
            allowed_exits = set(svc.get("allowed_exit_codes", [0]))
            if last_exit is not None and last_exit not in allowed_exits:
                svc_ok = False
                issues.append(
                    make_issue(
                        f"launchd:{label}:exit_nonzero",
                        "launchd",
                        f"排程 {label} 上次執行失敗 (exit {last_exit})",
                        f"last_exit={last_exit}, runs={runs}, group={group}",
                    )
                )

        services_report[label] = {
            "kind": kind,
            "group": group,
            "loaded": True,
            "pid": pid,
            "state": state,
            "runs": runs,
            "runs_delta": runs_delta if kind == "keep_alive" else None,
            "last_exit_code": last_exit,
            "ok": svc_ok,
        }

    result = {"ok": len(issues) == 0, "services": services_report}
    if print_failed:
        result["print_failed"] = print_failed
    return result, issues, new_runs_map


def check_http(config, connection_factory=None):
    conn_cls = connection_factory or http.client.HTTPConnection
    http_cfg = config.get("http_checks", [])
    issues = []
    services_report = []

    for svc in http_cfg:
        name = svc["name"]
        host = svc.get("host", "127.0.0.1")
        port = int(svc["port"])
        timeout = float(svc.get("timeout_seconds", 5))
        if host not in LOOPBACK_HOSTS and not svc.get("allow_non_loopback", False):
            issues.append(
                make_issue(
                    f"http:{name}",
                    "http",
                    f"HTTP 檢查 {name} 拒絕非本機位址",
                    f"host={host} not in loopback allowlist",
                )
            )
            services_report.append({"name": name, "ok": False, "probes": []})
            continue

        probe_results = []
        failed_notes = []
        for probe in svc.get("probes", []):
            path = probe["path"]
            expected = int(probe["expected_status"])
            conn = None
            try:
                conn = conn_cls(host, port, timeout=timeout)
                conn.request("GET", path, headers={"Host": f"{host}:{port}", "Connection": "close"})
                resp = conn.getresponse()
                resp.read(4096)
                status = resp.status
                ok = status == expected
                probe_results.append({"path": path, "expected": expected, "status": status, "ok": ok})
                if not ok:
                    failed_notes.append(f"{path} -> HTTP {status} (預期 {expected})")
            except (OSError, http.client.HTTPException) as exc:
                probe_results.append(
                    {"path": path, "expected": expected, "status": None, "ok": False, "error": type(exc).__name__}
                )
                failed_notes.append(f"{path} -> {type(exc).__name__}")
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except OSError:
                        pass

        all_ok = len(failed_notes) == 0
        services_report.append(
            {
                "name": name,
                "host": host,
                "port": port,
                "ok": all_ok,
                "probes": probe_results,
            }
        )
        if not all_ok:
            summary_tail = "; ".join(failed_notes[:2])
            if len(failed_notes) > 2:
                summary_tail += f" (+{len(failed_notes) - 2})"
            issues.append(
                make_issue(
                    f"http:{name}",
                    "http",
                    f"HTTP {name} ({host}:{port}) 異常: {summary_tail}",
                    "; ".join(failed_notes),
                )
            )

    return services_report, issues


def _sanitize_reason_code(value):
    if isinstance(value, str) and REASON_RE.fullmatch(value):
        return value
    return "UNKNOWN"


_STOP_RESETS = ("LOCAL_PUBLISHED", "EARLY_ALREADY_PUBLISHED", "NO_EARLY_SESSION", "PREVIEW_GATES_PASS_NOT_PUBLISHED")


def _trailing_stops(records):
    count = 0
    latest_stop_reason = None
    for rec in records:
        status = rec.get("status")
        if status == "STOP":
            count += 1
            latest_stop_reason = _sanitize_reason_code(rec.get("reasonCode"))
        elif status in _STOP_RESETS:
            count = 0
            latest_stop_reason = None
    return count, latest_stop_reason


def _attempt_fields(phase, doc):
    """Keep only the fields used below. Never persist a producer report verbatim."""
    def timestamp(key):
        try:
            dt = parse_iso_utc(doc.get(key))
        except OverflowError:
            return None
        return dt.isoformat() if dt else None

    def outcome(source, default_status=None, default_reason=None):
        status = source.get("status", default_status)
        return {
            "status": status if status == "STOP" or status in _STOP_RESETS else None,
            "reasonCode": _sanitize_reason_code(source.get("reasonCode", default_reason)),
        }

    if phase == "start":
        return {"startedAt": timestamp("startedAt"), "scheduled": doc.get("scheduled") is True,
                "historicalReplay": bool(doc.get("historicalReplay"))}
    if phase == "busy":
        return {"startedAt": timestamp("startedAt"), **outcome(doc, "STOP", "IMAP_RUN_BUSY")}
    if isinstance(doc.get("report"), dict):
        return {"finishedAt": timestamp("finishedAt"), "report": outcome(doc["report"])}
    return {}


def _load_attempt_cache(state_dir):
    if state_dir is None:
        return {}
    path = state_dir / IMAP_ATTEMPT_CACHE
    try:
        if stat.S_ISREG(path.lstat().st_mode):
            cache = read_regular_json(path, max_bytes=4 * MIB)
            if isinstance(cache, dict):
                return cache
    except (OSError, ValueError, RecursionError):
        pass  # Missing or unreadable cache: rebuild from the receipts.
    return {}


def _backup_failure(imap_cfg, deny):
    # state 位於另一掛載卷，沿用備份設定，避免寫死每台機器的目錄。
    config_path = expand_path(imap_cfg.get("backup_config", "/Volumes/JCV-Projects/runtime/imap-backup/config.json"))
    try:
        if deny.skip(config_path) or not stat.S_ISREG(config_path.lstat().st_mode):
            return None
        config = read_regular_json(config_path, max_bytes=64 * 1024)
        if not isinstance(config, dict) or not isinstance(config.get("state"), str):
            return None
        state = Path(config["state"])
        path = state / "last-run.json"
        if not state.is_absolute() or ".." in state.parts or deny.skip(path):
            return None
        info = state.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700 or not stat.S_ISREG(path.lstat().st_mode)):
            return None
        doc = read_regular_json(path, max_bytes=4096)
        if (not isinstance(doc, dict) or doc.get("status") != "FAILED"
                or not isinstance(doc.get("runId"), str) or not doc["runId"]
                or not parse_iso_utc(doc.get("finishedAt")) or not isinstance(doc.get("reasonCode"), str)):
            return None
        # 備份使用 stage:code；不放寬 producer 的單一錯誤碼規則。
        parts = doc["reasonCode"].split(":")
        if len(parts) > 2 or any(_sanitize_reason_code(part) == "UNKNOWN" for part in parts):
            return None
        return ":".join(parts)
    except (OSError, ValueError, OverflowError, RecursionError):
        return None


def check_imap(config, launchd_report, now, state_dir=None):
    imap_cfg = config.get("imap", {})
    data_root = expand_path(imap_cfg.get("data_root", "/Volumes/JCV-Projects/runtime/imap-producer/data"))
    logs_dir = expand_path(imap_cfg.get("logs_dir", "/Volumes/JCV-Projects/runtime/imap-producer/logs"))
    max_age_hours = float(imap_cfg.get("max_receipt_age_hours", 60))
    stop_thresh = int(imap_cfg.get("consecutive_stop_threshold", 2))
    backup_label = imap_cfg.get("backup_label", "tw.jcv.imap-backup")

    issues = []
    backup_svc = launchd_report.get("services", {}).get(backup_label)
    backup_info = {
        "label": backup_label,
        "loaded": backup_svc["loaded"] if backup_svc else None,
        "last_exit_code": backup_svc["last_exit_code"] if backup_svc else None,
        "ok": backup_svc["ok"] if backup_svc else None,
    }

    skipped = {}
    try:
        deny = _ScanDeny(config.get("hygiene"), skipped)
    except (ValueError, AttributeError):
        return {"error": "invalid scan policy", "backup": backup_info}, []
    # run 的一般失敗為 1。成功、重疊拒絕 (75) 或遭訊號中止時，舊檔不能代表該輪。
    failure = _backup_failure(imap_cfg, deny) if backup_info["last_exit_code"] in (None, 1) else None
    if failure:
        backup_info.update(ok=False, reasonCode=failure)
        issues.append(make_issue("imap:backup:failed", "imap", f"IMAP 備份失敗 ({failure})",
                                 f"reasonCode={failure}"))
    # Suppressing a receipt source must not turn into a false missing-receipt alert.
    if any(deny.skip(path, protect_tree=True) for path in (
        data_root / "site/status.json", data_root / "runs/attempts",
        data_root / "runs/latest.json", logs_dir / "launches",
    )):
        return {**skipped, "backup": backup_info, "data_root": str(data_root)}, issues

    if not data_root.exists() or data_root.is_symlink() or not data_root.is_dir():
        issues.append(
            make_issue(
                "imap:producer:receipt_missing",
                "imap",
                "IMAP producer 資料根目錄不存在",
                f"找不到 {data_root}",
            )
        )
        return {
            "data_root": str(data_root),
            "latest_receipt_at": None,
            "consecutive_stops": 0,
            "backup": backup_info,
            "unreadable": ["data_root"],
        }, issues

    try:
        with os.scandir(data_root):
            pass
    except OSError:
        issues.append(
            make_issue(
                "imap:producer:read_error",
                "imap",
                "IMAP 收據無法讀取或內容損毀 (data_root)",
                "unreadable=['data_root']",
            )
        )
        return {
            "data_root": str(data_root),
            "latest_receipt_at": None,
            "consecutive_stops": 0,
            "backup": backup_info,
            "unreadable": ["data_root"],
        }, issues

    timestamps = []
    unreadable = []
    status_info = None
    status_path = data_root / "site" / "status.json"
    if status_path.exists() and not status_path.is_symlink():
        try:
            st_doc = read_regular_json(status_path)
            if not isinstance(st_doc, dict):
                raise ValueError("status.json root must be object")
            status_info = {
                "status": st_doc.get("status"),
                "reasonCode": _sanitize_reason_code(st_doc.get("reasonCode")),
                "consecutiveFailures": st_doc.get("consecutiveFailures"),
                "lastAttemptAt": st_doc.get("lastAttemptAt"),
                "lastSuccessAt": st_doc.get("lastSuccessAt"),
                "nextExpectedAt": st_doc.get("nextExpectedAt"),
            }
            dt_attempt = parse_iso_utc(st_doc.get("lastAttemptAt"))
            if dt_attempt is not None:
                timestamps.append(dt_attempt)
            if st_doc.get("status") == "stale" or st_doc.get("reasonCode") == "IMAP_DEADLINE_MISSED":
                issues.append(
                    make_issue(
                        "imap:producer:stale",
                        "imap",
                        f"IMAP 發布狀態逾期 ({status_info['reasonCode']})",
                        f"status={st_doc.get('status')}, reasonCode={status_info['reasonCode']}, nextExpectedAt={st_doc.get('nextExpectedAt')}",
                    )
                )
        except (OSError, ValueError):
            unreadable.append("status.json")

    epoch_utc = datetime.min.replace(tzinfo=timezone.utc)
    attempts_dir = data_root / "runs" / "attempts"
    scheduled_attempts = []
    cache_update = {}
    if attempts_dir.exists() and not attempts_dir.is_symlink() and attempts_dir.is_dir():
        by_aid = {}
        try:
            with os.scandir(attempts_dir) as entries:
                for entry in entries:
                    if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                        continue
                    m = ATTEMPT_RE.match(entry.name)
                    if not m:
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    mtime = info.st_mtime
                    aid, phase = m.group(1), m.group(2)
                    item = by_aid.setdefault(aid, {"max_mtime": mtime, "files": {}})
                    if mtime > item["max_mtime"]:
                        item["max_mtime"] = mtime
                    item["files"][phase] = (entry.name, [
                        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                    ])
        except OSError:
            unreadable.append("attempts")
            by_aid = {}

        # UUIDs and mtimes cannot bound the receipt timestamps or the STOP
        # streak. Rebuild the original timeline from the current directory,
        # reusing only unchanged files within the original whole-attempt cap.
        cache = _load_attempt_cache(state_dir)
        current = {}
        pairs = {}
        file_count = 0
        for aid in sorted(by_aid.keys(), key=lambda key: (-by_aid[key]["max_mtime"], key)):
            files = by_aid[aid]["files"]
            if file_count + len(files) > MAX_ATTEMPT_FILES and file_count > 0:
                break
            file_count += len(files)
            pair = {}
            for phase in ("start", "finish", "busy"):
                if phase not in files:
                    continue
                start = pair.get("start")
                if phase == "finish" and (not start or not start["scheduled"] or start["historicalReplay"]):
                    continue
                if phase == "busy" and start is not None:
                    continue
                fname, signature = files[phase]
                cached = cache.get(fname)
                if (isinstance(cached, dict) and cached.get("stat") == signature
                        and isinstance(cached.get("fields"), dict)
                        and _attempt_fields(phase, cached["fields"]) == cached["fields"]):
                    fields = cached["fields"]
                else:
                    try:
                        doc = read_regular_json(attempts_dir / fname, max_bytes=256 * 1024)
                    except (OSError, ValueError):
                        continue
                    if not isinstance(doc, dict):
                        continue
                    fields = _attempt_fields(phase, doc)
                current[fname] = {"stat": signature, "fields": fields}
                pair[phase] = fields
            if pair:
                pairs[aid] = pair
        if state_dir is not None and current != cache:
            cache_update["_attempt_cache"] = current

        for aid, pair in pairs.items():
            if "start" in pair:
                s = pair["start"]
                if s.get("scheduled") is True and not s.get("historicalReplay"):
                    s_at = s.get("startedAt") or ""
                    if "finish" in pair and isinstance(pair["finish"].get("report"), dict):
                        f = pair["finish"]
                        rep = f["report"]
                        for ts_raw in (f.get("finishedAt"), s_at):
                            dt = parse_iso_utc(ts_raw)
                            if dt is not None:
                                timestamps.append(dt)
                        scheduled_attempts.append(
                            {
                                "attemptId": aid,
                                "startedAt": s_at,
                                "status": rep.get("status"),
                                "reasonCode": rep.get("reasonCode"),
                            }
                        )
                    else:
                        dt = parse_iso_utc(s_at)
                        if dt is not None:
                            timestamps.append(dt)
            elif "busy" in pair:
                b = pair["busy"]
                b_at = b.get("startedAt") or ""
                dt = parse_iso_utc(b_at)
                if dt is not None:
                    timestamps.append(dt)
                scheduled_attempts.append(
                    {
                        "attemptId": aid,
                        "startedAt": b_at,
                        "status": b.get("status", "STOP"),
                        "reasonCode": b.get("reasonCode", "IMAP_RUN_BUSY"),
                    }
                )
        scheduled_attempts.sort(key=lambda item: (parse_iso_utc(item["startedAt"]) or epoch_utc, item["attemptId"]))

    launch_records = []
    launches_dir = logs_dir / "launches"
    if launches_dir.exists() and not launches_dir.is_symlink() and launches_dir.is_dir():
        launch_files = []
        try:
            with os.scandir(launches_dir) as entries:
                for entry in entries:
                    if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or not entry.name.endswith(".json"):
                        continue
                    try:
                        mtime = entry.stat(follow_symlinks=False).st_mtime
                    except OSError:
                        continue
                    launch_files.append((mtime, entry.name))
        except OSError:
            unreadable.append("launches")
            launch_files = []
        launch_files.sort(key=lambda pair: (-pair[0], pair[1]))
        for _, name in launch_files[:MAX_LAUNCH_FILES]:
            try:
                doc = read_regular_json(launches_dir / name, max_bytes=256 * 1024)
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict) or doc.get("mode") != "live":
                continue
            for key in ("finishedAt", "startedAt", "at"):
                dt = parse_iso_utc(doc.get(key))
                if dt is not None:
                    timestamps.append(dt)
                    break
            if doc.get("status") != "REFUSED":
                launch_records.append(
                    {
                        "startedAt": doc.get("startedAt") or doc.get("at") or "",
                        "filename": name,
                        "status": doc.get("status"),
                        "reasonCode": doc.get("reasonCode"),
                    }
                )
        launch_records.sort(key=lambda item: (parse_iso_utc(item["startedAt"]) or epoch_utc, item["filename"]))

    # 只信任經 JSON 解析後的時間欄位，避免空檔或半截 JSON 用 mtime 蓋掉停擺告警。
    latest_path = data_root / "runs" / "latest.json"
    if latest_path.exists() and not latest_path.is_symlink():
        try:
            latest_doc = read_regular_json(latest_path, max_bytes=256 * 1024)
            if not isinstance(latest_doc, dict):
                raise ValueError("latest.json root must be object")
            for key in ("finishedAt", "startedAt", "at", "generatedAt", "updatedAt", "lastAttemptAt"):
                dt = parse_iso_utc(latest_doc.get(key))
                if dt is not None:
                    timestamps.append(dt)
                    break
        except (OSError, ValueError):
            unreadable.append("latest.json")

    if unreadable:
        issues.append(
            make_issue(
                "imap:producer:read_error",
                "imap",
                f"IMAP 收據無法讀取或內容損毀 ({', '.join(unreadable)})",
                f"unreadable={unreadable}",
            )
        )

    latest_receipt_dt = max(timestamps) if timestamps else None
    latest_receipt_str = format_iso_utc(latest_receipt_dt) if latest_receipt_dt else None
    receipt_age_hours = (
        round((now - latest_receipt_dt).total_seconds() / 3600.0, 2) if latest_receipt_dt else None
    )

    if latest_receipt_dt is None:
        issues.append(
            make_issue(
                "imap:producer:receipt_missing",
                "imap",
                "IMAP producer 找不到任何 run 收據",
                f"{data_root} 與 {launches_dir} 均無有效執行時間紀錄",
            )
        )
    elif (now - latest_receipt_dt).total_seconds() > max_age_hours * 3600.0:
        issues.append(
            make_issue(
                "imap:producer:receipt_stale",
                "imap",
                f"IMAP producer 收據過舊 ({receipt_age_hours:.1f}h > {max_age_hours:.0f}h)",
                f"最新收據時間 {latest_receipt_str}，距今 {receipt_age_hours:.1f} 小時",
            )
        )

    if scheduled_attempts:
        latest_attempt_dt = max(
            (parse_iso_utc(item["startedAt"]) or epoch_utc for item in scheduled_attempts),
            default=epoch_utc,
        )
        newer_launches = [
            rec
            for rec in launch_records
            if (parse_iso_utc(rec["startedAt"]) or epoch_utc) > latest_attempt_dt + timedelta(seconds=2)
        ]
        stop_timeline = scheduled_attempts + newer_launches
        stop_timeline.sort(
            key=lambda item: (parse_iso_utc(item["startedAt"]) or epoch_utc, item.get("attemptId", ""))
        )
    else:
        stop_timeline = launch_records

    attempt_stops, stop_reason = _trailing_stops(stop_timeline)
    status_consec = 0
    if status_info and isinstance(status_info.get("consecutiveFailures"), int) and not isinstance(status_info.get("consecutiveFailures"), bool):
        status_consec = max(0, status_info["consecutiveFailures"])
    consecutive_stops = max(attempt_stops, status_consec)
    if consecutive_stops >= stop_thresh:
        reason_label = stop_reason or (status_info["reasonCode"] if status_info else "UNKNOWN")
        issues.append(
            make_issue(
                "imap:producer:consecutive_stop",
                "imap",
                f"IMAP producer 連續 STOP {consecutive_stops} 次 ({reason_label})",
                f"consecutive_stops={consecutive_stops} >= {stop_thresh}, latest_reason={reason_label}",
            )
        )

    result = {
        **cache_update,
        "data_root": str(data_root),
        "latest_receipt_at": latest_receipt_str,
        "receipt_age_hours": receipt_age_hours,
        "consecutive_stops": consecutive_stops,
        "status": status_info,
        "backup": backup_info,
    }
    if unreadable:
        result["unreadable"] = unreadable
    return result, issues


def _parse_env_value(raw_val):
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
    """Read ONLY TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_ALERT_ENABLED."""
    path = expand_path(env_file)
    found = {key: "" for key in TELEGRAM_KEYS}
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


def send_telegram(api_base, token, chat_id, text, timeout=10):
    """Send a single Telegram Bot API message without ever leaking token or chat_id."""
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
    except (OSError, http.client.HTTPException):
        return {"ok": False, "error": "NETWORK_ERROR"}
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def send_osascript(title, body, osascript_bin="/usr/bin/osascript"):
    try:
        res = subprocess.run(
            [
                osascript_bin,
                "-e",
                "on run argv",
                "-e",
                "display notification (item 1 of argv) with title (item 2 of argv)",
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
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"prod-watch: osascript failed: {type(exc).__name__}", file=sys.stderr)
        return False


def load_watch_state(path):
    default = {"schema": "jcv.prod-watch-state/v1", "active_issues": {}, "pending_recoveries": {}, "keepalive_runs": {}}
    if not path.exists():
        return default, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return default, f"{path}: unreadable"
    if not isinstance(data, dict):
        return default, f"{path}: invalid"
    return {
        "schema": "jcv.prod-watch-state/v1",
        "active_issues": data.get("active_issues") if isinstance(data.get("active_issues"), dict) else {},
        "pending_recoveries": data.get("pending_recoveries") if isinstance(data.get("pending_recoveries"), dict) else {},
        "keepalive_runs": data.get("keepalive_runs") if isinstance(data.get("keepalive_runs"), dict) else {},
    }, None


def save_watch_state(path, state):
    temp = path.with_suffix(".tmp")
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
            stream.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    finally:
        os.close(fd)
    os.chmod(str(temp), 0o600)
    os.replace(str(temp), str(path))


def _worker_temp_notification(item, recovered=False):
    # Cached issues and pending recoveries may still hold pre-upgrade paths.
    summary = item.get("summary") or ""
    if item["key"] == "hygiene:stale_temp:worker-tmpdir":
        if recovered:
            summary = "施工暫存告警已解除"
        else:
            match = re.search(r"(\d+) 項(?:閒置逾 [0-9.]+h)?（共 ([0-9.]+ [MG]iB)）", summary)
            summary = f"施工暫存 {match[1]} 項（共 {match[2]}）" if match else "施工暫存告警"
    elif item["key"] == "hygiene:scan_stale" and "/Volumes/JCV-Projects/cache/tmp/" in summary:
        summary = "整潔掃描逾時告警已解除" if recovered else "整潔掃描未完整成功"
    else:
        return item
    return {**item, "summary": summary}


def evaluate_notifications(
    prev_state,
    current_issues,
    now,
    throttle_seconds,
    hygiene_throttle_seconds=None,
    hygiene_last_notified=None,
):
    prev_active = prev_state.get("active_issues", {})
    prev_pending = prev_state.get("pending_recoveries", {})
    current_keys = {issue["key"] for issue in current_issues}
    hyg_notified_map = hygiene_last_notified if isinstance(hygiene_last_notified, dict) else {}

    alerts_to_send = []
    for issue in current_issues:
        key = issue["key"]
        if key == "hygiene:auto_clean" or key.startswith("hygiene:auto_clean:"):
            alerts_to_send.append(issue)
            continue
        is_hygiene = isinstance(key, str) and key.startswith("hygiene:")
        eff_throttle = hygiene_throttle_seconds if (is_hygiene and hygiene_throttle_seconds is not None) else throttle_seconds
        candidates = []
        prev = prev_active.get(key)
        if prev and prev.get("last_notified_utc") is not None:
            dt_prev = parse_iso_utc(prev.get("last_notified_utc"))
            if dt_prev is not None:
                candidates.append(dt_prev)
        if is_hygiene and key in hyg_notified_map:
            dt_hyg = parse_iso_utc(hyg_notified_map.get(key))
            if dt_hyg is not None:
                candidates.append(dt_hyg)
        if not candidates:
            alerts_to_send.append(issue)
            continue
        last_dt = max(candidates)
        if (now - last_dt).total_seconds() >= eff_throttle:
            alerts_to_send.append(issue)

    recoveries_to_send = []
    now_iso = format_iso_utc(now)
    for key, info in prev_active.items():
        if key != "hygiene:auto_clean" and not key.startswith("hygiene:auto_clean:") and key not in current_keys and info.get("last_notified_utc") is not None:
            recoveries_to_send.append(
                {
                    "key": key,
                    "summary": info.get("last_summary", key),
                    "recovered_at_utc": now_iso,
                }
            )
    for key, info in prev_pending.items():
        if key not in current_keys:
            recoveries_to_send.append(
                {
                    "key": key,
                    "summary": info.get("last_summary", key),
                    "recovered_at_utc": info.get("recovered_at_utc", now_iso),
                }
            )
    for recovery in recoveries_to_send:
        key = recovery["key"]
        if key.startswith("hygiene:growth:"):
            recovery["summary"] = "白名單外成長告警已解除"
        elif key == "hygiene:auto_clean_insufficient" or key.startswith("hygiene:auto_clean_insufficient:"):
            recovery["summary"] = "自動清後可用空間不足的告警已解除"
    return ([_worker_temp_notification(item) for item in alerts_to_send],
            [_worker_temp_notification(item, recovered=True) for item in recoveries_to_send])


def apply_delivery_outcome(
    prev_state,
    current_issues,
    alerts_to_send,
    recoveries_to_send,
    keepalive_runs,
    now,
    delivered_alerts,
    delivered_recoveries,
):
    prev_active = prev_state.get("active_issues", {})
    alert_keys = {item["key"] for item in alerts_to_send}
    now_iso = format_iso_utc(now)

    new_active = {}
    for issue in current_issues:
        key = issue["key"]
        prev = prev_active.get(key, {})
        last_notified = prev.get("last_notified_utc")
        notified_count = int(prev.get("notified_count", 0) or 0)
        if delivered_alerts and key in alert_keys:
            last_notified = now_iso
            notified_count += 1
        new_active[key] = {
            "first_seen_utc": prev.get("first_seen_utc") or now_iso,
            "last_seen_utc": now_iso,
            "last_notified_utc": last_notified,
            "last_summary": issue["summary"],
            "notified_count": notified_count,
        }

    new_pending = {}
    if not delivered_recoveries:
        for rec in recoveries_to_send:
            new_pending[rec["key"]] = {
                "recovered_at_utc": rec["recovered_at_utc"],
                "last_summary": rec["summary"],
            }

    return {
        "schema": "jcv.prod-watch-state/v1",
        "updated_at_utc": now_iso,
        "active_issues": new_active,
        "pending_recoveries": new_pending,
        "keepalive_runs": keepalive_runs,
    }


def _alert_count(issues):
    return sum(issue.get("severity") != "info" for issue in issues)


def format_alert_message(host_label, now, issues, total_active):
    ts = now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    count = _alert_count(issues)
    if count:
        lines = [f"[告警] {host_label} 正式機巡檢異常 ({count} 項新/續報，共 {total_active} 項進行中) @ {ts}"]
    else:
        lines = [f"[資訊] {host_label} 正式機巡檢資訊 @ {ts}"]
    for issue in issues:
        prefix = "[資訊] " if issue.get("severity") == "info" else ""
        lines.append(f"- {prefix}{issue['summary']} ({issue['key']})")
    return "\n".join(lines)


def format_recovery_message(host_label, now, recoveries):
    ts = now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"[恢復] {host_label} 以下項目已恢復正常 ({len(recoveries)} 項) @ {ts}"]
    for rec in recoveries:
        key = rec["key"]
        suffix = "" if key.startswith("hygiene:growth:") else f" ({key})"
        lines.append(f"- {rec['summary']}{suffix}")
    return "\n".join(lines)


def _telegram_part_header(part_num, total_parts):
    return f"（接上一則 {part_num}/{total_parts}）"


def _telegram_truncation_footer(remaining_lines):
    return f"還有 {remaining_lines} 行沒列出，叫 t8 看巡檢紀錄"


def _split_telegram_text(text, max_len=None, max_parts=MAX_TELEGRAM_PARTS):
    limit = MAX_TELEGRAM_TEXT if max_len is None else max_len
    if len(text) <= limit:
        return [text]
    lines = text.split("\n")
    total_lines = len(lines)
    header_reserve = len(_telegram_part_header(max_parts, max_parts)) + 1 if max_parts > 1 else 0
    raw_parts = []
    idx = 0
    carry = None
    pre_last_state = (0, None)
    for part_idx in range(max_parts):
        if idx >= total_lines:
            break
        if part_idx == max_parts - 1:
            pre_last_state = (idx, carry)
        cap = limit if part_idx == 0 else max(1, limit - header_reserve)
        buf = []
        cur_len = 0
        while idx < total_lines:
            piece = carry if carry is not None else lines[idx]
            if not buf:
                if len(piece) <= cap:
                    buf.append(piece)
                    cur_len = len(piece)
                    idx += 1
                    carry = None
                else:
                    buf.append(piece[:cap])
                    carry = piece[cap:]
                    break
            elif cur_len + 1 + len(piece) <= cap:
                buf.append(piece)
                cur_len += 1 + len(piece)
                idx += 1
                carry = None
            else:
                break
        raw_parts.append(buf)
    if idx >= total_lines:
        total = len(raw_parts)
        return [
            "\n".join(buf) if part_num == 1 else f"{_telegram_part_header(part_num, total)}\n" + "\n".join(buf)
            for part_num, buf in enumerate(raw_parts, start=1)
        ]
    # Overflowed max_parts: rebuild final part to include truncation footer.
    idx, carry = pre_last_state
    last_header = _telegram_part_header(max_parts, max_parts) + "\n" if max_parts > 1 else ""
    last_cap = limit - len(last_header)
    last_buf = []
    cur_len = 0
    while idx < total_lines:
        rem_after = total_lines - (idx + 1)
        if rem_after <= 0:
            break
        footer = _telegram_truncation_footer(rem_after)
        piece = carry if carry is not None else lines[idx]
        new_len = (cur_len + 1 + len(piece)) if last_buf else len(piece)
        if new_len + 1 + len(footer) <= last_cap:
            last_buf.append(piece)
            cur_len = new_len
            idx += 1
            carry = None
        else:
            break
    rem = total_lines - idx
    footer = _telegram_truncation_footer(rem)
    if not last_buf:
        piece = carry if carry is not None else lines[idx]
        avail = last_cap - 1 - len(footer)
        if len(piece) > last_cap and avail > 0:
            last_buf.append(piece[:avail])
    last_buf.append(footer)
    last_body = "\n".join(last_buf)
    if len(last_header) + len(last_body) > limit:
        last_body = footer[:max(0, limit - len(last_header))]
    out = []
    for part_num in range(1, max_parts):
        buf = raw_parts[part_num - 1]
        out.append("\n".join(buf) if part_num == 1 else f"{_telegram_part_header(part_num, max_parts)}\n" + "\n".join(buf))
    out.append(last_header + last_body)
    return out


def _dispatch_telegram(tg_env, tg_cfg, text, telegram_sender):
    if tg_env["status"] != "ok":
        return False, f"env_{tg_env['status']}"
    if not tg_env["enabled"]:
        return True, "disabled"
    if tg_env["missing_keys"]:
        return False, "missing_credentials"
    api_base = tg_cfg.get("api_base", "https://api.telegram.org")
    timeout = float(tg_cfg.get("timeout_seconds", 10))
    for chunk in _split_telegram_text(text):
        res = telegram_sender(
            api_base,
            tg_env["token"],
            tg_env["chat_id"],
            chunk,
            timeout=timeout,
        )
        if not bool(res.get("ok")):
            return False, res.get("error", "FAILED")
    return True, "sent"


def _is_valid_hc_address(value):
    return isinstance(value, str) and bool(HC_ADDR_RE.fullmatch(value)) and ".." not in value


def _is_valid_hc_name(value):
    return isinstance(value, str) and bool(HC_NAME_RE.fullmatch(value))


def _sanitize_hc_kind(value):
    if value is None or value == "":
        return None
    if isinstance(value, str) and HC_KIND_RE.fullmatch(value):
        return value
    return "invalid"


def validate_hc_command(args):
    """Enforce strict verb & argument whitelist for hc subprocess calls."""
    if not isinstance(args, (list, tuple)) or not args:
        raise ValueError("hc command args must be a non-empty list")
    for item in args:
        if not isinstance(item, str) or not item or "\x00" in item:
            raise ValueError("hc command argument must be a non-empty string without NUL")

    verb = args[0]
    if verb == "ls":
        if list(args) != ["ls", "--json"]:
            raise ValueError("hc ls only permits ['ls', '--json']")
        return ("ls",)
    if verb == "get":
        if len(args) != 3 or args[2] != "--json" or not _is_valid_hc_address(args[1]):
            raise ValueError("hc get only permits ['get', '<valid-address>', '--json']")
        return ("get", args[1])
    if verb == "send":
        if len(args) != 3 or not _is_valid_hc_address(args[1]):
            raise ValueError("hc send only permits ['send', '<valid-address>', '<text>']")
        text = args[2]
        if text.startswith("-") or "\n" in text or "\r" in text:
            raise ValueError("hc send text must be single-line and must not start with '-'")
        return ("send", args[1])
    if verb == "server":
        if list(args) != ["server", "status", "--json"]:
            raise ValueError("hc server only permits ['server', 'status', '--json']")
        return ("server", "status")
    raise ValueError(f"disallowed hc verb: {verb}")


def _run_hc(hc_bin, args, timeout, run_cmd=None):
    validate_hc_command(args)
    runner = run_cmd or _default_run_cmd
    return runner([str(hc_bin)] + list(args), timeout)


def resolve_hc_socket_path(ws_cfg, env=None):
    environ = env if env is not None else os.environ
    if isinstance(ws_cfg, dict) and ws_cfg.get("hc_socket"):
        return expand_path(ws_cfg["hc_socket"])
    env_sock = environ.get("HC_SOCKET", "")
    if isinstance(env_sock, str) and env_sock.strip():
        return expand_path(env_sock.strip())
    session = environ.get("HC_SESSION") or "default"
    xdg_runtime = environ.get("XDG_RUNTIME_DIR", "")
    if isinstance(xdg_runtime, str) and xdg_runtime.strip():
        return expand_path(xdg_runtime.strip()) / "herdr-core" / f"{session}.sock"
    xdg_state = environ.get("XDG_STATE_HOME", "")
    state_root = expand_path(xdg_state.strip()) if isinstance(xdg_state, str) and xdg_state.strip() else Path.home() / ".local" / "state"
    return state_root / "herdr-core" / session / f"{session}.sock"


def is_hc_core_running(socket_path, timeout=1.0):
    """Probe herdr-core Unix socket without invoking hc (which auto-starts core on macOS)."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(float(timeout))
        sock.connect(str(socket_path))
        return "running", None
    except (FileNotFoundError, ConnectionRefusedError, NotADirectoryError):
        return "not_running", None
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ECONNREFUSED, errno.ENOTSOCK, errno.ENOTDIR):
            return "not_running", None
        return "error", type(exc).__name__
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _default_worker_stuck_state():
    return {
        "schema": WORKER_STUCK_STATE_SCHEMA,
        "updated_at_utc": None,
        "consecutive_failures": 0,
        "events": {},
    }


def load_worker_stuck_state(path):
    default = _default_worker_stuck_state()
    if not path.exists():
        return default, None
    try:
        data = read_regular_json(path)
    except (OSError, UnicodeDecodeError, ValueError):
        return default, f"{path}: unreadable"
    if not isinstance(data, dict) or data.get("schema") != WORKER_STUCK_STATE_SCHEMA:
        return default, f"{path}: invalid"
    consec = data.get("consecutive_failures", 0)
    if isinstance(consec, bool) or not isinstance(consec, int) or consec < 0:
        consec = 0
    raw_events = data.get("events")
    clean_events = {}
    if isinstance(raw_events, dict):
        for k, v in raw_events.items():
            if isinstance(k, str) and isinstance(v, dict):
                clean_events[k] = dict(v)
    return {
        "schema": WORKER_STUCK_STATE_SCHEMA,
        "updated_at_utc": data.get("updated_at_utc") if isinstance(data.get("updated_at_utc"), str) else None,
        "consecutive_failures": consec,
        "events": clean_events,
    }, None


def save_worker_stuck_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(temp), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
            stream.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    except BaseException:
        os.close(fd)
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    os.close(fd)
    try:
        os.chmod(str(temp), 0o600)
        os.replace(str(temp), str(path))
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def _prune_worker_stuck_events(events, now, repeat_seconds, active_event_keys, prune_inactive):
    if not isinstance(events, dict):
        return {}
    keep_seconds = max(float(repeat_seconds) * 2.0, 7.0 * 86400.0)
    kept = []
    for key, info in events.items():
        if not isinstance(key, str) or not isinstance(info, dict):
            continue
        if prune_inactive:
            if key not in active_event_keys:
                continue
        else:
            seen_dt = (
                parse_iso_utc(info.get("last_seen_utc"))
                or parse_iso_utc(info.get("first_seen_utc"))
                or parse_iso_utc(info.get("coordinator_notified_at_utc"))
                or parse_iso_utc(info.get("ha_inbox_notified_at_utc"))
            )
            if seen_dt is None or (now - seen_dt).total_seconds() > keep_seconds:
                continue
        sort_dt = parse_iso_utc(info.get("last_seen_utc")) or now
        kept.append((sort_dt, key, dict(info)))

    if len(kept) > WORKER_STUCK_MAX_EVENTS:
        kept.sort(key=lambda item: (item[0], item[1]), reverse=True)
        kept = kept[:WORKER_STUCK_MAX_EVENTS]
    return {key: info for _, key, info in kept}


def _extract_task_ref(raw_task, cwd=None, coord_where=None):
    if not isinstance(raw_task, str):
        return "unknown#unknown"
    raw_task = raw_task.strip()
    if not raw_task or not HC_TASK_LABEL_RE.fullmatch(raw_task):
        return "unknown#unknown"
    if "#" not in raw_task:
        return f"{raw_task}#unknown" if HC_REPO_RE.fullmatch(raw_task) else "unknown#unknown"

    raw_prefix, ticket = raw_task.rsplit("#", 1)
    if not HC_TICKET_RE.fullmatch(ticket):
        return "unknown#unknown"

    repo = None
    if raw_prefix.startswith("Volumes-JCV-Projects-app-"):
        candidate = raw_prefix[len("Volumes-JCV-Projects-app-"):]
        if HC_REPO_RE.fullmatch(candidate):
            repo = candidate
    if repo is None and isinstance(cwd, str) and "/.worktrees/herdr/" in cwd:
        after = cwd.split("/.worktrees/herdr/", 1)[1]
        candidate = after.split("/", 1)[0]
        if HC_REPO_RE.fullmatch(candidate) and (raw_prefix == candidate or raw_prefix.endswith("-" + candidate)):
            repo = candidate
    if repo is None and isinstance(coord_where, str) and " / " in coord_where:
        candidate = coord_where.split(" / ", 1)[0].strip()
        if HC_REPO_RE.fullmatch(candidate) and (raw_prefix == candidate or raw_prefix.endswith("-" + candidate)):
            repo = candidate
    if repo is None and HC_REPO_RE.fullmatch(raw_prefix):
        repo = raw_prefix

    if repo is None:
        return "unknown#unknown"
    return f"{repo}#{ticket}"


def _is_agy_terminal(doc, ls_entry):
    status = doc.get("status")
    if isinstance(status, dict) and status.get("app") == "antigravity":
        return True
    if isinstance(ls_entry, dict) and ls_entry.get("agent") == "antigravity":
        return True
    labels = doc.get("labels")
    if isinstance(labels, dict) and labels.get("herdr.agent") in ("agy", "antigravity"):
        return True
    return False


def _is_allowed_coordinator_foreground(fg):
    if not isinstance(fg, dict):
        return False, "foreground_unrecognized"
    fg_name = fg.get("name")
    if not isinstance(fg_name, str) or not fg_name.strip():
        return False, "foreground_unrecognized"
    raw_name = fg_name.strip()
    proc = os.path.basename(raw_name).lstrip("-").lower()
    if not proc:
        return False, "foreground_unrecognized"

    argv = fg.get("argv")
    if not isinstance(argv, list) or not argv or any(not isinstance(item, str) for item in argv):
        return False, (f"foreground_shell:{proc}" if proc in SHELL_PROCESS_NAMES else "foreground_unrecognized")
    if not argv[0].strip():
        return False, (f"foreground_shell:{proc}" if proc in SHELL_PROCESS_NAMES else "foreground_unrecognized")

    if proc in ALLOWED_COORDINATOR_FG_NAMES:
        return True, "ok"
    if SEMVER_FG_NAME_RE.fullmatch(raw_name) and os.path.basename(argv[0].strip()).lower() == "claude":
        return True, "ok"
    if (
        proc in SHELL_PROCESS_NAMES
        and len(argv) == 2
        and os.path.basename(argv[0].strip()).lstrip("-").lower() in SHELL_PROCESS_NAMES
        and argv[1].startswith("/")
        and len(argv[1]) > 1
        and "\n" not in argv[1]
        and "\r" not in argv[1]
        and "\x00" not in argv[1]
    ):
        return True, "ok"

    if proc in SHELL_PROCESS_NAMES:
        return False, f"foreground_shell:{proc}"
    return False, "foreground_unrecognized"


def _qualify_coordinator(coord_doc, ls_entry):
    if not isinstance(coord_doc, dict) or coord_doc.get("state") != "live":
        return False, None, "not_live"
    fg_ok, fg_reason = _is_allowed_coordinator_foreground(coord_doc.get("foreground"))
    if not fg_ok:
        return False, None, fg_reason

    status_obj = coord_doc.get("status")
    if not isinstance(status_obj, dict):
        return False, None, "no_status"

    raw_app = status_obj.get("app")
    status_app = raw_app.strip() if isinstance(raw_app, str) and raw_app.strip() else None
    if status_app is None or status_app not in ALLOWED_COORDINATOR_AGENTS:
        return False, None, "disallowed_agent"

    for extra_agent in (
        coord_doc.get("agent"),
        ls_entry.get("agent") if isinstance(ls_entry, dict) else None,
    ):
        if isinstance(extra_agent, str) and extra_agent.strip():
            if extra_agent.strip() not in ALLOWED_COORDINATOR_AGENTS:
                return False, None, "disallowed_agent"

    raw_state = status_obj.get("state")
    status_state = raw_state.strip() if isinstance(raw_state, str) else None
    if status_state == "blocked":
        return False, status_app, "coordinator_blocked"
    if status_state == "error":
        return False, status_app, "coordinator_error"
    if status_state not in ALLOWED_COORDINATOR_STATUS_STATES:
        return False, None, "coordinator_state_invalid"

    return True, status_app, "ok"


def _is_hc_not_found(res):
    if res.returncode == 3:
        return True
    for stream_text in (res.stderr, res.stdout):
        if not isinstance(stream_text, str) or not stream_text.strip():
            continue
        try:
            err_doc = json.loads(stream_text)
        except ValueError:
            continue
        if isinstance(err_doc, dict):
            err_obj = err_doc.get("error")
            if isinstance(err_obj, dict) and err_obj.get("kind") == "not_found":
                return True
    return False


def _hc_get_terminal(hc_bin, addr, cache, deadline, monotonic_fn, run_cmd, budget_err="total_budget_exceeded"):
    if cache is not None and addr in cache:
        return cache[addr], None
    remaining = deadline - monotonic_fn()
    if remaining <= 0:
        return None, budget_err
    timeout = min(HC_LS_GET_TIMEOUT_SECONDS, remaining)
    try:
        res = _run_hc(hc_bin, ["get", addr, "--json"], timeout, run_cmd=run_cmd)
    except subprocess.TimeoutExpired:
        return None, f"{addr}: get_timeout"
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return None, f"{addr}: get_{type(exc).__name__}"
    if res.returncode != 0:
        if _is_hc_not_found(res):
            return None, "not_found"
        return None, f"{addr}: get_exit_{res.returncode}"
    try:
        doc = json.loads(res.stdout)
    except ValueError:
        return None, f"{addr}: get_invalid_json"
    if not isinstance(doc, dict):
        return None, f"{addr}: get_invalid_payload"
    if cache is not None:
        cache[addr] = doc
    return doc, None


def _format_coordinator_message(ev):
    return (
        f"[prod-watch 自動通知] 施工終端 {ev['address']}（任務 {ev['task']}）"
        f"已卡在確認狀態約 {ev['stuck_minutes']} 分鐘（主控 {ev['coordinator']}）。"
        f"本巡檢未替它按任何選項；請執行 hc read {ev['address']} 查看畫面後依主控規則處理，"
        f"若需 HA 或本人決定請寫入 HA-inbox。"
    )


def _format_ha_inbox_line(now, ev, coord_status, coord_reason_zh):
    ts_taipei = now.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M")
    kind_label = ev["kind"] if ev["kind"] is not None else "none"
    problem = f"施工終端卡在確認狀態約 {ev['stuck_minutes']} 分鐘（kind={kind_label}）"
    addr = ev["address"]
    coord = ev.get("coordinator")
    coord_label = coord or ev.get("prev_notified_coord") or ev.get("coordinator_candidate") or "原主控"
    if coord_status == "sent":
        advice = f"已通知主控 {coord_label}，請以 hc read {addr} 查看畫面並確認是否需處理"
    elif coord_status == "already_sent":
        advice = f"先前已通知主控 {coord_label}，請以 hc read {addr} 查看畫面並確認是否需處理"
    elif coord_status in ("uncertain", "already_uncertain"):
        advice = f"通知主控 {coord_label} 逾時（送達狀態不確定，未重送），請以 hc read {addr} 查看畫面並確認是否需處理"
    elif coord_status == "failed":
        advice = f"通知主控 {coord_label} 失敗（下輪將重試），請以 hc read {addr} 查看畫面並確認是否需處理"
    elif coord_status == "deferred":
        advice = f"通知主控 {coord_label} 延至下輪（本輪時間預算不足），請以 hc read {addr} 查看畫面並確認是否需處理"
    elif coord_status in ("coordinator_blocked", "coordinator_error"):
        target_label = ev.get("coordinator_candidate") or "上層主控"
        state_word = "blocked" if coord_status == "coordinator_blocked" else "error"
        advice = f"主控 {target_label} 目前也停住了（{state_word}，暫未送出，待主控恢復後下輪補送），請以 hc read {addr} 查看畫面並確認是否需處理"
    else:
        advice = f"找不到主控（{coord_reason_zh}），請以 hc read {addr} 查看畫面並確認是否需處理"
    return f"- {ts_taipei}｜prod-watch（自動）｜{ev['task']} {addr}｜{problem}｜{advice}"


def _append_ha_inbox(path, line):
    if "\n" in line or "\r" in line:
        raise ValueError("ha_inbox line must be single-line")
    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("ha_inbox is not a regular file")
        prefix = ""
        if st.st_size > 0:
            last_byte = os.pread(fd, 1, st.st_size - 1)
            if last_byte != b"\n":
                prefix = "\n"
        payload = (prefix + line + "\n").encode("utf-8")
        view = memoryview(payload)
        written_total = 0
        while written_total < len(payload):
            written = os.write(fd, view[written_total:])
            if written <= 0:
                raise OSError("short write to ha_inbox")
            written_total += written
    finally:
        os.close(fd)


def _coord_reason_to_zh(reason):
    mapping = {
        "parent_cycle": "parent 鏈出現循環",
        "parent_depth_exceeded": "parent 層數超過上限",
        "parent_fetch_failed": "讀取上層終端失敗",
        "parent_gone": "上層終端已不存在",
        "invalid_parent": "上層終端位址格式不合法",
        "not_live": "上層終端已非 live",
        "no_status": "上層終端沒有 AI 狀態回報",
        "coordinator_blocked": "主控終端目前也停在 blocked",
        "coordinator_error": "主控終端目前處於 error",
        "coordinator_state_invalid": "主控終端狀態不完整",
        "unknown_agent": "上層終端不是合格 AI 助理",
        "disallowed_agent": "上層終端為非 AI 助理或 shell",
        "foreground_unrecognized": "上層終端前景非已知 AI 助理",
    }
    if isinstance(reason, str) and reason.startswith("foreground_shell:"):
        return "上層終端目前在 shell 前景"
    return mapping.get(reason, "無合格 AI 主控終端")


def detect_worker_stuck(
    config,
    state_dir,
    now,
    check_only=False,
    no_notify=False,
    monotonic_fn=time.monotonic,
    hc_run_cmd=None,
    core_running_fn=None,
):
    if "worker_stuck" not in config or config["worker_stuck"] is None:
        return None
    ws_cfg = config["worker_stuck"]
    if not isinstance(ws_cfg, dict):
        raise ValueError("worker_stuck must be an object")
    if ws_cfg.get("enabled") is False:
        return None

    hc_bin = expand_path(ws_cfg.get("hc_bin", "~/.local/bin/hc"))
    min_minutes = float(ws_cfg.get("min_minutes", 15))
    repeat_hours = float(ws_cfg.get("repeat_hours", 24))
    if min_minutes < 0 or repeat_hours < 0 or not math.isfinite(min_minutes) or not math.isfinite(repeat_hours):
        raise ValueError("worker_stuck min_minutes/repeat_hours must be non-negative finite numbers")
    raw_kinds = ws_cfg.get("kinds", ["permission", "question"])
    if not isinstance(raw_kinds, list):
        raise ValueError("worker_stuck.kinds must be a list")
    allowed_kinds = {str(k) for k in raw_kinds if isinstance(k, str) and k}
    ha_inbox_path = expand_path(ws_cfg.get("ha_inbox", "/Volumes/JCV-Projects/tools/handoff/HA-inbox.md"))
    socket_path = resolve_hc_socket_path(ws_cfg)

    start_mono = monotonic_fn()
    detect_deadline = start_mono + WORKER_STUCK_DETECT_BUDGET_SECONDS
    state_path = state_dir / "worker-stuck-state.json"
    prev_state, prev_err = load_worker_stuck_state(state_path)
    skipped = [prev_err] if prev_err else []

    errors = []
    ignored = []
    below_threshold = []
    stuck_events = []
    active_event_keys = set()
    incomplete = False
    core_running = False
    candidates_checked = 0
    now_ms = now.timestamp() * 1000.0
    now_iso = format_iso_utc(now)
    min_ms = min_minutes * 60.0 * 1000.0
    repeat_seconds = repeat_hours * 3600.0

    def _add_error(msg):
        if len(errors) < WORKER_STUCK_MAX_ERRORS:
            errors.append(msg)

    probe_fn = core_running_fn or is_hc_core_running
    if not os.path.isfile(str(hc_bin)) or not os.access(str(hc_bin), os.X_OK):
        incomplete = True
        _add_error("hc_bin_missing_or_not_executable")
    else:
        core_state, core_err = probe_fn(socket_path)
        if core_state == "error":
            incomplete = True
            _add_error(f"core_socket_error:{core_err or 'OSError'}")
        elif core_state == "running":
            core_running = True
            remaining = detect_deadline - monotonic_fn()
            if remaining <= 0:
                incomplete = True
                _add_error("detect_budget_exceeded")
            else:
                ls_doc = None
                try:
                    ls_res = _run_hc(
                        hc_bin,
                        ["ls", "--json"],
                        min(HC_LS_GET_TIMEOUT_SECONDS, remaining),
                        run_cmd=hc_run_cmd,
                    )
                    if ls_res.returncode != 0:
                        incomplete = True
                        _add_error(f"hc_ls_exit_{ls_res.returncode}")
                    else:
                        ls_doc = json.loads(ls_res.stdout)
                        if not isinstance(ls_doc, dict) or not isinstance(ls_doc.get("terminals"), list):
                            incomplete = True
                            _add_error("hc_ls_invalid_payload")
                            ls_doc = None
                except subprocess.TimeoutExpired:
                    incomplete = True
                    _add_error("hc_ls_timeout")
                except (OSError, subprocess.SubprocessError, ValueError) as exc:
                    incomplete = True
                    _add_error(f"hc_ls_{type(exc).__name__}")

                if ls_doc is not None:
                    ls_by_addr = {}
                    candidates = []
                    for term in ls_doc["terminals"]:
                        if not isinstance(term, dict):
                            continue
                        addr = term.get("address")
                        if _is_valid_hc_address(addr):
                            ls_by_addr[addr] = term
                        if term.get("state") == "live" and term.get("status") == "blocked":
                            if not _is_valid_hc_address(addr):
                                _add_error("invalid_terminal_address")
                                continue
                            candidates.append(addr)

                    get_cache = {}
                    for addr in candidates:
                        if monotonic_fn() >= detect_deadline:
                            incomplete = True
                            _add_error("detect_budget_exceeded")
                            break
                        candidates_checked += 1
                        doc, get_err = _hc_get_terminal(
                            hc_bin, addr, get_cache, detect_deadline, monotonic_fn, hc_run_cmd, budget_err="detect_budget_exceeded"
                        )
                        if get_err == "not_found":
                            continue
                        if get_err is not None:
                            incomplete = True
                            _add_error(get_err)
                            continue
                        if doc.get("state") != "live":
                            continue
                        status_obj = doc.get("status")
                        if not isinstance(status_obj, dict) or status_obj.get("state") != "blocked":
                            continue

                        raw_parent = doc.get("parent")
                        if not isinstance(raw_parent, str) or not raw_parent:
                            continue

                        raw_name = doc.get("name")
                        if raw_name is not None and not _is_valid_hc_name(raw_name):
                            _add_error(f"{addr}: invalid_terminal_name")

                        labels = doc.get("labels") if isinstance(doc.get("labels"), dict) else {}
                        raw_task = labels.get("herdr.task")
                        seen_task = isinstance(raw_task, str) and bool(raw_task.strip())
                        task_label_raw = raw_task.strip() if seen_task else None
                        task_cwd = doc.get("cwd") if seen_task else None

                        visited = {addr}
                        cur_parent = raw_parent
                        coord_addr = None
                        coord_doc = None
                        coord_reason = "no_coordinator"
                        parent_fetch_failed = False

                        for _ in range(WORKER_STUCK_MAX_PARENT_HOPS):
                            if not _is_valid_hc_address(cur_parent):
                                coord_reason = "invalid_parent"
                                break
                            if cur_parent in visited:
                                coord_reason = "parent_cycle"
                                break
                            visited.add(cur_parent)

                            p_doc, p_err = _hc_get_terminal(
                                hc_bin, cur_parent, get_cache, detect_deadline, monotonic_fn, hc_run_cmd, budget_err="detect_budget_exceeded"
                            )
                            if p_err == "not_found":
                                coord_reason = "parent_gone"
                                break
                            if p_err is not None:
                                incomplete = True
                                _add_error(p_err)
                                coord_reason = "parent_fetch_failed"
                                parent_fetch_failed = True
                                break

                            p_labels = p_doc.get("labels") if isinstance(p_doc.get("labels"), dict) else {}
                            p_task = p_labels.get("herdr.task")
                            p_has_task = isinstance(p_task, str) and bool(p_task.strip())
                            if p_has_task:
                                if not seen_task:
                                    seen_task = True
                                    task_label_raw = p_task.strip()
                                    task_cwd = p_doc.get("cwd")
                                next_parent = p_doc.get("parent")
                                if not isinstance(next_parent, str) or not next_parent:
                                    coord_reason = "no_coordinator"
                                    break
                                cur_parent = next_parent
                                continue

                            if seen_task:
                                coord_addr = cur_parent
                                coord_doc = p_doc
                                break
                            next_parent = p_doc.get("parent")
                            if not isinstance(next_parent, str) or not next_parent:
                                break
                            cur_parent = next_parent
                        else:
                            if seen_task:
                                coord_reason = "parent_depth_exceeded"

                        if not seen_task:
                            continue

                        raw_kind = status_obj.get("kind")
                        if raw_kind is None or raw_kind == "":
                            kind_val = None
                        elif isinstance(raw_kind, str):
                            kind_val = raw_kind
                        else:
                            ignored.append({"address": addr, "reason": "kind:invalid"})
                            continue

                        if kind_val == "auth":
                            ignored.append({"address": addr, "reason": "auth"})
                            continue
                        raw_msg = status_obj.get("msg")
                        if (
                            _is_agy_terminal(doc, ls_by_addr.get(addr))
                            and kind_val == "permission"
                            and isinstance(raw_msg, str)
                            and raw_msg.strip() == "Approve plan"
                        ):
                            ignored.append({"address": addr, "reason": "agy_approve_plan"})
                            continue
                        if kind_val is not None and kind_val not in allowed_kinds:
                            ignored.append({"address": addr, "reason": f"kind:{_sanitize_hc_kind(kind_val)}"})
                            continue

                        status_ms = doc.get("status_ms")
                        if (
                            isinstance(status_ms, bool)
                            or not isinstance(status_ms, (int, float))
                            or not math.isfinite(status_ms)
                            or status_ms <= 0
                        ):
                            _add_error(f"{addr}: invalid_status_ms")
                            continue
                        if status_ms > now_ms:
                            _add_error(f"{addr}: future_status_ms")
                            continue

                        elapsed_ms = now_ms - float(status_ms)
                        stuck_minutes = int(elapsed_ms // 60000.0)
                        if elapsed_ms < min_ms:
                            below_threshold.append(
                                {
                                    "address": addr,
                                    "kind": kind_val,
                                    "stuck_minutes": stuck_minutes,
                                }
                            )
                            continue

                        status_ms_int = int(status_ms)
                        event_key = f"{addr}:{status_ms_int}"
                        active_event_keys.add(event_key)

                        coord_where = None
                        if isinstance(coord_doc, dict):
                            c_labels = coord_doc.get("labels") if isinstance(coord_doc.get("labels"), dict) else {}
                            coord_where = c_labels.get("where")
                            if not isinstance(coord_where, str) and coord_addr in ls_by_addr:
                                coord_where = ls_by_addr[coord_addr].get("where")
                        task_ref = _extract_task_ref(task_label_raw, cwd=task_cwd, coord_where=coord_where)

                        if coord_doc is not None:
                            coord_qualified, coord_agent, coord_reason = _qualify_coordinator(
                                coord_doc, ls_by_addr.get(coord_addr)
                            )
                        else:
                            coord_qualified = False
                            coord_agent = None

                        prev_ev = prev_state["events"].get(event_key, {})
                        prev_coord_dt = parse_iso_utc(prev_ev.get("coordinator_notified_at_utc"))
                        prev_ha_dt = parse_iso_utc(prev_ev.get("ha_inbox_notified_at_utc"))
                        prev_coord_outcome = prev_ev.get("coordinator_last_outcome")
                        prev_ha_outcome = prev_ev.get("ha_inbox_last_coord_outcome")
                        ha_stale_for_uncertain = (
                            prev_coord_outcome == "uncertain"
                            and prev_ha_outcome in ("failed", "deferred", "coordinator_blocked", "coordinator_error")
                        )
                        need_coord = (prev_coord_dt is None) or ((now - prev_coord_dt).total_seconds() >= repeat_seconds)
                        need_ha_inbox = (
                            (prev_ha_dt is None)
                            or ((now - prev_ha_dt).total_seconds() >= repeat_seconds)
                            or ha_stale_for_uncertain
                        )

                        stuck_events.append(
                            {
                                "event_key": event_key,
                                "address": addr,
                                "task": task_ref,
                                "kind": kind_val,
                                "status_ms": status_ms_int,
                                "stuck_minutes": stuck_minutes,
                                "coordinator": coord_addr if coord_qualified else None,
                                "coordinator_candidate": coord_addr,
                                "coordinator_agent": coord_agent,
                                "coordinator_qualified": coord_qualified,
                                "coordinator_reason": coord_reason,
                                "parent_fetch_failed": parent_fetch_failed,
                                "need_coord": need_coord,
                                "need_ha_inbox": need_ha_inbox,
                                "prev_coord_outcome": prev_coord_outcome,
                                "prev_notified_coord": prev_ev.get("coordinator_notified_addr"),
                            }
                        )

    consecutive_failures = (prev_state["consecutive_failures"] + 1) if incomplete else 0
    issues = []
    if consecutive_failures >= WORKER_STUCK_CONSECUTIVE_FAIL_THRESHOLD:
        first_err = errors[0] if errors else "unknown"
        issues.append(
            make_issue(
                "worker_stuck:check_failed",
                "worker_stuck",
                f"施工終端卡住巡檢已連續 {consecutive_failures} 輪失敗 ({first_err})",
                f"consecutive_failures={consecutive_failures}, errors={'; '.join(errors[:5])}",
            )
        )

    prune_inactive = core_running and not incomplete
    working_events = _prune_worker_stuck_events(
        prev_state.get("events", {}),
        now,
        repeat_seconds,
        active_event_keys,
        prune_inactive=prune_inactive,
    )
    for ev in stuck_events:
        ekey = ev["event_key"]
        existing = working_events.get(ekey, {})
        working_events[ekey] = {
            "address": ev["address"],
            "status_ms": ev["status_ms"],
            "task": ev["task"],
            "coordinator": ev["coordinator"],
            "first_seen_utc": existing.get("first_seen_utc") or now_iso,
            "last_seen_utc": now_iso,
            "coordinator_notified_at_utc": existing.get("coordinator_notified_at_utc"),
            "coordinator_last_outcome": existing.get("coordinator_last_outcome"),
            "coordinator_notified_addr": existing.get("coordinator_notified_addr"),
            "ha_inbox_notified_at_utc": existing.get("ha_inbox_notified_at_utc"),
            "ha_inbox_last_coord_outcome": existing.get("ha_inbox_last_coord_outcome"),
        }

    working_state = {
        "schema": WORKER_STUCK_STATE_SCHEMA,
        "updated_at_utc": now_iso,
        "consecutive_failures": consecutive_failures,
        "events": working_events,
    }

    state_writable = True
    if not check_only and not no_notify:
        try:
            save_worker_stuck_state(state_path, working_state)
        except OSError as exc:
            state_writable = False
            _add_error(f"state_write_failed:{type(exc).__name__}")
            issues.append(
                make_issue(
                    "worker_stuck:state_error",
                    "worker_stuck",
                    f"worker_stuck 狀態檔無法寫入 ({type(exc).__name__})，已暫停送出卡住通知",
                    f"path={state_path}, error={type(exc).__name__}",
                )
            )

    phase1_elapsed = max(0.0, monotonic_fn() - start_mono)
    report = {
        "core_running": core_running,
        "incomplete": incomplete,
        "consecutive_failures": consecutive_failures,
        "candidates_checked": candidates_checked,
        "stuck_count": len(stuck_events),
        "stuck": [
            {
                "address": ev["address"],
                "task": ev["task"],
                "kind": ev["kind"],
                "stuck_minutes": ev["stuck_minutes"],
                "coordinator": ev["coordinator"],
                "coordinator_qualified": ev["coordinator_qualified"],
                "coordinator_reason": ev["coordinator_reason"],
                "need_coord": ev["need_coord"],
                "need_ha_inbox": ev["need_ha_inbox"],
            }
            for ev in stuck_events
        ],
        "below_threshold": below_threshold,
        "ignored": ignored,
        "error_count": len(errors),
        "errors": errors,
        "elapsed_seconds": round(phase1_elapsed, 3),
    }

    return {
        "report": report,
        "issues": issues,
        "stuck_events": stuck_events,
        "working_state": working_state,
        "state_writable": state_writable,
        "phase1_elapsed": phase1_elapsed,
        "budget_remaining": max(0.0, WORKER_STUCK_TOTAL_BUDGET_SECONDS - phase1_elapsed),
        "hc_bin": hc_bin,
        "socket_path": socket_path,
        "probe_fn": probe_fn,
        "ha_inbox_path": ha_inbox_path,
        "state_path": state_path,
        "skipped": skipped,
    }


def notify_worker_stuck(ws_plan, now, check_only=False, no_notify=False, monotonic_fn=time.monotonic, hc_run_cmd=None):
    if ws_plan is None:
        return None
    report = ws_plan["report"]
    if check_only or no_notify:
        return {
            **report,
            "notified": [],
            "notifications_suppressed": bool(no_notify),
        }
    if not ws_plan["state_writable"]:
        return {
            **report,
            "notified": [],
            "state_error": True,
        }

    phase2_start = monotonic_fn()
    deadline = phase2_start + ws_plan["budget_remaining"]
    state = ws_plan["working_state"]
    state_path = ws_plan["state_path"]
    hc_bin = ws_plan["hc_bin"]
    socket_path = ws_plan["socket_path"]
    probe_fn = ws_plan["probe_fn"]
    ha_inbox_path = ws_plan["ha_inbox_path"]
    now_iso = format_iso_utc(now)
    notified = []

    pending = [ev for ev in ws_plan["stuck_events"] if ev["need_coord"] or ev["need_ha_inbox"]]
    pending.sort(key=lambda item: (item["status_ms"], item["address"]))

    for ev in pending:
        remaining = deadline - monotonic_fn()
        will_attempt_send = bool(ev["need_coord"] and ev["coordinator_qualified"] and ev["coordinator"])
        ekey = ev["event_key"]
        ev_state = state["events"].setdefault(
            ekey,
            {
                "address": ev["address"],
                "status_ms": ev["status_ms"],
                "task": ev["task"],
                "coordinator": ev["coordinator"],
                "first_seen_utc": now_iso,
                "last_seen_utc": now_iso,
                "coordinator_notified_at_utc": None,
                "coordinator_last_outcome": None,
                "coordinator_notified_addr": ev.get("prev_notified_coord"),
                "ha_inbox_notified_at_utc": None,
                "ha_inbox_last_coord_outcome": None,
            },
        )

        if will_attempt_send and remaining < HC_SEND_TIMEOUT_SECONDS:
            report["incomplete"] = True
            err_tag = "total_budget_exceeded" if remaining <= 0 else "send_budget_deferred"
            if len(report["errors"]) < WORKER_STUCK_MAX_ERRORS:
                report["errors"].append(err_tag)
                report["error_count"] = len(report["errors"])
            coord_status = "deferred"
            ev_state["coordinator_last_outcome"] = "deferred"
        elif will_attempt_send:
            core_state, core_err = probe_fn(socket_path)
            if core_state == "not_running":
                report["core_running"] = False
                break
            if core_state == "error":
                report["incomplete"] = True
                if len(report["errors"]) < WORKER_STUCK_MAX_ERRORS:
                    report["errors"].append(f"core_socket_error:{core_err or 'OSError'}")
                    report["error_count"] = len(report["errors"])
                coord_status = "failed"
                ev_state["coordinator_last_outcome"] = "failed"
            else:
                fresh_w, w_err = _hc_get_terminal(hc_bin, ev["address"], None, deadline, monotonic_fn, hc_run_cmd)
                if w_err == "not_found":
                    continue
                if w_err is not None:
                    report["incomplete"] = True
                    if len(report["errors"]) < WORKER_STUCK_MAX_ERRORS:
                        report["errors"].append(w_err)
                        report["error_count"] = len(report["errors"])
                    coord_status = "failed"
                    ev_state["coordinator_last_outcome"] = "failed"
                else:
                    w_st = fresh_w.get("status")
                    w_ms = fresh_w.get("status_ms")
                    if (
                        fresh_w.get("state") != "live"
                        or not isinstance(w_st, dict)
                        or w_st.get("state") != "blocked"
                        or isinstance(w_ms, bool)
                        or not isinstance(w_ms, (int, float))
                        or int(w_ms) != ev["status_ms"]
                    ):
                        continue

                    fresh_c, c_err = _hc_get_terminal(hc_bin, ev["coordinator"], None, deadline, monotonic_fn, hc_run_cmd)
                    if c_err == "not_found":
                        ev["coordinator"] = None
                        ev["coordinator_qualified"] = False
                        ev["coordinator_reason"] = "parent_gone"
                        ev_state["coordinator"] = None
                        coord_status = "no_coordinator"
                        ev_state["coordinator_last_outcome"] = "no_coordinator"
                    elif c_err is not None:
                        report["incomplete"] = True
                        if len(report["errors"]) < WORKER_STUCK_MAX_ERRORS:
                            report["errors"].append(c_err)
                            report["error_count"] = len(report["errors"])
                        coord_status = "failed"
                        ev_state["coordinator_last_outcome"] = "failed"
                    else:
                        c_ok, _, c_reason = _qualify_coordinator(fresh_c, None)
                        if not c_ok:
                            if c_reason in ("coordinator_blocked", "coordinator_error"):
                                ev["coordinator_candidate"] = ev["coordinator"]
                                ev["coordinator"] = None
                                ev["coordinator_qualified"] = False
                                ev["coordinator_reason"] = c_reason
                                ev_state["coordinator"] = None
                                coord_status = c_reason
                                ev_state["coordinator_last_outcome"] = c_reason
                            else:
                                ev["coordinator"] = None
                                ev["coordinator_qualified"] = False
                                ev["coordinator_reason"] = c_reason
                                ev_state["coordinator"] = None
                                coord_status = "no_coordinator"
                                ev_state["coordinator_last_outcome"] = "no_coordinator"
                        else:
                            send_remaining = deadline - monotonic_fn()
                            if send_remaining < HC_SEND_TIMEOUT_SECONDS:
                                report["incomplete"] = True
                                err_tag = "total_budget_exceeded" if send_remaining <= 0 else "send_budget_deferred"
                                if len(report["errors"]) < WORKER_STUCK_MAX_ERRORS:
                                    report["errors"].append(err_tag)
                                    report["error_count"] = len(report["errors"])
                                coord_status = "deferred"
                                ev_state["coordinator_last_outcome"] = "deferred"
                            else:
                                msg = _format_coordinator_message(ev)
                                try:
                                    res = _run_hc(
                                        hc_bin,
                                        ["send", ev["coordinator"], msg],
                                        HC_SEND_TIMEOUT_SECONDS,
                                        run_cmd=hc_run_cmd,
                                    )
                                    if res.returncode == 0:
                                        coord_status = "sent"
                                        ev_state["coordinator_notified_at_utc"] = now_iso
                                        ev_state["coordinator_last_outcome"] = "sent"
                                        ev_state["coordinator_notified_addr"] = ev["coordinator"]
                                    else:
                                        coord_status = "failed"
                                        ev_state["coordinator_last_outcome"] = "failed"
                                except subprocess.TimeoutExpired:
                                    coord_status = "uncertain"
                                    ev_state["coordinator_notified_at_utc"] = now_iso
                                    ev_state["coordinator_last_outcome"] = "uncertain"
                                    ev_state["coordinator_notified_addr"] = ev["coordinator"]
                                except (OSError, subprocess.SubprocessError, ValueError):
                                    coord_status = "failed"
                                    ev_state["coordinator_last_outcome"] = "failed"
        elif ev["need_coord"]:
            if ev.get("parent_fetch_failed"):
                coord_status = "parent_fetch_failed"
                ev_state["coordinator_last_outcome"] = "failed"
            elif ev.get("coordinator_reason") in ("coordinator_blocked", "coordinator_error"):
                coord_status = ev["coordinator_reason"]
                ev_state["coordinator_last_outcome"] = coord_status
            else:
                coord_status = "no_coordinator"
                ev_state["coordinator_last_outcome"] = "no_coordinator"
        else:
            coord_status = "already_uncertain" if ev.get("prev_coord_outcome") == "uncertain" else "already_sent"

        force_ha_update = (
            not ev.get("parent_fetch_failed")
            and coord_status in ("uncertain", "no_coordinator")
            and ev_state.get("ha_inbox_last_coord_outcome")
            in ("failed", "deferred", "coordinator_blocked", "coordinator_error")
        )
        should_write_ha = (ev["need_ha_inbox"] and not ev.get("parent_fetch_failed")) or force_ha_update
        if should_write_ha:
            reason_zh = _coord_reason_to_zh(ev.get("coordinator_reason"))
            line = _format_ha_inbox_line(now, ev, coord_status, reason_zh)
            try:
                _append_ha_inbox(ha_inbox_path, line)
                ha_status = "appended"
                ev_state["ha_inbox_notified_at_utc"] = now_iso
                ev_state["ha_inbox_last_coord_outcome"] = coord_status
            except (OSError, ValueError) as exc:
                ha_status = f"failed:{type(exc).__name__}"
        elif ev["need_ha_inbox"] and ev.get("parent_fetch_failed"):
            ha_status = "deferred_parent_error"
        else:
            ha_status = "already_appended"

        state_save_failed = False
        try:
            save_worker_stuck_state(state_path, state)
        except OSError as exc:
            state_save_failed = True
            report["incomplete"] = True
            if len(report["errors"]) < WORKER_STUCK_MAX_ERRORS:
                report["errors"].append(f"state_save_failed:{type(exc).__name__}")
                report["error_count"] = len(report["errors"])

        notified.append(
            {
                "address": ev["address"],
                "task": ev["task"],
                "coordinator": ev["coordinator"],
                "coordinator_status": coord_status,
                "ha_inbox_status": ha_status,
            }
        )
        if state_save_failed:
            break

    total_elapsed = ws_plan["phase1_elapsed"] + max(0.0, monotonic_fn() - phase2_start)
    report["elapsed_seconds"] = round(total_elapsed, 3)
    return {
        **report,
        "notified": notified,
    }


PODCAST_ROOT = "/Volumes/JCV-Projects/runtime/jcv-podcast/podcast"
DRIVE_FEED_ROOT = "~/.local/state/jcv-podcast/drive-feed"
DEADMAN_STATE_DIR = "~/Library/Logs/jcv-prod-watch-deadman"
PRODUCE_STATE_ERROR_MARKER = "produce-state-error-notified.json"
PRODUCE_SCAN_SECONDS = 60  # plus 2s scan grace, including worker startup
PRODUCE_BASELINE = 82
PRODUCE_GRID_MAX_AGE = timedelta(minutes=45)


def _produce_scan(root, now, deadlines, baseline=PRODUCE_BASELINE, feed_root=None, holidays=None):
    # -I excludes the script directory. Load the sibling in this immutable
    # release inside the bounded worker, so a broken module also raises an alert.
    import runpy
    module = runpy.run_path(str(Path(WORKER_SCRIPT).with_name("produce_check.py")))
    try:
        if holidays is not None:
            return module["build_grid"](root, now, deadlines, baseline, feed_root=feed_root, holidays=holidays)
        return module["build_grid"](root, now, deadlines, baseline, feed_root=feed_root)
    except OSError as exc:
        raise ValueError(f"Podcast SSD 或檔案讀取失敗 ({type(exc).__name__})") from None


def _record_first_outputs(grid, previous):
    """A later rewrite is not proof that this episode first arrived late.

    Keep only verified observations, never fill a missing cell from
    history. Preserve the current file fingerprint separately in the grid.
    """
    observed = previous.setdefault("first_outputs", {})
    # Keep JO-43's exact five-field evidence shape readable on rollback.
    receipts = previous.setdefault("first_receipts", {})
    for episode, row in grid["episodes"].items():
        for index, cell in row["cells"].items():
            if not cell["produced_at"] or not cell["deadline"]:
                continue
            key = f"{episode}:{index}"
            if index == "14":
                # A scheduled recheck may replace latest.json. A new script
                # or revision must earn its own proof within its own window.
                key += f":{cell['draft_revision']}:{cell['draft_sha256']}:{cell['deadline']}"
            evidence = {k: cell[k] for k in ("produced_at", "time_source", "path", "sha256", "bytes")}
            receipt = {k: cell[k] for k in ("revision", "receipt_sha256") if k in cell}
            first = observed.get(key)
            due = datetime.fromisoformat(cell["deadline"])
            # JO-43 stored one shared mtime for several episodes. Recheck it
            # per deadline: the same write can prove EP81 but not EP77/79.
            if not first or datetime.fromisoformat(first["produced_at"]) > due:
                if datetime.fromisoformat(cell["produced_at"]) <= due:
                    observed[key] = evidence
                    if receipt:
                        receipts[key] = receipt
                continue
            if first == evidence and receipts.get(key, {}) == receipt:
                continue
            cell["current"] = {**evidence, **receipt}
            cell.update(first)
            cell.update(receipts.get(key, {}))
            if cell["status"] in ("late", "undefined"):
                cell.update(status="ok", reason=None)


def _produce_detail(index, cell):
    deadline = datetime.fromisoformat(cell["deadline"])
    detail = f"{cell.get('current', cell)['path']}，期限 {deadline:%Y-%m-%d %H:%M}"
    if cell["status"] == "missing":
        if cell.get("read_error"):
            return f"{cell['reason']}，{detail}"
        hint = "。先確認 MacBook 的 auto-transcript 有沒有在跑" if index in ("15", "16", "17", "18") else ""
        return f"缺件 {detail}（{cell['reason']}）{hint}"
    if cell["status"] == "late":
        produced = datetime.fromisoformat(cell["produced_at"])
        minutes = math.ceil((produced - deadline).total_seconds() / 60)
        return f"晚 {minutes} 分鐘，檔案已經有了，{detail}，產生於 {produced:%Y-%m-%d %H:%M:%S}"
    return detail


def _bump_streak(prior, active, key):
    count = prior.get(key, 0)
    value = 2 if type(count) is int and count >= 1 else 1
    active[key] = value
    return value


def _deadline_taipei_date(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(TAIPEI_TZ)
    except (ValueError, OverflowError):
        return None
    return stamp.date()


def _produce_events(grid, previous, preflight_enabled=False):
    issues = []
    changes = {}
    deadlines = {}
    sent = previous["sent"]
    sent_deadlines = previous.get("sent_deadlines")
    if not isinstance(sent_deadlines, dict):
        sent_deadlines = {}
        previous["sent_deadlines"] = sent_deadlines
    # Rebuild on every scan, including failed scans with no episodes. Only
    # sent records delivery, so pre-streak snapshots can still recover.
    prior = previous.get("checker_streaks", {})
    if not isinstance(prior, dict):
        prior = {}
    prior_relost = previous.get("relost_streaks", {})
    if not isinstance(prior_relost, dict):
        prior_relost = {}
    prior_read_err = previous.get("read_error_streaks", {})
    if not isinstance(prior_read_err, dict):
        prior_read_err = {}
    active = {}
    active_relost = {}
    active_read_err = {}
    for code, reason in grid.get("errors", {}).items():
        if code.startswith(("registry:", "receipt:")):
            episode = code.partition(":")[2]
            if re.fullmatch(r"ep[1-9][0-9]*", episode) and int(episode[2:]) <= previous["baseline"]:
                continue
        key = "checker:" + code
        streak = _bump_streak(prior, active, key)
        issues.append(make_issue("produce:" + key, "produce", "Podcast 驗收器錯誤", reason))
        if streak == 2 and not sent.get(key) and (preflight_enabled or not code.startswith("receipt:")):
            changes[key] = ("error", f"驗收器錯誤，{reason}")
    previous["checker_streaks"] = active
    unregistered = grid.get("unregistered_today")
    if isinstance(unregistered, str) and unregistered:
        key = f"unregistered:{unregistered}"
        msg = f"{unregistered} 今天沒有登記集數；停播請登記成 cancelled，並保留 air_date"
        issues.append(make_issue("produce:" + key, "produce", "Podcast 登記表漏登", msg))
        if not sent.get(key):
            changes[key] = ("missing", msg)
    if not grid.get("episodes"):
        previous["relost_streaks"] = active_relost
        previous["read_error_streaks"] = active_read_err
        return issues, changes, deadlines
    for key, value in sent.items():
        if not preflight_enabled and key.startswith("checker:receipt:"):
            continue
        if key.startswith("checker:") and value == "error" and key not in active:
            changes[key] = (None, f"驗收器已恢復（{key[8:]}）")
    for episode, row in grid["episodes"].items():
        if int(episode[2:]) <= previous["baseline"]:
            continue
        for index, cell in row["cells"].items():
            key = f"{episode}:{index}"
            before = sent.get(key)
            status = cell["status"]
            cell_deadline = cell["deadline"]
            if not cell_deadline or status not in ("missing", "late", "ok"):
                continue
            title = f"{episode.upper()} 第 {index} 項 {cell['name']}"
            detail = _produce_detail(index, cell)
            if status != "ok":
                issues.append(make_issue("produce:" + key, "produce", title, detail))
            if index == "14" and not preflight_enabled:
                continue
            # Backfill legacy sent entries without sent_deadlines so upgrade never re-alerts.
            if before and key not in sent_deadlines:
                sent_deadlines[key] = cell_deadline
            prev_deadline = sent_deadlines.get(key)
            if index == "14":
                deadline_changed = prev_deadline != cell_deadline
            else:
                prev_day = _deadline_taipei_date(prev_deadline)
                curr_day = _deadline_taipei_date(cell_deadline)
                deadline_changed = prev_day is None or curr_day is None or prev_day != curr_day
            rescheduled = bool(before and status in ("missing", "late") and deadline_changed)
            read_err = status == "missing" and bool(cell.get("read_error"))
            if read_err:
                read_streak = _bump_streak(prior_read_err, active_read_err, key)
            else:
                read_streak = 0
            # A file first seen late can subsequently disappear. Report the
            # missing file once, even if the late alert was already delivered.
            if (not before and status != "ok") or (status == "missing" and before == "late") or rescheduled:
                if not read_err or read_streak == 2:
                    changes[key] = (status, f"{title} {detail}")
                    deadlines[key] = cell_deadline
            elif status == "missing" and before in ("restored", "late_restored"):
                relost_streak = _bump_streak(prior_relost, active_relost, key)
                if relost_streak == 2 and (not read_err or read_streak == 2):
                    changes[key] = (status, f"{title} {detail}")
                    deadlines[key] = cell_deadline
            elif (before == "missing" and status in ("ok", "late")) or (before == "late" and status == "ok"):
                suffix = "（逾期）" if status == "late" else ""
                changes[key] = ("late_restored" if before == "late" else "restored",
                                f"{title} 已補上{suffix} {detail}")
                deadlines[key] = cell_deadline
    previous["relost_streaks"] = active_relost
    previous["read_error_streaks"] = active_read_err
    return issues, changes, deadlines


def _produce_state(state_dir):
    """A corrupt notification snapshot must neither erase history nor stop scans."""
    snapshots, writable, faults = [], [], {}
    for name in ("produce-state.json", "produce-state-backup.json"):
        path = state_dir / name
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError
            saved = read_regular_json(path, 16 * 1024 * 1024)
            if (not isinstance(saved, dict) or type(saved.get("baseline")) is not int
                    or type(saved.get("generation", 0)) is not int
                    or not isinstance(saved.get("sent"), dict)
                    or not isinstance(saved.get("sent_deadlines", {}), dict)
                    or not isinstance(saved.get("relost_streaks", {}), dict)
                    or not isinstance(saved.get("read_error_streaks", {}), dict)
                    or not isinstance(saved.get("first_receipts", {}), dict)
                    or not isinstance(saved.get("first_outputs", {}), dict)):
                raise ValueError
            for record in saved.get("first_receipts", {}).values():
                if not isinstance(record, dict) or set(record) != {"revision", "receipt_sha256"}:
                    raise ValueError
            for record in saved.get("first_outputs", {}).values():
                if (not isinstance(record, dict) or set(record) != {"path", "produced_at", "time_source", "sha256", "bytes"}
                        or not isinstance(record["produced_at"], str)):
                    raise ValueError
                if datetime.fromisoformat(record["produced_at"]).tzinfo is None:
                    raise ValueError
            snapshots.append(saved)
        except FileNotFoundError:
            pass
        except (ValueError, OSError, RecursionError):
            faults[name] = f"通知紀錄讀取失敗 {name}"
            continue  # preserve the damaged file for diagnosis
        writable.append(path)
    if not writable:
        # Both copies are damaged. Preserve the originals before rebuilding.
        writable = [state_dir / "produce-state-backup.json"]
    previous = max(snapshots, key=lambda s: s.get("generation", 0),
                   default={"baseline": PRODUCE_BASELINE, "sent": {}})
    previous.setdefault("sent_deadlines", {})
    return previous, writable, faults


def _save_produce_state(state_dir, writable, previous, faults):
    saved_any = False
    had_error = False
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False, True
    for state_path in writable:
        try:
            if state_path.name in faults:
                if not stat.S_ISREG(state_path.lstat().st_mode):
                    continue
                os.replace(state_path, state_path.with_suffix(f".{time.time_ns()}.bad"))
                faults.pop(state_path.name, None)
            _save_json_state(state_path, previous)
            saved_any = True
        except OSError:
            had_error = True
    return saved_any, had_error


def _deadman_marker_read(marker_path):
    try:
        data = read_regular_json(marker_path, 64 * 1024)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, OSError, ValueError, RecursionError):
        return {}


def _deadman_dir_writable(deadman_dir):
    try:
        deadman_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryFile(dir=deadman_dir) as probe:
            probe.write(b"ok")
            probe.flush()
        return True
    except OSError:
        return False


def _save_deadman_marker(deadman_dir, marker_path, today):
    try:
        deadman_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temp = tempfile.mkstemp(prefix=f".{marker_path.name}-", dir=deadman_dir)
        try:
            os.chmod(temp, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(json.dumps({"date": today}, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, marker_path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
    except OSError:
        pass


def _scan_failure(exc):
    if isinstance(exc, _ScanFailed):
        if exc.timed_out:
            return "timeout", "逾時"
        if "Podcast SSD" in str(exc):
            return "storage", "SSD 或 registry 讀取失敗"
        if "registry" in str(exc):
            return "registry", "registry 格式錯誤或缺少應檢集數"
    return "worker", f"巡檢程序失敗（{type(exc).__name__}）"


def _preserved_grid(path, now, errors):
    """On scan failure, keep a fresh regular grid.json for readers without advancing checked_at."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        saved = read_regular_json(path, 16 * 1024 * 1024)
        if not isinstance(saved, dict) or saved.get("schema") != "jcv.podcast-grid/v1":
            return None
        episodes = saved.get("episodes")
        if (not isinstance(episodes, dict) or not episodes
                or not all(isinstance(ep, str) and isinstance(row, dict) and isinstance(row.get("cells"), dict)
                           for ep, row in episodes.items())):
            return None
        raw_checked = saved.get("checked_at")
        checked = parse_iso_utc(raw_checked)
        if checked is None:
            return None
        age = now.astimezone(timezone.utc) - checked
        if not (timedelta(0) <= age <= PRODUCE_GRID_MAX_AGE):
            return None
    except (FileNotFoundError, OSError, ValueError, TypeError, OverflowError, RecursionError):
        return None
    preserved = {
        "schema": "jcv.podcast-grid/v1",
        "checked_at": raw_checked,
        "last_attempt_at": now.isoformat(),
        "episodes": episodes,
    }
    if errors:
        preserved["errors"] = dict(errors)
    return preserved


def _produce_watch(config, state_dir, now, check_only, no_notify, dispatch):
    settings = config.get("produce_check", {})
    if isinstance(settings, dict) and settings.get("enabled") is False:
        return {"enabled": False}, []
    path = state_dir / "grid.json"
    report = {"path": str(path)}
    started = time.monotonic()
    previous, writable, faults = _produce_state(state_dir)
    feed_root = str(expand_path(settings.get("drive_feed_root") or DRIVE_FEED_ROOT)) if isinstance(settings, dict) else str(expand_path(DRIVE_FEED_ROOT))
    deadman_dir = expand_path(settings.get("deadman_state_dir") or DEADMAN_STATE_DIR) if isinstance(settings, dict) else expand_path(DEADMAN_STATE_DIR)
    scan_failed = False
    holidays = (settings.get("holidays") or settings.get("market_holidays")) if isinstance(settings, dict) else None
    try:
        grid = _run_scan(_produce_scan, PRODUCE_SCAN_SECONDS, root=PODCAST_ROOT, now=now,
                         deadlines=settings.get("deadlines", {}), baseline=previous["baseline"],
                         feed_root=feed_root, holidays=holidays)
        report["episodes"] = len(grid["episodes"])
        _record_first_outputs(grid, previous)
    except Exception as exc:
        scan_failed = True
        code, reason = _scan_failure(exc)
        faults[code] = reason
        grid = {"schema": "jcv.podcast-grid/v1", "checked_at": now.isoformat(), "episodes": {}}
    if faults:
        grid.setdefault("errors", {}).update(faults)
    if not check_only:
        disk_grid = grid
        if scan_failed:
            preserved = _preserved_grid(path, now, grid.get("errors"))
            if preserved is not None:
                disk_grid = preserved
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            _save_json_state(path, disk_grid)
        except OSError:
            grid.setdefault("errors", {})["write"] = "grid.json 無法寫入"
    if grid.get("errors"):
        report["error"] = "、".join(list(grid["errors"].values())[:5])
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    preflight_enabled = isinstance(settings, dict) and settings.get("preflight_enabled") is True
    issues, changes, change_deadlines = _produce_events(grid, previous, preflight_enabled)
    report["issue_count"] = len(issues)
    report["telegram"] = "none"
    if check_only or no_notify:
        if changes:
            report["telegram"] = "suppressed"
        changes = {}

    if not check_only:
        # Test-write state before sending per-item alerts so a read-only state_dir never spams every round.
        probe_state = dict(previous)
        saved_ok, had_err = _save_produce_state(state_dir, writable, probe_state, faults)
        if not saved_ok:
            report["state_error"] = "無法儲存通知紀錄"
            marker_path = deadman_dir / PRODUCE_STATE_ERROR_MARKER
            today = now.astimezone(TAIPEI_TZ).date().isoformat()
            if _deadman_marker_read(marker_path).get("date") != today and _deadman_dir_writable(deadman_dir):
                if no_notify:
                    report["telegram"] = "suppressed"
                else:
                    msg = "Podcast 產出巡檢（台北時間）\n通知紀錄存不進去，今天先不逐項通知"
                    try:
                        delivered, report["telegram"] = dispatch(msg)
                    except Exception:
                        delivered, report["telegram"] = False, "failed"
                    if delivered and report["telegram"] == "sent":
                        _save_deadman_marker(deadman_dir, marker_path, today)
            elif no_notify:
                report["telegram"] = "suppressed"
            return report, issues
        if had_err:
            report["state_error"] = "無法儲存通知紀錄"

    # Only mark lines actually delivered. A long backlog continues next round.
    if changes:
        text = "Podcast 產出巡檢（台北時間）"
        batch = {}
        for key, (value, line) in changes.items():
            if len(text) + 1 + len(line) > MAX_TELEGRAM_TEXT:
                break
            text += "\n" + line
            batch[key] = value
        try:
            delivered, report["telegram"] = dispatch(text)
        except Exception:
            delivered, report["telegram"] = False, "failed"
        if delivered and report["telegram"] == "sent":
            for key, value in batch.items():
                if value is None:
                    previous["sent"].pop(key, None)
                    previous["sent_deadlines"].pop(key, None)
                else:
                    previous["sent"][key] = value
                    if key in change_deadlines:
                        previous["sent_deadlines"][key] = change_deadlines[key]
    if not check_only:
        previous["generation"] = previous.get("generation", 0) + 1
        saved_ok, had_err = _save_produce_state(state_dir, writable, previous, faults)
        if had_err or not saved_ok:
            report["state_error"] = "無法儲存通知紀錄"
    return report, issues


BAND_STATE_SCHEMA = "jcv.prod-watch-bands/v2"
BAND_SCAN_SECONDS = 90
BAND_MIN_AGE_SECONDS = 30 * 60
BAND_DEFAULT_BUNDLES = ("/Volumes/T7 Shield/JCV-Projects.sparsebundle", "/Volumes/T7 Shield/JCV-Archive.sparsebundle")


def _band_scan(bundle, seen, now, zero=None, checked_at=None, rebuild_zero=False, scan_start=None, recheck=None):
    import runpy
    mod = runpy.run_path(str(Path(WORKER_SCRIPT).with_name("band_check.py")))
    try:
        if seen is None:
            return mod["scan_baseline"](bundle, scan_start=scan_start)
        if rebuild_zero:
            return mod["scan_upgrade"](
                bundle, seen, now,
                on_bad=lambda items: _checkpoint({"bad": items}),
                scan_start=scan_start,
            )
        return mod["scan"](
            bundle, seen, now,
            on_progress=lambda bad_items, cleared_items: _checkpoint({"bad": bad_items, "cleared": cleared_items}),
            zero=zero,
            checked_at=checked_at,
            recheck=recheck,
        )
    except OSError as exc:
        raise ValueError(f"{type(exc).__name__}: {exc.strerror or exc}") from None


def _band_checked_day(checked_at):
    try:
        return datetime.fromtimestamp(checked_at + BAND_MIN_AGE_SECONDS, tz=TAIPEI_TZ).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _band_has_valid_zero_meta(entry):
    if not isinstance(entry, dict):
        return False
    z, c = entry.get("zero"), entry.get("checked_at")
    return (
        isinstance(z, list)
        and all(isinstance(x, str) for x in z)
        and isinstance(c, (int, float))
        and not isinstance(c, bool)
        and math.isfinite(c)
        and _band_checked_day(c) is not None
    )


def _band_valid_recheck(entry):
    raw = entry.get("recheck") if isinstance(entry, dict) else None
    if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
        return list(raw)
    return []


def _band_natural_count(entry):
    val = entry.get("natural_count") if isinstance(entry, dict) else 0
    return val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else 0


def _band_needs_scan_today(entry, today):
    return (
        entry is None
        or entry.get("day") != today
        or entry.get("manual_day") == today
        or not _band_has_valid_zero_meta(entry)
        or _band_checked_day(entry["checked_at"]) != today
    )


def _load_band_state(path):
    empty = {"schema": BAND_STATE_SCHEMA, "bundles": {}, "pending_error_day": {}}
    try:
        doc = read_regular_json(path, max_bytes=32 * 1024 * 1024)
    except FileNotFoundError:
        return empty, "ok"
    except OSError as exc:
        return empty, f"read_error:{type(exc).__name__}"
    except (UnicodeDecodeError, ValueError, RecursionError):
        return empty, "corrupt"
    if not isinstance(doc, dict) or doc.get("schema") != BAND_STATE_SCHEMA:
        return empty, "corrupt"
    bundles, ped = doc.get("bundles"), doc.get("pending_error_day", {})
    if not isinstance(bundles, dict) or not isinstance(ped, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in ped.items()
    ):
        return empty, "corrupt"
    for key, e in bundles.items():
        if not (isinstance(key, str) and isinstance(e, dict)
                and all(isinstance(e.get(f), list) and all(isinstance(x, str) for x in e[f]) for f in ("seen", "bad", "told"))
                and all(e.get(f) is None or isinstance(e.get(f), str) for f in ("day", "error_day", "manual_day"))):
            return empty, "corrupt"
    return {"schema": BAND_STATE_SCHEMA, "bundles": bundles, "pending_error_day": ped}, "ok"


def _band_config_bundles(config):
    raw = config.get("band_check")
    if "band_check" not in config or (isinstance(raw, dict) and "bundles" not in raw):
        return list(BAND_DEFAULT_BUNDLES), None
    if isinstance(raw, dict) and isinstance(raw["bundles"], list) and all(isinstance(p, str) and p.strip() for p in raw["bundles"]):
        return [os.path.normpath(p.strip()) for p in raw["bundles"]], None
    return list(BAND_DEFAULT_BUNDLES), "band_check.bundles 設定型別不對，改用預設"


def _band_bundle_summary(entry, err):
    info = {
        "seen_count": len(entry["seen"]) if entry else 0,
        "bad_count": len(entry["bad"]) if entry else 0,
        "natural_count": _band_natural_count(entry),
        "day": entry.get("day") if entry else None,
        "error": err,
    }
    if entry is not None and "manual_day" in entry:
        info["manual_day"] = entry["manual_day"]
    return info


def _read_band_report(config, state_dir):
    bundles, cfg_error = _band_config_bundles(config)
    if not bundles:
        return {"bundles": {}}
    state_path = state_dir / "bands.json"
    report = {"path": str(state_path), "bundles": {}}
    if cfg_error:
        report["config_error"] = cfg_error
    state, load_status = _load_band_state(state_path)
    if load_status.startswith("read_error:"):
        return {**report, "error": f"bands.json 暫時讀不到（{load_status.split(':', 1)[1]}）"}
    if load_status == "corrupt":
        return {**report, "error": "bands.json 格式壞掉"}
    for bpath in bundles:
        bname = Path(bpath).name.removesuffix(".sparsebundle")
        report["bundles"][bname] = _band_bundle_summary(state["bundles"].get(bpath), None)
    return report


def _band_watch(config, state_dir, now, check_only, no_notify, dispatch, real_clock=False):
    bundles, cfg_error = _band_config_bundles(config)
    if not bundles:
        return {"bundles": {}}
    state_path, now_tw = state_dir / "bands.json", now.astimezone(TAIPEI_TZ)
    today = now_tw.date().isoformat()
    report = {"path": str(state_path), "bundles": {}}
    if cfg_error:
        report["config_error"] = cfg_error
    state, load_status = _load_band_state(state_path)
    if load_status.startswith("read_error:"):
        return {**report, "error": f"bands.json 暫時讀不到（{load_status.split(':', 1)[1]}）"}
    corrupt = load_status == "corrupt"
    if corrupt and not check_only:
        if now_tw.hour < 7:
            return {**report, "error": "狀態檔壞掉，待 07:00 重建基準"}
        try:
            os.replace(state_path, state_path.with_name(f"bands.{time.time_ns()}.bad"))
        except OSError as exc:
            return {**report, "state_error": f"無法封存壞狀態檔（{type(exc).__name__}）"}

    def save():
        if check_only:
            return True
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            _save_json_state(state_path, state)
            return True
        except OSError as exc:
            report["state_error"] = f"bands.json 無法寫入（{type(exc).__name__}）"
            return False

    def send(text):
        try:
            return not (check_only or no_notify) and (lambda d, s: bool(d and s == "sent"))(*dispatch(text))
        except Exception:
            return False

    new_checked_at = now.timestamp() - BAND_MIN_AGE_SECONDS
    for bpath in bundles:
        bname, entry = Path(bpath).name.removesuffix(".sparsebundle"), state["bundles"].get(bpath)
        err, save_ok = None, True
        if entry is None and (check_only or now_tw.hour >= 7):
            try:
                scan_start = utc_now().timestamp() if real_clock else now.timestamp()
                res = _run_scan(_band_scan, BAND_SCAN_SECONDS, bundle=bpath, seen=None, now=now, scan_start=scan_start)
                unck = res.get("unchecked") or []
                if unck:
                    u0 = unck[0]
                    err = f"{len(unck)} 段沒判到（{u0['band']}：{u0['reason']}）"
                else:
                    entry = {
                        "seen": list(res["full"]),
                        "zero": list(res.get("zero", [])),
                        "bad": [],
                        "told": [],
                        "recheck": [],
                        "natural_count": 0,
                        "day": today,
                        "checked_at": new_checked_at,
                        "error_day": state["pending_error_day"].get(bpath),
                    }
                    state["bundles"][bpath] = entry
                    save_ok = save()
                    if not save_ok:
                        state["bundles"].pop(bpath, None)
                        entry = None
                    elif not check_only:
                        state["pending_error_day"].pop(bpath, None)
                        if not no_notify and not send(f"{'外接碟檢查紀錄壞掉，重新建立基準' if corrupt else '外接碟檢查建立基準'}：{bname} {len(entry['seen'])} 段"):
                            report["notify_error"] = f"{bname} 基準通知送出失敗"
            except _ScanFailed as exc:
                err = "逾時" if exc.timed_out else str(exc)
        elif entry is not None and (check_only or (now_tw.hour >= 7 and _band_needs_scan_today(entry, today))):
            rebuild_zero = not _band_has_valid_zero_meta(entry)
            existing_recheck = _band_valid_recheck(entry)
            last_scan_day = _band_checked_day(entry["checked_at"]) if not rebuild_zero else entry.get("day")
            same_day = last_scan_day == today
            try:
                if rebuild_zero:
                    scan_start = utc_now().timestamp() if real_clock else now.timestamp()
                    res = _run_scan(
                        _band_scan, BAND_SCAN_SECONDS, bundle=bpath, seen=entry["seen"], now=now,
                        rebuild_zero=True, scan_start=scan_start,
                    )
                else:
                    res = _run_scan(
                        _band_scan, BAND_SCAN_SECONDS, bundle=bpath, seen=entry["seen"], now=now,
                        zero=entry["zero"], checked_at=entry["checked_at"],
                        recheck=[] if same_day else existing_recheck,
                    )
                unck = res.get("unchecked") or []
                res_natural = res.get("natural") or []
                res_recheck = res.get("recheck") or []
                entry["bad"] = sorted(set(entry["bad"]) | set(res["bad"]))
                if unck:
                    entry["seen"] = sorted(set(entry["seen"]) | set(res["bad"]))
                    if not rebuild_zero:
                        entry["zero"] = sorted(set(entry["zero"]) - set(res["good"]) - set(res["bad"]))
                    u0 = unck[0]
                    err = f"{len(unck)} 段沒判到（{u0['band']}：{u0['reason']}）"
                else:
                    entry["seen"] = sorted(set(entry["seen"]) | set(res["good"]) | set(res_natural) | set(res["bad"]))
                    if rebuild_zero:
                        entry["zero"] = sorted(set(res.get("zero", [])) - set(entry["bad"]))
                    else:
                        entry["zero"] = sorted(set(entry["zero"]) - set(res["good"]) - set(res["bad"]))
                    if same_day:
                        entry["recheck"] = sorted((set(existing_recheck) | set(res_recheck)) - set(res["bad"]))
                    else:
                        entry["recheck"] = sorted(set(res_recheck))
                    entry["natural_count"] = len(res_natural)
                    entry["checked_at"] = new_checked_at
                    entry["day"] = today
                    entry.pop("manual_day", None)
                save_ok = save()
            except _ScanFailed as exc:
                err = "逾時" if exc.timed_out else str(exc)
                partial = exc.partial if isinstance(exc.partial, dict) else {}
                pb = [x for x in (partial.get("bad") if isinstance(partial.get("bad"), list) else ()) if isinstance(x, str)]
                pc = [x for x in (partial.get("cleared") if isinstance(partial.get("cleared"), list) else ()) if isinstance(x, str)]
                if pb or (pc and not rebuild_zero):
                    if pb:
                        entry["seen"] = sorted(set(entry["seen"]) | set(pb))
                        entry["bad"] = sorted(set(entry["bad"]) | set(pb))
                    if not rebuild_zero:
                        entry["zero"] = sorted(set(entry["zero"]) - set(pb) - set(pc))
                    save_ok = save()
        if not check_only and not no_notify and save_ok and entry is not None:
            unsent = sorted(set(entry["bad"]) - set(entry["told"]))
            if unsent and save():
                if send(
                    f"外接碟 {bname} 有 {len(unsent)} 段尾巴變成 0，可能有檔案寫壞：{'、'.join(unsent[:5])}。先不要刪原件，叫 t8 查是哪個檔。"
                ):
                    entry["told"] = sorted(set(entry["told"]) | set(unsent))
                    save()
                else:
                    report["notify_error"] = f"{bname} 壞段通知送出失敗"
        if not check_only and not no_notify and save_ok and now_tw.hour >= 12:
            err_day = entry.get("error_day") if entry is not None else state["pending_error_day"].get(bpath)
            if _band_needs_scan_today(entry, today) and err_day != today and save() and send(
                f"外接碟檢查今天還沒查成：{bname}，{err or '尚未完成'}"
            ):
                (entry if entry is not None else state["pending_error_day"])["error_day" if entry is not None else bpath] = today
                save()
        report["bundles"][bname] = _band_bundle_summary(entry, err)
    return report


FEED_OFFLOAD_RUNS, FEED_OFFLOAD_MOUNT, FEED_OFFLOAD_SECONDS = "~/.local/state/jcv-podcast/drive-feed/runs", "/Volumes/JCV-Projects", 240
FEED_OFFLOAD_DEST = "/Volumes/JCV-Projects/offload/podcast-feed-runs"
FEED_OFFLOAD_MAX_PENDING_MISMATCH = 50


def _format_pending_mismatch_message(pending):
    items = list(pending.items())
    if len(items) == 1:
        key, day = items[0]
        return f"放料暫存搬去外接碟後核對不對：{key}（{day} 發現）。已經停下來，沒有再刪。叫 t8 看。"
    lines = ["放料暫存搬去外接碟後核對不對："]
    lines.extend(f"- {key}（{day} 發現）" for key, day in items)
    lines.append("已經停下來，沒有再刪。叫 t8 看。")
    return "\n".join(lines)


def _feed_offload_scan(runs, dest, now, mount=FEED_OFFLOAD_MOUNT, feed_state=None, copied_today=False, deleted_today=False, skip_runs=()):
    import runpy
    try:
        return runpy.run_path(str(Path(WORKER_SCRIPT).with_name("feed_offload.py")))["step"](runs, dest, now, mount=mount, feed_state=feed_state, copied_today=copied_today, deleted_today=deleted_today, skip_runs=skip_runs)
    except OSError as exc:
        raise ValueError(f"{type(exc).__name__}: {exc.strerror or exc}") from None


def _feed_offload_watch(config, state_dir, now, check_only, no_notify, dispatch):
    if config.get("feed_offload") is False:
        return {"enabled": False}
    state_path, now_tw = state_dir / "feed-offload.json", now.astimezone(TAIPEI_TZ)
    today = now_tw.date().isoformat()
    try:
        raw = read_regular_json(state_path)
        raw = raw if isinstance(raw, dict) else {}
    except (FileNotFoundError, OSError, ValueError, UnicodeDecodeError):
        raw = {}

    def vday(val):
        try:
            return val if isinstance(val, str) and date.fromisoformat(val).isoformat() == val else None
        except ValueError:
            return None

    bad_day = vday(raw.get("bad_runs_day"))
    told_mismatch = [k for k in (raw.get("told_mismatch") if isinstance(raw.get("told_mismatch"), list) else ()) if isinstance(k, str)]
    raw_pending = raw.get("pending_mismatch")
    pending_mismatch = {}
    if isinstance(raw_pending, dict):
        for pkey, pday in raw_pending.items():
            valid_day = vday(pday)
            if (
                isinstance(pkey, str)
                and pkey
                and valid_day
                and pkey not in told_mismatch
                and len(pending_mismatch) < FEED_OFFLOAD_MAX_PENDING_MISMATCH
            ):
                pending_mismatch[pkey] = valid_day
    state = {
        "done_day": vday(raw.get("done_day")), "copied_day": vday(raw.get("copied_day")), "deleted_day": vday(raw.get("deleted_day")),
        "bad_runs_day": today, "bad_runs": [r for r in (raw.get("bad_runs") if bad_day == today and isinstance(raw.get("bad_runs"), list) else ()) if isinstance(r, str)],
        "stalled_days": [d for d in (raw.get("stalled_days") if isinstance(raw.get("stalled_days"), list) else ()) if vday(d)],
        "told_stalled": vday(raw.get("told_stalled")),
        "told_mismatch": told_mismatch,
        "pending_mismatch": pending_mismatch,
        "last_summary": raw.get("last_summary") if isinstance(raw.get("last_summary"), str) else None,
    }
    if check_only:
        return {"path": str(state_path), "status": "check_only", "summary": state["last_summary"]}
    def send(text):
        try: return not no_notify and (lambda d, s: bool(d and s == "sent"))(*dispatch(text))
        except Exception: return False
    retry_state_error = None
    if state["pending_mismatch"] and not no_notify:
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            _save_json_state(state_path, state)
        except OSError as exc:
            retry_state_error = type(exc).__name__
        else:
            if send(_format_pending_mismatch_message(state["pending_mismatch"])):
                for pkey in state["pending_mismatch"]:
                    if pkey not in state["told_mismatch"]:
                        state["told_mismatch"].append(pkey)
                state["pending_mismatch"] = {}
                try:
                    state_dir.mkdir(parents=True, exist_ok=True)
                    _save_json_state(state_path, state)
                except OSError as exc:
                    retry_state_error = type(exc).__name__
    skip = "outside_window" if not ((4, 15) <= (now_tw.hour, now_tw.minute) <= (5, 30)) else "done_today" if state["done_day"] == today else None
    if skip:
        out = {"path": str(state_path), "status": skip, "summary": state["last_summary"]}
        if retry_state_error:
            out["state_error"] = retry_state_error
        return out
    def stall(reason):
        days = state["stalled_days"]
        if not days or days[-1] != today:
            days.append(today) if days and (date.fromisoformat(today) - date.fromisoformat(days[-1])).days == 1 else state.update(stalled_days=[today], told_stalled=None)
        if len(state["stalled_days"]) >= 3 and not state["told_stalled"] and send(f"放料暫存三天沒搬成：{reason}。內碟會慢慢變滿，叫 t8 看。"):
            state["told_stalled"] = today
    try:
        res = _run_scan(_feed_offload_scan, FEED_OFFLOAD_SECONDS, runs=os.path.expanduser(FEED_OFFLOAD_RUNS), dest=FEED_OFFLOAD_DEST, now=now, mount=FEED_OFFLOAD_MOUNT, copied_today=state["copied_day"] == today, deleted_today=state["deleted_day"] == today, skip_runs=state["bad_runs"])
    except _ScanFailed as exc:
        res = {"action": "error", "reason": "逾時" if exc.timed_out else str(exc)}
    act = res.get("action")
    if act in ("copy", "delete"):
        summary = f"{res['run']} {'抄' if act == 'copy' else '刪'} {res['files']} 檔 {_format_size_bytes(res['bytes'])} {res['seconds']:.1f}s"
        state.update({f"{'copied' if act == 'copy' else 'deleted'}_day": today, "last_summary": summary})
        if not state["bad_runs"]:
            state.update(stalled_days=[], told_stalled=None)
        res = {**res, "summary": summary}
    elif act in ("idle", "wait_next_day"):
        state["done_day"] = today
        if not state["bad_runs"]:
            state.update(stalled_days=[], told_stalled=None)
    elif act == "mismatch":
        key = f"{res.get('run', '')}/{res.get('file', '')}"
        if res.get("run") and res["run"] not in state["bad_runs"]:
            state["bad_runs"].append(res["run"])
        if key not in state["told_mismatch"] and key not in state["pending_mismatch"]:
            if send(f"放料暫存搬去外接碟後核對不對：{key}。已經停下來，沒有再刪。叫 t8 看。"):
                state["told_mismatch"].append(key)
            elif len(state["pending_mismatch"]) < FEED_OFFLOAD_MAX_PENDING_MISMATCH:
                state["pending_mismatch"][key] = today
        stall(res.get("reason") or f"{key} 核對不對")
    else:
        stall(res.get("reason") or act)
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        _save_json_state(state_path, state)
    except OSError as exc:
        res = {**res, "state_error": type(exc).__name__}
    if retry_state_error and "state_error" not in res:
        res = {**res, "state_error": retry_state_error}
    return res


def run_bands_only(config, now=None, check_only=False, no_notify=False, telegram_sender=None):
    if telegram_sender is None:
        telegram_sender = send_telegram
    now_was_none = now is None
    now = now or utc_now()
    host_label = config.get("host_label", "mac-mini")
    state_dir = expand_path(config.get("state_dir", "~/Library/Logs/jiucai-disk-watch"))
    tg_cfg = config.get("telegram", {})
    tg_env = read_telegram_env(tg_cfg.get("env_file", "~/.config/jcv/portfolio-dashboard/portfolio-runtime.env"))
    try:
        band_report = _band_watch(
            config, state_dir, now, check_only, no_notify,
            lambda text: _dispatch_telegram(tg_env, tg_cfg, text, telegram_sender),
            real_clock=now_was_none,
        )
    except Exception as exc:  # noqa: BLE001
        band_report = {"bundles": {}, "error": f"{type(exc).__name__}: {exc}"}
    today = now.astimezone(TAIPEI_TZ).date().isoformat()
    bundles_report = band_report.get("bundles")
    ok = (
        not band_report.get("error")
        and not band_report.get("state_error")
        and not band_report.get("config_error")
        and not band_report.get("notify_error")
        and isinstance(bundles_report, dict)
        and all(
            isinstance(info, dict) and info.get("day") == today and info.get("manual_day") != today and not info.get("error")
            for info in bundles_report.values()
        )
    )
    return {
        "schema": "jcv.prod-watch-bands-run/v1",
        "host": host_label,
        "at_utc": format_iso_utc(now),
        "ok": ok,
        "band_check": band_report,
    }


def run_once(
    config,
    now=None,
    check_only=False,
    no_notify=False,
    uid=None,
    run_cmd=None,
    statvfs_fn=os.statvfs,
    ismount_fn=os.path.ismount,
    exists_fn=os.path.exists,
    connection_factory=None,
    telegram_sender=send_telegram,
    osascript_sender=send_osascript,
    sample_caches_fn=sample_caches,
    monotonic_fn=time.monotonic,
    hc_run_cmd=None,
    core_running_fn=None,
):
    now_was_none = now is None
    now = now or utc_now()
    host_label = config.get("host_label", "mac-mini")
    state_dir = expand_path(config.get("state_dir", "~/Library/Logs/jiucai-disk-watch"))
    sample_state_path = state_dir / "latest.json"
    sample_log_path = state_dir / "samples.jsonl"
    watch_state_path = state_dir / "prod-watch-state.json"

    prev_sample, prev_sample_err = read_previous_sample(sample_state_path)
    history, skipped = read_history(sample_log_path)
    if prev_sample_err:
        skipped.append(prev_sample_err)
    prev_state, prev_state_err = load_watch_state(watch_state_path)
    if prev_state_err:
        skipped.append(prev_state_err)

    disk_report, disk_issues = check_disk(
        config,
        prev_sample,
        history,
        now,
        statvfs_fn=statvfs_fn,
        ismount_fn=ismount_fn,
        exists_fn=exists_fn,
        sample_caches_fn=sample_caches_fn,
    )
    launchd_report, launchd_issues, new_keepalive_runs = check_launchd(
        config,
        prev_state.get("keepalive_runs", {}),
        uid=uid,
        run_cmd=run_cmd,
    )
    http_report, http_issues = check_http(config, connection_factory=connection_factory)
    try:
        imap_report, imap_issues = _run_scan(
            check_imap, IMAP_SCAN_SECONDS, config=config, launchd_report=launchd_report, now=now,
            state_dir=state_dir,
        )
    except _ScanFailed as exc:
        imap_report = {"error": str(exc)}
        imap_issues = [make_issue("imap:scan_error", "imap", "IMAP 巡檢未完成", str(exc))]
    # 同一輪失敗只通知一次；沿用 launchd 的告警鍵、節流與復原紀錄。
    backup = imap_report.get("backup", {})
    if backup.get("reasonCode"):
        for issue in launchd_issues:
            if issue["key"] == f"launchd:{backup['label']}:exit_nonzero":
                issue["summary"] += f" {backup['reasonCode']}"
                issue["detail"] += f", reasonCode={backup['reasonCode']}"
                imap_issues = [item for item in imap_issues if item["key"] != "imap:backup:failed"]
                break
    attempt_cache = imap_report.pop("_attempt_cache", None)

    try:
        hygiene_report, hygiene_issues, next_hygiene_state, hygiene_skipped = check_hygiene(
            config,
            state_dir,
            utc_now() if now_was_none else now,
            check_only=check_only,
            monotonic_fn=monotonic_fn,
            prev_active_issues=prev_state.get("active_issues", {}),
            statvfs_fn=statvfs_fn,
            ismount_fn=ismount_fn,
        )
        if hygiene_skipped:
            skipped.extend(hygiene_skipped)
    except Exception as exc:  # noqa: BLE001
        hygiene_issues = _issues_from_active(prev_state.get("active_issues", {}))
        hygiene_issues.append(
            make_issue(
                "hygiene:config_error",
                "hygiene",
                f"內碟整潔巡檢設定或執行失敗 ({type(exc).__name__})",
                f"check_hygiene failed: {type(exc).__name__}: {exc}",
            )
        )
        hygiene_report = {
            "cached": False,
            "incomplete": True,
            "timed_out": False,
            "elapsed_seconds": 0.0,
            "checked_at_utc": format_iso_utc(now),
            "error_count": 1,
            "errors": [f"hygiene: {type(exc).__name__}"],
        }
        next_hygiene_state = None
    try:
        ws_now = utc_now() if now_was_none else now
        ws_plan = detect_worker_stuck(
            config,
            state_dir,
            ws_now,
            check_only=check_only,
            no_notify=no_notify,
            monotonic_fn=monotonic_fn,
            hc_run_cmd=hc_run_cmd,
            core_running_fn=core_running_fn,
        )
        if ws_plan is not None:
            if ws_plan["skipped"]:
                skipped.extend(ws_plan["skipped"])
            ws_issues = ws_plan["issues"]
        else:
            ws_issues = []
    except Exception as exc:  # noqa: BLE001
        ws_plan = None
        ws_issues = [
            make_issue(
                "worker_stuck:check_failed",
                "worker_stuck",
                f"施工終端卡住巡檢設定或執行失敗 ({type(exc).__name__})",
                f"detect_worker_stuck failed: {type(exc).__name__}: {exc}",
            )
        ]
    report_skipped(skipped)

    all_issues = disk_issues + launchd_issues + http_issues + imap_issues + hygiene_issues + ws_issues
    issue_count = _alert_count(all_issues)

    tg_cfg = config.get("telegram", {})
    tg_env = read_telegram_env(tg_cfg.get("env_file", "~/.config/jcv/portfolio-dashboard/portfolio-runtime.env"))

    produce, produce_issues = _produce_watch(
        config, state_dir, utc_now() if now_was_none else now, check_only, no_notify,
        lambda text: _dispatch_telegram(tg_env, tg_cfg, text, telegram_sender),
    )
    try:
        band_report = _read_band_report(config, state_dir)
    except Exception as exc:  # noqa: BLE001
        band_report = {"bundles": {}, "error": f"{type(exc).__name__}: {exc}"}
    try:
        feed_offload_report = _feed_offload_watch(
            config, state_dir, utc_now() if now_was_none else now, check_only, no_notify,
            lambda text: _dispatch_telegram(tg_env, tg_cfg, text, telegram_sender),
        )
    except Exception as exc:  # noqa: BLE001
        feed_offload_report = {"error": f"{type(exc).__name__}: {exc}"}
    # Podcast notifications have a lifetime per cell, independent of the
    # repeating host-alert throttle. Do not feed them into both channels.
    issue_count += len(produce_issues)
    if check_only:
        check_result = {
            "schema": "jcv.prod-watch-check/v1",
            "host": host_label,
            "at_utc": format_iso_utc(now),
            "ok": issue_count == 0,
            "issue_count": issue_count,
            "issues": all_issues + produce_issues,
            "produce_check": produce,
            "band_check": band_report,
            "feed_offload": feed_offload_report,
            "disk": {
                "volumes": disk_report["volumes"],
                "sample": disk_report["sample"],
            },
            "launchd": launchd_report,
            "http": http_report,
            "imap": imap_report,
            "telegram": {
                "enabled": tg_env["enabled"],
                "env_exists": tg_env["env_exists"],
                "credentials_present": len(tg_env["missing_keys"]) == 0,
                "missing_keys": tg_env["missing_keys"],
            },
            "skipped_records": len(skipped),
        }
        if hygiene_report is not None:
            check_result["hygiene"] = hygiene_report
        if ws_plan is not None:
            check_result["worker_stuck"] = ws_plan["report"]
        _, check_unmeasured_sources = _collect_measurement_failures(
            prev_state.get("active_issues", {}),
            disk_report,
            launchd_report,
            http_report,
            imap_report,
            hygiene_report,
            ws_plan,
            ws_issues,
        )
        if isinstance(produce, dict) and (produce.get("error") or produce.get("state_error")):
            check_unmeasured_sources.append("produce_check")
        if isinstance(band_report, dict) and band_report.get("error"):
            check_unmeasured_sources.append("band_check")
        if isinstance(feed_offload_report, dict) and (
            feed_offload_report.get("action") == "error"
            or feed_offload_report.get("error")
            or feed_offload_report.get("state_error")
        ):
            check_unmeasured_sources.append("feed_offload")
        if check_unmeasured_sources:
            check_result["unmeasured"] = check_unmeasured_sources
        return check_result

    # A missing measurement supplies no evidence that an earlier alert cleared.
    # Do not notify (or lose) those keys until the next actual measurement.
    unmeasured, unmeasured_sources = _collect_measurement_failures(
        prev_state.get("active_issues", {}),
        disk_report,
        launchd_report,
        http_report,
        imap_report,
        hygiene_report,
        ws_plan,
        ws_issues,
    )
    if isinstance(produce, dict) and (produce.get("error") or produce.get("state_error")):
        unmeasured_sources.append("produce_check")
    if isinstance(band_report, dict) and band_report.get("error"):
        unmeasured_sources.append("band_check")
    if isinstance(feed_offload_report, dict) and (
        feed_offload_report.get("action") == "error"
        or feed_offload_report.get("error")
        or feed_offload_report.get("state_error")
    ):
        unmeasured_sources.append("feed_offload")

    alerting_cfg = config.get("alerting", {})
    throttle_seconds = float(alerting_cfg.get("throttle_seconds", 21600))
    desktop_enabled = bool(alerting_cfg.get("desktop_notify", True))

    if hygiene_report is not None:
        hygiene_throttle_seconds = _parse_hygiene_throttle_seconds(config.get("hygiene"), strict=False)
        prev_hyg_state, _ = load_hygiene_state(state_dir / "hygiene-state.json")
        if prev_hyg_state is not None:
            hyg_last_notified = _valid_last_notified_map(prev_hyg_state.get("last_notified_by_key"))
        else:
            hyg_last_notified = _seed_hygiene_notified_from_active(prev_state.get("active_issues", {}))
        alerts_to_send, recoveries_to_send = evaluate_notifications(
            prev_state,
            all_issues,
            now,
            throttle_seconds,
            hygiene_throttle_seconds=hygiene_throttle_seconds,
            hygiene_last_notified=hyg_last_notified,
        )
    else:
        hygiene_throttle_seconds = None
        prev_hyg_state = None
        hyg_last_notified = {}
        alerts_to_send, recoveries_to_send = evaluate_notifications(
            prev_state, all_issues, now, throttle_seconds
        )

    unmeasured.intersection_update(prev_state["active_issues"])
    recoveries_to_send = [item for item in recoveries_to_send if item["key"] not in unmeasured]
    tg_alert_status = "none"
    tg_recovery_status = "none"
    delivered_alerts = False
    delivered_recoveries = False

    if no_notify:
        tg_alert_status = "suppressed" if alerts_to_send else "none"
        tg_recovery_status = "suppressed" if recoveries_to_send else "none"
    else:
        if alerts_to_send:
            alert_text = format_alert_message(host_label, now, alerts_to_send, _alert_count(all_issues))
            delivered_alerts, tg_alert_status = _dispatch_telegram(
                tg_env, tg_cfg, alert_text, telegram_sender
            )
            if desktop_enabled:
                title = f"{host_label} 正式機告警" if _alert_count(alerts_to_send) else f"[資訊] {host_label} 正式機巡檢資訊"
                osascript_sender(
                    title,
                    "；".join(item["summary"] for item in alerts_to_send[:3]),
                )

        if recoveries_to_send:
            rec_text = format_recovery_message(host_label, now, recoveries_to_send)
            delivered_recoveries, tg_recovery_status = _dispatch_telegram(
                tg_env, tg_cfg, rec_text, telegram_sender
            )
            if desktop_enabled:
                osascript_sender(
                    f"{host_label} 正式機恢復",
                    "；".join(item["summary"] for item in recoveries_to_send[:3]),
                )

    if hygiene_report is not None and not no_notify and delivered_alerts:
        delivered_hyg_keys = [item["key"] for item in alerts_to_send if item["key"].startswith("hygiene:")]
        if delivered_hyg_keys:
            now_iso = format_iso_utc(now)
            updated_notified = _merge_last_notified_maps(
                hyg_last_notified,
                {k: now_iso for k in delivered_hyg_keys},
            )
            keep_seconds = max(hygiene_throttle_seconds, DEFAULT_HYGIENE_THROTTLE_SECONDS) * 2.0
            updated_notified = _prune_last_notified_map(updated_notified, now, keep_seconds)
            if next_hygiene_state is not None:
                next_hygiene_state["last_notified_by_key"] = updated_notified
            elif prev_hyg_state is not None:
                next_hygiene_state = dict(prev_hyg_state)
                next_hygiene_state["last_notified_by_key"] = updated_notified
            else:
                next_hygiene_state = {
                    "schema": HYGIENE_STATE_SCHEMA,
                    "last_notified_by_key": updated_notified,
                }

    next_state = apply_delivery_outcome(
        prev_state,
        all_issues,
        alerts_to_send,
        recoveries_to_send,
        new_keepalive_runs,
        now,
        delivered_alerts,
        delivered_recoveries,
    )

    for key in unmeasured:
        next_state["active_issues"].setdefault(key, prev_state["active_issues"][key])

    # On a full disk state writes may fail; alerts above were already attempted.
    if imap_report.get("error"):
        disk_report["sample"]["imap"] = {"error": imap_report["error"]}
    if unmeasured_sources:
        disk_report["sample"]["unmeasured"] = unmeasured_sources
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        disk_report["sample"]["produce_check"] = produce
        disk_report["sample"]["band_check"] = band_report
        disk_report["sample"]["feed_offload"] = feed_offload_report
        append_sample(sample_log_path, disk_report["sample"])
        temp_sample = sample_state_path.with_suffix(".tmp")
        temp_sample.write_text(json.dumps(disk_report["sample"], ensure_ascii=False) + "\n", encoding="utf-8")
        temp_sample.replace(sample_state_path)
        save_watch_state(watch_state_path, next_state)
        if next_hygiene_state is not None:
            save_hygiene_state(state_dir / "hygiene-state.json", next_hygiene_state)
        if attempt_cache is not None:
            _save_json_state(state_dir / IMAP_ATTEMPT_CACHE, attempt_cache)
    except OSError as exc:
        print(f"prod-watch: could not record state: {type(exc).__name__}", file=sys.stderr)

    ws_run_report = None
    if ws_plan is not None:
        try:
            ws_notify_now = utc_now() if now_was_none else now
            ws_run_report = notify_worker_stuck(
                ws_plan,
                ws_notify_now,
                check_only=check_only,
                no_notify=no_notify,
                monotonic_fn=monotonic_fn,
                hc_run_cmd=hc_run_cmd,
            )
        except Exception as exc:  # noqa: BLE001
            ws_run_report = {
                **ws_plan["report"],
                "incomplete": True,
                "error_count": ws_plan["report"]["error_count"] + 1,
                "errors": (ws_plan["report"]["errors"] + [f"notify_{type(exc).__name__}"])[:WORKER_STUCK_MAX_ERRORS],
            }

    data_vol = disk_report["volumes"][0] if disk_report["volumes"] else {}
    run_result = {
        "schema": "jcv.prod-watch-run/v1",
        "host": host_label,
        "at_utc": format_iso_utc(now),
        "ok": issue_count == 0,
        "free_gib": data_vol.get("avail_gib"),
        "used_pct": data_vol.get("used_pct"),
        "issue_count": issue_count,
        "issues": [item["key"] for item in all_issues + produce_issues],
        "produce_check": produce,
        "band_check": band_report,
        "feed_offload": feed_offload_report,
        "alerts_due": [item["key"] for item in alerts_to_send],
        "recoveries_due": [item["key"] for item in recoveries_to_send],
        "telegram": {
            "enabled": tg_env["enabled"],
            "alert_status": tg_alert_status,
            "recovery_status": tg_recovery_status,
        },
        "skipped_records": len(skipped),
    }
    if disk_report["sample"].get("cache_error"):
        run_result["cache_error"] = disk_report["sample"]["cache_error"]
    if unmeasured_sources:
        run_result["unmeasured"] = unmeasured_sources
    if imap_report.get("error"):
        run_result["imap"] = disk_report["sample"]["imap"]
    if imap_report.get("skipped_paths"):
        run_result["imap_skipped_paths"] = imap_report["skipped_paths"]
    if disk_report["sample"].get("skipped_paths"):
        run_result["cache_skipped_paths"] = disk_report["sample"]["skipped_paths"]
    if hygiene_report is not None:
        run_result["hygiene"] = {
            "cached": hygiene_report["cached"],
            "incomplete": hygiene_report["incomplete"],
            "elapsed_seconds": hygiene_report.get("elapsed_seconds"),
            "error_count": hygiene_report.get("error_count", 0),
            "errors": hygiene_report.get("errors", [])[:5],
            "unexpected_repos": len(hygiene_report.get("repos", {}).get("unexpected", [])),
            "known_repos": len(hygiene_report.get("repos", {}).get("known", [])),
        }
        for name in ("auto_clean", "auto_clean_extra", "growth_watch", "skipped_paths", "timed_out", "last_path"):
            if name in hygiene_report:
                run_result["hygiene"][name] = hygiene_report[name]
    if ws_run_report is not None:
        run_result["worker_stuck"] = ws_run_report
    return run_result


def report_skipped(skipped):
    if skipped:
        shown = ", ".join(skipped[:5]) + (" ..." if len(skipped) > 5 else "")
        print(f"prod-watch: skipped {len(skipped)} unusable record(s): {shown}", file=sys.stderr)


def check_health(config_path):
    """Probe CD startup without running any of the scheduled inspections."""
    result = {
        "schema": "jcv.prod-watch-check/v1",
        "mode": "health",
        "at_utc": format_iso_utc(utc_now()),
        "ok": False,
        "skipped": [
            "history", "disk", "sample_caches", "launchd", "http", "imap",
            "hygiene", "growth_watch", "auto_clean", "worker_stuck", "band_check", "feed_offload", "telegram", "notifications",
        ],
    }
    try:
        config = load_config(config_path)
        if config.get("schema") != "jcv.prod-watch-config/v1":
            raise ValueError("invalid config schema")
        raw = config.get("state_dir", "~/Library/Logs/jiucai-disk-watch")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("invalid state_dir")
        state_dir = expand_path(raw)
    except (OSError, ValueError):
        result["error"] = "invalid_config"
        return result

    # The first scheduled run creates state_dir. Probe its parent on first use
    # without creating the directory or opening any real state files.
    try:
        probe_dir = state_dir
        try:
            state_dir.lstat()
        except FileNotFoundError:
            probe_dir = state_dir.parent
        if not os.access(probe_dir, os.R_OK | os.X_OK):
            raise PermissionError("state directory is not readable")
        with tempfile.TemporaryFile(dir=probe_dir) as probe:
            probe.write(b"ok")
            probe.flush()
    except (OSError, ValueError):
        result["error"] = "state_dir_unavailable"
        return result
    for fname, err_code in (("band_check.py", "band_check_unavailable"), ("feed_offload.py", "feed_offload_unavailable")):
        try:
            mp = Path(WORKER_SCRIPT).with_name(fname)
            if mp.is_symlink() or not mp.is_file():
                raise ValueError(f"missing {fname}")
            compile(mp.read_text(encoding="utf-8"), str(mp), "exec")
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            result["error"] = err_code
            return result
    result["ok"] = True
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="mac-mini production watcher")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check CD startup, config and state access without running inspections")
    mode.add_argument("--check-only", action="store_true", help="Full read-only inspection without writing state or notifying")
    mode.add_argument("--trend", action="store_true", help="Read-only 24h disk cache trend comparison")
    mode.add_argument("--auto-clean-plan", action="store_true", help="Read-only auto-clean candidates, regardless of free space")
    mode.add_argument("--bands-only", action="store_true", help="Run only external-disk sparsebundle band check and exit 0 only if all bundles succeeded today")
    parser.add_argument("--no-notify", action="store_true", help="Run scheduled checks and configured auto-clean without sending notifications")
    parser.add_argument("--fail-on-issue", action="store_true", help="Exit 1 when active issues are found with --check-only")
    args = parser.parse_args(argv)

    if args.check:
        if args.fail_on_issue:
            parser.error("use --check-only --fail-on-issue for a full inspection")
        result = check_health(args.config)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1

    config = load_config(args.config)
    if args.bands_only:
        result = run_bands_only(config, no_notify=args.no_notify)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1
    if args.auto_clean_plan:
        report, _ = _clean_pass(config, None, utc_now(), plan=True)
        extra_reports, _ = _clean_extra_passes(config, None, utc_now(), plan=True)
        if extra_reports is not None:
            report["extra"] = extra_reports
        print(json.dumps(report, ensure_ascii=True))
        return 0
    if args.trend:
        state_dir = expand_path(config.get("state_dir", "~/Library/Logs/jiucai-disk-watch"))
        history, skipped = read_history(state_dir / "samples.jsonl")
        report_skipped(skipped)
        volumes_cfg = config.get("disk", {}).get("volumes", [])
        primary_metrics = None
        if volumes_cfg:
            try:
                primary_metrics = compute_statvfs_metrics(os.statvfs(volumes_cfg[0]["path"]))
            except OSError:
                primary_metrics = None
        current = _cache_sample(utc_now(), primary_metrics, config)
        result = trend(current, history)
        for key in ("skipped_paths", "cache_error"):
            if key in current:
                result[key] = current[key]
        print(json.dumps(result, ensure_ascii=False))
        return 0

    result = run_once(config, check_only=args.check_only, no_notify=args.no_notify)
    print(json.dumps(result, ensure_ascii=False))
    if args.check_only and args.fail_on_issue and not result["ok"]:
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--scan-worker":
        _scan_worker(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit(main())
