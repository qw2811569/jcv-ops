#!/usr/bin/env python3
"""Weekly backup of external SSD data and git bundles to Google Drive folder."""
from __future__ import annotations

import argparse, fnmatch, hashlib, io, json, os, re, shutil, stat, subprocess, sys, tarfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

TAIPEI, TOOL_NAME, CHUNK = timezone(timedelta(hours=8)), "jcv-drive-backup", 65536
MEM_BUF_LIMIT, SECRET_SCAN_MAX_BYTES = 64 * 1024 * 1024, 5 * 1024 * 1024
BUNDLE_CREATE_TIMEOUT, BUNDLE_VERIFY_TIMEOUT = 1800, 600
DATE_RE, DRIVE_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$"), re.compile(r"^[A-Za-z0-9_-]{16,64}$")
HARD_EXCLUDES = (
    "*.env", "*.env.*", ".env*", "*oauth*", "*credential*", "*.pem", "*.key", "keys",
    "*token*", "*secret*", ".podcast-local.json", "trial-1", "answer-side-notes",
    "node_modules", ".cache", ".tmp", "._*", ".DS_Store",
)
SECRET_PATTERNS = (
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai_like_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    ("github_token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{30,}|gho_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("google_oauth_token", re.compile(r"\bya29\.[0-9A-Za-z._-]{20,}")),
    ("google_refresh_token", re.compile(r"(?<![A-Za-z0-9_/-])1//0[0-9A-Za-z_-]{20,}")),
    ("slack_token", re.compile(r"\bxox[abp]-[0-9A-Za-z-]{10,}")),
    ("telegram_bot_token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)

def _hash_stream(src, dst=None) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    for buf in iter(lambda: src.read(CHUNK), b""):
        if dst is not None:
            dst.write(buf)
        digest.update(buf)
        total += len(buf)
    return digest.hexdigest(), total

def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return _hash_stream(handle)[0]
def _matches_any(rel_parts: tuple[str, ...], patterns: tuple[str, ...], *, any_part: bool) -> bool:
    joined = "/".join(rel_parts).lower()
    targets = [p.lower() for p in rel_parts] if any_part else [rel_parts[-1].lower()]
    for pat in patterns:
        pl = pat.lower()
        if "/" in pl and fnmatch.fnmatchcase(joined, pl):
            return True
        if any(fnmatch.fnmatchcase(t, pl) for t in targets):
            return True
    return False
def is_excluded(rel_parts: tuple[str, ...], extra: tuple[str, ...]) -> bool:
    return _matches_any(rel_parts, HARD_EXCLUDES + extra, any_part=True)
def is_included(rel_parts: tuple[str, ...], includes: tuple[str, ...]) -> bool:
    return True if not includes else _matches_any(rel_parts, includes, any_part=False)
def detect_secret(data: bytes) -> str | None:
    if len(data) >= SECRET_SCAN_MAX_BYTES or b"\x00" in data[:8192]:
        return None
    text = data.decode("utf-8", errors="ignore")
    for kind, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return kind
    return None
def max_file_bytes(pkg: dict) -> int | None:
    value = pkg.get("max_file_mib")
    return None if value is None else int(float(value) * 1024 * 1024)
def is_blackout(now: datetime) -> bool:
    local = now.astimezone(TAIPEI)
    return local.weekday() in (2, 4) and 13 <= local.hour < 22

def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)

def _copy_atomic(src: Path, dst_dir: Path) -> Path:
    dst_dir.mkdir(parents=True, exist_ok=True)
    final = dst_dir / src.name
    part = dst_dir / (src.name + ".part")
    with src.open("rb") as rf, part.open("wb") as wf:
        _hash_stream(rf, wf)
        wf.flush()
        os.fsync(wf.fileno())
    os.replace(part, final)
    return final

def _clean_partials(directory: Path) -> None:
    if not directory.is_dir():
        return
    for entry in os.scandir(directory):
        if entry.name.endswith((".part", ".snap.tmp")):
            try:
                if entry.is_file(follow_symlinks=False) or entry.is_symlink():
                    os.unlink(entry.path)
            except OSError:
                pass
def _dir_size(path: Path) -> int:
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in sorted(dirs) if not os.path.islink(os.path.join(root, d))]
        for fn in sorted(files):
            fp = Path(root) / fn
            try:
                if not fp.is_symlink():
                    total += fp.lstat().st_size
            except OSError:
                pass
    return total

def collect_entries(pkg: dict) -> tuple[list[tuple[Path, str, str, int]], list[str], list[dict]]:
    base, extra, includes, limit = Path(pkg["base"]), tuple(pkg.get("exclude") or ()), tuple(pkg.get("include") or ()), max_file_bytes(pkg)
    entries, excluded, skipped_large = [], [], []
    if pkg.get("type") == "git-bundle":
        for rel in pkg["paths"]:
            repo = base / rel
            if not ((repo / ".git").exists() or ((repo / "HEAD").is_file() and (repo / "objects").is_dir())):
                raise FileNotFoundError(f"git repository not found: {repo}")
            entries.append((repo, rel, "repo", _dir_size(repo)))
        return entries, excluded, skipped_large

    def _visit(fp: Path, rel_parts: tuple[str, ...]) -> bool:
        rel_str = "/".join(rel_parts)
        if is_excluded(rel_parts, extra):
            excluded.append(rel_str)
            return False
        if fp.is_symlink():
            if is_included(rel_parts, includes):
                entries.append((fp, rel_str, "symlink", 0))
            return False
        try:
            fst = fp.lstat()
        except FileNotFoundError:
            return False
        if stat.S_ISDIR(fst.st_mode):
            return True
        if stat.S_ISREG(fst.st_mode) and is_included(rel_parts, includes):
            if limit is not None and fst.st_size > limit:
                skipped_large.append({"path": rel_str, "size": fst.st_size})
            else:
                entries.append((fp, rel_str, "file", fst.st_size))
        return False

    for rel in pkg["paths"]:
        src = base / rel
        if not os.path.lexists(src):
            raise FileNotFoundError(f"missing source path: {src}")
        if not _visit(src, Path(rel).parts):
            continue
        for root, dirs, files in os.walk(src, followlinks=False):
            rrel = Path(root).relative_to(base).parts
            dirs[:] = [d for d in sorted(dirs) if _visit(Path(root) / d, rrel + (d,))]
            for fn in sorted(files):
                _visit(Path(root) / fn, rrel + (fn,))
    return entries, excluded, skipped_large

def verify_tar(tar_path: Path, expected: list[dict]) -> None:
    seen: list[dict] = []
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.issym():
                seen.append({"path": member.name, "type": "symlink", "size": 0, "linkname": member.linkname})
            elif member.isreg():
                ef = tf.extractfile(member)
                if ef is None:
                    raise RuntimeError(f"cannot read tar member: {member.name}")
                dg, total = _hash_stream(ef)
                seen.append({"path": member.name, "type": "file", "size": total, "sha256": dg})
    if len(seen) != len(expected) or {e["path"]: e for e in expected} != {e["path"]: e for e in seen}:
        raise RuntimeError(f"tar verification mismatch: expected {len(expected)} entries, got {len(seen)}")

def _read_for_tar(src: Path, snap: Path, limit: int | None):
    with src.open("rb") as rf:
        st = os.fstat(rf.fileno())
        if limit is not None and st.st_size > limit:
            return "too_large", st, st.st_size, "", None
        chunks: list[bytes] = []
        total, digest, wf = 0, hashlib.sha256(), None
        if st.st_size > MEM_BUF_LIMIT:
            wf = snap.open("wb")
        try:
            for buf in iter(lambda: rf.read(CHUNK), b""):
                total += len(buf)
                if limit is not None and total > limit:
                    return "too_large", st, total, "", None
                if wf is None and total > MEM_BUF_LIMIT:
                    wf = snap.open("wb")
                    for prev in chunks:
                        wf.write(prev)
                        digest.update(prev)
                    chunks.clear()
                if wf is not None:
                    wf.write(buf)
                    digest.update(buf)
                else:
                    chunks.append(buf)
        finally:
            if wf is not None:
                wf.close()
        if wf is not None:
            return "snap", st, total, digest.hexdigest(), None
        data = b"".join(chunks)
        return "mem", st, len(data), hashlib.sha256(data).hexdigest(), data

def build_tar(pkg: dict, entries: list[tuple[Path, str, str, int]], stage: Path, skipped_large_init: list[dict] | None = None) -> tuple[list[Path], dict]:
    name, limit = pkg["name"], max_file_bytes(pkg)
    stage.mkdir(parents=True, exist_ok=True)
    tar_path, tar_part, snap = stage / f"{name}.tar.gz", stage / f"{name}.tar.gz.part", stage / f".{name}.snap.tmp"
    manifest_entries, skipped_large, skipped_secrets = [], list(skipped_large_init or ()), []
    try:
        with tarfile.open(tar_part, "w:gz", format=tarfile.PAX_FORMAT) as tf:
            for src, arc, kind, _ in entries:
                try:
                    if kind == "symlink":
                        link, st = os.readlink(src), src.lstat()
                        ti = tarfile.TarInfo(arc)
                        ti.type, ti.linkname, ti.mode, ti.mtime = tarfile.SYMTYPE, link, 0o777, int(st.st_mtime)
                        tf.addfile(ti)
                        manifest_entries.append({"path": arc, "type": "symlink", "size": 0, "linkname": link})
                        continue
                    mode, st, total, dg, data = _read_for_tar(src, snap, limit)
                except FileNotFoundError:
                    continue
                if mode == "too_large":
                    snap.unlink(missing_ok=True)
                    skipped_large.append({"path": arc, "size": total})
                    continue
                secret_kind = detect_secret(data) if mode == "mem" and data is not None else None
                if secret_kind is not None:
                    skipped_secrets.append({"path": arc, "kind": secret_kind})
                    continue
                ti = tarfile.TarInfo(arc)
                ti.size, ti.mode, ti.mtime = total, st.st_mode & 0o777, int(st.st_mtime)
                if mode == "mem" and data is not None:
                    tf.addfile(ti, io.BytesIO(data))
                else:
                    with snap.open("rb") as sf:
                        tf.addfile(ti, sf)
                    snap.unlink(missing_ok=True)
                manifest_entries.append({"path": arc, "type": "file", "size": total, "sha256": dg})
    finally:
        snap.unlink(missing_ok=True)
    os.replace(tar_part, tar_path)
    verify_tar(tar_path, manifest_entries)
    arc_size, arc_sha, mp = tar_path.stat().st_size, sha256_file(tar_path), stage / f"{name}.manifest.json"
    _write_json_atomic(mp, {"package": name, "archive": tar_path.name, "archive_size": arc_size, "archive_sha256": arc_sha, "file_count": len(manifest_entries), "entries": manifest_entries, "skipped_large": skipped_large, "skipped_secrets": skipped_secrets})
    return [tar_path, mp], {"name": name, "file_count": len(manifest_entries), "size": arc_size, "sha256": arc_sha, "skipped_large": skipped_large, "skipped_secrets": skipped_secrets}

def build_bundles(pkg: dict, entries: list[tuple[Path, str, str, int]], stage: Path) -> tuple[list[Path], dict]:
    name, arts, manifest_entries, total_size = pkg["name"], [], [], 0
    stage.mkdir(parents=True, exist_ok=True)
    for repo, rel, _, _ in entries:
        bname = rel.strip("/").replace("/", "__") + ".bundle"
        bpath, bpart = stage / bname, stage / (bname + ".part")
        subprocess.run(["git", "-C", str(repo), "bundle", "create", str(bpart), "--all"], check=True, timeout=BUNDLE_CREATE_TIMEOUT)
        os.replace(bpart, bpath)
        subprocess.run(["git", "-C", str(repo), "bundle", "verify", str(bpath)], check=True, timeout=BUNDLE_VERIFY_TIMEOUT, stdout=subprocess.DEVNULL)
        sz, dg = bpath.stat().st_size, sha256_file(bpath)
        total_size += sz
        arts.append(bpath)
        manifest_entries.append({"bundle": bname, "repo": rel, "size": sz, "sha256": dg, "verified": True})
    mp = stage / f"{name}.manifest.json"
    _write_json_atomic(mp, {"package": name, "type": "git-bundle", "entries": manifest_entries})
    return arts + [mp], {"name": name, "file_count": len(manifest_entries), "size": total_size, "sha256": sha256_file(mp), "skipped_large": [], "skipped_secrets": []}

def is_uploaded(path: Path) -> bool:
    try:
        xa = subprocess.run(["xattr", "-p", "com.google.drivefs.item-id#S", str(path)], capture_output=True, text=True, timeout=10)
        val = xa.stdout.strip()
        if xa.returncode != 0 or not DRIVE_ID_RE.fullmatch(val) or val.lower().startswith("local"):
            return False
        fp = subprocess.run(["fileproviderctl", "evaluate", str(path)], capture_output=True, text=True, timeout=15)
        required = ("isUploaded = 1;", "isUploading = 0;", "hasUnresolvedConflicts = 0;", "isExcludedFromSync = 0;")
        return fp.returncode == 0 and all(tok in fp.stdout for tok in required)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False

def wait_uploaded(paths: list[Path], timeout_sec: float, poll_sec: float) -> bool:
    deadline = time.monotonic() + timeout_sec
    while not all(is_uploaded(p) for p in paths):
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(poll_sec, max(0.0, deadline - time.monotonic())))
    return True

