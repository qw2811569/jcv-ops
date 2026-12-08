#!/usr/bin/env python3
"""Check mac-mini deployed portfolio-dashboard SHA against GitHub main.

Replaces the legacy MacBook deploy-drift monitor (which pointed at the
decommissioned VM endpoint and went silent after 4 failures).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

JOBS_ROOT = Path(__file__).resolve().parents[1]
if str(JOBS_ROOT) not in sys.path:
    sys.path.insert(0, str(JOBS_ROOT))

from common.alert import atomic_write_json, build_no_redirect_opener, load_json_or_default, send_alert
from common.github_api import GitHubApiError, GitHubClient


DEFAULT_REPO = "qw2811569/portfolio-dashboard"
DEFAULT_BRANCH = "main"
DEFAULT_TARGET_URL = "http://127.0.0.1:3000/healthz"
DEFAULT_STATE_DIR = "/Volumes/JCV-Projects/runtime/jcv-ops/state/deploy-drift"
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


def _validate_target_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.username or parsed.password or not parsed.hostname:
        raise ValueError("invalid target URL")
    if parsed.scheme == "https":
        return url
    if parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
        return url
    raise ValueError("target URL must be https or loopback http")


def read_deployed_sha(*, target_url: str, manifest_file: str = "", timeout: int = 15) -> str:
    """Read and validate 40-hex deployed commit SHA from manifest file or healthz URL."""
    if manifest_file:
        path = Path(manifest_file)
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        url = _validate_target_url(target_url)
        opener = build_no_redirect_opener()
        req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP_{resp.status}")
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            exc.close()
            raise RuntimeError(f"HTTP_{exc.code}") from None
    if not isinstance(data, dict):
        raise ValueError("deployed payload is not a JSON object")
    sha = str(data.get("gitCommit") or data.get("targetSha") or "").strip()
    if not SHA40_RE.fullmatch(sha):
        raise ValueError("deployed SHA missing or invalid")
    return sha


def read_main_sha(client: GitHubClient, repo: str, branch: str) -> str:
    """Fetch 40-hex SHA for repo's branch from GitHub."""
    data = client.get_json(f"repos/{repo}/commits/{branch}")
    if not isinstance(data, dict):
        raise ValueError("github commit response invalid")
    sha = str(data.get("sha") or "").strip()
    if not SHA40_RE.fullmatch(sha):
        raise ValueError("github commit sha invalid")
    return sha


