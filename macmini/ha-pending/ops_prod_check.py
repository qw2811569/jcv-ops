#!/usr/bin/env python3
"""Read local operational evidence for ha-pending. No probes or notifications."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import xml.parsers.expat

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ops_heartbeat
from monitor_summary import safe_summary

PATHS = {
    "cd_log": "/Volumes/JCV-Projects/runtime/_cd/logs/cd-puller.log",
    "cd_err": "/Volumes/JCV-Projects/runtime/_cd/logs/cd-puller.err.log",
    "receipts": "/Volumes/JCV-Projects/runtime/_cd/receipts",
    "cd_state": "/Volumes/JCV-Projects/runtime/_cd/state.json",
    "watch": "~/Library/Logs/jiucai-disk-watch/latest.json",
    "watch_err": "/private/tmp/com.jiucai.mac-disk-watch.err",
    "bands": "~/Library/Logs/jiucai-disk-watch/bands.json",
    "bands_handled": "~/Library/Logs/jiucai-disk-watch/bands-handled.json",
    "hygiene": "~/Library/Logs/jiucai-disk-watch/hygiene-state.json",
    "worker": "~/Library/Logs/jiucai-disk-watch/worker-stuck-state.json",
    "imap": "~/Library/Logs/jcv-imap-backup/run.log",
    "mount_state": "~/Library/Logs/jcv-mount/mount-state.json",  # Legacy --paths key only.
    "ssd": "/Volumes/JCV-Projects",
    "volumes": "/Volumes",
    "podcast-login": "/Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current",
    "ha-pending": "/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current",
    "zshenv": "~/.zshenv",
    "episodes": "/Volumes/JCV-Projects/runtime/jcv-podcast/podcast",
    "transcripts": "/Volumes/JCV-Projects/tools/prod-requests/out/transcripts-backfill",
    "main-ci-red": str(ops_heartbeat.DIRECTORY / "main-ci-red.json"),
    "deploy-drift": str(ops_heartbeat.DIRECTORY / "deploy-drift.json"),
    "podcast_oauth": "~/.config/jcv/podcast-drive/oauth.json",
    "podcast_batch_receipts": "~/.local/state/jcv-podcast/drive-feed/batch-receipts",
    "podcast_drive_probe": "~/.local/state/jcv-podcast/drive-login-probe.json",
    "launch_agents": "~/Library/LaunchAgents",
    "drive_backup": "~/Library/Logs/jcv-drive-backup/last.json",
    "drive_backup_pd": "~/Library/Logs/jcv-drive-backup/pd-daily.json",
    "cd_mirror": "/Volumes/JCV-Projects/runtime/_cd/mirrors/qw2811569__jcv-ops.git",
    "installed-cd-puller": "/Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current",
    "installed-imap-backup": "/Volumes/JCV-Projects/runtime/imap-backup",
    "installed-mount": "~/.local/libexec/jcv",
    "installed-tool-cache": "~/.local/share/jcv-tool-cache",
    "installed-worker-tmpdir": "~/.local/share/jcv-worker-tmpdir",
    "installed-drive-backup": "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current",
    "installed-live-edit": "/Volumes/JCV-Projects/runtime/live-edit/ops-app",
    "installed-deadman": "~/.local/libexec/jcv",
}
# 不走自動換版、由人逐檔原樣複製的程式：元件、repo 目錄、檔名。安裝目錄是 PATHS["installed-<元件>"]。
# 不列安裝後會改寫的設定、只複製檔案不算生效的排程 plist，以及 main 沒有對應檔的 Node 工具鏈。
MANUAL_INSTALLS = (
    ("cd-puller", "macmini/cd-puller",
     ("cd_puller.py", "validate_contract.py", "cd-contract.v1.schema.json", "pilot-wrapper.sh")),
    ("imap-backup", "imap-backup", ("macos-backup.py",)),
    ("mount", "macmini/mount", ("mount-jcv-projects.sh",)),
    ("tool-cache", "macmini/tool-cache", ("tool-cache.zsh",)),
    ("worker-tmpdir", "macmini/worker-tmpdir", ("worker-tmpdir.zsh",)),
    ("drive-backup", "macmini/drive-backup", ("drive_backup.py",)),
    ("live-edit", "live-edit",
     ("store.py", "lock_handoff.py", "mcp_server.py", "public_router.py", "deploy.py")),
    ("deadman", "macmini/prod-watch", ("deadman.py",)),
)
DRIVE_BACKUP_PLIST = "local.jcv.drive-backup.plist"
DRIVE_BACKUP_PD_PLIST = "local.jcv.drive-backup-pd-daily.plist"
DEADMAN_PLIST = "local.jcv.prod-watch-deadman.plist"
# 還沒裝過的元件：排程 plist 和 runtime 目錄（或共用目錄下的目標檔）都不存在時才算不適用，其他元件不見一律要報。
MANUAL_INSTALLS_OPTIONAL = {
    "drive-backup": DRIVE_BACKUP_PLIST,
    "deadman": DEADMAN_PLIST,
}
# 共用安裝目錄的選裝元件：不可看 parent 目錄，改看自身目標檔是否不存在。
MANUAL_INSTALLS_SHARED_DIR = {"deadman"}
GIT = "/usr/bin/git"
GIT_TIMEOUT = 10
SHA_RE = re.compile(r"[0-9a-f]{40}")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
DRIVE_BACKUP_MAX_AGE = timedelta(days=8)
DRIVE_BACKUP_RUNNING_MAX_AGE = timedelta(hours=6)
DRIVE_BACKUP_PD_MAX_AGE = timedelta(hours=26)
DRIVE_BACKUP_PD_RUNNING_MAX_AGE = timedelta(hours=2)
BANDS_SCHEMA = "jcv.prod-watch-bands/v2"
BANDS_HANDLED_SCHEMA = "jcv.bands-handled/v1"
BANDS_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
BANDS_BAD_FILE_RE = re.compile(r"bands\..+\.bad")
BANDS_PROJECTS_BUNDLE = "/Volumes/T7 Shield/JCV-Projects.sparsebundle"
BANDS_ARCHIVE_BUNDLE = "/Volumes/T7 Shield/JCV-Archive.sparsebundle"
BANDS_EXPECTED_BUNDLES = (BANDS_PROJECTS_BUNDLE, BANDS_ARCHIVE_BUNDLE)
BANDS_UNRESOLVED_PREFIX = "未解決："
DETAIL_LIMIT = 200
DETAIL_TRUNCATED_SUFFIX = "…另有未顯示"
PROGRAMS = {"podcast-login": "set_podcast_password.py", "ha-pending": "ha_pending.py"}
AUDIO = "published.mp3"
TAIPEI = timezone(timedelta(hours=8))
HEARTBEAT = timedelta(minutes=45)
RECEIPT_CLOCK_SKEW = timedelta(minutes=5)
PODCAST_DRIVE_LOGIN_MAX_AGE = timedelta(days=8)
PODCAST_BATCH_RECEIPT_SCHEMA = "drive-batch-receipt/v1"
PODCAST_DRIVE_PROBE_SCHEMA = "jcv.drive-login-probe/v1"
PODCAST_RECEIPT_MAX_FILES = 20
PODCAST_RECEIPT_MAX_BYTES = 2 * 1024 * 1024
PODCAST_OAUTH_FUTURE_SKEW = timedelta(minutes=5)
ISO_AWARE_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$"
)
SCHEDULE_PARSE_EXCEPTIONS = {
    "com.canva.availability-check-agent.plist": "第三方 Canva 桌面代理程式自帶非標準 plist，非 JCV 正式排程",
}
# 2026-12-23 盤點現有 65 份 ~/Library/LaunchAgents/*.plist：
# 0 份指向 /Volumes/JCV-Projects/app/ 或 .worktrees/；
# tw.jcv.course-site.* 的 --config 位於內碟 ~/app/jcv-course-site/etc/site-install.json，
# com.q002.mcp-bridge 為非 JCV 內碟 ~/app/ 服務，故目前無需豁免正式排程。
SCHEDULE_PATH_EXCEPTIONS: dict[str, str] = {}
_SCHEDULE_TOKEN_SPLIT_RE = re.compile(r"""[\s"'`,;:\[\]()]+""")
_WORKTREES_RE = re.compile(r"(?:^|/)\.worktrees(?:/|$)")


