#!/usr/bin/env python3
"""Weekly backup of external SSD data and git bundles to Google Drive folder."""
from __future__ import annotations

import argparse, codecs, fcntl, fnmatch, hashlib, io, json, math, os, re, shutil, stat, subprocess, sys, tarfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
TAIPEI, TOOL_NAME, CHUNK, SCAN_CHUNK, SCAN_TAIL, MEM_BUF_LIMIT = timezone(timedelta(hours=8)), "jcv-drive-backup", 65536, 262144, 512, 64 * 1024 * 1024
BUNDLE_CREATE_TIMEOUT, BUNDLE_VERIFY_TIMEOUT, DEST_LIST_TIMEOUT = 1800, 600, 120
_UNSET = object()
_LIST_CODE = (
    "import json, os, stat, sys\n"
    "out = []\n"
    "with os.scandir(sys.argv[1]) as it:\n"
    "    for e in it:\n"
    "        try:\n"
    "            st = e.stat(follow_symlinks=False)\n"
    "            is_dir = stat.S_ISDIR(st.st_mode)\n"
    "            is_reg = stat.S_ISREG(st.st_mode)\n"
    "        except OSError:\n"
    "            is_dir = False\n"
    "            is_reg = False\n"
    "        out.append([e.name, is_dir, is_reg])\n"
    "print(json.dumps(out))\n"
)
DATE_RE, RUN_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$"), re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}$")
RUNNING_DIR_RE, FAILED_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}-RUNNING$"), re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}-FAILED(?:-\d+)?$")
DRIVE_ID_RE, ESCAPE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$"), re.compile(r'\\u[0-9A-Fa-f]{4}|%[0-9A-Fa-f]{2}|\x1b\[[0-9;]*[A-Za-z]|\\[A-Za-z"\']')
HARD_EXCLUDES = ("*.env", "*.env.*", ".env*", "*oauth*", "*credential*", "*.pem", "*.key", "keys", "*token*.json", "*token*.txt", "*token*.env", "token", ".token*", "*secret*.json", "*secret*.txt", "*secret*.env", "*secret*.yaml", "*secret*.yml", "secret", ".secret*", ".podcast-local.json", "trial-1", "answer-side-notes", "node_modules", ".cache", ".tmp", "._*", ".DS_Store")
SECRET_PATTERNS = (
    ("anthropic_key", re.compile(r"(?<![A-Za-z0-9_-])sk-ant-([A-Za-z0-9_-]{20,})")),
    ("openai_like_key", re.compile(r"(?<![A-Za-z0-9_-])sk-(?:proj|svcacct)-([A-Za-z0-9_-]{20,})")),
    ("openai_like_key", re.compile(r"(?<![A-Za-z0-9_-])sk-(?=[A-Za-z0-9]*[A-Z])(?=[A-Za-z0-9]*[a-z])(?=[A-Za-z0-9]*[0-9])([A-Za-z0-9]{20,})(?![A-Za-z0-9_-])")),
    ("github_token", re.compile(r"(?<![A-Za-z0-9_-])(?:ghp_|gho_|ghs_)([A-Za-z0-9]{30,})")),
    ("github_token", re.compile(r"(?<![A-Za-z0-9_-])github_pat_([A-Za-z0-9_]{20,})")),
    ("google_api_key", re.compile(r"(?<![A-Za-z0-9_-])AIza([0-9A-Za-z_-]{30,})")),
    ("google_client_secret", re.compile(r"(?<![A-Za-z0-9_-])GOCSPX-([0-9A-Za-z_-]{20,})")),
    ("google_oauth_token", re.compile(r"(?<![A-Za-z0-9_-])ya29\.([0-9A-Za-z._-]{20,})")),
    ("google_refresh_token", re.compile(r"(?<![A-Za-z0-9_/-])1//0([0-9A-Za-z_-]{20,})")),
    ("slack_token", re.compile(r"(?<![A-Za-z0-9_-])xox[abp]-([0-9A-Za-z-]{10,})")),
    ("telegram_bot_token", re.compile(r"(?:(?<![A-Za-z0-9_])|(?<![A-Za-z0-9_-])bot)\d{8,10}:([A-Za-z0-9_-]{35})(?![A-Za-z0-9_-])")),
    ("aws_access_key", re.compile(r"(?<![A-Za-z0-9_-])AKIA([0-9A-Z]{16})(?![A-Za-z0-9_-])")),
    ("notion_token", re.compile(r"(?<![A-Za-z0-9_-])ntn_([A-Za-z0-9]{20,})")),
    ("private_key", re.compile(r"(-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----)")),
)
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
def _text_score(text: str) -> float:
    return (sum(1 for c in text if 0x20 <= ord(c) <= 0x7E or ord(c) in (9, 10, 13) or 0x3000 <= ord(c) <= 0x9FFF or 0xFF00 <= ord(c) <= 0xFFEF or 0x3400 <= ord(c) <= 0x4DBF) / len(text)) if text else 0.0
def _detect_text_encoding(sample: bytes) -> str | None:
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if b"\x00" not in sample:
        for trim in range(4):
            try:
                view = sample if trim == 0 else sample[:-trim]
                view.decode("utf-8", errors="strict")
                return "utf-8" if view and sum(1 for b in view if b < 0x20 and b not in (9, 10, 13)) < len(view) * 0.05 else None
            except UnicodeDecodeError:
                continue
    head = sample[:len(sample) - (len(sample) % 2)]
    if len(head) >= 4:
        pairs, even_nul, odd_nul = len(head) // 2, head[0::2].count(0), head[1::2].count(0)
        if odd_nul >= pairs * 0.4 and even_nul <= pairs * 0.1: return "utf-16-le"
        if even_nul >= pairs * 0.4 and odd_nul <= pairs * 0.1: return "utf-16-be"
        le, be = _text_score(head.decode("utf-16-le", errors="ignore")), _text_score(head.decode("utf-16-be", errors="ignore"))
        if le >= 0.85 and be < 0.65: return "utf-16-le"
        if be >= 0.85 and le < 0.65: return "utf-16-be"
    return None