def check_once(
    *,
    repo: str,
    branch: str,
    target_url: str,
    manifest_file: str,
    state_dir: Path,
    client: GitHubClient,
    grace_seconds: int = 3600,
    repeat_seconds: int = 21600,
    down_threshold: int = 4,
    now_ts: int | None = None,
    env: dict[str, str] | None = None,
) -> dict:
    """Run one deploy-drift evaluation, persist state, and emit alerts if needed."""
    now = int(time.time()) if now_ts is None else int(now_ts)
    now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
    stamp = now_dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    state_path = state_dir / "state.json"
    state = load_json_or_default(state_path, {
        "seen_dep": "",
        "seen_sha": "",
        "seen_at": 0,
        "alerted_at": 0,
        "down": 0,
        "down_alerted_at": 0,
    })

    dep = ""
    main_sha = ""
    dep_err = None
    main_err = None
    try:
        dep = read_deployed_sha(target_url=target_url, manifest_file=manifest_file)
    except (ValueError, RuntimeError) as exc:
        dep_err = str(exc) or type(exc).__name__
    except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
        dep_err = type(exc).__name__

    try:
        main_sha = read_main_sha(client, repo, branch)
    except (GitHubApiError, ValueError) as exc:
        main_err = str(exc) or type(exc).__name__

    if not dep or not main_sha:
        down = int(state.get("down", 0)) + 1
        down_alerted_at = int(state.get("down_alerted_at", 0))
        state["down"] = down
        if down >= down_threshold and (down_alerted_at == 0 or now - down_alerted_at >= repeat_seconds):
            send_alert(
                state_dir,
                "deploy-drift",
                "持倉看板監看失敗",
                f"連續 {down} 次讀不到正式機版本（{dep_err or 'ok'}）或 GitHub main（{main_err or 'ok'}）",
                severity="error",
                env=env,
                now_utc=now_dt,
            )
            state["down_alerted_at"] = now
        atomic_write_json(state_path, state)
        msg = f"{stamp} CHECK_FAILED dep={dep or '?'} main={main_sha or '?'} down={down}"
        print(msg)
        return {"status": "CHECK_FAILED", "down": down, "dep_err": dep_err, "main_err": main_err}

    if int(state.get("down", 0)) >= down_threshold and int(state.get("down_alerted_at", 0)) > 0:
        send_alert(
            state_dir,
            "deploy-drift",
            "持倉看板監看恢復",
            f"已恢復讀取正式機版本 {dep[:9]} 與 GitHub main {main_sha[:9]}",
            severity="info",
            env=env,
            now_utc=now_dt,
        )
    state["down"] = 0
    state["down_alerted_at"] = 0

    if dep == main_sha:
        if int(state.get("alerted_at", 0)) > 0:
            send_alert(
                state_dir,
                "deploy-drift",
                "持倉看板部署已恢復",
                f"正式機已是 {branch} 最新版 {dep[:9]}",
                severity="info",
                env=env,
                now_utc=now_dt,
            )
        state.update({"seen_dep": "", "seen_sha": "", "seen_at": 0, "alerted_at": 0})
        atomic_write_json(state_path, state)
        print(f"{stamp} OK deployed={dep[:9]}")
        return {"status": "OK", "deployed": dep, "main": main_sha}

    if not state.get("seen_at") or state.get("seen_dep") != dep:
        state["seen_at"] = now
    state["seen_dep"] = dep
    state["seen_sha"] = main_sha

    age = max(0, now - int(state.get("seen_at", now)))
    alerted_at = int(state.get("alerted_at", 0))
    print(f"{stamp} BEHIND deployed={dep[:9]} main={main_sha[:9]} waited={age // 60}m")

    alerted = False
    if age >= grace_seconds and (alerted_at == 0 or now - alerted_at >= repeat_seconds):
        ahead_by = "?"
        try:
            cmp_data = client.get_json(f"repos/{repo}/compare/{dep}...{main_sha}")
            if isinstance(cmp_data, dict) and isinstance(cmp_data.get("ahead_by"), int):
                ahead_by = str(cmp_data["ahead_by"])
        except GitHubApiError:
            pass
        send_alert(
            state_dir,
            "deploy-drift",
            "持倉看板部署落後",
            f"正式機還是 {dep[:9]}，{branch} 已到 {main_sha[:9]}（落後 {ahead_by} 個 commit，超過 {age // 60} 分鐘未上線）",
            severity="warning",
            env=env,
            now_utc=now_dt,
        )
        state["alerted_at"] = now
        alerted = True

    atomic_write_json(state_path, state)
    return {"status": "BEHIND", "deployed": dep, "main": main_sha, "waited_seconds": age, "alerted": alerted}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check portfolio-dashboard deployment drift on mac-mini.")
    parser.add_argument("--repo", default=os.environ.get("DEPLOY_DRIFT_REPO", DEFAULT_REPO))
    parser.add_argument("--branch", default=os.environ.get("DEPLOY_DRIFT_BRANCH", DEFAULT_BRANCH))
    parser.add_argument("--target-url", default=os.environ.get("DEPLOY_DRIFT_TARGET_URL", DEFAULT_TARGET_URL))
    parser.add_argument("--manifest-file", default=os.environ.get("DEPLOY_DRIFT_MANIFEST_FILE", ""))
    parser.add_argument("--state-dir", default=os.environ.get("JCV_OPS_STATE_DIR", DEFAULT_STATE_DIR))
    parser.add_argument("--grace-seconds", type=int, default=int(os.environ.get("DEPLOY_DRIFT_GRACE", "3600")))
    parser.add_argument("--repeat-seconds", type=int, default=int(os.environ.get("DEPLOY_DRIFT_REPEAT", "21600")))
    parser.add_argument("--down-threshold", type=int, default=int(os.environ.get("DEPLOY_DRIFT_DOWN_THRESHOLD", "4")))
    parser.add_argument("--now", type=int, default=None)
    args = parser.parse_args(argv)

    client = GitHubClient()
    result = check_once(
        repo=args.repo,
        branch=args.branch,
        target_url=args.target_url,
        manifest_file=args.manifest_file,
        state_dir=Path(args.state_dir),
        client=client,
        grace_seconds=args.grace_seconds,
        repeat_seconds=args.repeat_seconds,
        down_threshold=args.down_threshold,
        now_ts=args.now,
    )
    return 1 if result["status"] == "CHECK_FAILED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
