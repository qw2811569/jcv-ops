"""MacBook-only state, bounded SSH calls and heartbeat transport."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
# HA copies the shared redactor beside the installed scripts.
if not (HERE / "monitor_summary.py").is_file():
    sys.path.insert(0, str(HERE.parent / "macmini/ha-pending"))
from monitor_summary import safe_summary

JOBS = Path.home() / "jcv-jobs"
REMOTE = "/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "mac-mini", "/usr/bin/python3", "-I", "-B"]


def interval(value):
    seconds = int(value)
    if seconds <= 0:
        raise argparse.ArgumentTypeError("interval must be positive")
    return seconds


def remote(script, *args, payload=None):
    stdin = {"stdin": subprocess.DEVNULL} if payload is None else {"input": payload}
    return subprocess.run([*SSH, f"{REMOTE}/{script}", *args], **stdin,
                          capture_output=True, check=True, timeout=30).stdout


def last_failures(path):
    try:
        state = json.loads(path.read_bytes())
        count = state.get("consecutive_failures") if isinstance(state, dict) else None
        if type(count) is int and count >= 0:
            return count
    except (FileNotFoundError, ValueError, RecursionError):
        pass  # The previous shell monitor used a different state format.
    return 0


def record(name, status, summary, seconds, *, macbook_versions=None):
    filename = "deploy-drift.state" if name == "deploy-drift" else "main-ci-red.hb-state"
    path = JOBS / "monitor" / filename
    failures = int(status == "fail")
    errors = []
    try:
        if failures:
            failures += last_failures(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as stream:
            json.dump({"consecutive_failures": failures}, stream)
        os.replace(stream.name, path)
    except OSError:
        errors.append("state")
    data = dict(status=status, summary=safe_summary(summary), interval_seconds=seconds,
                consecutive_failures=failures)
    # Keep raw link targets out of the local log, even when the receiver rejects them.
    report = data if macbook_versions is None else dict(data, macbook_versions=macbook_versions)
    try:
        payload = json.dumps(report, ensure_ascii=False).encode("utf-8")
        remote("ops_heartbeat.py", "write", "--name", name, payload=payload)
    except (OSError, UnicodeEncodeError, subprocess.SubprocessError):
        errors.append("heartbeat")
    return data, errors