def detect_secret_text(text: str) -> str | None:
    for candidate in (text, ESCAPE_RE.sub(" ", text)):
        for kind, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(candidate):
                if kind == "private_key" or len(set(match.group(1))) > 1:
                    return kind
    return None
def lock_path_for(dest: Path) -> Path:
    digest = hashlib.sha256(os.path.realpath(str(dest)).encode("utf-8")).hexdigest()[:16]
    return Path("~/Library/Logs/jcv-drive-backup").expanduser() / f"{digest}.lock"
def _paths_overlap(a: Path, b: Path) -> bool:
    ra, rb = os.path.realpath(str(a)).casefold(), os.path.realpath(str(b)).casefold()
    try:
        common = os.path.commonpath([ra, rb])
    except ValueError:
        return False
    return common == ra or common == rb
def _list_dest_once(dest: Path, timeout_sec: float) -> list[tuple[str, bool, bool]]:
    res = subprocess.run([sys.executable, "-I", "-B", "-c", _LIST_CODE, str(dest)], capture_output=True, text=True, timeout=timeout_sec)
    if res.returncode != 0:
        msg = (res.stderr or "").strip().splitlines()
        detail = msg[-1] if msg else f"exit {res.returncode}"
        raise OSError(detail)
    try:
        raw = json.loads(res.stdout)
    except ValueError as exc:
        raise OSError(f"invalid listing output: {exc}")
    if not isinstance(raw, list):
        raise OSError("invalid listing output: expected list")
    out: list[tuple[str, bool, bool]] = []
    for item in raw:
        if isinstance(item, list) and len(item) == 3 and isinstance(item[0], str):
            out.append((item[0], bool(item[1]), bool(item[2])))
    return out
def _list_dest_with_retry(dest: Path, timeout_sec: float = DEST_LIST_TIMEOUT) -> list[tuple[str, bool, bool]]:
    last_exc: Exception | None = None
    for _ in range(2):
        try:
            return _list_dest_once(dest, timeout_sec)
        except (subprocess.TimeoutExpired, OSError) as exc:
            last_exc = exc
    raise OSError(f"雲端資料夾列不出來：{type(last_exc).__name__}: {last_exc}")
def _local_index_path(rec_path: Path) -> Path:
    return rec_path.with_name(rec_path.stem + ".index.json")
