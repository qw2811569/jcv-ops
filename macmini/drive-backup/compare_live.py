#!/usr/bin/env python3
"""Read-only comparison between live PD directories and a pd-data backup manifest."""
from __future__ import annotations

import argparse
from datetime import datetime
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

SOURCES = (
    "runtime/portfolio-dashboard/data",
    "runtime/portfolio-dashboard/logs",
)
DATA_PREFIX = "runtime/portfolio-dashboard/data/"
EXEMPT_PATTERNS = ("*.log", ".DS_Store", "._*")
CRITICAL_ITEMS = (
    "holdings.json",
    "holdings-backup",
    "portfolio-snapshots",
    "holdings-evidence",
    "analysis-history",
    "persistent-state-backup",
    "shared-knowledge",
    "strategy-brain.json",
    "events.json",
    "research",
    "tracked-stocks",
    "tdcc-large-holder",
    "news-feed",
    "target-prices",
    "analyst-reports",
    "daily-events",
    "snapshot",
)


def _is_exempt(name: str) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, pat.lower()) for pat in EXEMPT_PATTERNS)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _match_critical(rel_str: str) -> str | None:
    if not rel_str.startswith(DATA_PREFIX):
        return None
    sub = rel_str[len(DATA_PREFIX):]
    top = sub.split("/", 1)[0]
    if top in CRITICAL_ITEMS:
        return top
    if top.startswith("analysis-history"):
        return "analysis-history"
    if top.startswith("research"):
        return "research"
    if top.startswith("tracked-stocks."):
        return "tracked-stocks"
    return None


def _parse_iso(value: object) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.timestamp()


def _forced_missing_paths(manifest: dict) -> tuple[set[str], set[str], set[str]]:
    vanished = {p for p in (manifest.get("vanished") or ()) if isinstance(p, str)}
    skipped_large = {
        x["path"] for x in (manifest.get("skipped_large") or ())
        if isinstance(x, dict) and isinstance(x.get("path"), str)
    }
    skipped_secrets = {
        x["path"] for x in (manifest.get("skipped_secrets") or ())
        if isinstance(x, dict) and isinstance(x.get("path"), str)
    }
    return vanished, skipped_large, skipped_secrets


