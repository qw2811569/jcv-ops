#!/usr/bin/env python3
"""Check default-branch push CI and scheduled nightly CI across JCV repos.

Replaces the legacy MacBook CI monitor with mac-mini formal runtime
paths and Telegram/JSONL alerting.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import time

JOBS_ROOT = Path(__file__).resolve().parents[1]
if str(JOBS_ROOT) not in sys.path:
    sys.path.insert(0, str(JOBS_ROOT))

from common.alert import atomic_write_json, load_json_or_default, send_alert
from common.github_api import GitHubApiError, GitHubClient


DEFAULT_OWNER = "qw2811569"
DEFAULT_REPOS = ("portfolio-dashboard", "jcv-podcast", "jcv-courses-v2", "jcv-self-media", "jcv-ops")
DEFAULT_STATE_DIR = "/Volumes/JCV-Projects/runtime/jcv-ops/state/main-ci-red"
BAD_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
MAX_HISTORY = 500


def _append_bounded(items: list[str], key: str, limit: int = MAX_HISTORY) -> list[str]:
    if key in items:
        return items
    updated = [*items, key]
    return updated[-limit:] if len(updated) > limit else updated


def evaluate_runs(runs: list[dict]) -> tuple[str, str, str]:
    """Return (verdict, workflow_name, html_url) for push/workflow_dispatch runs."""
    relevant = [r for r in runs if r.get("event") in ("push", "workflow_dispatch")]
    bad = [r for r in relevant if r.get("conclusion") in BAD_CONCLUSIONS]
    if bad:
        return "RED", str(bad[0].get("name") or "unknown"), str(bad[0].get("html_url") or "")
    if not relevant:
        return "NONE", "", ""
    if any(r.get("status") != "completed" for r in relevant):
        return "PENDING", "", ""
    return "GREEN", "", ""


def check_repos_once(
    *,
    owner: str,
    repos: tuple[str, ...],
    state_dir: Path,
    client: GitHubClient,
    now_ts: int | None = None,
    env: dict[str, str] | None = None,
) -> dict:
    """Check all target repos once, persist deduped alert state, return summary."""
    now = int(time.time()) if now_ts is None else int(now_ts)
    now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
    stamp = now_dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    state_path = state_dir / "state.json"
    state = load_json_or_default(state_path, {
        "red_seen": [],
        "was_red": [],
        "night_seen": [],
    })
    red_seen = list(state.get("red_seen") or [])
    was_red = list(state.get("was_red") or [])
    night_seen = list(state.get("night_seen") or [])

    results = {}
    had_api_error = False

    for repo in repos:
        try:
            repo_info = client.get_json(f"repos/{owner}/{repo}")
            if not isinstance(repo_info, dict):
                raise GitHubApiError("invalid_repo_info")
            branch = str(repo_info.get("default_branch") or "")
            if not branch:
                raise GitHubApiError("missing_default_branch")
            commit_info = client.get_json(f"repos/{owner}/{repo}/commits/{branch}")
            if not isinstance(commit_info, dict):
                raise GitHubApiError("invalid_commit_info")
            sha = str(commit_info.get("sha") or "")
            if not sha:
                raise GitHubApiError("missing_commit_sha")
            runs_payload = client.get_json(f"repos/{owner}/{repo}/actions/runs?head_sha={sha}&per_page=50")
            runs = runs_payload.get("workflow_runs") if isinstance(runs_payload, dict) else None
            if not isinstance(runs, list):
                raise GitHubApiError("invalid_workflow_runs")
        except GitHubApiError as exc:
            print(f"{stamp} {repo} CHECK_FAILED ({exc})")
            results[repo] = {"state": "CHECK_FAILED", "error": str(exc)}
            had_api_error = True
            continue

        verdict, wf_name, wf_url = evaluate_runs(runs)
        key = f"{repo}:{sha[:12]}"
        print(f"{stamp} {repo} {branch} {sha[:9]} {verdict}")
        results[repo] = {"branch": branch, "sha": sha, "state": verdict}

        if verdict == "RED" and key not in red_seen:
            send_alert(
                state_dir,
                "main-ci-red",
                f"main 紅燈：{repo}",
                f"{branch} 最新 commit {sha[:9]} 的「{wf_name}」失敗 {wf_url}".strip(),
                severity="error",
                env=env,
                now_utc=now_dt,
            )
            red_seen = _append_bounded(red_seen, key)
            if repo not in was_red:
                was_red.append(repo)
        elif verdict == "GREEN" and repo in was_red:
            send_alert(
                state_dir,
                "main-ci-red",
                f"main 恢復綠燈：{repo}",
                f"{branch} 最新 commit {sha[:9]} 的 CI 全部通過",
                severity="info",
                env=env,
                now_utc=now_dt,
            )
            was_red = [r for r in was_red if r != repo]

        try:
            sched_payload = client.get_json(
                f"repos/{owner}/{repo}/actions/runs?event=schedule&branch={branch}&status=completed&per_page=1"
            )
            if not isinstance(sched_payload, dict):
                raise GitHubApiError("invalid_schedule_payload")
            sched_runs = sched_payload.get("workflow_runs")
            if not isinstance(sched_runs, list):
                raise GitHubApiError("invalid_schedule_runs")
            if sched_runs:
                latest_sched = sched_runs[0]
                if not isinstance(latest_sched, dict):
                    raise GitHubApiError("invalid_schedule_run_item")
                nid = str(latest_sched.get("id") or "")
                n_conc = str(latest_sched.get("conclusion") or "")
                n_key = f"{repo}:{nid}"
                if nid and n_conc in BAD_CONCLUSIONS and n_key not in night_seen:
                    n_name = str(latest_sched.get("name") or "schedule")
                    n_url = str(latest_sched.get("html_url") or "")
                    n_sha = str(latest_sched.get("head_sha") or "")[:9]
                    send_alert(
                        state_dir,
                        "main-ci-red",
                        f"夜跑紅燈：{repo}",
                        f"排程「{n_name}」在 {n_sha} 失敗 {n_url}".strip(),
                        severity="error",
                        env=env,
                        now_utc=now_dt,
                    )
                    night_seen = _append_bounded(night_seen, n_key)
        except GitHubApiError as exc:
            print(f"{stamp} {repo} NIGHT_CHECK_FAILED ({exc})")
            had_api_error = True

    atomic_write_json(state_path, {
        "red_seen": red_seen,
        "was_red": was_red,
        "night_seen": night_seen,
        "updated_at": now_dt.isoformat(timespec="seconds"),
    })
    return {"results": results, "had_api_error": had_api_error}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Monitor default-branch CI across JCV repos.")
    parser.add_argument("--owner", default=os.environ.get("MAIN_CI_OWNER", DEFAULT_OWNER))
    parser.add_argument("--repos", default=os.environ.get("MAIN_CI_REPOS", ",".join(DEFAULT_REPOS)))
    parser.add_argument("--state-dir", default=os.environ.get("JCV_OPS_STATE_DIR", DEFAULT_STATE_DIR))
    parser.add_argument("--now", type=int, default=None)
    args = parser.parse_args(argv)

    repos = tuple(r.strip() for r in args.repos.split(",") if r.strip())
    client = GitHubClient()
    summary = check_repos_once(
        owner=args.owner,
        repos=repos,
        state_dir=Path(args.state_dir),
        client=client,
        now_ts=args.now,
    )
    return 1 if summary["had_api_error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