def parse_time(value, default_tz=timezone.utc):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=default_tz)
        return dt.astimezone(TAIPEI)
    except (ValueError, OverflowError):
        return None


def _parse_aware_time(value):
    if not isinstance(value, str) or not ISO_AWARE_TS_RE.fullmatch(value):
        return None
    try:
        raw = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            return None
        return dt.astimezone(TAIPEI)
    except (ValueError, OverflowError):
        return None


def iso(dt):
    return dt.isoformat() if dt else None


def _prefix_problem_count(reason, count):
    return f"共 {count} 個問題：{reason}" if count > 1 else reason


def item(key, name, status, reason, latest=None, expected=None):
    detail = f"最新 {iso(latest)}，{reason}" if latest else reason
    detail = detail.encode("utf-8", "replace").decode("utf-8")
    if len(detail) > DETAIL_LIMIT:
        detail = detail[: DETAIL_LIMIT - len(DETAIL_TRUNCATED_SUFFIX)] + DETAIL_TRUNCATED_SUFFIX
    return {"id": key, "name": name, "status": status, "latest": iso(latest),
            "expected": iso(expected), "detail": detail}


def freshness(key, name, latest, expected, errors=(), *, stale_reason="", note="", problem_count=None):
    if latest is None:
        status, reason = "empty", "缺少有效時間"
    elif latest < expected or stale_reason:
        status, reason = "stale", stale_reason or f"早於 {iso(expected)}"
    elif errors:
        status, reason = "log_error", ""
    else:
        status, reason = "ok", "時間符合要求"
    detail = "。".join(filter(None, (reason, *errors, note)))
    if problem_count is not None and status != "ok":
        detail = _prefix_problem_count(detail, problem_count)
    return item(key, name, status, detail, latest, expected)


def regular(path):
    try:
        info = path.lstat()
        return info if stat.S_ISREG(info.st_mode) else None
    except OSError:
        return None


def object_from(raw):
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    return {}


def read_object(path):
    try:
        if regular(path):
            return object_from(path.read_bytes())
    except OSError:
        pass
    return {}


def recent_error(path, since):
    info = regular(path)
    if info and info.st_size and info.st_mtime >= since.timestamp():
        return [f"錯誤紀錄更新於 {datetime.fromtimestamp(info.st_mtime, TAIPEI).isoformat()}"]
    return []


def _update_refused(refused_map, repos, is_normal_run):
    listed = set()
    for entry in repos:
        if not isinstance(entry, dict):
            continue
        repo = entry.get("repo")
        repo_key = repo if isinstance(repo, str) and repo else ""
        if repo_key:
            listed.add(repo_key)
        entry_sha = entry.get("sha") if isinstance(entry.get("sha"), str) and entry.get("sha") else None
        if repo_key and entry_sha:
            for key in [k for k, v in refused_map.items() if k[0] == repo_key and v != entry_sha]:
                del refused_map[key]
        reports = [entry]
        skipped = entry.get("skipped_components")
        if isinstance(skipped, list):
            reports.extend(skipped)
        for rep in reports:
            if not isinstance(rep, dict):
                continue
            status = rep.get("status")
            comp = rep.get("component")
            rsha = rep.get("sha") if isinstance(rep.get("sha"), str) and rep.get("sha") else entry_sha
            if status == "RELEASE_EXISTS_REFUSED":
                refused_map[(repo_key, _safe_cd_name(comp))] = rsha or ""
            elif status == "DEPLOYED" or status == "NO_CHANGE":
                if isinstance(comp, str) and comp:
                    refused_map.pop((repo_key, _safe_cd_name(comp)), None)
                elif status == "NO_CHANGE" and repo_key:
                    for key in [k for k in refused_map if k[0] == repo_key]:
                        del refused_map[key]
    if is_normal_run:
        for key in [k for k in refused_map if k[0] and k[0] not in listed]:
            del refused_map[key]


def read_cd_log(path, now):
    """The last CD run, newest settled time per repo, last seen sha per repo, and refused components."""
    last, settled, seen_shas, refused_map = {}, {}, {}, {}
    if not regular(path):
        return last, settled, seen_shas, set()
    try:
        with path.open("rb") as stream:
            for line in stream:
                if line.strip():
                    last = object_from(line)
                    for repo, at in settled_repos(last, now).items():
                        settled[repo] = max(at, settled.get(repo, at))
                    if last.get("ok") is True and last.get("dry_run") is not True:
                        repos = last.get("repos")
                        if isinstance(repos, list):
                            listed = set()
                            for entry in repos:
                                if isinstance(entry, dict) and isinstance(entry.get("repo"), str) and entry["repo"]:
                                    listed.add(entry["repo"])
                                    if isinstance(entry.get("sha"), str) and entry["sha"]:
                                        seen_shas[entry["repo"]] = entry["sha"]
                            is_normal = not last.get("status")
                            _update_refused(refused_map, repos, is_normal)
                            if is_normal:
                                for repo in list(seen_shas):
                                    if repo not in listed:
                                        del seen_shas[repo]
    except OSError:
        return {}, {}, {}, set()
    return last, settled, seen_shas, {comp for (_, comp) in refused_map}


def settled_repos(cd, now):
    """Repos that this CD run proved got past every repo-level gate, with the run's time.

    NO_CHANGE, NO_MATCHING_COMPONENTS, DEFERRED_SINGLE_COMPONENT_LIMIT, and any
    component-level report (such as WAIT_WINDOW) are emitted only after repo gates pass.
    """
    at = parse_time(cd.get("at_utc"))
    if at is None or at - now > RECEIPT_CLOCK_SKEW or cd.get("ok") is not True or cd.get("dry_run") is True:
        return {}
    repos = cd.get("repos")
    return {r["repo"]: at for r in (repos if isinstance(repos, list) else [])
            if isinstance(r, dict) and isinstance(r.get("repo"), str)
            and ((isinstance(r.get("component"), str) and r["component"])
                 or r.get("status") in (
                     "NO_CHANGE", "NO_MATCHING_COMPONENTS", "DEFERRED_SINGLE_COMPONENT_LIMIT"))}


def _safe_cd_name(name):
    return name if isinstance(name, str) and NAME_RE.fullmatch(name) else "未標明元件"


def _cd_state_errors(state, seen_shas, refused=None):
    """Live gate, blocked-sha, paused-component, and refused-component conditions regardless of receipt age."""
    blocked = set()
    paused = set()
    active_repo_keys = set()
    repos = state.get("repos")
    if isinstance(repos, dict):
        for repo, data in repos.items():
            if not isinstance(repo, str) or not repo or not isinstance(data, dict):
                continue
            sha = (seen_shas or {}).get(repo)
            if not sha or sha == data.get("last_completed_sha"):
                continue
            mg = data.get("manual_gate_shas")
            blk = data.get("blocked_shas")
            in_mg = isinstance(mg, dict) and sha in mg
            in_blk = isinstance(blk, dict) and sha in blk
            if in_mg:
                active_repo_keys.add((repo, sha, "MANUAL_GATE"))
            if in_blk:
                active_repo_keys.add((repo, sha, "BLOCKED_SHA"))
            if in_mg or in_blk:
                blocked.add(_safe_cd_name(repo.rsplit("/", 1)[-1]))
    components = state.get("components")
    if isinstance(components, dict):
        for comp, data in components.items():
            if not isinstance(comp, str) or not isinstance(data, dict):
                continue
            if data.get("paused") is True:
                paused.add(_safe_cd_name(comp))
            owner_repo = data.get("repo")
            comp_blk = data.get("blocked_shas")
            if isinstance(owner_repo, str) and owner_repo and isinstance(comp_blk, dict):
                sha = (seen_shas or {}).get(owner_repo)
                repo_doc = repos.get(owner_repo) if isinstance(repos, dict) else None
                repo_done = repo_doc.get("last_completed_sha") if isinstance(repo_doc, dict) else None
                if sha and sha != data.get("current_sha") and sha != repo_done and sha in comp_blk:
                    active_repo_keys.add((owner_repo, sha, "BLOCKED_SHA"))
                    blocked.add(_safe_cd_name(comp))
    errors = []
    if blocked:
        errors.append("換版卡在閘門或封鎖 " + "、".join(sorted(blocked)))
    if paused:
        errors.append("換版元件暫停 " + "、".join(sorted(paused)))
    if refused:
        errors.append("換版被拒 " + "、".join(sorted(refused)))
    return errors, len(blocked) + len(paused) + len(refused or ()), active_repo_keys


