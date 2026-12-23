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
import re
import stat
import sys

SOURCES = (
    "runtime/portfolio-dashboard/data",
    "runtime/portfolio-dashboard/logs",
)
DATA_PREFIX = "runtime/portfolio-dashboard/data/"
LOGS_PREFIX = "runtime/portfolio-dashboard/logs/"
EXEMPT_PATTERNS = ("*.log", ".DS_Store", "._*")
BAD_RUN_DIR_RE = re.compile(r"-(?:FAILED(?:-\d+)?|RUNNING)$")
CRITICAL_DATA_ITEMS = (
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
CRITICAL_LOGS_ITEM = "trade-audit"
CRITICAL_ITEMS = CRITICAL_DATA_ITEMS + (CRITICAL_LOGS_ITEM,)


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
    if rel_str.startswith(DATA_PREFIX):
        top = rel_str[len(DATA_PREFIX):].split("/", 1)[0]
        for cat in CRITICAL_DATA_ITEMS:
            if top == cat or top.startswith((cat + "__", cat + ".", cat + "-index.")):
                return cat
        return None
    if rel_str.startswith(LOGS_PREFIX):
        top = rel_str[len(LOGS_PREFIX):].split("/", 1)[0]
        if top.startswith("trade-audit-"):
            return CRITICAL_LOGS_ITEM
    return None


def _is_critical_aux(rel_str: str, cat: str) -> bool:
    if rel_str.lower().endswith(".gcsmeta"):
        return True
    if rel_str.startswith(DATA_PREFIX):
        top = rel_str[len(DATA_PREFIX):].split("/", 1)[0]
        if top.startswith(cat + "-index."):
            return True
    return False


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


def _rel_from_exc(exc: OSError, base_dir: Path) -> str:
    raw = exc.filename
    if not raw:
        return "?"
    try:
        return "/".join(Path(raw).relative_to(base_dir).parts)
    except ValueError:
        return str(raw)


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
    if receipt.get("ok") is not True:
        print("FAIL: 收據 ok 不是 true")
        return 1
    run_dir = receipt.get("run_dir")
    if not isinstance(run_dir, str) or not run_dir or BAD_RUN_DIR_RE.search(run_dir):
        print(f"FAIL: 收據 run_dir 異常 ({run_dir!r})")
        return 1
    arc_sha = manifest.get("archive_sha256")
    entries = manifest.get("entries")
    pkg_name = manifest.get("package", "pd-data")
    started_ts = _parse_iso(receipt.get("started_at"))
    packages = receipt.get("packages")
    if not isinstance(arc_sha, str) or not arc_sha or not isinstance(entries, list) or started_ts is None or not isinstance(packages, list):
        print("FAIL: 收據與 manifest 欄位不完整")
        return 1
    matched_pkg = next(
        (p for p in packages if isinstance(p, dict) and p.get("name") == pkg_name and p.get("sha256") == arc_sha),
        None,
    )
    if matched_pkg is None:
        print("FAIL: 收據與 manifest 不符（archive_sha256 不匹配）")
        return 1
    if matched_pkg.get("ok") is not True or matched_pkg.get("uploaded") is not True:
        print(f"FAIL: 收據內 {pkg_name} 的 ok 或 uploaded 不是 true")
        return 1

    backed: dict[str, dict] = {}
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            backed[entry["path"]] = entry

    m_vanished, m_large, m_secrets = _forced_missing_paths(manifest)

    critical_live = {c: 0 for c in CRITICAL_ITEMS}
    critical_backed = {c: 0 for c in CRITICAL_ITEMS}
    critical_not_backed = {c: 0 for c in CRITICAL_ITEMS}
    critical_modified = {c: 0 for c in CRITICAL_ITEMS}
    critical_symlink_paths: dict[str, set[str]] = {c: set() for c in CRITICAL_ITEMS}
    for rel_str, entry in backed.items():
        cat = _match_critical(rel_str)
        if cat is not None:
            critical_backed[cat] += 1
            if entry.get("type") == "symlink":
                critical_symlink_paths[cat].add(rel_str)

    missing_sources: list[str] = []
    walk_errors: list[str] = []
    disappeared_during_compare: list[str] = []
    disappeared_critical: list[str] = []
    live_paths: set[str] = set()
    same = 0
    modified_after_start: list[str] = []
    mismatch_before_start: list[str] = []
    new_after_start: list[str] = []
    missing_before_start: list[str] = []
    missing_plain: list[str] = []
    vanished_still_live: list[str] = []
    vanished_gone: list[str] = []
    vanished_critical_gone: list[str] = []
    skipped_large_hits: list[str] = []
    skipped_secrets_hits: list[str] = []

    def _record_disappeared(rel_str: str) -> None:
        disappeared_during_compare.append(rel_str)
        cat = _match_critical(rel_str)
        if cat is not None:
            disappeared_critical.append(rel_str)

    def _on_walk_error(exc: OSError) -> None:
        rel_str = _rel_from_exc(exc, base_dir)
        if isinstance(exc, FileNotFoundError):
            _record_disappeared(rel_str)
        else:
            walk_errors.append(f"{rel_str}: {exc.strerror or type(exc).__name__}")

    def _check_entry(fp: Path, rel_str: str) -> None:
        nonlocal same
        try:
            st = fp.lstat()
        except FileNotFoundError:
            _record_disappeared(rel_str)
            return
        except OSError as exc:
            walk_errors.append(f"{rel_str}: {exc.strerror or type(exc).__name__}")
            return
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            return
        cat = _match_critical(rel_str)
        if cat is not None and stat.S_ISLNK(st.st_mode):
            critical_symlink_paths[cat].add(rel_str)
        entry = backed.get(rel_str)
        if entry is None:
            live_paths.add(rel_str)
            if cat is not None:
                if not _is_critical_aux(rel_str, cat):
                    critical_live[cat] += 1
                critical_not_backed[cat] += 1
            birth_ts = getattr(st, "st_birthtime", None)
            if birth_ts is None:
                birth_ts = st.st_ctime
            if rel_str in m_vanished:
                missing_before_start.append(rel_str)
                vanished_still_live.append(rel_str)
            elif rel_str in m_large:
                missing_before_start.append(rel_str)
                skipped_large_hits.append(rel_str)
            elif rel_str in m_secrets:
                missing_before_start.append(rel_str)
                skipped_secrets_hits.append(rel_str)
            elif birth_ts < started_ts:
                missing_before_start.append(rel_str)
                missing_plain.append(rel_str)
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
        except FileNotFoundError:
            _record_disappeared(rel_str)
            return
        except OSError as exc:
            walk_errors.append(f"{rel_str}: {exc.strerror or type(exc).__name__}")
            return
        live_paths.add(rel_str)
        if cat is not None and not _is_critical_aux(rel_str, cat):
            critical_live[cat] += 1
        if matched:
            same += 1
        else:
            if cat is not None:
                critical_modified[cat] += 1
            if st.st_mtime >= started_ts:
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

    for p in sorted(m_vanished - live_paths - set(backed)):
        cat = _match_critical(p)
        if os.path.lexists(base_dir / p):
            missing_before_start.append(p)
            vanished_still_live.append(p)
            if cat is not None:
                critical_not_backed[cat] += 1
        elif cat is not None:
            critical_not_backed[cat] += 1
            vanished_critical_gone.append(p)
        else:
            vanished_gone.append(p)
    for p in sorted(m_large - live_paths - set(backed)):
        missing_before_start.append(p)
        skipped_large_hits.append(p)
        cat = _match_critical(p)
        if cat is not None:
            critical_not_backed[cat] += 1
    for p in sorted(m_secrets - live_paths - set(backed)):
        missing_before_start.append(p)
        skipped_secrets_hits.append(p)
        cat = _match_critical(p)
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
    print(f"vanished_gone={len(vanished_gone)}")
    print(f"manifest_skipped_large={len(m_large)}")
    print(f"manifest_skipped_secrets={len(m_secrets)}")
    print(f"disappeared_during_compare={len(disappeared_during_compare)}")
    print(f"walk_errors={len(walk_errors)}")
    for cat in CRITICAL_ITEMS:
        print(f"critical {cat}: live={critical_live[cat]} backed={critical_backed[cat]} not_backed={critical_not_backed[cat]} modified={critical_modified[cat]}")

    if show_paths:
        for label, items in (
            ("missing_plain", missing_plain),
            ("vanished_still_live", vanished_still_live),
            ("vanished_critical_gone", vanished_critical_gone),
            ("vanished_gone", vanished_gone),
            ("skipped_large", skipped_large_hits),
            ("skipped_secrets", skipped_secrets_hits),
            ("new_after_start", new_after_start),
            ("mismatch_before_start", mismatch_before_start),
            ("modified_after_start", modified_after_start),
            ("in_backup_only", in_backup_only),
            ("disappeared_during_compare", disappeared_during_compare),
            ("walk_errors", walk_errors),
            ("critical_symlinks", sorted(p for s in critical_symlink_paths.values() for p in s)),
        ):
            for entry_path in items:
                print(f"path [{label}] {entry_path}")

    reasons: list[str] = []
    if missing_sources:
        reasons.append("來源不存在: " + ", ".join(missing_sources))
    if walk_errors:
        reasons.append(f"走訪出錯({len(walk_errors)})")
    if disappeared_critical:
        reasons.append(f"比對途中關鍵類消失({len(disappeared_critical)})")
    if same == 0:
        reasons.append("same == 0")
    if skipped_large_hits:
        reasons.append(f"skipped_large={len(skipped_large_hits)}")
    if skipped_secrets_hits:
        reasons.append(f"skipped_secrets={len(skipped_secrets_hits)}")
    if vanished_still_live:
        reasons.append(f"vanished_still_live={len(vanished_still_live)}")
    if vanished_critical_gone:
        reasons.append(f"vanished_critical={len(vanished_critical_gone)}")
    if missing_plain:
        reasons.append(f"missing_before_start={len(missing_plain)}")
    if mismatch_before_start:
        reasons.append(f"mismatch_before_start={len(mismatch_before_start)}")
    empty_critical = [c for c in CRITICAL_DATA_ITEMS if critical_live[c] == 0]
    if empty_critical:
        reasons.append("關鍵類 live=0(" + ", ".join(empty_critical) + ")")
    symlink_critical = [f"{c}={len(critical_symlink_paths[c])}" for c in CRITICAL_ITEMS if critical_symlink_paths[c]]
    if symlink_critical:
        reasons.append("關鍵類含捷徑(" + ", ".join(symlink_critical) + ")")
    dirty_critical = [c for c in CRITICAL_ITEMS if critical_not_backed[c] > 0 or critical_modified[c] > 0]
    if dirty_critical:
        reasons.append("關鍵類有新檔或改過(" + ", ".join(dirty_critical) + ")，再備份一次再比")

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
