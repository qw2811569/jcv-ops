#!/usr/bin/env python3
"""Read local operational evidence for ha-pending. No probes or notifications."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import plistlib
import re
import stat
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
    "launch_agents": "~/Library/LaunchAgents",
    "drive_backup": "~/Library/Logs/jcv-drive-backup/last.json",
}
DRIVE_BACKUP_PLIST = "local.jcv.drive-backup.plist"
DRIVE_BACKUP_MAX_AGE = timedelta(days=8)
DRIVE_BACKUP_RUNNING_MAX_AGE = timedelta(hours=6)
PROGRAMS = {"podcast-login": "set_podcast_password.py", "ha-pending": "ha_pending.py"}
AUDIO = "published.mp3"
TAIPEI = timezone(timedelta(hours=8))
HEARTBEAT = timedelta(minutes=45)
RECEIPT_CLOCK_SKEW = timedelta(minutes=5)
PODCAST_OAUTH_WARN_AGE = timedelta(days=5)
PODCAST_OAUTH_EXPIRE_AGE = timedelta(days=7)
PODCAST_OAUTH_FUTURE_SKEW = timedelta(minutes=5)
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


def iso(dt):
    return dt.isoformat() if dt else None


def item(key, name, status, reason, latest=None, expected=None):
    detail = f"最新 {iso(latest)}，{reason}" if latest else reason
    return {"id": key, "name": name, "status": status, "latest": iso(latest),
            "expected": iso(expected), "detail": detail[:200]}


def freshness(key, name, latest, expected, errors=(), *, stale_reason="", note=""):
    if latest is None:
        status, reason = "empty", "缺少有效時間"
    elif latest < expected or stale_reason:
        status, reason = "stale", stale_reason or f"早於 {iso(expected)}"
    elif errors:
        status, reason = "log_error", ""
    else:
        status, reason = "ok", "時間符合要求"
    detail = "。".join(filter(None, (reason, *errors, note)))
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


def last_cd_run(path):
    if not regular(path):
        return {}
    try:
        with path.open("rb") as stream:
            last = None
            for line in stream:
                if line.strip():
                    last = line
            return object_from(last) if last else {}
    except OSError:
        return {}


def settled_repos(cd, now):
    """Repos that the last CD run found fully up to date, with that run's time.

    Both statuses mean the commit passed every gate, and CD writes no receipt for them.
    """
    at = parse_time(cd.get("at_utc"))
    if at is None or at - now > RECEIPT_CLOCK_SKEW or cd.get("ok") is not True or cd.get("dry_run") is True:
        return {}
    repos = cd.get("repos")
    return {r["repo"]: at for r in (repos if isinstance(repos, list) else [])
            if isinstance(r, dict) and isinstance(r.get("repo"), str)
            and r.get("status") in ("NO_CHANGE", "NO_MATCHING_COMPONENTS")}


def receipt_errors(directory, since, now, cd=None):
    settled = settled_repos(cd or {}, now)
    latest = {}
    latest_by_repo = {}
    failed = set()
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
                error = doc.get("outcome") not in ("DEPLOYED", "NO_CHANGE")
                # The fallback label cannot identify which failure was resolved.
                if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", name):
                    if error:
                        failed.add("未標明元件")
                    continue
                if at is None or at - now > RECEIPT_CLOCK_SKEW:
                    if error:
                        failed.add(name)
                    continue
                # A failure wins a timestamp tie, regardless of directory order.
                result = (at, error)
                key = (repo, component)
                if key not in latest or result > latest[key]:
                    latest[key] = result
                if repo and (repo not in latest_by_repo or result > latest_by_repo[repo]):
                    latest_by_repo[repo] = result
    except OSError:
        return ["無法讀取換版收據目錄"]
    for (repo, component), (_, error) in latest.items():
        if not error:
            continue
        if component is not None:
            failed.add(component)
        # After a repo gate, CD may write only component receipts for that repo,
        # or no receipt at all when no component needs the new commit.
        elif latest_by_repo[repo][1] and not (repo in settled and settled[repo] > latest_by_repo[repo][0]):
            failed.add(repo.rsplit("/", 1)[-1])
    return ["換版收據異常 " + "、".join(sorted(failed))] if failed else []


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


def completed_sha(state):
    repos = state.get("repos")
    if isinstance(repos, dict):
        for repo, data in repos.items():
            if repo.split("/")[-1] == "jcv-ops" and isinstance(data, dict):
                return data.get("last_completed_sha")
    return state.get("last_completed_sha")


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
    transcript = regular(transcripts / (episode + ".txt"))
    if transcript:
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


def podcast_drive_login_check(path, now):
    key, name = "podcast-drive-login", "Podcast 雲端登入"
    # Metadata only: never open, read, or hash oauth.json.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return item(key, name, "empty", "找不到 oauth.json（需重新登入）")
    except OSError:
        return item(key, name, "empty", "無法讀取 oauth.json 檔案資訊")
    if not stat.S_ISREG(info.st_mode):
        return item(key, name, "empty", "oauth.json 不是一般檔案（可能是捷徑或目錄）")
    try:
        modified = datetime.fromtimestamp(info.st_mtime, TAIPEI)
    except (OSError, OverflowError, ValueError):
        return item(key, name, "empty", "無法解析 oauth.json 修改時間")
    expires_at = modified + PODCAST_OAUTH_EXPIRE_AGE
    expected = now - PODCAST_OAUTH_WARN_AGE
    if modified > now + PODCAST_OAUTH_FUTURE_SKEW:
        return item(
            key, name, "log_error",
            "oauth.json 修改時間位於未來（超過 5 分鐘），請檢查時鐘或檔案",
            modified, expected,
        )
    if now - modified >= PODCAST_OAUTH_WARN_AGE:
        verb = "已於" if now >= expires_at else "將於"
        return item(
            key, name, "stale",
            f"登入已滿 5 天，{verb} {iso(expires_at)} 到期（台北時間），請重新登入",
            modified, expected,
        )
    return item(key, name, "ok", f"未滿 5 天，將於 {iso(expires_at)} 到期", modified, expected)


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
        return item(key, name, "log_error", "；".join(parts))
    note = f"（略過 {skipped_parse} 份已知例外）" if skipped_parse else ""
    return item(key, name, "ok", f"已檢查 {checked} 份排程 plist{note}，無指向開發目錄")


def drive_backup_check(receipt_path, launch_agents, now):
    key, name = "drive-backup", "雲端備份"
    plist_exists = os.path.lexists(launch_agents / DRIVE_BACKUP_PLIST)
    receipt_exists = os.path.lexists(receipt_path)
    if not plist_exists and not receipt_exists:
        return item(key, name, "ok", "不適用（尚未安裝）")
    if not receipt_exists:
        return item(key, name, "empty", "排程已安裝但找不到備份收據")
    if not regular(receipt_path):
        return item(key, name, "empty", "備份收據不是一般檔案")
    data = read_object(receipt_path)
    if data.get("result") == "running":
        started = parse_time(data.get("started_at") or data.get("finished_at"))
        if started is None:
            return item(key, name, "empty", "備份執行中收據缺少有效開始時間")
        expected = now - DRIVE_BACKUP_RUNNING_MAX_AGE
        if started - now > RECEIPT_CLOCK_SKEW:
            return item(key, name, "log_error", "備份開始時間位於未來（超過 5 分鐘）", started, expected)
        if started < expected:
            return item(key, name, "log_error", f"備份執行中已超過 6 小時（可能中斷或卡住，早於 {iso(expected)}）", started, expected)
        return item(key, name, "ok", "備份正在執行中", started, expected)
    at = parse_time(data.get("finished_at") or data.get("at_utc"))
    if at is None:
        return item(key, name, "empty", "備份收據缺少有效時間")
    expected = now - DRIVE_BACKUP_MAX_AGE
    if at - now > RECEIPT_CLOCK_SKEW:
        return item(key, name, "log_error", "備份收據時間位於未來（超過 5 分鐘）", at, expected)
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
            detail += f"，且超過 8 天（應於 {iso(expected)} 後）"
        return item(key, name, "log_error", detail, at, expected)
    if at < expected:
        return item(key, name, "stale", f"超過 8 天未成功備份（早於 {iso(expected)}）", at, expected)
    return item(key, name, "ok", "最近一次備份成功", at, expected)


def report(paths, now):
    since = now - timedelta(days=7)
    cd = last_cd_run(paths["cd_log"])
    watch = read_object(paths["watch"])
    hygiene = read_object(paths["hygiene"])
    worker = read_object(paths["worker"])
    sha = completed_sha(read_object(paths["cd_state"]))
    items = [
        freshness("cd-puller", "自動換版", parse_time(cd.get("at_utc")), now - HEARTBEAT,
                  receipt_errors(paths["receipts"], since, now, cd) + recent_error(paths["cd_err"], since),
                  stale_reason="" if cd.get("ok") is True else "最後一輪未成功"),
        freshness("prod-watch", "內碟巡檢與告警通知", parse_time(watch.get("at_utc")), now - HEARTBEAT,
                  recent_error(paths["watch_err"], since)),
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
        podcast_drive_login_check(paths["podcast_oauth"], now),
        prod_schedule_paths_check(paths["launch_agents"]),
        drive_backup_check(paths["drive_backup"], paths["launch_agents"], now),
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