def cd_state_errors(state, seen_shas, refused=None):
    return _cd_state_errors(state, seen_shas, refused)[0]


def _receipt_errors(directory, since, now, settled=None, completed=None, approved=None, active_repo_keys=None):
    latest = {}
    # Newest proof per repo that CD got past its gates. Later runs never take it back.
    passed = dict(settled or {})
    failed = set()
    counted = set()
    active_keys = active_repo_keys or set()
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.name.endswith(".json"):
                    continue
                path = Path(entry.path)
                info = regular(path)
                if not info or info.st_mtime < since.timestamp():
                    continue
                doc = read_object(path)
                at = parse_time(doc.get("at_utc"))
                if at and at < since:
                    continue
                repo = doc.get("repo")
                if not isinstance(repo, str) or not repo:
                    repo = None
                component = doc.get("component") or None
                name = repo.rsplit("/", 1)[-1] if repo and component is None else component
                outcome = doc.get("outcome")
                error = outcome not in ("DEPLOYED", "NO_CHANGE", "UNBLOCKED")
                # CD completes or approves a commit past its gate, even before the next log line or deploy window.
                doc_sha = doc.get("sha")
                cleared_shas = {v for v in ((completed or {}).get(repo), (approved or {}).get(repo))
                                if isinstance(v, str) and v}
                if (repo and component is None and outcome == "MANUAL_GATE"
                        and isinstance(doc_sha, str) and doc_sha and doc_sha in cleared_shas):
                    error = False
                # The fallback label cannot identify which failure was resolved.
                if not isinstance(name, str) or not NAME_RE.fullmatch(name):
                    if error:
                        failed.add("未標明元件")
                        counted.add(("unnamed",))
                    continue
                if at is None or at - now > RECEIPT_CLOCK_SKEW:
                    if error:
                        failed.add(name)
                        if not (component is None and repo and isinstance(doc_sha, str) and doc_sha
                                and (repo, doc_sha, outcome) in active_keys):
                            counted.add(("bad_time", repo, component, name))
                    continue
                # A failure wins a timestamp tie, regardless of directory order.
                result = (at, error)
                key = (repo, component)
                if key not in latest or result > (latest[key][0], latest[key][1]):
                    latest[key] = (at, error, outcome, doc_sha)
                if repo and not error:
                    passed[repo] = max(at, passed.get(repo, at))
    except OSError:
        return ["無法讀取換版收據目錄"], 1
    for (repo, component), (at, error, outcome, doc_sha) in latest.items():
        if not error:
            continue
        if component is not None:
            failed.add(component)
            counted.add(("component", repo, component))
        # After a repo gate, CD may write only component receipts for that repo,
        # or no receipt at all when no component needs the new commit.
        elif repo not in passed or passed[repo] <= at:
            failed.add(repo.rsplit("/", 1)[-1])
            if not (isinstance(doc_sha, str) and doc_sha and (repo, doc_sha, outcome) in active_keys):
                counted.add(("repo", repo, doc_sha, outcome))
    if not failed:
        return [], 0
    return ["換版收據異常 " + "、".join(sorted(failed))], len(counted)


def receipt_errors(directory, since, now, settled=None, completed=None, approved=None):
    return _receipt_errors(directory, since, now, settled, completed, approved)[0]


def imap_check(path, now):
    # Shifting the clock first also handles 23:20 + 40 minutes at midnight.
    cutoff = now - timedelta(minutes=40)
    evening = cutoff.replace(hour=17, minute=5, second=0, microsecond=0)
    night = evening.replace(hour=23, minute=20)
    expected = max(t for t in (night - timedelta(days=1), evening, night) if t <= cutoff)
    latest = last_id = final = None
    if regular(path):
        try:
            with path.open("rb") as stream:
                for line in stream:
                    event = object_from(line)
                    run_id = event.get("runId")
                    if not isinstance(run_id, str) or not run_id:
                        # macos-backup emits FAILED without a runId. Only an
                        # unfinished run can own it, never a preceding success.
                        if last_id and final != "RUN_OK" and event.get("status") == "FAILED":
                            final = "FAILED"
                        continue
                    if run_id != last_id:
                        last_id, final = run_id, None
                    if "status" in event:
                        final = event["status"]
                        if final == "RUN_OK":
                            # macos-backup.py uses YYYYMMDDTHHMMSS+0800-<nonce>.
                            try:
                                latest = datetime.strptime(run_id[:20], "%Y%m%dT%H%M%S%z").astimezone(TAIPEI)
                            except (ValueError, OverflowError):
                                latest = None
        except OSError:
            latest = None
    errors = []
    if last_id and final != "RUN_OK":
        errors.append("最後一輪尚未記錄 RUN_OK，可能仍在執行" if final in (None, "EXPORTED", "SEALED", "PUSHED")
                      else "最後一輪失敗")
    return freshness("imap-backup", "帳本異地備份", latest, expected, errors)


def imap_recovery_mount_check(volumes):
    key, name = "imap-recovery-mount", "帳本備份加密卷掛載"
    try:
        recovery = (volumes / "jcv-imap-recovery").lstat()
        mounted = stat.S_ISDIR(recovery.st_mode) and recovery.st_dev != volumes.stat().st_dev
    except OSError:
        mounted = False
    if mounted:
        return item(key, name, "ok", "加密卷已掛載")
    return item(key, name, "log_error", "加密卷沒掛，帳本備份會停；要本人用密碼掛上")


def mount_check(ssd, volumes):
    try:
        mounted = ssd.stat().st_dev != volumes.stat().st_dev
    except OSError:
        mounted = False
    return item("ssd-mount", "外接 SSD 掛載", "ok" if mounted else "empty",
                "已掛載" if mounted else "找不到獨立掛載的 SSD")


def completed_shas(state):
    repos = state.get("repos")
    return {repo: data.get("last_completed_sha") for repo, data in (repos if isinstance(repos, dict) else {}).items()
            if isinstance(data, dict)}


def approved_gate_shas(state):
    repos = state.get("repos")
    return {repo: data.get("approved_gate_sha") for repo, data in (repos if isinstance(repos, dict) else {}).items()
            if isinstance(data, dict)}


def jcv_ops_repo_state(state):
    repos = state.get("repos")
    if isinstance(repos, dict):
        for repo, data in repos.items():
            if isinstance(repo, str) and repo.split("/")[-1] == "jcv-ops" and isinstance(data, dict):
                return repo, data
    return None, state if isinstance(state, dict) else {}


def completed_sha(state):
    return jcv_ops_repo_state(state)[1].get("last_completed_sha")


def manual_install_target(state, seen_shas):
    repo, data = jcv_ops_repo_state(state)
    completed = data.get("last_completed_sha")
    approved = data.get("approved_gate_sha")
    seen = (seen_shas or {}).get(repo) if repo else None
    reverted = isinstance(completed, str) and bool(completed) and seen == completed
    use_approved = isinstance(approved, str) and bool(approved) and not reverted
    target_sha = approved if use_approved else completed
    mg = data.get("manual_gate_shas")
    gated = bool(seen) and seen != completed and isinstance(mg, dict) and seen in mg
    ahead = bool(seen) and bool(target_sha) and seen != target_sha
    return target_sha, use_approved, gated, ahead


