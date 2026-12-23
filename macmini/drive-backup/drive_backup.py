#!/usr/bin/env python3
"""Weekly backup of external SSD data and git bundles to Google Drive folder."""
from __future__ import annotations

import argparse, codecs, fcntl, fnmatch, hashlib, io, json, os, re, shutil, stat, subprocess, sys, tarfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

TAIPEI, TOOL_NAME, CHUNK, SCAN_CHUNK, SCAN_TAIL = timezone(timedelta(hours=8)), "jcv-drive-backup", 65536, 262144, 512
MEM_BUF_LIMIT, BUNDLE_CREATE_TIMEOUT, BUNDLE_VERIFY_TIMEOUT = 64 * 1024 * 1024, 1800, 600
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RUN_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}$")
FAILED_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}-FAILED(?:-\d+)?$")
DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
HARD_EXCLUDES = (
    "*.env", "*.env.*", ".env*", "*oauth*", "*credential*", "*.pem", "*.key", "keys",
    "*token*.json", "*token*.txt", "*token*.env", "token", ".token*",
    "*secret*.json", "*secret*.txt", "*secret*.env", "*secret*.yaml", "*secret*.yml", "secret", ".secret*",
    ".podcast-local.json", "trial-1", "answer-side-notes", "node_modules", ".cache", ".tmp", "._*", ".DS_Store",
)
SECRET_PATTERNS = (
    ("anthropic_key", re.compile(r"\bsk-ant-([A-Za-z0-9_-]{20,})")),
    ("openai_like_key", re.compile(r"\bsk-proj-([A-Za-z0-9_-]{20,})")),
    ("openai_like_key", re.compile(r"\bsk-(?=[A-Za-z0-9]*[A-Z])(?=[A-Za-z0-9]*[a-z])(?=[A-Za-z0-9]*[0-9])([A-Za-z0-9]{20,})")),
    ("github_token", re.compile(r"\b(?:ghp_|gho_)([A-Za-z0-9]{30,})")),
    ("github_token", re.compile(r"\bgithub_pat_([A-Za-z0-9_]{20,})")),
    ("google_api_key", re.compile(r"\bAIza([0-9A-Za-z_-]{30,})")),
    ("google_oauth_token", re.compile(r"\bya29\.([0-9A-Za-z._-]{20,})")),
    ("google_refresh_token", re.compile(r"(?<![A-Za-z0-9_/-])1//0([0-9A-Za-z_-]{20,})")),
    ("slack_token", re.compile(r"\bxox[abp]-([0-9A-Za-z-]{10,})")),
    ("telegram_bot_token", re.compile(r"(?:(?<![A-Za-z0-9_])|\bbot)\d{8,10}:([A-Za-z0-9_-]{35})\b")),
    ("private_key", re.compile(r"(-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----)")),
)

def _raise_os_error(exc: OSError) -> None:
    raise exc
def _hash_stream(src, dst=None) -> tuple[str, int]:
    digest, total = hashlib.sha256(), 0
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
        if ("/" in pl and fnmatch.fnmatchcase(joined, pl)) or any(fnmatch.fnmatchcase(t, pl) for t in targets):
            return True
    return False
def is_excluded(rel_parts: tuple[str, ...], extra: tuple[str, ...]) -> bool:
    return _matches_any(rel_parts, HARD_EXCLUDES + extra, any_part=True)
def is_included(rel_parts: tuple[str, ...], includes: tuple[str, ...]) -> bool:
    return True if not includes else _matches_any(rel_parts, includes, any_part=False)
def _detect_text_encoding(sample: bytes) -> str | None:
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    head = sample[:2048]
    if len(head) >= 8:
        even_nul, odd_nul, pairs = head[0::2].count(0), head[1::2].count(0), len(head) // 2
        if odd_nul >= pairs * 0.4 and even_nul <= pairs * 0.1:
            return "utf-16-le"
        if even_nul >= pairs * 0.4 and odd_nul <= pairs * 0.1:
            return "utf-16-be"
    return None if b"\x00" in sample else "utf-8"
