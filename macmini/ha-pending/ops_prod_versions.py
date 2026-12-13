#!/usr/bin/env python3
"""Read deployment SHAs without running git or contacting any service."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re

RUNTIME = Path("/Volumes/JCV-Projects/runtime")
# repo, source relative to runtime, GitHub branch (None = report only)
REPOS = (
    ("portfolio-dashboard", "portfolio-dashboard/current", "main"),
    ("jcv-courses", "live-edit/course-adapters/courses/current", "deploy/map-login-on-32153c6a"),
    ("jcv-ops", "_cd/state.json", "main"),
    ("jcv-podcast", "jcv-podcast/.git/HEAD", None),
)


def git_head(path):
    head = path.read_text(encoding="utf-8").strip()
    if not head.startswith("ref:"):
        return head
    ref = head[4:].strip()
    if not ref.startswith("refs/") or ".." in ref or any(c.isspace() for c in ref):
        raise ValueError("invalid HEAD ref")
    loose = path.parent / ref
    if not loose.resolve().is_relative_to((path.parent / "refs").resolve()):
        raise ValueError("invalid ref path")
    try:
        return loose.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        with (path.parent / "packed-refs").open(encoding="utf-8") as stream:
            for line in stream:
                sha, _, name = line.strip().partition(" ")
                if name == ref:
                    return sha
    raise ValueError("missing packed ref")


def read_sha(path, github):
    if path.name == "current":
        if not path.is_symlink() or not path.is_dir():
            raise ValueError("current must link to a directory")
        sha = path.resolve(strict=True).name
    elif path.name == "state.json":
        state = json.loads(path.read_bytes())
        sha = state["repos"][github]["last_completed_sha"]
    else:
        sha = git_head(path)
    if not isinstance(sha, str) or not re.fullmatch("[a-fA-F0-9]{40}", sha):
        raise ValueError("invalid SHA")
    return sha.lower()


def report(runtime):
    rows = []
    for repo, source, branch in REPOS:
        github = "qw2811569/" + repo
        row = dict(repo=repo, source=source, github=github, branch=branch,
                   compare=branch is not None, prod_sha=None)
        try:
            row["prod_sha"] = read_sha(runtime / source, github)
        except (OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
            # Never reflect the contents of a bad state file or ref.
            row["error"] = str(exc) if type(exc) is ValueError else type(exc).__name__
        rows.append(row)
    return {"schema": "jcv.prod-versions/v1", "at": datetime.now(timezone.utc).isoformat(), "repos": rows}


if __name__ == "__main__":
    print(json.dumps(report(RUNTIME)))