def release_check(key, name, current, completed):
    try:
        target = current.resolve(strict=True)
        program = regular(target / PROGRAMS[key])
    except (OSError, RuntimeError):
        program = None
    if not program:
        return item(key, name, "empty", "無法解析 current 或找不到主程式")
    if not completed:
        reason = "主程式存在，無 CD 完成版本可比較"
    elif target.name != completed:
        reason = "主程式存在，current 與 CD 最後完成的 SHA 不同"
    else:
        reason = "主程式存在，版本與 CD 一致"
    return item(key, name, "ok", reason, datetime.fromtimestamp(program.st_mtime, TAIPEI))


def committed_files(mirror, sha, names):
    """Contents of names at commit sha in CD's bare mirror, or None if the mirror lacks the commit.

    A single offline git process that ignores the caller's environment and settings.
    """
    queries = [f"{sha}^{{commit}}", *(f"{sha}:{name}" for name in names)]
    run = subprocess.run(
        [GIT, "-c", "protocol.allow=never", f"--git-dir={mirror}", "cat-file", "--batch"],
        input="".join(query + "\n" for query in queries).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/", timeout=GIT_TIMEOUT, check=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
             "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"},
    )
    stream = io.BytesIO(run.stdout)
    contents = []
    for _ in queries:
        header = stream.readline().split()
        if header[-1] == b"missing":
            contents.append(None)
        else:
            contents.append(stream.read(int(header[2])))
            stream.read(1)
    return None if contents[0] is None else dict(zip(names, contents[1:]))


def install_problem(path, wanted):
    if wanted is None:
        return "mirror 讀不到這個檔（檔案壞掉，或 main 已刪掉）"
    info = regular(path)
    if not info:
        return "檔案不見"
    try:
        same = info.st_size == len(wanted) and path.read_bytes() == wanted
    except OSError:
        return "無法讀取"
    return "" if same else "內容不同"


def manual_installs_check(paths, sha, *, approved=False, gated=False, ahead=False):
    key, name = "manual-installs", "人工安裝程式"
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        return item(key, name, "empty", "無法比對：找不到 CD 最後完成的版本")
    sources = [f"{folder}/{filename}" for _, folder, names in MANUAL_INSTALLS for filename in names]
    try:
        wanted = committed_files(paths["cd_mirror"], sha, sources)
    except subprocess.TimeoutExpired:
        return item(key, name, "empty", "無法比對：git 逾時")
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return item(key, name, "empty", "無法比對：讀不到 CD 的 mirror")
    if wanted is None:
        return item(key, name, "empty", f"無法比對：CD 的 mirror 沒有 {sha[:7]}")
    problems, skipped, compared = {}, [], 0
    for component, folder, names in MANUAL_INSTALLS:
        directory = paths["installed-" + component]
        optional_plist = MANUAL_INSTALLS_OPTIONAL.get(component)
        if optional_plist is not None and not os.path.lexists(paths["launch_agents"] / optional_plist):
            if component in MANUAL_INSTALLS_SHARED_DIR:
                if not any(os.path.lexists(directory / filename) for filename in names):
                    skipped.append(component)
                    continue
            elif not os.path.lexists(directory.parent):
                skipped.append(component)
                continue
        found = {}
        for filename in names:
            compared += 1
            problem = install_problem(directory / filename, wanted[f"{folder}/{filename}"])
            if problem:
                found.setdefault(problem, []).append(filename)
        # Releases expose <sha> in their resolved path; other components (e.g. mount's .release-commit) are not read here.
        version = os.path.basename(os.path.realpath(directory))
        for problem, files in found.items():
            notes = [f"裝的是 {version[:7]}"] if SHA_RE.fullmatch(version) else []
            if len(names) > 1:
                notes.append(files[0] + (f" 等 {len(files)} 檔" if len(files) > 1 else ""))
            problems.setdefault(problem, []).append(component + (f"（{'，'.join(notes)}）" if notes else ""))
    label = f"已放行的 {sha[:7]} " if approved else f" CD 完成版 {sha[:7]} "
    if problems:
        detail = "；".join(f"{problem}：{'、'.join(found)}" for problem, found in problems.items())
        if gated:
            gate_note = "；最新版還在等放行，也可能是先裝了"
        elif ahead:
            gate_note = "；main 有更新的版本還沒換完，也可能是先裝了"
        else:
            gate_note = ""
        return item(key, name, "stale",
                    _prefix_problem_count(f"{detail}。要和{label}一樣{gate_note}",
                                          sum(len(found) for found in problems.values())))
    note = f"。{'、'.join(skipped)} 不適用（尚未安裝）" if skipped else ""
    return item(key, name, "ok", f"已比對 {compared} 個檔，與{label}相同{note}")


def cache_check(path):
    found = False
    if regular(path):
        try:
            with path.open("rb") as stream:
                found = any(line.strip() == b"# >>> jcv-tool-cache >>>" for line in stream)
        except OSError:
            pass
    return item("tool-cache", "工具快取導向", "ok" if found else "empty",
                "已設定快取標記" if found else "找不到快取標記")


def _has_nonempty_text(path, limit_bytes=65536):
    """確認逐字稿檔案包含非空白文字且不含 NUL，避免 0-byte 或空白檔誤亮綠燈。"""
    with path.open("rb") as stream:
        raw = stream.read(limit_bytes)
    if not raw or b"\x00" in raw:
        return False
    return bool(raw.decode("utf-8", errors="ignore").strip())


def transcript_check(episodes, transcripts, now):
    key, name = "transcripts", "已有音檔的最新一集逐字稿"
    limit = "只看已落地音檔，無法確認 MacBook 排程是否運作"
    newest = None
    try:
        with os.scandir(episodes) as entries:
            for entry in entries:
                if not re.fullmatch(r"ep[0-9]+", entry.name) or not entry.is_dir(follow_symlinks=False):
                    continue
                audio = regular(Path(entry.path) / AUDIO)
                if audio and (newest is None or int(entry.name[2:]) > newest[0]):
                    newest = int(entry.name[2:]), entry.name, audio.st_mtime
    except OSError:
        return item(key, name, "empty", "無法讀取集數目錄")
    if not newest:
        return item(key, name, "empty", f"找不到已發布的集數。{limit}")
    _, episode, mtime = newest
    published = datetime.fromtimestamp(mtime, TAIPEI)
    deadline = published + timedelta(hours=6)
    transcript_path = transcripts / (episode + ".txt")
    transcript = regular(transcript_path)
    if transcript:
        if transcript.st_size <= 0:
            return item(key, name, "empty", f"{episode} 逐字稿為空檔或內容空白。{limit}",
                        datetime.fromtimestamp(transcript.st_mtime, TAIPEI), deadline)
        try:
            has_text = _has_nonempty_text(transcript_path)
        except OSError:
            return item(key, name, "empty", f"{episode} 逐字稿無法讀取。{limit}",
                        datetime.fromtimestamp(transcript.st_mtime, TAIPEI), deadline)
        if not has_text:
            return item(key, name, "empty", f"{episode} 逐字稿為空檔或內容空白。{limit}",
                        datetime.fromtimestamp(transcript.st_mtime, TAIPEI), deadline)
        return item(key, name, "ok", f"{episode} 逐字稿已產生。{limit}",
                    datetime.fromtimestamp(transcript.st_mtime, TAIPEI), deadline)
    late = now > deadline
    reason = "超過 6 小時仍缺逐字稿" if late else "逐字稿仍在 6 小時寬限期內"
    return item(key, name, "stale" if late else "ok", f"{episode} 發布後{reason}。{limit}", published, deadline)


def monitor_check(key, name, path, now):
    data = read_object(path)
    at = parse_time(data.pop("received_at", None))
    if at is None:
        return item(key, name, "empty", "缺少有效的 MacBook 回報時間")
    try:
        ops_heartbeat.validate(data, key)
        expected = now - timedelta(seconds=2 * data["interval_seconds"] + 600)
    except (ValueError, OverflowError):
        return item(key, name, "empty", "MacBook 回報格式錯誤", at)
    failures = data["consecutive_failures"]
    status = data["status"]
    reason = f"連續失敗 {failures} 次" if status == "fail" else status
    if at < expected:
        result, reason = "stale", "回報過期，" + reason
    elif status == "drift":
        result = "stale"
    elif status == "fail" and failures >= 2:
        result = "log_error"
    else:
        result = "ok"
    return item(key, name, result, reason + "。" + safe_summary(data["summary"]), at, expected)