def detect_secret_text(text: str) -> str | None:
    for kind, pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            if kind == "private_key" or len(set(match.group(1))) > 1:
                return kind
    return None
def scan_stream_for_secret(stream) -> tuple[bool, str | None]:
    chunk = stream.read(SCAN_CHUNK)
    if not chunk:
        return True, None
    enc = _detect_text_encoding(chunk[:8192])
    if enc is None:
        return False, None
    decoder, tail = codecs.getincrementaldecoder(enc)(errors="ignore"), ""
    while chunk:
        text = tail + decoder.decode(chunk, final=False)
        kind = detect_secret_text(text)
        if kind is not None:
            return True, kind
        tail, chunk = text[-SCAN_TAIL:], stream.read(SCAN_CHUNK)
    return True, detect_secret_text(tail + decoder.decode(b"", final=True))
def max_file_bytes(pkg: dict) -> int | None:
    value = pkg.get("max_file_mib")
    return None if value is None else int(float(value) * 1024 * 1024)
def is_blackout(now: datetime) -> bool:
    local = now.astimezone(TAIPEI)
    return local.weekday() in (2, 4) and 13 <= local.hour < 22

def _write_json_atomic(path: Path, data: dict, *, create_parent: bool = True) -> None:
    if create_parent:
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
def _copy_atomic(src: Path, dst_dir: Path) -> tuple[Path, int, str]:
    if not dst_dir.is_dir():
        raise FileNotFoundError(f"run destination disappeared: {dst_dir}")
    final, part = dst_dir / src.name, dst_dir / (src.name + ".part")
    with src.open("rb") as rf, part.open("wb") as wf:
        src_sha, size = _hash_stream(rf, wf)
        wf.flush()
        os.fsync(wf.fileno())
    os.replace(part, final)
    if sha256_file(final) != src_sha:
        raise RuntimeError(f"post-copy SHA-256 mismatch for {final.name}")
    return final, size, src_sha
def _clean_staging_root(staging_root: Path) -> None:
    if not staging_root.is_dir():
        return
    for entry in os.scandir(staging_root):
        name = entry.name
        try:
            if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                if name.endswith((".part", ".snap.tmp")):
                    os.unlink(entry.path)
            elif entry.is_dir(follow_symlinks=False) and (RUN_DIR_RE.fullmatch(name) or DATE_RE.fullmatch(name) or FAILED_DIR_RE.fullmatch(name)):
                shutil.rmtree(entry.path)
        except OSError:
            pass