def prune_old_backups(dest: Path, keep: int) -> list[str]:
    valid: list[str] = []
    for entry in os.scandir(dest):
        if not DATE_RE.fullmatch(entry.name) or not entry.is_dir(follow_symlinks=False):
            continue
        rec = Path(entry.path) / "backup-receipt.json"
        try:
            data = json.loads(rec.read_text(encoding="utf-8")) if stat.S_ISREG(rec.lstat().st_mode) else None
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("tool") == TOOL_NAME and data.get("ok") is True:
            valid.append(entry.name)
    valid.sort(reverse=True)
    for old in valid[keep:]:
        shutil.rmtree(dest / old)
    return valid[keep:]

def preflight(cfg: dict, now: datetime, dry_run: bool) -> str | None:
    if is_blackout(now):
        return f"blackout window (Wed/Fri 13:00-22:00 Asia/Taipei): {now.astimezone(TAIPEI).isoformat()}"
    if dry_run:
        return None
    dest = Path(cfg["destination"]).expanduser()
    if not dest.is_dir() or not os.access(dest, os.W_OK | os.X_OK):
        return f"destination missing or not writable: {dest}"
    gi = 1024 ** 3
    for key, dp, dg in (("internal", "/", 15), ("external", "/Volumes/JCV-Projects", 10)):
        min_gib = cfg.get(f"min_{key}_gib", dg)
        if shutil.disk_usage(cfg.get(f"{key}_disk_path", dp)).free <= min_gib * gi:
            return f"{key} disk free space <= {min_gib} GiB"
    return None

