#!/usr/bin/env python3
"""Compare the deployed revisions from mac-mini with GitHub branch heads."""
import argparse
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor_common import JOBS, interval, record, remote

COMPARE = {"portfolio-dashboard", "jcv-courses", "jcv-ops"}
ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, RecursionError, OverflowError)


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("missing date")
    dt = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
    if dt.tzinfo is None:
        raise ValueError("missing timezone")
    return dt


def sha(value):
    if not isinstance(value, str) or not re.fullmatch("[a-fA-F0-9]{40}", value):
        raise ValueError("invalid SHA")
    return value.lower()


def versions(raw):
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get("schema") != "jcv.prod-versions/v1" or not isinstance(doc["repos"], list):
        raise ValueError("invalid versions")
    timestamp(doc["at"])
    seen = set()
    for row in doc["repos"]:
        repo = row["repo"]
        if (repo in seen or repo not in COMPARE | {"jcv-podcast"}
                or row["compare"] is not (repo in COMPARE) or row["github"] != "qw2811569/" + repo
                or not isinstance(row["source"], str) or not row["source"]):
            raise ValueError("invalid repo")
        seen.add(repo)
        if row["compare"] and (not isinstance(row["branch"], str) or not row["branch"]):
            raise ValueError("invalid branch")
        if row["prod_sha"] is not None:
            sha(row["prod_sha"])
        elif not isinstance(row.get("error"), str):
            raise ValueError("missing version error")
    if seen != COMPARE | {"jcv-podcast"}:
        raise ValueError("incomplete versions")
    return doc["repos"]


def gh_command():
    # LaunchAgent PATH often omits Homebrew. Keep PATH first for custom installs.
    return shutil.which("gh") or shutil.which("gh", path="/opt/homebrew/bin:/usr/local/bin") or "gh"


def diagnostic(exc):
    if isinstance(exc, subprocess.CalledProcessError):
        return f"rc={exc.returncode}"
    return type(exc).__name__


def branch_head(row):
    endpoint = f"repos/{row['github']}/commits/{quote(row['branch'], safe='')}"
    proc = subprocess.run([gh_command(), "api", endpoint], stdin=subprocess.DEVNULL,
                          capture_output=True, check=True, timeout=20)
    data = json.loads(proc.stdout)
    return sha(data["sha"]), timestamp(data["commit"]["committer"]["date"])


def check(grace):
    try:
        rows = versions(remote("ops_prod_versions.py"))
    except ERRORS as exc:
        return "fail", f"ssh 讀取正式版失敗 ({diagnostic(exc)})"
    errors, drift, pending = [], [], []
    for row in rows:
        if not row["compare"]:
            continue
        repo = row["repo"]
        if row["prod_sha"] is None:
            errors.append(f"{repo} 無正式版 SHA")
            continue
        try:
            latest, date = branch_head(row)
        except ERRORS as exc:
            errors.append(f"{repo} gh 失敗 ({diagnostic(exc)})")
            continue
        if latest != row["prod_sha"].lower():
            age = (datetime.now(timezone.utc) - date).total_seconds()
            if age > grace:
                drift.append(f"{repo} 落後 {int(age // 60)} 分鐘")
            else:
                pending.append(repo)
    if errors:
        return "fail", "、".join(errors + drift)
    if drift:
        return "drift", "、".join(drift)
    return "ok", "、".join(pending) + " 寬限期內" if pending else "正式版與分支一致"


def rk_version(path):
    try:
        target = os.readlink(path)
    except OSError as exc:
        reason = "not a symlink" if exc.errno == errno.EINVAL else errno.errorcode.get(exc.errno, "OSError")
        return {"current": None, "error": reason}
    try:
        if re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", target):
            raise ValueError("invalid link")
        current = sha(os.path.basename(target))
    except ValueError:
        return {"current": None, "error": "not a sha"}
    return {"current": current, "error": None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=interval, default=1800)
    parser.add_argument("--grace-seconds", type=int, default=3600)
    parser.add_argument("--rk-current", type=Path, default=Path.home() / ".local/share/rk/current")
    args = parser.parse_args()
    if args.grace_seconds < 0:
        parser.error("negative grace")
    status, summary = check(args.grace_seconds)
    data, errors = record("deploy-drift", status, summary, args.interval,
                          macbook_versions={"rk": rk_version(args.rk_current)})
    log = JOBS / "logs/deploy-drift.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            print(json.dumps(dict(data, at=datetime.now(timezone.utc).isoformat(), errors=errors),
                             ensure_ascii=False), file=stream)
    except OSError:
        return 1
    return int(status == "fail" or bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