def hygiene_check(state, now):
    errors = []
    note = ""
    if state.get("last_timed_out") is True:
        root = state.get("last_timeout_root")
        if not root:  # Older watchers recorded the root only in the partial report.
            report = state.get("last_report")
            temp = report.get("temp") if isinstance(report, dict) else None
            roots = temp.get("roots") if isinstance(temp, dict) else None
            if isinstance(roots, list):
                root = next((r.get("path") for r in roots if isinstance(r, dict) and r.get("timed_out") is True), None)
        label = safe_summary(root)[:80] if isinstance(root, str) and root.startswith(("/", "~")) else "未知"
        count = state.get("consecutive_timeouts")
        streak = f"，連續 {count} 次" if type(count) is int and count > 1 else ""
        detail = f"掃描逾時（根：{label}）{streak}"
        if count == 1 and state.get("temp_progress") and not state.get("stalled_timeouts"):
            note = detail + "，下輪續掃"
        else:
            errors.append(detail)
    if state.get("last_errors"):
        errors.append("清理紀錄有錯誤")
    return freshness("hygiene", "內碟整潔與成長告警", parse_time(state.get("last_complete_at_utc")),
                     now - timedelta(hours=13), errors, note=note)


def _read_json_object_bounded(path, max_bytes):
    info = regular(path)
    if not info or info.st_size > max_bytes:
        return None
    try:
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def podcast_drive_login_check(oauth_path, batch_receipts_dir, probe_path, now):
    key, name = "podcast-drive-login", "Podcast 雲端登入"
    # Metadata only: never open, read, or hash oauth.json.
    try:
        info = oauth_path.lstat()
    except FileNotFoundError:
        return item(key, name, "empty", "找不到 oauth.json（需重新登入）")
    except OSError:
        return item(key, name, "empty", "無法讀取 oauth.json 檔案資訊")
    if not stat.S_ISREG(info.st_mode):
        return item(key, name, "empty", "oauth.json 不是一般檔案（可能是捷徑或目錄）")
    try:
        oauth_mtime = datetime.fromtimestamp(info.st_mtime, TAIPEI)
    except (OSError, OverflowError, ValueError):
        return item(key, name, "empty", "無法解析 oauth.json 修改時間")
    expected = now - PODCAST_DRIVE_LOGIN_MAX_AGE
    if oauth_mtime > now + PODCAST_OAUTH_FUTURE_SKEW:
        return item(
            key, name, "log_error",
            "oauth.json 修改時間位於未來（超過 5 分鐘），請檢查時鐘或檔案",
            oauth_mtime, expected,
        )

    candidates = []
    subdir_scan_error = False
    try:
        with os.scandir(batch_receipts_dir) as ep_entries:
            subdirs = [entry.path for entry in ep_entries if entry.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        return item(key, name, "empty", "找不到放料收據資料夾（batch-receipts）", None, expected)
    except NotADirectoryError:
        return item(key, name, "empty", "放料收據資料夾（batch-receipts）不是目錄", None, expected)
    except OSError:
        return item(key, name, "empty", "無法讀取放料收據資料夾（batch-receipts）", None, expected)

    for subdir in subdirs:
        try:
            with os.scandir(subdir) as entries:
                for entry in entries:
                    if not entry.name.endswith(".json"):
                        continue
                    rpath = Path(entry.path)
                    rinfo = regular(rpath)
                    if rinfo:
                        candidates.append((rinfo.st_mtime, str(rpath), rpath, rinfo.st_size))
        except OSError:
            subdir_scan_error = True

    candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
    receipt_latest = None
    for _, _, rpath, size in candidates[:PODCAST_RECEIPT_MAX_FILES]:
        if size > PODCAST_RECEIPT_MAX_BYTES:
            continue
        doc = _read_json_object_bounded(rpath, PODCAST_RECEIPT_MAX_BYTES)
        if not doc:
            continue
        schema = doc.get("schema")
        listing = doc.get("listing")
        if schema != PODCAST_BATCH_RECEIPT_SCHEMA:
            continue
        if doc.get("mode") != "live" or not isinstance(listing, dict):
            continue
        if listing.get("source") != "drive-api":
            continue
        direct_files = listing.get("direct_files")
        if type(direct_files) is not int or direct_files <= 0:
            continue
        at = _parse_aware_time(doc.get("checked_at_utc"))
        if at is None or at > now + PODCAST_OAUTH_FUTURE_SKEW:
            continue
        if receipt_latest is None or at > receipt_latest:
            receipt_latest = at

    if receipt_latest is None and subdir_scan_error:
        return item(key, name, "empty", "無法讀取放料收據資料夾（batch-receipts）", None, expected)

    probe_event = None
    pdoc = _read_json_object_bounded(probe_path, PODCAST_RECEIPT_MAX_BYTES)
    if pdoc and pdoc.get("schema") == PODCAST_DRIVE_PROBE_SCHEMA and type(pdoc.get("ok")) is bool:
        raw_reason = pdoc.get("reason")
        pat = _parse_aware_time(pdoc.get("checked_at_utc"))
        if (
            pat is not None
            and pat <= now + PODCAST_OAUTH_FUTURE_SKEW
            and (raw_reason is None or isinstance(raw_reason, str))
        ):
            clean_reason = (
                safe_summary(raw_reason).encode("utf-8", "replace").decode("utf-8")
                if isinstance(raw_reason, str) else ""
            )
            probe_event = (pat, pdoc["ok"], clean_reason)

    connected_times = []
    if receipt_latest is not None:
        connected_times.append(receipt_latest)
    if probe_event is not None and probe_event[1] is True:
        connected_times.append(probe_event[0])
    latest_connected = max(connected_times) if connected_times else None

    event = None
    if probe_event is not None and receipt_latest is not None:
        if probe_event[0] > receipt_latest or (probe_event[0] == receipt_latest and not probe_event[1]):
            event = probe_event
        else:
            event = (receipt_latest, True, "")
    elif probe_event is not None:
        event = probe_event
    elif receipt_latest is not None:
        event = (receipt_latest, True, "")

    if event is None:
        return item(key, name, "stale", "超過 8 天沒有任何真的連上紀錄", None, expected)

    event_at, event_ok, event_reason = event
    relogin_note = (
        "；登入檔之後換過，還沒連過"
        if (latest_connected is not None and oauth_mtime > latest_connected) else ""
    )
    if not event_ok:
        msg = f"雲端登入探測失敗：{event_reason}" if event_reason else "雲端登入探測失敗"
        return item(key, name, "log_error", msg + relogin_note, event_at, expected)
    if event_at >= expected:
        return item(key, name, "ok", f"最近一次真的連上：{iso(event_at)}{relogin_note}", event_at, expected)
    return item(
        key, name, "stale",
        f"超過 8 天未真的連上（最近一次真的連上：{iso(event_at)}）{relogin_note}",
        event_at, expected,
    )


def _normalize_schedule_path(raw):
    collapsed = re.sub(r"^/+", "/", raw)
    return os.path.normpath(collapsed)


def _matches_forbidden_path(normalized):
    return (
        normalized == "/Volumes/JCV-Projects/app"
        or normalized.startswith("/Volumes/JCV-Projects/app/")
        or bool(_WORKTREES_RE.search(normalized))
    )


def _forbidden_schedule_path(value, *, base_dir=None, realpath_cache=None):
    cache = realpath_cache if realpath_cache is not None else {}
    for token in _SCHEDULE_TOKEN_SPLIT_RE.split(value):
        if not token:
            continue
        if "=" in token:
            parts = token.split("=")
            candidates = [token] + ["=".join(parts[i:]) for i in range(1, len(parts))]
        else:
            candidates = [token]
        for candidate in candidates:
            if not candidate:
                continue
            norm = _normalize_schedule_path(candidate)
            if _matches_forbidden_path(norm):
                return norm
            if "/" not in candidate and not candidate.startswith("~"):
                continue
            expanded = os.path.expanduser(candidate) if candidate.startswith("~") else candidate
            if not os.path.isabs(expanded):
                if base_dir and os.path.isabs(base_dir):
                    expanded = os.path.join(base_dir, expanded)
                else:
                    continue
            if expanded not in cache:
                try:
                    cache[expanded] = os.path.realpath(expanded)
                except OSError:
                    cache[expanded] = ""
            resolved = cache[expanded]
            if resolved:
                resolved_norm = _normalize_schedule_path(resolved)
                if _matches_forbidden_path(resolved_norm):
                    return resolved_norm
    return None


def prod_schedule_paths_check(launch_agents):
    key, name = "prod-schedule-paths", "正式排程路徑檢查"
    try:
        with os.scandir(launch_agents) as entries:
            plists = sorted(
                (entry for entry in entries if entry.name.endswith(".plist")),
                key=lambda entry: entry.name,
            )
    except OSError:
        return item(key, name, "empty", "無法讀取 LaunchAgents 目錄")
    if not plists:
        return item(key, name, "empty", "找不到任何排程 plist")

    checked = 0
    skipped_parse = 0
    violations = []
    parse_errors = []
    realpath_cache = {}
    for entry in plists:
        symlink_hits = []
        try:
            if entry.is_symlink():
                for link_target in (os.readlink(entry.path), entry.path):
                    hit = _forbidden_schedule_path(link_target, realpath_cache=realpath_cache)
                    if hit and hit not in symlink_hits:
                        symlink_hits.append(hit)
        except OSError:
            pass
        try:
            with Path(entry.path).open("rb") as stream:
                doc = plistlib.load(stream)
        except (
            OSError,
            plistlib.InvalidFileException,
            xml.parsers.expat.ExpatError,
            ValueError,
            TypeError,
            OverflowError,
            RecursionError,
        ):
            if symlink_hits:
                checked += 1
                stem = Path(entry.name).stem
                if stem not in SCHEDULE_PATH_EXCEPTIONS:
                    violations.append(f"{safe_summary(stem)}（{safe_summary(symlink_hits[0])}）")
                continue
            if entry.name in SCHEDULE_PARSE_EXCEPTIONS:
                skipped_parse += 1
                continue
            parse_errors.append(f"plist 無法解析：{safe_summary(entry.name)}")
            continue
        if not isinstance(doc, dict):
            if symlink_hits:
                checked += 1
                stem = Path(entry.name).stem
                if stem not in SCHEDULE_PATH_EXCEPTIONS:
                    violations.append(f"{safe_summary(stem)}（{safe_summary(symlink_hits[0])}）")
                continue
            if entry.name in SCHEDULE_PARSE_EXCEPTIONS:
                skipped_parse += 1
                continue
            parse_errors.append(f"plist 根物件格式錯誤：{safe_summary(entry.name)}")
            continue
        # Only inspect Label, WorkingDirectory, Program, and ProgramArguments; never read EnvironmentVariables.
        raw_label = doc.get("Label")
        label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else Path(entry.name).stem
        wd = doc.get("WorkingDirectory")
        program = doc.get("Program")
        pargs = doc.get("ProgramArguments")
        if (
            (wd is not None and not isinstance(wd, str))
            or (program is not None and not isinstance(program, str))
            or (pargs is not None and (not isinstance(pargs, list) or not all(isinstance(a, str) for a in pargs)))
        ):
            if symlink_hits and label not in SCHEDULE_PATH_EXCEPTIONS:
                checked += 1
                violations.append(f"{safe_summary(label)}（{safe_summary(symlink_hits[0])}）")
                continue
            parse_errors.append(f"plist 欄位型別錯誤：{safe_summary(entry.name)}")
            continue
        checked += 1
        if label in SCHEDULE_PATH_EXCEPTIONS:
            continue
        wd_expanded = os.path.expanduser(wd) if isinstance(wd, str) else None
        wd_base = wd_expanded if wd_expanded and os.path.isabs(wd_expanded) else None
        hits = list(symlink_hits)
        values = (
            ([wd] if isinstance(wd, str) else [])
            + ([program] if isinstance(program, str) else [])
            + (pargs if isinstance(pargs, list) else [])
        )
        for val in values:
            hit = _forbidden_schedule_path(val, base_dir=wd_base, realpath_cache=realpath_cache)
            if hit and hit not in hits:
                hits.append(hit)
        if hits:
            violations.append(f"{safe_summary(label)}（{safe_summary(hits[0])}）")

    if violations or parse_errors:
        parts = []
        if violations:
            parts.append("正式排程指向開發目錄：" + "、".join(violations))
        if parse_errors:
            parts.extend(parse_errors)
        return item(key, name, "log_error", _prefix_problem_count("；".join(parts), len(violations) + len(parse_errors)))
    note = f"（略過 {skipped_parse} 份已知例外）" if skipped_parse else ""
    return item(key, name, "ok", f"已檢查 {checked} 份排程 plist{note}，無指向開發目錄")


def _format_duration(td):
    if td.seconds == 0 and td.days > 0:
        return f"{td.days} 天"
    total_sec = int(td.total_seconds())
    if total_sec % 3600 == 0:
        return f"{total_sec // 3600} 小時"
    return f"{total_sec // 60} 分鐘"


def drive_backup_check(
    receipt_path,
    launch_agents,
    now,
    *,
    key="drive-backup",
    name="雲端備份",
    plist_name=DRIVE_BACKUP_PLIST,
    max_age=DRIVE_BACKUP_MAX_AGE,
    running_max_age=DRIVE_BACKUP_RUNNING_MAX_AGE,
    check_daily_extras=False,
):
    plist_exists = os.path.lexists(launch_agents / plist_name)
    receipt_exists = os.path.lexists(receipt_path)
    if not plist_exists and not receipt_exists:
        return item(key, name, "ok", "不適用（尚未安裝）")
    if not receipt_exists:
        return item(key, name, "empty", "排程已安裝但找不到備份收據")
    if not regular(receipt_path):
        return item(key, name, "empty", "備份收據不是一般檔案")
    data = read_object(receipt_path)
    max_age_label = _format_duration(max_age)
    running_label = _format_duration(running_max_age)
    if data.get("result") == "running":
        started = parse_time(data.get("started_at") or data.get("finished_at"))
        if started is None:
            return item(key, name, "empty", "備份執行中收據缺少有效開始時間")
        expected = now - running_max_age
        if started - now > RECEIPT_CLOCK_SKEW:
            return item(key, name, "log_error", "備份開始時間位於未來（超過 5 分鐘）", started, expected)
        if started < expected:
            return item(key, name, "log_error", f"備份執行中已超過 {running_label}（可能中斷或卡住，早於 {iso(expected)}）", started, expected)
        return item(key, name, "ok", "備份正在執行中", started, expected)
    at = parse_time(data.get("finished_at") or data.get("at_utc"))
    if at is None:
        return item(key, name, "empty", "備份收據缺少有效時間")
    expected = now - max_age
    if at - now > RECEIPT_CLOCK_SKEW:
        return item(key, name, "log_error", "備份收據時間位於未來（超過 5 分鐘）", at, expected)
    skipped_total = 0
    if isinstance(data.get("packages"), list):
        for pkg in data["packages"]:
            if isinstance(pkg, dict):
                for field in ("skipped_secrets", "skipped_large"):
                    if isinstance(pkg.get(field), list):
                        skipped_total += len(pkg[field])
    if data.get("ok") is not True:
        packages = data.get("packages")
        failed = [
            safe_summary(p["name"])[:40]
            for p in (packages if isinstance(packages, list) else [])
            if isinstance(p, dict) and p.get("ok") is not True and isinstance(p.get("name"), str) and p["name"].strip()
        ]
        detail = "最近一次備份失敗"
        if failed:
            detail += "：" + "、".join(failed[:5])
        elif isinstance(data.get("error"), str) and data["error"].strip():
            detail += "：" + safe_summary(data["error"])[:80]
        if at < expected:
            detail += f"，且超過 {max_age_label}（應於 {iso(expected)} 後）"
        parts = [detail]
        if skipped_total > 0:
            parts.append(f"有 {skipped_total} 個檔沒收進去，檔名在收據")
        problem_count = (len(failed) if failed else 1) + (1 if at < expected else 0) + (1 if skipped_total > 0 else 0)
        return item(key, name, "log_error", _prefix_problem_count("；".join(parts), problem_count), at, expected)
    raw_count = data.get("backup_count")
    has_count = "backup_count" in data
    valid_count = raw_count if check_daily_extras and type(raw_count) is int and raw_count >= 0 else None
    raw_limit = data.get("notify_over_backups")
    valid_limit = raw_limit if type(raw_limit) is int and raw_limit >= 1 else None
    over_limit = check_daily_extras and data.get("over_limit") is True
    count_missing = check_daily_extras and has_count and valid_count is None
    issues = []
    if over_limit:
        c_txt = str(valid_count) if valid_count is not None else "?"
        l_txt = str(valid_limit) if valid_limit is not None else "?"
        issues.append(f"雲端已留 {c_txt} 份（上限 {l_txt}），要決定清哪些；程式不會自己刪")
    if count_missing:
        issues.append("份數沒數到")
    raw_prune_errors = data.get("prune_errors")
    prune_errors = (
        [e for e in raw_prune_errors if isinstance(e, str) and e.strip()]
        if isinstance(raw_prune_errors, list) else []
    )
    if prune_errors:
        issues.append(f"刪舊備份失敗（{len(prune_errors)} 筆），雲端會一直變多")
    elif data.get("prune_skipped") is True:
        issues.append("舊份沒清（雲端清單列不出來），雲端會一直變多")
    if skipped_total > 0:
        issues.append(f"有 {skipped_total} 個檔沒收進去，檔名在收據")
    if at < expected:
        parts = [f"超過 {max_age_label}未成功備份（早於 {iso(expected)}）"]
        if issues:
            parts.extend(issues)
        elif valid_count is not None:
            parts.append(f"已留 {valid_count} 份")
        return item(key, name, "stale", _prefix_problem_count("；".join(parts), 1 + len(issues)), at, expected)
    if issues:
        return item(key, name, "log_error", _prefix_problem_count("備份成功，但" + "；".join(issues), len(issues)), at, expected)
    msg = f"最近一次備份成功，已留 {valid_count} 份" if valid_count is not None else "最近一次備份成功"
    return item(key, name, "ok", msg, at, expected)


def unmeasured_errors(watch):
    raw = watch.get("unmeasured")
    if not isinstance(raw, list):
        return []
    items = [safe_summary(x)[:40] for x in raw if isinstance(x, str) and x.strip()]
    if not items:
        return []
    return ["本輪有項目量不到：" + "、".join(items[:5])]


def produce_check_errors(watch):
    pc = watch.get("produce_check")
    if not isinstance(pc, dict):
        return []
    errors = []
    if pc.get("enabled") is False:
        errors.append("產出巡檢被關掉")
    tg = pc.get("telegram")
    if tg is not None and tg not in ("none", "sent", "suppressed"):
        errors.append("產出巡檢的通知送不出去")
    if pc.get("state_error"):
        errors.append("通知紀錄存不進去，會重複發")
    return errors


def _bundle_label(bundle_path):
    base = os.path.basename(bundle_path.rstrip("/")) or bundle_path
    if base.endswith(".sparsebundle") and len(base) > len(".sparsebundle"):
        base = base[: -len(".sparsebundle")]
    return safe_summary(base)


def _format_band_list(bands):
    shown = ",".join(safe_summary(b) for b in bands[:3])
    return f"{shown}{'等' if len(bands) > 3 else ''}"


def _load_bands_state(bands_path, handled_path, now):
    now_tp = now.astimezone(TAIPEI)
    expected_date = now_tp.date() if now_tp.hour >= 12 else now_tp.date() - timedelta(days=1)
    expected = datetime(expected_date.year, expected_date.month, expected_date.day, 7, 0, tzinfo=TAIPEI)

    handled_bundles, handled_error = {}, False
    try:
        handled_path.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        handled_error = True
    else:
        hdata = read_object(handled_path) if regular(handled_path) else {}
        hb = hdata.get("bundles")
        if (
            hdata.get("schema") != BANDS_HANDLED_SCHEMA
            or not isinstance(hb, dict)
            or not all(
                isinstance(k, str) and k.strip() and isinstance(v, dict)
                and all(isinstance(bk, str) and isinstance(note, str) for bk, note in v.items())
                for k, v in hb.items()
            )
        ):
            handled_error = True
        else:
            handled_bundles = hb

    bad_files, scan_error = [], False
    try:
        with os.scandir(bands_path.parent) as entries:
            bad_files = sorted(e.name for e in entries if BANDS_BAD_FILE_RE.fullmatch(e.name))
    except FileNotFoundError:
        pass
    except OSError:
        scan_error = True

    def _state(empty_reason=None, parsed_bundles=None):
        return {
            "expected_date": expected_date,
            "expected": expected,
            "empty_reason": empty_reason,
            "parsed_bundles": parsed_bundles or {},
            "handled_bundles": handled_bundles,
            "handled_error": handled_error,
            "bad_files": bad_files,
            "scan_error": scan_error,
        }

    try:
        bands_path.lstat()
    except FileNotFoundError:
        return _state("找不到 bands.json")
    except OSError:
        return _state("無法讀取 bands.json")
    if not regular(bands_path):
        return _state("bands.json 不是一般檔案")
    data = read_object(bands_path)
    if not data:
        return _state("bands.json 為空、無法讀取或不是 JSON 物件")
    if data.get("schema") != BANDS_SCHEMA:
        return _state("bands.json schema 不對")
    bundles = data.get("bundles")
    ped = data.get("pending_error_day", {})
    if not isinstance(bundles, dict):
        return _state("bands.json 格式不對（bundles 不是物件）")
    if not isinstance(ped, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in ped.items()):
        return _state("bands.json 格式不對（pending_error_day 格式不對）")
    if not bundles:
        return _state("bands.json 的 bundles 是空的")

    parsed_bundles = {}
    for bundle_path in sorted(bundles):
        entry = bundles[bundle_path]
        if not isinstance(bundle_path, str) or not bundle_path.strip() or not isinstance(entry, dict):
            return _state("bands.json 格式不對（bundle 無效）")
        for list_field in ("seen", "told"):
            val = entry.get(list_field)
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                return _state(f"bands.json 格式不對（{list_field} 不是字串清單）")
        bad = entry.get("bad")
        if not isinstance(bad, list) or not all(isinstance(b, str) and b.strip() for b in bad):
            return _state("bands.json 格式不對（bad 不是清單）")
        for opt_field in ("error_day", "manual_day"):
            oval = entry.get(opt_field)
            if oval is not None and not isinstance(oval, str):
                return _state(f"bands.json 格式不對（{opt_field} 格式不對）")
        raw_day = entry.get("day")
        if raw_day is None:
            parsed_day = None
        elif isinstance(raw_day, str) and BANDS_DAY_RE.fullmatch(raw_day):
            try:
                parsed_day = datetime.strptime(raw_day, "%Y-%m-%d").date()
            except ValueError:
                return _state("bands.json 格式不對（day 日期無效）")
        else:
            return _state("bands.json 格式不對（day 格式不對）")
        parsed_bundles[bundle_path] = (bad, parsed_day, entry.get("manual_day"))

    return _state(None, parsed_bundles)


def band_check(
    bands_path,
    handled_path,
    now,
    *,
    key="band-check",
    name="外接碟檢查：正式碟",
    bundle=BANDS_PROJECTS_BUNDLE,
    _state=None,
):
    state = _load_bands_state(bands_path, handled_path, now) if _state is None else _state
    expected = state["expected"]
    expected_date = state["expected_date"]
    shared_errors = []
    bad_files = state["bad_files"]
    if bad_files:
        more = f"等{len(bad_files)}檔" if len(bad_files) > 1 else ""
        shared_errors.append(f"紀錄壞過，從{safe_summary(bad_files[-1])}{more}對回")
    if state["scan_error"]:
        shared_errors.append("查不了 .bad 檔")
    if state["handled_error"]:
        shared_errors.append("處理紀錄讀不懂")
    if state["empty_reason"]:
        parts = [state["empty_reason"]] + shared_errors
        status = "log_error" if shared_errors else "empty"
        reason = "；".join(parts).encode("utf-8", "replace").decode("utf-8")
        return item(key, name, status, reason, None, expected)

    label = _bundle_label(bundle)
    new_bad, unresolved_bad = [], []
    latest, stale_msg = None, ""
    if bundle not in state["parsed_bundles"]:
        stale_msg = f"太久沒查成：{label} 沒有紀錄"
    else:
        bad, parsed_day, manual_day = state["parsed_bundles"][bundle]
        hmap = state["handled_bundles"].get(bundle, {})
        for band_name in dict.fromkeys(bad):
            note = hmap.get(band_name)
            if not isinstance(note, str) or not note.strip():
                new_bad.append(band_name)
            elif note.strip().startswith(BANDS_UNRESOLVED_PREFIX):
                unresolved_bad.append(band_name)
        if parsed_day is None:
            stale_msg = f"太久沒查成：{label} 尚未查成"
        else:
            latest = datetime(parsed_day.year, parsed_day.month, parsed_day.day, 7, 0, tzinfo=TAIPEI)
            if parsed_day < expected_date:
                stale_msg = f"太久沒查成：{label} {parsed_day.isoformat()}"
            elif parsed_day == expected_date and manual_day == parsed_day.isoformat():
                stale_msg = f"太久沒查成：{label} 僅手動補查，自動尚未查成（{parsed_day.isoformat()}）"

    errors = []
    if new_bad:
        msg = f"新出現 {len(new_bad)} 段（{_format_band_list(new_bad)}）"
        if unresolved_bad:
            msg += f"，另有 {len(unresolved_bad)} 段已知、等處理"
        msg += "，叫 t8"
        errors.append(msg)
    errors.extend(shared_errors)
    unresolved_msg = (
        f"{len(unresolved_bad)} 段已知、等處理（{_format_band_list(unresolved_bad)}）"
        if (not new_bad and unresolved_bad) else ""
    )
    parts = errors + ([unresolved_msg] if unresolved_msg else []) + ([stale_msg] if stale_msg else [])
    status = "log_error" if errors else ("stale" if (unresolved_msg or stale_msg) else "ok")
    reason = "；".join(parts) if parts else f"{label} 已檢查，無未處理壞段"
    reason = reason.encode("utf-8", "replace").decode("utf-8")
    return item(key, name, status, reason, latest, expected)


def band_checks(bands_path, handled_path, now):
    state = _load_bands_state(bands_path, handled_path, now)
    return [
        band_check(bands_path, handled_path, now, key="band-check", name="外接碟檢查：正式碟",
                   bundle=BANDS_PROJECTS_BUNDLE, _state=state),
        band_check(bands_path, handled_path, now, key="band-check-archive", name="外接碟檢查：封存碟",
                   bundle=BANDS_ARCHIVE_BUNDLE, _state=state),
    ]


def report(paths, now):
    since = now - timedelta(days=7)
    cd, settled, seen_shas, refused = read_cd_log(paths["cd_log"], now)
    watch = read_object(paths["watch"])
    hygiene = read_object(paths["hygiene"])
    worker = read_object(paths["worker"])
    cd_state = read_object(paths["cd_state"])
    sha = completed_sha(cd_state)
    target_sha, use_approved, gated, ahead = manual_install_target(cd_state, seen_shas)
    cd_latest = parse_time(cd.get("at_utc"))
    cd_stale_reason = "" if cd.get("ok") is True else "最後一輪未成功"
    cd_state_errs, cd_state_count, cd_active_keys = _cd_state_errors(cd_state, seen_shas, refused)
    cd_rcpt_errs, cd_rcpt_count = _receipt_errors(
        paths["receipts"], since, now, settled, completed_shas(cd_state), approved_gate_shas(cd_state),
        active_repo_keys=cd_active_keys,
    )
    cd_err_log = recent_error(paths["cd_err"], since)
    cd_base_problem = 1 if (cd_latest is None or cd_latest < now - HEARTBEAT or cd_stale_reason) else 0
    cd_problem_count = cd_base_problem + cd_state_count + cd_rcpt_count + len(cd_err_log)
    items = [
        freshness("cd-puller", "自動換版", cd_latest, now - HEARTBEAT,
                  cd_state_errs + cd_rcpt_errs + cd_err_log,
                  stale_reason=cd_stale_reason, problem_count=cd_problem_count),
        freshness("prod-watch", "內碟巡檢與告警通知", parse_time(watch.get("at_utc")), now - HEARTBEAT,
                  recent_error(paths["watch_err"], since) + produce_check_errors(watch) + unmeasured_errors(watch)),
        hygiene_check(hygiene, now),
        freshness("worker-stuck", "施工終端卡住偵測", parse_time(worker.get("updated_at_utc")), now - HEARTBEAT),
        imap_check(paths["imap"], now),
        imap_recovery_mount_check(paths["volumes"]),
        mount_check(paths["ssd"], paths["volumes"]),
        release_check("podcast-login", "Podcast 密碼入口", paths["podcast-login"], sha),
        release_check("ha-pending", "HA 待裁清單", paths["ha-pending"], sha),
        cache_check(paths["zshenv"]),
        transcript_check(paths["episodes"], paths["transcripts"], now),
        monitor_check("main-ci-red", "主分支 CI 紅燈監看", paths["main-ci-red"], now),
        monitor_check("deploy-drift", "正式版落後監看", paths["deploy-drift"], now),
        podcast_drive_login_check(paths["podcast_oauth"], paths["podcast_batch_receipts"],
                                  paths["podcast_drive_probe"], now),
        prod_schedule_paths_check(paths["launch_agents"]),
        drive_backup_check(paths["drive_backup"], paths["launch_agents"], now),
        drive_backup_check(
            paths["drive_backup_pd"],
            paths["launch_agents"],
            now,
            key="drive-backup-pd",
            name="PD 每日雲端備份",
            plist_name=DRIVE_BACKUP_PD_PLIST,
            max_age=DRIVE_BACKUP_PD_MAX_AGE,
            running_max_age=DRIVE_BACKUP_PD_RUNNING_MAX_AGE,
            check_daily_extras=True,
        ),
        manual_installs_check(paths, target_sha, approved=use_approved, gated=gated, ahead=ahead),
        *band_checks(paths["bands"], paths["bands_handled"], now),
    ]
    return {"schema": "jcv.prod-check/v1", "repo": "jcv-ops", "checked_at": iso(now), "items": items}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paths", help="JSON object or JSON file. Omitted keys use production paths!")
    parser.add_argument("--now", help="ISO timestamp (defaults to Taipei time)")
    args = parser.parse_args()
    now = datetime.now(TAIPEI).replace(microsecond=0) if args.now is None else parse_time(args.now, TAIPEI)
    if now is None:
        parser.error("invalid --now")
    paths = PATHS.copy()
    if args.paths is not None:
        try:
            raw = args.paths if args.paths.lstrip().startswith("{") else Path(args.paths).read_bytes()
            overrides = json.loads(raw)
        except (OSError, ValueError, RecursionError):
            parser.error("invalid --paths JSON")
        if not isinstance(overrides, dict) or any(
            k not in paths or not isinstance(v, str) or not v or "\x00" in v for k, v in overrides.items()
        ):
            parser.error("invalid --paths entry")
        paths.update(overrides)
    result = report({k: Path(v).expanduser() for k, v in paths.items()}, now)
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