def _dir_size(path: Path) -> int:
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False, onerror=_raise_os_error):
        dirs[:] = [d for d in sorted(dirs) if not os.path.islink(os.path.join(root, d))]
        for fn in sorted(files):
            fp = Path(root) / fn
            try:
                if not fp.is_symlink():
                    total += fp.lstat().st_size
            except FileNotFoundError:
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
        if not entries:
            raise RuntimeError(f"package {pkg['name']} has 0 repositories")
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
            (skipped_large.append({"path": rel_str, "size": fst.st_size}) if limit is not None and fst.st_size > limit else entries.append((fp, rel_str, "file", fst.st_size)))
        return False
    for rel in pkg["paths"]:
        src = base / rel
        if not os.path.lexists(src):
            raise FileNotFoundError(f"missing source path: {src}")
        if not _visit(src, Path(rel).parts):
            continue
        for root, dirs, files in os.walk(src, followlinks=False, onerror=_raise_os_error):
            rrel = Path(root).relative_to(base).parts
            dirs[:] = [d for d in sorted(dirs) if _visit(Path(root) / d, rrel + (d,))]
            for fn in sorted(files):
                _visit(Path(root) / fn, rrel + (fn,))
    if not entries:
        raise RuntimeError(f"package {pkg['name']} matched 0 files")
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
        chunks, total, digest = [], 0, hashlib.sha256()
        wf = snap.open("wb") if st.st_size > MEM_BUF_LIMIT else None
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
def build_tar(pkg: dict, entries: list[tuple[Path, str, str, int]], stage: Path, excluded: list[str] | None = None, skipped_large_init: list[dict] | None = None) -> tuple[list[Path], dict]:
    name, limit = pkg["name"], max_file_bytes(pkg)
    stage.mkdir(parents=True, exist_ok=True)
    tar_path, tar_part, snap = stage / f"{name}.tar.gz", stage / f"{name}.tar.gz.part", stage / f".{name}.snap.tmp"
    manifest_entries, excluded_list = [], list(excluded or ())
    skipped_large, skipped_secrets, not_scanned, source_bytes = list(skipped_large_init or ()), [], 0, 0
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
                if mode == "mem" and data is not None:
                    was_scanned, secret_kind = scan_stream_for_secret(io.BytesIO(data))
                else:
                    with snap.open("rb") as sf:
                        was_scanned, secret_kind = scan_stream_for_secret(sf)
                not_scanned += int(not was_scanned)
                if secret_kind is not None:
                    snap.unlink(missing_ok=True)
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
                source_bytes += total
                manifest_entries.append({"path": arc, "type": "file", "size": total, "sha256": dg})
    finally:
        snap.unlink(missing_ok=True)
    if not manifest_entries:
        tar_part.unlink(missing_ok=True)
        raise RuntimeError(f"package {name} has 0 archived files after filtering")
    os.replace(tar_part, tar_path)
    verify_tar(tar_path, manifest_entries)
    arc_size, arc_sha, mp = tar_path.stat().st_size, sha256_file(tar_path), stage / f"{name}.manifest.json"
    _write_json_atomic(mp, {"package": name, "archive": tar_path.name, "archive_size": arc_size, "archive_sha256": arc_sha, "source_bytes": source_bytes, "file_count": len(manifest_entries), "entries": manifest_entries, "excluded": excluded_list, "skipped_large": skipped_large, "skipped_secrets": skipped_secrets, "not_scanned": not_scanned})
    return [tar_path, mp], {"name": name, "file_count": len(manifest_entries), "size": arc_size, "source_bytes": source_bytes, "sha256": arc_sha, "excluded_count": len(excluded_list), "skipped_large": skipped_large, "skipped_secrets": skipped_secrets, "not_scanned": not_scanned}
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
    _write_json_atomic(mp, {"package": name, "type": "git-bundle", "entries": manifest_entries, "excluded": []})
    return arts + [mp], {"name": name, "file_count": len(manifest_entries), "size": total_size, "source_bytes": total_size, "sha256": sha256_file(mp), "excluded_count": 0, "skipped_large": [], "skipped_secrets": [], "not_scanned": 0}
def _is_good_backup(dir_path: Path) -> dict | None:
    try:
        rec = dir_path / "backup-receipt.json"
        data = json.loads(rec.read_text(encoding="utf-8")) if stat.S_ISREG(rec.lstat().st_mode) else None
    except (OSError, ValueError):
        return None
    pkgs = data.get("packages") if isinstance(data, dict) and data.get("tool") == TOOL_NAME and data.get("ok") is True else None
    if not isinstance(pkgs, list) or not pkgs:
        return None
    for pkg in pkgs:
        files = pkg.get("files") if isinstance(pkg, dict) and pkg.get("ok") is True else None
        if not isinstance(files, list) or not files:
            return None
        for item in files:
            fname, fsize = (item.get("name"), item.get("size")) if isinstance(item, dict) else (None, None)
            if not isinstance(fname, str) or not fname or fname in (".", "..") or "/" in fname or "\\" in fname or not isinstance(fsize, int):
                return None
            try:
                fst = (dir_path / fname).lstat()
            except OSError:
                return None
            if not stat.S_ISREG(fst.st_mode) or fst.st_size != fsize:
                return None
    return data