def _valid_index_entry(name: str, entry: object) -> bool:
    if not isinstance(entry, dict) or not RUN_DIR_RE.fullmatch(name):
        return False
    pnames = entry.get("package_names")
    pkgs = entry.get("packages")
    return (
        isinstance(pnames, list)
        and len(pnames) > 0
        and all(isinstance(n, str) and n for n in pnames)
        and isinstance(pkgs, list)
        and len(pkgs) == len(pnames)
        and all(isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"] for p in pkgs)
    )
def _load_local_index(index_path: Path, dest: Path) -> tuple[dict | None, str | None]:
    if not os.path.lexists(index_path):
        return None, None
    try:
        st = index_path.lstat()
        if not stat.S_ISREG(st.st_mode):
            return None, "本機清單不是一般檔案，已當成沒有"
        data = json.loads(index_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("tool") != TOOL_NAME or data.get("version") != 1:
            return None, "本機清單格式不符，已當成沒有"
        if data.get("destination") != os.path.realpath(str(dest)):
            return None, "本機清單目的地不符，已當成沒有"
        backups = data.get("backups")
        if not isinstance(backups, dict) or not isinstance(data.get("complete"), bool):
            return None, "本機清單內容損毀，已當成沒有"
        if not all(_valid_index_entry(k, v) for k, v in backups.items()):
            return None, "本機清單項目損毀，已當成沒有"
        return data, None
    except (OSError, ValueError) as exc:
        return None, f"本機清單讀取失敗，已當成沒有：{type(exc).__name__}: {exc}"
def _entry_from_dir(dir_path: Path) -> dict | None:
    try:
        rec = dir_path / "backup-receipt.json"
        if not stat.S_ISREG(rec.lstat().st_mode):
            return None
        data = json.loads(rec.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("tool") != TOOL_NAME or data.get("ok") is not True:
        return None
    pnames, pkgs = data.get("package_names"), data.get("packages")
    if not isinstance(pnames, list) or not pnames or not all(isinstance(n, str) and n for n in pnames):
        return None
    if not isinstance(pkgs, list) or len(pkgs) != len(pnames):
        return None
    if {p.get("name") for p in pkgs if isinstance(p, dict)} != set(pnames):
        return None
    clean_pkgs = []
    for p in pkgs:
        files = p.get("files") if isinstance(p, dict) else None
        if not isinstance(files, list) or not files:
            return None
        clean_files = [
            {"name": f["name"], "size": f["size"], "sha256": f.get("sha256")}
            for f in files
            if isinstance(f, dict) and isinstance(f.get("name"), str) and isinstance(f.get("size"), int)
        ]
        if len(clean_files) != len(files):
            return None
        sb = p.get("source_bytes") if p.get("source_bytes") is not None else (p.get("size") or 0)
        clean_pkgs.append({"name": p["name"], "file_count": int(p.get("file_count") or 0), "size": int(p.get("size") or 0), "source_bytes": int(sb), "sha256": p.get("sha256"), "files": clean_files})
    return {"run_id": dir_path.name, "finished_at": data.get("finished_at"), "package_names": list(pnames), "packages": clean_pkgs}
def _entry_from_run(run_id: str, finished_at: str, pkg_names: list[str], results: list[dict], file_shas: dict[str, dict[str, str]]) -> dict:
    clean_pkgs = []
    for p in results:
        shas = file_shas.get(p["name"], {})
        sb = p.get("source_bytes") if p.get("source_bytes") is not None else (p.get("size") or 0)
        clean_files = [{"name": f["name"], "size": int(f["size"]), "sha256": shas.get(f["name"])} for f in p.get("files") or ()]
        clean_pkgs.append({"name": p["name"], "file_count": int(p.get("file_count") or 0), "size": int(p.get("size") or 0), "source_bytes": int(sb), "sha256": p.get("sha256"), "files": clean_files})
    return {"run_id": run_id, "finished_at": finished_at, "package_names": list(pkg_names), "packages": clean_pkgs}
def _reconcile_local_index(dest: Path, dest_entries: list[tuple[str, bool, bool]], local_index: dict | None) -> tuple[dict[str, dict], list[str]]:
    warns: list[str] = []
    run_dirs = sorted(name for name, is_dir, _ in dest_entries if is_dir and RUN_DIR_RE.fullmatch(name))
    run_set = set(run_dirs)
    prev = dict(local_index["backups"]) if local_index is not None else {}
    reconciled: dict[str, dict] = {}
    missing_on_cloud = sorted(set(prev) - run_set)
    if missing_on_cloud:
        warns.append(f"本機清單與雲端不一致（雲端沒有 {','.join(missing_on_cloud[:5])}），以雲端為準")
    missing_in_local: list[str] = []
    changed_in_cloud: list[str] = []
    for name in run_dirs:
        cloud_entry = _entry_from_dir(dest / name)
        if cloud_entry is None:
            if name in prev:
                changed_in_cloud.append(name)
            continue
        if name not in prev:
            reconciled[name] = cloud_entry
            if local_index is not None:
                missing_in_local.append(name)
        else:
            if prev[name].get("package_names") != cloud_entry.get("package_names"):
                changed_in_cloud.append(name)
                reconciled[name] = cloud_entry
            else:
                reconciled[name] = prev[name]
    if missing_in_local:
        warns.append(f"本機清單與雲端不一致（本機沒有 {','.join(missing_in_local[:5])}），以雲端為準")
    if changed_in_cloud:
        warns.append(f"本機清單與雲端不一致（內容不同 {','.join(changed_in_cloud[:5])}），以雲端為準")
    return reconciled, warns
def _save_local_index(index_path: Path, dest: Path, backups: dict[str, dict], *, complete: bool) -> str | None:
    payload = {"tool": TOOL_NAME, "version": 1, "destination": os.path.realpath(str(dest)), "complete": bool(complete), "updated_at": datetime.now(TAIPEI).isoformat(), "backups": dict(sorted(backups.items()))}
    try:
        _write_json_atomic(index_path, payload)
        return None
    except OSError as exc:
        return f"本機清單寫入失敗：{type(exc).__name__}: {exc}"
def _count_completed_backups(dest: Path, *, dest_entries=_UNSET, timeout_sec: float = DEST_LIST_TIMEOUT) -> int:
    entries = _list_dest_with_retry(dest, timeout_sec) if dest_entries is _UNSET else dest_entries
    return sum(1 for name, is_dir, _ in entries if RUN_DIR_RE.fullmatch(name) and is_dir)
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
            elif entry.is_dir(follow_symlinks=False) and (RUN_DIR_RE.fullmatch(name) or RUNNING_DIR_RE.fullmatch(name) or DATE_RE.fullmatch(name) or FAILED_DIR_RE.fullmatch(name)):
                shutil.rmtree(entry.path)
        except OSError:
            pass
def _source_ids(pkg: dict) -> dict[str, tuple[int, int] | None]:
    base, out = Path(pkg["base"]), {}
    for rel in pkg["paths"]:
        st = (base / rel).lstat()
        if stat.S_ISLNK(st.st_mode):
            raise RuntimeError(f"source path {rel} is a symlink")
        out[rel] = (st.st_dev, st.st_ino) if stat.S_ISDIR(st.st_mode) else None
    return out
def _verify_source_ids(pkg: dict, before: dict[str, tuple[int, int] | None]) -> None:
    base = Path(pkg["base"])
    for rel, prev_id in before.items():
        try:
            st = (base / rel).lstat()
        except FileNotFoundError:
            raise RuntimeError(f"source path {rel} 備份途中不見或被換掉")
        if stat.S_ISLNK(st.st_mode):
            raise RuntimeError(f"source path {rel} is a symlink")
        if prev_id is not None and (not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != prev_id):
            raise RuntimeError(f"source path {rel} 備份途中不見或被換掉")
def _has_or_parent(norm: str, items: set[str]) -> bool:
    parts = norm.split("/")
    return any("/".join(parts[:i]) in items for i in range(1, len(parts) + 1))
def _check_must_include(pkg: dict, present_paths: set[str], *, excluded=(), skipped_large=(), skipped_secrets=(), vanished=()) -> None:
    required = pkg.get("must_include")
    if not required:
        return
    sec_paths = {x["path"] for x in skipped_secrets if isinstance(x, dict) and isinstance(x.get("path"), str)}
    lrg_paths = {x["path"] for x in skipped_large if isinstance(x, dict) and isinstance(x.get("path"), str)}
    van_set, exc_set = set(vanished), set(excluded)
    extra, includes = tuple(pkg.get("exclude") or ()), tuple(pkg.get("include") or ())
    for rel in required:
        norm = "/".join(Path(rel).parts)
        if norm in present_paths:
            continue
        rparts = Path(norm).parts
        if norm in sec_paths:
            reason = "像憑證"
        elif norm in lrg_paths:
            reason = "太大"
        elif _has_or_parent(norm, van_set):
            reason = "途中消失"
        elif _has_or_parent(norm, exc_set) or is_excluded(rparts, extra) or (includes and not is_included(rparts, includes)):
            reason = "被排除"
        else:
            reason = "不存在"
        raise RuntimeError(f"must_include missing in {pkg['name']}: {norm}（{reason}）")
def _raise_unless_not_found(exc: OSError) -> None:
    if not isinstance(exc, FileNotFoundError):
        raise exc
def _dir_size(path: Path) -> int:
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False, onerror=_raise_unless_not_found):
        dirs[:] = [d for d in sorted(dirs) if not os.path.islink(os.path.join(root, d))]
        for fn in sorted(files):
            fp = Path(root) / fn
            try:
                if not fp.is_symlink():
                    total += fp.lstat().st_size
            except FileNotFoundError:
                pass
    return total
def collect_entries(pkg: dict, vanished: list[str] | None = None) -> tuple[list[tuple[Path, str, str, int]], list[str], list[dict]]:
    base, extra, includes, limit = Path(pkg["base"]), tuple(pkg.get("exclude") or ()), tuple(pkg.get("include") or ()), max_file_bytes(pkg)
    entries, excluded, skipped_large = [], [], []
    def _record_vanished(rel_str: str) -> None:
        if vanished is not None and rel_str not in vanished:
            vanished.append(rel_str)
    if pkg.get("type") == "git-bundle":
        for rel in pkg["paths"]:
            repo = base / rel
            if not ((repo / ".git").exists() or ((repo / "HEAD").is_file() and (repo / "objects").is_dir())):
                raise FileNotFoundError(f"git repository not found: {repo}")
            entries.append((repo, rel, "repo", _dir_size(repo)))
        if not entries:
            raise RuntimeError(f"package {pkg['name']} has 0 repositories")
        return entries, excluded, skipped_large
    def _visit(fp: Path, rel_parts: tuple[str, ...], *, is_root: bool = False, is_file_hint: bool = False) -> bool:
        rel_str = "/".join(rel_parts)
        if is_excluded(rel_parts, extra):
            excluded.append(rel_str)
            return False
        try:
            fst = fp.lstat()
        except FileNotFoundError:
            if is_root:
                raise
            if not is_file_hint or is_included(rel_parts, includes):
                _record_vanished(rel_str)
            return False
        if stat.S_ISLNK(fst.st_mode):
            if is_included(rel_parts, includes):
                entries.append((fp, rel_str, "symlink", 0))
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
        if not _visit(src, Path(rel).parts, is_root=True):
            continue
        def _on_walk_error(exc: OSError, root_src: Path = src) -> None:
            if not isinstance(exc, FileNotFoundError) or not exc.filename or Path(exc.filename) == root_src:
                raise exc
            try:
                _record_vanished("/".join(Path(exc.filename).relative_to(base).parts))
            except ValueError:
                _record_vanished(str(exc.filename))
        for root, dirs, files in os.walk(src, followlinks=False, onerror=_on_walk_error):
            rrel = Path(root).relative_to(base).parts
            dirs[:] = [d for d in sorted(dirs) if _visit(Path(root) / d, rrel + (d,))]
            for fn in sorted(files):
                _visit(Path(root) / fn, rrel + (fn,), is_file_hint=True)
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
        chunks, total, digest, wf = [], 0, hashlib.sha256(), (snap.open("wb") if st.st_size > MEM_BUF_LIMIT else None)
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
        return ("snap", st, total, digest.hexdigest(), None) if wf is not None else ("mem", st, sum(map(len, chunks)), hashlib.sha256(b"".join(chunks)).hexdigest(), b"".join(chunks))
def build_tar(pkg: dict, entries: list[tuple[Path, str, str, int]], stage: Path, excluded: list[str] | None = None, skipped_large_init: list[dict] | None = None, vanished_init: list[str] | None = None) -> tuple[list[Path], dict]:
    name, limit = pkg["name"], max_file_bytes(pkg)
    stage.mkdir(parents=True, exist_ok=True)
    tar_path, tar_part, snap = stage / f"{name}.tar.gz", stage / f"{name}.tar.gz.part", stage / f".{name}.snap.tmp"
    manifest_entries, excluded_list, vanished = [], list(excluded or ()), list(vanished_init or ())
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
                    if arc not in vanished:
                        vanished.append(arc)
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
    try:
        _check_must_include(pkg, {e["path"] for e in manifest_entries}, excluded=excluded_list, skipped_large=skipped_large, skipped_secrets=skipped_secrets, vanished=vanished)
    except RuntimeError:
        tar_part.unlink(missing_ok=True)
        raise
    if not manifest_entries:
        tar_part.unlink(missing_ok=True)
        raise RuntimeError(f"package {name} has 0 archived files after filtering")
    os.replace(tar_part, tar_path)
    verify_tar(tar_path, manifest_entries)
    arc_size, arc_sha, mp = tar_path.stat().st_size, sha256_file(tar_path), stage / f"{name}.manifest.json"
    _write_json_atomic(mp, {"package": name, "archive": tar_path.name, "archive_size": arc_size, "archive_sha256": arc_sha, "source_bytes": source_bytes, "file_count": len(manifest_entries), "entries": manifest_entries, "excluded": excluded_list, "skipped_large": skipped_large, "skipped_secrets": skipped_secrets, "vanished": vanished, "not_scanned": not_scanned})
    return [tar_path, mp], {"name": name, "file_count": len(manifest_entries), "size": arc_size, "source_bytes": source_bytes, "sha256": arc_sha, "excluded_count": len(excluded_list), "skipped_large": skipped_large, "skipped_secrets": skipped_secrets, "vanished": vanished, "not_scanned": not_scanned}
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
    _write_json_atomic(mp, {"package": name, "type": "git-bundle", "entries": manifest_entries, "excluded": [], "vanished": []})
    return arts + [mp], {"name": name, "file_count": len(manifest_entries), "size": total_size, "source_bytes": total_size, "sha256": sha256_file(mp), "excluded_count": 0, "skipped_large": [], "skipped_secrets": [], "vanished": [], "not_scanned": 0}
def _is_good_backup(dir_path: Path) -> dict | None:
    try:
        rec = dir_path / "backup-receipt.json"
        data = json.loads(rec.read_text(encoding="utf-8")) if stat.S_ISREG(rec.lstat().st_mode) else None
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("tool") != TOOL_NAME or data.get("ok") is not True:
        return None
    pkgs, pkg_names = data.get("packages"), data.get("package_names")
    if not isinstance(pkgs, list) or not pkgs or not isinstance(pkg_names, list) or not pkg_names:
        return None
    if not all(isinstance(n, str) and n for n in pkg_names) or len(pkgs) != len(pkg_names) or {p.get("name") for p in pkgs if isinstance(p, dict)} != set(pkg_names):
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
def _load_last_ok_packages(rec_path: Path, dest: Path, pkg_names: list[str], *, dest_entries=_UNSET, local_index: dict | None = None, timeout_sec: float = DEST_LIST_TIMEOUT) -> tuple[dict[str, dict], bool]:
    target_set, corrupt = set(pkg_names), False
    if os.path.lexists(rec_path):
        try:
            data = json.loads(rec_path.read_text(encoding="utf-8")) if stat.S_ISREG(rec_path.lstat().st_mode) else None
            if not isinstance(data, dict) or data.get("tool") != TOOL_NAME or not isinstance(data.get("ok"), bool):
                corrupt = True
            elif data.get("ok") is True and isinstance(data.get("packages"), list) and set(data.get("package_names") or ()) == target_set:
                return {p["name"]: p for p in data["packages"] if isinstance(p, dict) and isinstance(p.get("name"), str)}, False
        except (OSError, ValueError):
            corrupt = True
    if corrupt:
        return {}, True
    if dest_entries is _UNSET and local_index is None:
        dest_entries = _list_dest_with_retry(dest, timeout_sec)
    if dest_entries is not None and dest_entries is not _UNSET:
        candidates = sorted((name for name, is_dir, _ in dest_entries if RUN_DIR_RE.fullmatch(name) and is_dir), reverse=True)
        for name in candidates:
            doc = _is_good_backup(dest / name)
            if doc is not None and set(doc["package_names"]) == target_set:
                return {p["name"]: p for p in doc["packages"] if isinstance(p, dict) and isinstance(p.get("name"), str)}, False
        return {}, False
    if local_index is not None:
        for name in sorted(local_index["backups"], reverse=True):
            entry = local_index["backups"][name]
            if set(entry.get("package_names") or ()) == target_set:
                return {p["name"]: p for p in entry["packages"] if isinstance(p, dict) and isinstance(p.get("name"), str)}, False
    return {}, False
def _check_shrink(pkg_name: str, info: dict, prev: dict | None, accept_shrink: set[str], corrupt_receipt: bool, shrink_check: str | None = None) -> None:
    if pkg_name in accept_shrink:
        return
    if corrupt_receipt:
        raise RuntimeError(f"previous receipt is corrupt; cannot verify shrink for {pkg_name} (可以用 --accept-shrink {pkg_name})")
    if prev is None:
        return
    pf, pb = int(prev.get("file_count") or 0), int(prev.get("source_bytes") if prev.get("source_bytes") is not None else (prev.get("size") or 0))
    cf, cb = int(info.get("file_count") or 0), int(info.get("source_bytes") if info.get("source_bytes") is not None else (info.get("size") or 0))
    if shrink_check != "bytes" and pf > 0 and cf < pf * 0.8:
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
def _rename_failed_dir(dest: Path, src_dir: Path, base_id: str) -> str:
    if not os.path.lexists(src_dir) or src_dir.is_symlink() or not src_dir.is_dir():
        return base_id
    target, idx = dest / f"{base_id}-FAILED", 1
    while os.path.lexists(target):
        target = dest / f"{base_id}-FAILED-{idx}"
        idx += 1
    os.replace(src_dir, target)
    return target.name
def _mark_stale_running_failed(dest: Path, *, dest_entries=_UNSET, timeout_sec: float = DEST_LIST_TIMEOUT) -> list[str]:
    entries = _list_dest_with_retry(dest, timeout_sec) if dest_entries is _UNSET else dest_entries
    marked = []
    for name, is_dir, _ in entries:
        if RUNNING_DIR_RE.fullmatch(name) and is_dir:
            base_id = name[:-len("-RUNNING")]
            try:
                marked.append(_rename_failed_dir(dest, dest / name, base_id))
            except OSError:
                pass
    return sorted(marked)
def prune_old_backups(dest: Path, keep: int, current_run_id: str, pkg_names: list[str], *, dest_entries=_UNSET, timeout_sec: float = DEST_LIST_TIMEOUT) -> tuple[list[str], list[str], list[str], list[str]]:
    entries = _list_dest_with_retry(dest, timeout_sec) if dest_entries is _UNSET else dest_entries
    target_set, same_set, other_sets, failed_dirs, warnings = set(pkg_names), [], [], [], []
    for name, is_dir, _ in entries:
        if not is_dir:
            continue
        if FAILED_DIR_RE.fullmatch(name):
            failed_dirs.append(name)
        elif RUN_DIR_RE.fullmatch(name):
            doc = _is_good_backup(dest / name)
            if doc is not None:
                (same_set if set(doc["package_names"]) == target_set else other_sets).append(name)
    same_set.sort(reverse=True)
    pruned_ok, cleaned_ok = [], []
    for old in ([] if len(same_set) <= keep else [d for d in same_set[keep:] if d != current_run_id]):
        try:
            moved_name = _rename_failed_dir(dest, dest / old, old)
            shutil.rmtree(dest / moved_name)
            pruned_ok.append(old)
        except OSError as exc:
            warnings.append(f"failed to prune {old}: {exc}")
    for bad in sorted(failed_dirs):
        try:
            shutil.rmtree(dest / bad)
            cleaned_ok.append(bad)
        except OSError as exc:
            warnings.append(f"failed to remove {bad}: {exc}")
    return pruned_ok, cleaned_ok, sorted(other_sets), warnings
def preflight(cfg: dict, now: datetime, dry_run: bool, accept_shrink: set[str]) -> str | None:
    if is_blackout(now):
        return f"blackout window (Wed/Fri 13:00-22:00 Asia/Taipei): {now.astimezone(TAIPEI).isoformat()}"
    pkgs = cfg.get("packages")
    if not isinstance(pkgs, list) or not pkgs:
        return "packages list is empty"
    names = [p.get("name") for p in pkgs if isinstance(p, dict)]
    if len(names) != len(pkgs) or not all(isinstance(n, str) and n for n in names) or len(set(names)) != len(names):
        return "packages list has missing or duplicate names"
    unknown = sorted(accept_shrink - set(names))
    if unknown:
        return f"unknown --accept-shrink package(s): {', '.join(unknown)}"
    for pkg in pkgs:
        if "shrink_check" in pkg and pkg["shrink_check"] != "bytes":
            return f"invalid shrink_check for {pkg['name']}: {pkg['shrink_check']!r} (only 'bytes' is allowed)"
        if "must_include" in pkg:
            mi = pkg["must_include"]
            if not (isinstance(mi, list) and len(mi) > 0 and all(isinstance(x, str) and x.strip() for x in mi)):
                return f"invalid must_include for {pkg['name']}: must be a non-empty list of non-empty strings"
    if "keep_backups" in cfg:
        kb = cfg["keep_backups"]
        if not (kb is None or (type(kb) is int and kb >= 1)):
            return f"invalid keep_backups: {kb!r} (must be null or integer >= 1)"
    if "notify_over_backups" in cfg:
        nb = cfg["notify_over_backups"]
        if not (type(nb) is int and nb >= 1):
            return f"invalid notify_over_backups: {nb!r} (must be integer >= 1)"
    if "dest_list_timeout_sec" in cfg:
        dt = cfg["dest_list_timeout_sec"]
        if not (type(dt) in (int, float) and math.isfinite(dt) and dt > 0):
            return f"invalid dest_list_timeout_sec: {dt!r} (must be positive number)"
    raw_dest, raw_stage = cfg.get("destination"), cfg.get("staging_dir")
    if not isinstance(raw_dest, str) or not raw_dest or not isinstance(raw_stage, str) or not raw_stage:
        return "destination and staging_dir must be non-empty strings"
    dest_path, stage_path = Path(raw_dest).expanduser(), Path(raw_stage).expanduser()
    if _paths_overlap(stage_path, dest_path):
        return "staging_dir and destination must not be the same or nested"
    if dry_run:
        return None
    dest = dest_path
    if not dest.is_dir() or not os.access(dest, os.W_OK | os.X_OK):
        return f"destination missing or not writable: {dest}"
    gi = 1024 ** 3
    for key, dp, dg in (("internal", "/", 15), ("external", "/Volumes/JCV-Projects", 10)):
        min_gib = cfg.get(f"min_{key}_gib", dg)
        if shutil.disk_usage(cfg.get(f"{key}_disk_path", dp)).free <= min_gib * gi:
            return f"{key} disk free space <= {min_gib} GiB"
    return None
def _run_dry_run(packages: list[dict]) -> int:
    sf = sb = se = sl = sv = 0
    for pkg in packages:
        vanished: list[str] = []
        src_ids = _source_ids(pkg)
        try:
            entries, excl, skipped_large = collect_entries(pkg, vanished)
        except Exception:
            _verify_source_ids(pkg, src_ids)
            raise
        _verify_source_ids(pkg, src_ids)
        _check_must_include(pkg, {rel for _, rel, _, _ in entries}, excluded=excl, skipped_large=skipped_large, vanished=vanished)
        pkg_bytes = sum(e[3] for e in entries)
        sf, sb, se, sl, sv = sf + len(entries), sb + pkg_bytes, se + len(excl), sl + len(skipped_large), sv + len(vanished)
        print(f"PACKAGE {pkg['name']}: files={len(entries)} size={pkg_bytes} bytes excluded={len(excl)} skipped_large={len(skipped_large)} vanished={len(vanished)}")
        for _, rel, kind, sz in entries:
            print(f"  + [{kind}] {rel} ({sz})")
        for ex in excl:
            print(f"  - [excluded] {ex}")
        for item in skipped_large:
            print(f"  - [skipped_large] {item['path']} ({item['size']})")
        for vp in vanished:
            print(f"  - [vanished] {vp}")
    print(f"TOTAL: packages={len(packages)} files={sf} size={sb} bytes ({sb / (1024 ** 3):.2f} GiB) excluded={se} skipped_large={sl} vanished={sv}")
    return 0
def _execute_run(cfg: dict, now: datetime, rec_path: Path, accept_shrink: set[str]) -> int:
    try:
        os.nice(10)
    except OSError:
        pass
    t0, started_iso, run_id, pkg_names = time.monotonic(), now.astimezone(TAIPEI).isoformat(), now.astimezone(TAIPEI).strftime("%Y-%m-%d-%H%M%S"), [p["name"] for p in cfg["packages"]]
    stage_root, dest = Path(cfg["staging_dir"]).expanduser(), Path(cfg["destination"]).expanduser()
    list_timeout = float(cfg.get("dest_list_timeout_sec", DEST_LIST_TIMEOUT))
    index_path = _local_index_path(rec_path)
    _clean_staging_root(stage_root)
    local_index, index_warn = _load_local_index(index_path, dest)
    results, all_ok, pruned, cleaned_failed, other_sets, warnings = [], True, [], [], [], []
    if index_warn:
        warnings.append(index_warn)
    cloud_entries, list_error, stale_marked = None, None, []
    try:
        cloud_entries = _list_dest_with_retry(dest, list_timeout)
    except OSError as exc:
        list_error = str(exc)
    index_backups: dict[str, dict] = {}
    if cloud_entries is not None:
        stale_marked = _mark_stale_running_failed(dest, dest_entries=cloud_entries, timeout_sec=list_timeout)
        index_backups, rec_warns = _reconcile_local_index(dest, cloud_entries, local_index)
        warnings.extend(rec_warns)
    else:
        if local_index is not None:
            index_backups = dict(local_index["backups"])
    prev_pkgs, corrupt_receipt = _load_last_ok_packages(rec_path, dest, pkg_names, dest_entries=cloud_entries, local_index=local_index, timeout_sec=list_timeout)
    stage, running_dir, final_dir = stage_root / run_id, dest / f"{run_id}-RUNNING", dest / run_id
    _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": False, "result": "running", "run_id": run_id, "run_dir": running_dir.name, "started_at": started_iso, "finished_at": None, "package_names": pkg_names, "packages": [], "stale_running_marked": stale_marked})
    final_run_dir, top_error, renamed_to_final = running_dir.name, None, False
    pre_ok = True
    try:
        running_dir.mkdir(exist_ok=False)
    except OSError as exc:
        pre_ok, all_ok = False, False
        top_error = f"{list_error}; mkdir failed: {exc}" if list_error else f"{type(exc).__name__}: {exc}"
    if pre_ok:
        try:
            os.lstat(final_dir)
            pre_ok, all_ok = False, False
            top_error = f"FileExistsError: final backup directory already exists: {final_dir}"
        except FileNotFoundError:
            pass
        except OSError as exc:
            pre_ok, all_ok = False, False
            top_error = f"{list_error}; stat failed: {exc}" if list_error else f"{type(exc).__name__}: {exc}"
    timeout, poll = float(cfg.get("upload_timeout_sec", 1800)), float(cfg.get("upload_poll_sec", 5))
    file_shas: dict[str, dict[str, str]] = {}
    if pre_ok:
        for pkg in cfg["packages"]:
            pt0 = time.monotonic()
            src_ids = None
            try:
                vanished: list[str] = []
                src_ids = _source_ids(pkg)
                entries, excluded, skipped_large = collect_entries(pkg, vanished)
                _check_must_include(pkg, {rel for _, rel, _, _ in entries}, excluded=excluded, skipped_large=skipped_large, vanished=vanished)
                arts, info = build_bundles(pkg, entries, stage) if pkg.get("type") == "git-bundle" else build_tar(pkg, entries, stage, excluded, skipped_large, vanished)
                _verify_source_ids(pkg, src_ids)
                _check_shrink(pkg["name"], info, prev_pkgs.get(pkg["name"]), accept_shrink, corrupt_receipt, pkg.get("shrink_check"))
                copied_meta = [_copy_atomic(a, running_dir) for a in arts]
                file_shas[pkg["name"]] = {m[0].name: m[2] for m in copied_meta}
                for art in arts:
                    art.unlink(missing_ok=True)
                up = wait_uploaded([m[0] for m in copied_meta], timeout, poll)
                all_ok = all_ok and up
                row = {**info, "files": [{"name": m[0].name, "size": m[1]} for m in copied_meta], "uploaded": up, "ok": up, "elapsed_sec": round(time.monotonic() - pt0, 2)}
                if not up:
                    row["error"] = "upload confirmation timed out"
                results.append(row)
            except Exception as exc:
                if src_ids is not None:
                    try:
                        _verify_source_ids(pkg, src_ids)
                    except RuntimeError as src_exc:
                        exc = src_exc
                    except OSError:
                        pass
                all_ok = False
                results.append({"name": pkg["name"], "file_count": 0, "size": 0, "source_bytes": 0, "sha256": None, "files": [], "uploaded": False, "ok": False, "elapsed_sec": round(time.monotonic() - pt0, 2), "excluded_count": 0, "skipped_large": [], "skipped_secrets": [], "vanished": [], "not_scanned": 0, "error": f"{type(exc).__name__}: {exc}"})
        shutil.rmtree(stage, ignore_errors=True)
    finished_iso = datetime.now(TAIPEI).isoformat()
    if all_ok:
        try:
            rec_in_run = running_dir / "backup-receipt.json"
            _write_json_atomic(rec_in_run, {"tool": TOOL_NAME, "ok": True, "run_id": run_id, "package_names": pkg_names, "started_at": started_iso, "finished_at": finished_iso, "packages": results}, create_parent=False)
            if not wait_uploaded([rec_in_run], timeout, poll):
                raise RuntimeError("backup-receipt.json upload confirmation timed out")
            if os.path.lexists(final_dir):
                raise FileExistsError(f"final backup directory already exists: {final_dir}")
            os.rename(running_dir, final_dir)
            renamed_to_final = True
            final_run_dir = run_id
            if _is_good_backup(final_dir) is None:
                raise RuntimeError("post-rename backup verification failed")
            final_files = [final_dir / "backup-receipt.json"] + [final_dir / f["name"] for p in results for f in p["files"]]
            if not wait_uploaded(final_files, timeout, poll):
                raise RuntimeError("post-rename upload confirmation timed out")
        except Exception as exc:
            all_ok, top_error = False, f"{type(exc).__name__}: {exc}"
    keep_backups, has_notify, notify_limit = cfg.get("keep_backups", 4), "notify_over_backups" in cfg, cfg.get("notify_over_backups")
    backup_count, over_limit = None, None
    if all_ok:
        index_backups[run_id] = _entry_from_run(run_id, finished_iso, pkg_names, results, file_shas)
        if cloud_entries is not None:
            if keep_backups is not None:
                try:
                    post_entries = _list_dest_with_retry(dest, list_timeout)
                    pruned, cleaned_failed, other_sets, p_warns = prune_old_backups(dest, keep_backups, run_id, pkg_names, dest_entries=post_entries, timeout_sec=list_timeout)
                    warnings.extend(p_warns)
                    for old_id in pruned:
                        index_backups.pop(old_id, None)
                except OSError as exc:
                    warnings.append(f"prune failed: {exc}")
            if has_notify:
                try:
                    backup_count = _count_completed_backups(dest, timeout_sec=list_timeout)
                    over_limit = backup_count > notify_limit
                except OSError as exc:
                    warnings.append(f"count backups failed: {exc}")
                    backup_count, over_limit = None, None
            save_warn = _save_local_index(index_path, dest, index_backups, complete=True)
            if save_warn:
                warnings.append(save_warn)
        else:
            warnings.append(f"這次沒列到雲端清單，用本機清單（{list_error}）")
            idx_complete = bool(local_index is not None and local_index.get("complete") is True)
            if has_notify:
                if idx_complete:
                    backup_count = len(index_backups)
                    over_limit = backup_count > notify_limit
                else:
                    warnings.append("本機清單不完整或不存在，份數無法計算")
                    backup_count, over_limit = None, None
            save_warn = _save_local_index(index_path, dest, index_backups, complete=idx_complete)
            if save_warn:
                warnings.append(save_warn)
    else:
        if list_error:
            if top_error and "雲端資料夾列不出來" not in top_error:
                top_error = f"{list_error}; {top_error}"
            elif not top_error:
                top_error = list_error
        for candidate in ((running_dir, final_dir) if renamed_to_final else (running_dir,)):
            if os.path.lexists(candidate):
                try:
                    final_run_dir = _rename_failed_dir(dest, candidate, run_id)
                except OSError:
                    pass
    summary = {"tool": TOOL_NAME, "ok": all_ok, "result": "ok" if all_ok else "failed", "run_id": run_id, "run_dir": final_run_dir, "started_at": started_iso, "finished_at": datetime.now(TAIPEI).isoformat(), "elapsed_sec": round(time.monotonic() - t0, 2), "package_names": pkg_names, "packages": results, "pruned": pruned, "cleaned_failed": cleaned_failed, "other_sets": other_sets, "warnings": warnings, "stale_running_marked": stale_marked}
    if all_ok and has_notify:
        summary["backup_count"] = backup_count
        summary["notify_over_backups"] = notify_limit
        summary["over_limit"] = over_limit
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
    now, accept_shrink = (now.replace(tzinfo=TAIPEI) if now.tzinfo is None else now), set(args.accept_shrink)
    cfg = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8"))
    rec_path = Path(cfg.get("receipt_path", "~/Library/Logs/jcv-drive-backup/last.json")).expanduser()
    if args.dry_run:
        err = preflight(cfg, now, True, accept_shrink)
        if err:
            print(f"REFUSED: {err}", file=sys.stderr)
            return 1
        try:
            return _run_dry_run(cfg["packages"])
        except Exception as exc:
            print(f"REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
    lock_path = lock_path_for(Path(cfg["destination"]).expanduser())
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("REFUSED: another drive-backup instance is already running", file=sys.stderr)
            return 1
        try:
            err = preflight(cfg, now, False, accept_shrink)
            if err:
                print(f"REFUSED: {err}", file=sys.stderr)
                if not is_blackout(now) and not err.startswith("unknown --accept-shrink"):
                    _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": False, "result": "preflight_failed", "error": err, "finished_at": now.astimezone(TAIPEI).isoformat(), "packages": []})
                return 1
            return _execute_run(cfg, now, rec_path, accept_shrink)
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            print(f"ERROR: {msg}", file=sys.stderr)
            _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": False, "result": "failed", "error": msg, "finished_at": datetime.now(TAIPEI).isoformat(), "packages": []})
            return 1
    finally:
        os.close(lock_fd)
if __name__ == "__main__":
    sys.exit(main())