def _run_dry_run(packages: list[dict]) -> int:
    sf = sb = se = sl = 0
    for pkg in packages:
        entries, excl, skipped_large = collect_entries(pkg)
        pkg_bytes = sum(e[3] for e in entries)
        sf, sb, se, sl = sf + len(entries), sb + pkg_bytes, se + len(excl), sl + len(skipped_large)
        print(f"PACKAGE {pkg['name']}: files={len(entries)} size={pkg_bytes} bytes excluded={len(excl)} skipped_large={len(skipped_large)}")
        for _, rel, kind, sz in entries:
            print(f"  + [{kind}] {rel} ({sz})")
        for ex in excl:
            print(f"  - [excluded] {ex}")
        for item in skipped_large:
            print(f"  - [skipped_large] {item['path']} ({item['size']})")
    print(f"TOTAL: packages={len(packages)} files={sf} size={sb} bytes ({sb / (1024 ** 3):.2f} GiB) excluded={se} skipped_large={sl}")
    return 0

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--now")
    args = ap.parse_args(argv)
    now = datetime.now(TAIPEI) if not args.now else datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    now = now.replace(tzinfo=TAIPEI) if now.tzinfo is None else now
    cfg = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8"))
    rec_path = Path(cfg.get("receipt_path", "~/Library/Logs/jcv-drive-backup/last.json")).expanduser()
    err = preflight(cfg, now, args.dry_run)
    if err:
        print(f"REFUSED: {err}", file=sys.stderr)
        if not args.dry_run and not is_blackout(now):
            _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": False, "result": "preflight_failed", "error": err, "finished_at": now.astimezone(TAIPEI).isoformat(), "packages": []})
        return 1
    if args.dry_run:
        return _run_dry_run(cfg["packages"])
    try:
        os.nice(10)
    except OSError:
        pass
    t0, date_str = time.monotonic(), now.astimezone(TAIPEI).strftime("%Y-%m-%d")
    stage, dest_dir = Path(cfg["staging_dir"]).expanduser() / date_str, Path(cfg["destination"]).expanduser() / date_str
    timeout, poll = float(cfg.get("upload_timeout_sec", 1800)), float(cfg.get("upload_poll_sec", 5))
    _clean_partials(stage)
    _clean_partials(dest_dir)
    results, all_ok, pruned = [], True, []
    for pkg in cfg["packages"]:
        pt0 = time.monotonic()
        try:
            entries, _, skipped_large = collect_entries(pkg)
            arts, info = build_bundles(pkg, entries, stage) if pkg.get("type") == "git-bundle" else build_tar(pkg, entries, stage, skipped_large)
            copied = [_copy_atomic(a, dest_dir) for a in arts]
            for art in arts:
                art.unlink(missing_ok=True)
            up = wait_uploaded(copied, timeout, poll)
            all_ok = all_ok and up
            row = {**info, "uploaded": up, "ok": up, "elapsed_sec": round(time.monotonic() - pt0, 2)}
            if not up:
                row["error"] = "upload confirmation timed out"
            results.append(row)
        except Exception as exc:
            all_ok = False
            results.append({"name": pkg["name"], "file_count": 0, "size": 0, "sha256": None, "uploaded": False, "ok": False, "elapsed_sec": round(time.monotonic() - pt0, 2), "skipped_large": [], "skipped_secrets": [], "error": f"{type(exc).__name__}: {exc}"})
    shutil.rmtree(stage, ignore_errors=True)
    if all_ok:
        day_rec = dest_dir / "backup-receipt.json"
        _write_json_atomic(day_rec, {"tool": TOOL_NAME, "ok": True, "date": date_str, "finished_at": datetime.now(TAIPEI).isoformat(), "packages": results})
        if wait_uploaded([day_rec], timeout, poll):
            pruned = prune_old_backups(dest_dir.parent, int(cfg.get("keep_backups", 4)))
        else:
            all_ok = False
    _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": all_ok, "result": "ok" if all_ok else "failed", "date": date_str, "finished_at": datetime.now(TAIPEI).isoformat(), "elapsed_sec": round(time.monotonic() - t0, 2), "packages": results, "pruned": pruned})
    return 0 if all_ok else 1

if __name__ == "__main__":
    sys.exit(main())