def _load_last_ok_packages(rec_path: Path, dest: Path) -> dict[str, dict]:
    try:
        data = json.loads(rec_path.read_text(encoding="utf-8")) if stat.S_ISREG(rec_path.lstat().st_mode) else None
        if isinstance(data, dict) and data.get("ok") is True and isinstance(data.get("packages"), list):
            return {p["name"]: p for p in data["packages"] if isinstance(p, dict) and isinstance(p.get("name"), str)}
    except (OSError, ValueError):
        pass
    good = sorted(((e.name, doc) for e in os.scandir(dest) if RUN_DIR_RE.fullmatch(e.name) and e.is_dir(follow_symlinks=False) for doc in [_is_good_backup(Path(e.path))] if doc is not None), key=lambda item: item[0], reverse=True)
    return {p["name"]: p for p in good[0][1]["packages"] if isinstance(p, dict) and isinstance(p.get("name"), str)} if good else {}
def _check_shrink(pkg_name: str, info: dict, prev: dict | None, accept_shrink: set[str]) -> None:
    if prev is None or pkg_name in accept_shrink:
        return
    pf, pb = int(prev.get("file_count") or 0), int(prev.get("source_bytes") if prev.get("source_bytes") is not None else (prev.get("size") or 0))
    cf, cb = int(info.get("file_count") or 0), int(info.get("source_bytes") if info.get("source_bytes") is not None else (info.get("size") or 0))
    if pf > 0 and cf < pf * 0.8:
        raise RuntimeError(f"package {pkg_name} shrunk >20% in file count: {pf} -> {cf} (pass --accept-shrink {pkg_name})")
    if pb > 0 and cb < pb * 0.8:
        raise RuntimeError(f"package {pkg_name} shrunk >20% in bytes: {pb} -> {cb} (pass --accept-shrink {pkg_name})")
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
def _rename_failed_dir(dest: Path, dest_dir: Path, run_id: str) -> str:
    if not os.path.lexists(dest_dir) or dest_dir.is_symlink() or not dest_dir.is_dir():
        return run_id
    target, idx = dest / f"{run_id}-FAILED", 1
    while os.path.lexists(target):
        target = dest / f"{run_id}-FAILED-{idx}"
        idx += 1
    os.replace(dest_dir, target)
    return target.name
def prune_old_backups(dest: Path, keep: int, current_run_id: str) -> tuple[list[str], list[str]]:
    good, failed_dirs = [], []
    for entry in os.scandir(dest):
        if not entry.is_dir(follow_symlinks=False):
            continue
        if FAILED_DIR_RE.fullmatch(entry.name):
            failed_dirs.append(entry.name)
        elif RUN_DIR_RE.fullmatch(entry.name) and _is_good_backup(Path(entry.path)) is not None:
            good.append(entry.name)
    good.sort(reverse=True)
    pruned = [] if len(good) <= keep else [d for d in good[keep:] if d != current_run_id]
    for old in pruned:
        shutil.rmtree(dest / old)
    for bad in sorted(failed_dirs):
        shutil.rmtree(dest / bad)
    return pruned, sorted(failed_dirs)
