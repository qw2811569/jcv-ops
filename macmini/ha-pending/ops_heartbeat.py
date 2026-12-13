#!/usr/bin/env python3
"""Accept a single bounded MacBook monitor report over stdin."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor_summary import PRIVATE, safe_summary

DIRECTORY = Path("/Volumes/JCV-Projects/runtime/jcv-ops/state/macbook-monitors")
NAMES = ("main-ci-red", "deploy-drift")
FIELDS = {"status", "summary", "consecutive_failures", "interval_seconds"}


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def validate_versions(versions):
    if not isinstance(versions, dict) or versions.keys() != {"rk"}:
        raise ValueError("invalid macbook versions")
    rk = versions["rk"]
    if not isinstance(rk, dict) or rk.keys() != {"current", "error"}:
        raise ValueError("invalid rk fields")
    current, error = rk["current"], rk["error"]
    if current is not None:
        # Use the summary redactor's pattern without normalizing or truncating the link.
        if (not isinstance(current, str) or len(current) > 300
                or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", current) or PRIVATE.search(current)):
            raise ValueError("invalid rk current")
        current.encode("utf-8")
    if error is not None:
        if not isinstance(error, str) or len(error) > 200:
            raise ValueError("invalid rk error")
        error.encode("utf-8")


def validate(data, name):
    fields = FIELDS
    if isinstance(data, dict) and name == "deploy-drift" and "macbook_versions" in data:
        validate_versions(data["macbook_versions"])
        fields = FIELDS | {"macbook_versions"}
    if (not isinstance(data, dict) or data.keys() != fields
            or data["status"] not in ("ok", "fail", "drift")
            or not isinstance(data["summary"], str)
            or type(data["consecutive_failures"]) is not int or data["consecutive_failures"] < 0
            or type(data["interval_seconds"]) is not int or data["interval_seconds"] <= 0):
        raise ValueError("invalid monitor data")
    data["summary"].encode("utf-8")


def write(name, raw):
    if name not in NAMES or len(raw) > 4096:
        raise ValueError("invalid name or size")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    validate(data, name)
    data["summary"] = safe_summary(data["summary"])
    data["received_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payload = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")

    # Pin the destination directory through rename. Never follow a redirected
    # state directory or create missing runtime ancestors.
    if DIRECTORY.parent.resolve(strict=True) != DIRECTORY.parent:
        raise ValueError("invalid state directory")
    DIRECTORY.mkdir(mode=0o755, exist_ok=True)
    directory = os.open(DIRECTORY, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        os.fchmod(directory, 0o755)
        tmp = f".{name}.{secrets.token_hex(12)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fchmod(fd, 0o644)
            os.replace(tmp, name + ".json", src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            os.unlink(tmp, dir_fd=directory)
            raise
    finally:
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["write"])
    parser.add_argument("--name", choices=NAMES, required=True)
    args = parser.parse_args()
    try:
        write(args.name, sys.stdin.buffer.read(4097))
    except (ValueError, OSError, RecursionError) as exc:
        print("heartbeat rejected:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