def compare(manifest_path: Path, receipt_path: Path, base_dir: Path, *, show_paths: bool = False) -> int:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"FAIL: 無法讀取 manifest 或收據 ({type(exc).__name__}: {exc})")
        return 1

    if not isinstance(manifest, dict) or not isinstance(receipt, dict):
        print("FAIL: manifest 或收據格式錯誤")
        return 1
    arc_sha = manifest.get("archive_sha256")
    entries = manifest.get("entries")
    pkg_name = manifest.get("package", "pd-data")
    started_ts = _parse_iso(receipt.get("started_at"))
    packages = receipt.get("packages")
    if (
        not isinstance(arc_sha, str) or not arc_sha
        or not isinstance(entries, list)
        or started_ts is None
        or not isinstance(packages, list)
        or not any(
            isinstance(p, dict) and p.get("name") == pkg_name and p.get("sha256") == arc_sha
            for p in packages
        )
    ):
        print("FAIL: 收據與 manifest 不符（archive_sha256 或 started_at 不匹配）")
        return 1

    backed: dict[str, dict] = {}
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            backed[entry["path"]] = entry

    m_vanished, m_large, m_secrets = _forced_missing_paths(manifest)
    forced_missing = m_vanished | m_large | m_secrets

    critical_live = {c: 0 for c in CRITICAL_ITEMS}
    critical_backed = {c: 0 for c in CRITICAL_ITEMS}
    critical_not_backed = {c: 0 for c in CRITICAL_ITEMS}
    for rel_str in backed:
        cat = _match_critical(rel_str)
        if cat is not None:
            critical_backed[cat] += 1

    missing_sources: list[str] = []
    walk_errors: list[str] = []
    live_paths: set[str] = set()
    same = 0
    modified_after_start: list[str] = []
    mismatch_before_start: list[str] = []
    new_after_start: list[str] = []
    missing_before_start: list[str] = []

    def _on_walk_error(exc: OSError) -> None:
        walk_errors.append(f"{exc.filename or '?'}: {exc.strerror or type(exc).__name__}")

    def _check_entry(fp: Path, rel_str: str) -> None:
        nonlocal same
        try:
            st = fp.lstat()
        except OSError as exc:
            walk_errors.append(f"{rel_str}: {exc.strerror or type(exc).__name__}")
            return
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            return
        live_paths.add(rel_str)
        cat = _match_critical(rel_str)
        if cat is not None:
            critical_live[cat] += 1
        entry = backed.get(rel_str)
        if entry is None:
            if cat is not None:
                critical_not_backed[cat] += 1
            birth_ts = getattr(st, "st_birthtime", None)
            if birth_ts is None:
                birth_ts = st.st_ctime
            if rel_str in forced_missing or birth_ts < started_ts:
                missing_before_start.append(rel_str)
            else:
                new_after_start.append(rel_str)
            return
        try:
            if stat.S_ISLNK(st.st_mode):
                matched = entry.get("type") == "symlink" and os.readlink(fp) == entry.get("linkname")
            else:
                matched = (
                    entry.get("type") == "file"
                    and st.st_size == entry.get("size")
                    and _file_sha256(fp) == entry.get("sha256")
                )
        except OSError as exc:
            walk_errors.append(f"{rel_str}: {exc.strerror or type(exc).__name__}")
            return
        if matched:
            same += 1
        elif st.st_mtime >= started_ts:
            modified_after_start.append(rel_str)
        else:
            mismatch_before_start.append(rel_str)

    for rel_root in SOURCES:
        root_path = base_dir / rel_root
        if not root_path.is_dir():
            missing_sources.append(rel_root)
            continue
        for cur, dirs, files in os.walk(root_path, followlinks=False, onerror=_on_walk_error):
            rrel = Path(cur).relative_to(base_dir).parts
            real_dirs: list[str] = []
            for dn in sorted(dirs):
                dp = Path(cur) / dn
                if dp.is_symlink():
                    if not _is_exempt(dn):
                        _check_entry(dp, "/".join(rrel + (dn,)))
                else:
                    real_dirs.append(dn)
            dirs[:] = real_dirs
            for fn in sorted(files):
                if _is_exempt(fn):
                    continue
                _check_entry(Path(cur) / fn, "/".join(rrel + (fn,)))

    for extra_missing in sorted(forced_missing - live_paths - set(backed)):
        missing_before_start.append(extra_missing)
        cat = _match_critical(extra_missing)
        if cat is not None:
            critical_not_backed[cat] += 1

    in_backup_only = sorted(set(backed) - live_paths)

    print(f"same={same}")
    print(f"modified_after_start={len(modified_after_start)}")
    print(f"mismatch_before_start={len(mismatch_before_start)}")
    print(f"new_after_start={len(new_after_start)}")
    print(f"missing_before_start={len(missing_before_start)}")
    print(f"in_backup_only={len(in_backup_only)}")
    print(f"manifest_vanished={len(m_vanished)}")
    print(f"manifest_skipped_large={len(m_large)}")
    print(f"manifest_skipped_secrets={len(m_secrets)}")
    print(f"walk_errors={len(walk_errors)}")
    for cat in CRITICAL_ITEMS:
        print(f"critical {cat}: live={critical_live[cat]} backed={critical_backed[cat]} not_backed={critical_not_backed[cat]}")

    if show_paths:
        for label, items in (
            ("missing_before_start", missing_before_start),
            ("new_after_start", new_after_start),
            ("mismatch_before_start", mismatch_before_start),
            ("modified_after_start", modified_after_start),
            ("in_backup_only", in_backup_only),
            ("walk_errors", walk_errors),
        ):
            for entry_path in items:
                print(f"path [{label}] {entry_path}")

    reasons: list[str] = []
    if missing_sources:
        reasons.append("來源不存在: " + ", ".join(missing_sources))
    if walk_errors:
        reasons.append(f"走訪出錯({len(walk_errors)})")
    if same == 0:
        reasons.append("same == 0")
    if missing_before_start:
        reasons.append(f"missing_before_start={len(missing_before_start)}")
    if mismatch_before_start:
        reasons.append(f"mismatch_before_start={len(mismatch_before_start)}")
    crit_missing = [c for c in CRITICAL_ITEMS if critical_not_backed[c] > 0]
    if crit_missing:
        reasons.append("關鍵類未備份(" + ", ".join(crit_missing) + ")：有新檔，再備份一次再比")

    if reasons:
        print("FAIL: " + "；".join(reasons))
        return 1
    print("PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--base", default="/Volumes/JCV-Projects")
    parser.add_argument("--show-paths", action="store_true")
    args = parser.parse_args(argv)
    return compare(
        Path(args.manifest).expanduser(),
        Path(args.receipt).expanduser(),
        Path(args.base).expanduser(),
        show_paths=args.show_paths,
    )


if __name__ == "__main__":
    sys.exit(main())