def preflight(cfg: dict, now: datetime, dry_run: bool) -> str | None:
    if is_blackout(now):
        return f"blackout window (Wed/Fri 13:00-22:00 Asia/Taipei): {now.astimezone(TAIPEI).isoformat()}"
    if not isinstance(cfg.get("packages"), list) or not cfg["packages"]:
        return "packages list is empty"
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
def _execute_run(cfg: dict, now: datetime, rec_path: Path, accept_shrink: set[str]) -> int:
    try:
        os.nice(10)
    except OSError:
        pass
    t0, run_id = time.monotonic(), now.astimezone(TAIPEI).strftime("%Y-%m-%d-%H%M%S")
    stage_root, dest = Path(cfg["staging_dir"]).expanduser(), Path(cfg["destination"]).expanduser()
    _clean_staging_root(stage_root)
    stage, dest_dir = stage_root / run_id, dest / run_id
    prev_pkgs = _load_last_ok_packages(rec_path, dest)
    dest_dir.mkdir(exist_ok=False)
    timeout, poll = float(cfg.get("upload_timeout_sec", 1800)), float(cfg.get("upload_poll_sec", 5))
    results, all_ok, pruned, cleaned_failed = [], True, [], []
    for pkg in cfg["packages"]:
        pt0 = time.monotonic()
        try:
            entries, excluded, skipped_large = collect_entries(pkg)
            arts, info = build_bundles(pkg, entries, stage) if pkg.get("type") == "git-bundle" else build_tar(pkg, entries, stage, excluded, skipped_large)
            _check_shrink(pkg["name"], info, prev_pkgs.get(pkg["name"]), accept_shrink)
            copied_meta = [_copy_atomic(a, dest_dir) for a in arts]
            for art in arts:
                art.unlink(missing_ok=True)
            copied_paths = [m[0] for m in copied_meta]
            up = wait_uploaded(copied_paths, timeout, poll)
            all_ok = all_ok and up
            row = {**info, "files": [{"name": m[0].name, "size": m[1]} for m in copied_meta], "uploaded": up, "ok": up, "elapsed_sec": round(time.monotonic() - pt0, 2)}
            if not up:
                row["error"] = "upload confirmation timed out"
            results.append(row)
        except Exception as exc:
            all_ok = False
            results.append({"name": pkg["name"], "file_count": 0, "size": 0, "source_bytes": 0, "sha256": None, "files": [], "uploaded": False, "ok": False, "elapsed_sec": round(time.monotonic() - pt0, 2), "excluded_count": 0, "skipped_large": [], "skipped_secrets": [], "not_scanned": 0, "error": f"{type(exc).__name__}: {exc}"})
    shutil.rmtree(stage, ignore_errors=True)
    final_run_dir, top_error = run_id, None
    if all_ok:
        day_rec = dest_dir / "backup-receipt.json"
        try:
            _write_json_atomic(day_rec, {"tool": TOOL_NAME, "ok": True, "run_id": run_id, "finished_at": datetime.now(TAIPEI).isoformat(), "packages": results}, create_parent=False)
            if wait_uploaded([day_rec], timeout, poll):
                pruned, cleaned_failed = prune_old_backups(dest, int(cfg.get("keep_backups", 4)), run_id)
            else:
                all_ok, top_error = False, "backup-receipt.json upload confirmation timed out"
        except Exception as exc:
            all_ok, top_error = False, f"{type(exc).__name__}: {exc}"
    if not all_ok:
        try:
            final_run_dir = _rename_failed_dir(dest, dest_dir, run_id)
        except OSError:
            pass
    summary = {"tool": TOOL_NAME, "ok": all_ok, "result": "ok" if all_ok else "failed", "run_id": run_id, "run_dir": final_run_dir, "finished_at": datetime.now(TAIPEI).isoformat(), "elapsed_sec": round(time.monotonic() - t0, 2), "packages": results, "pruned": pruned, "cleaned_failed": cleaned_failed}
    if top_error:
        summary["error"] = top_error
    _write_json_atomic(rec_path, summary)
    return 0 if all_ok else 1
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--now")
    ap.add_argument("--accept-shrink", action="append", default=[])
    args = ap.parse_args(argv)
    now = datetime.now(TAIPEI) if not args.now else datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    now = now.replace(tzinfo=TAIPEI) if now.tzinfo is None else now
    cfg = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8"))
    rec_path = Path(cfg.get("receipt_path", "~/Library/Logs/jcv-drive-backup/last.json")).expanduser()
    if args.dry_run:
        err = preflight(cfg, now, True)
        if err:
            print(f"REFUSED: {err}", file=sys.stderr)
            return 1
        try:
            return _run_dry_run(cfg["packages"])
        except Exception as exc:
            print(f"REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
    lock_path = Path(cfg.get("lock_path", rec_path.parent / "drive-backup.lock")).expanduser()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("REFUSED: another drive-backup instance is already running", file=sys.stderr)
            return 1
        err = preflight(cfg, now, False)
        if err:
            print(f"REFUSED: {err}", file=sys.stderr)
            if not is_blackout(now):
                _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": False, "result": "preflight_failed", "error": err, "finished_at": now.astimezone(TAIPEI).isoformat(), "packages": []})
            return 1
        return _execute_run(cfg, now, rec_path, set(args.accept_shrink))
    finally:
        os.close(lock_fd)
if __name__ == "__main__":
    sys.exit(main())
