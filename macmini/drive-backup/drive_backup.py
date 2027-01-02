#!/usr/bin/env python3
"""Weekly backup of external SSD data and git bundles to Google Drive folder."""
from __future__ import annotations

import argparse, codecs, fcntl, fnmatch, hashlib, io, json, math, os, re, shutil, stat, subprocess, sys, tarfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
TAIPEI, TOOL_NAME, CHUNK, SCAN_CHUNK, SCAN_TAIL, MEM_BUF_LIMIT = timezone(timedelta(hours=8)), "jcv-drive-backup", 65536, 262144, 512, 64 * 1024 * 1024
BUNDLE_CREATE_TIMEOUT, BUNDLE_VERIFY_TIMEOUT, DEST_LIST_TIMEOUT, DEST_LIST_KILL_WAIT = 1800, 600, 120, 5
UPLOAD_XATTR_TIMEOUT, UPLOAD_FP_TIMEOUT, PRUNE_WORKER_TIMEOUT = 10, 15, 600
SCRIPT_REALPATH = os.path.realpath(__file__)
_UNSET = object()
_ACTIVE_RUN: dict | None = None
_LIST_CODE = (
    "import json, os, re, stat, sys\n"
    "pat = re.compile(r'^\\d{4}-\\d{2}-\\d{2}-\\d{6}(?:-RUNNING|-FAILED(?:-\\d+)?)?$')\n"
    "out = []\n"
    "with os.scandir(sys.argv[1]) as it:\n"
    "    for e in it:\n"
    "        try:\n"
    "            st = e.stat(follow_symlinks=False)\n"
    "            is_dir = stat.S_ISDIR(st.st_mode)\n"
    "            is_reg = stat.S_ISREG(st.st_mode)\n"
    "        except OSError as exc:\n"
    "            if pat.fullmatch(e.name):\n"
    "                sys.stderr.write(f'stat failed for {e.name}: {exc}\\n')\n"
    "                sys.exit(2)\n"
    "            is_dir = False\n"
    "            is_reg = False\n"
    "        out.append([e.name, is_dir, is_reg])\n"
    "print(json.dumps(out))\n"
)
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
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
class _SubprocessZombieError(OSError):
    def __init__(self, pid: int, msg: str):
        super().__init__(msg)
        self.pid = pid
_ListZombieError = _SubprocessZombieError
def _kind_zombie(kind: str) -> bool:
    if _ACTIVE_RUN is None:
        return False
    if kind == "list":
        return bool(_ACTIVE_RUN["list_zombie"] or _ACTIVE_RUN["upload_zombie"] or _ACTIVE_RUN["worker_zombie"])
    if kind == "worker":
        return bool(_ACTIVE_RUN["worker_zombie"] or _ACTIVE_RUN["upload_zombie"])
    return bool(_ACTIVE_RUN["upload_zombie"])
def _record_zombie(kind: str, exc: _SubprocessZombieError, warnings: list[str] | None = None) -> None:
    msg = str(exc)
    if _ACTIVE_RUN is not None:
        _ACTIVE_RUN[f"{kind}_zombie"] = True
        if msg not in _ACTIVE_RUN["warnings"]:
            _ACTIVE_RUN["warnings"].append(msg)
    if warnings is not None and msg not in warnings:
        warnings.append(msg)
def _list_dest_argv(dest: Path) -> list[str]:
    return [sys.executable, "-I", "-B", "-c", _LIST_CODE, str(dest)]
def _close_pipes(proc) -> None:
    for pipe in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass
def _run_bounded(argv: list[str], timeout_sec: float, label: str, *, kill_wait: float = DEST_LIST_KILL_WAIT) -> tuple[int, str, str]:
    if timeout_sec <= 0:
        raise TimeoutError(f"{label}逾時（已無剩餘時間）")
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=kill_wait)
        except subprocess.TimeoutExpired:
            _close_pipes(proc)
            raise _SubprocessZombieError(proc.pid, f"{label}子程序逾時且 kill 後仍無法結束（PID {proc.pid}）")
        _close_pipes(proc)
        raise TimeoutError(f"{label}逾時（>{timeout_sec:g}s）")
    return proc.returncode, out, err
def _list_dest_once(dest: Path, timeout_sec: float) -> list[tuple[str, bool, bool]]:
    rc, out, err = _run_bounded(_list_dest_argv(dest), timeout_sec, "列清單")
    if rc != 0:
        msg = (err or "").strip().splitlines()
        raise OSError(msg[-1] if msg else f"exit {rc}")
    try:
        raw = json.loads(out)
    except ValueError as exc:
        raise OSError(f"invalid listing output: {exc}")
    if not isinstance(raw, list):
        raise OSError("invalid listing output: expected list")
    return [(item[0], bool(item[1]), bool(item[2])) for item in raw if isinstance(item, list) and len(item) == 3 and isinstance(item[0], str)]
def _list_dest_with_retry(dest: Path, timeout_sec: float = DEST_LIST_TIMEOUT, warnings: list[str] | None = None) -> list[tuple[str, bool, bool]]:
    if _kind_zombie("list"):
        raise OSError("雲端資料夾列不出來：前序子程序無法結束，不再開新子程序")
    last_exc: Exception | None = None
    for _ in range(2):
        try:
            return _list_dest_once(dest, timeout_sec)
        except _SubprocessZombieError as exc:
            _record_zombie("list", exc, warnings)
            raise OSError(f"雲端資料夾列不出來：{exc}")
        except (TimeoutError, OSError) as exc:
            last_exc = exc
    raise OSError(f"雲端資料夾列不出來：{type(last_exc).__name__}: {last_exc}")
def _local_index_path(rec_path: Path) -> Path:
    return rec_path.with_name(rec_path.stem + ".index.json")
def _is_nonneg_int(val: object) -> bool:
    return type(val) is int and val >= 0
def _valid_pkg_metrics(p: object, *, require_sha: bool) -> bool:
    if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not p["name"]:
        return False
    if not (_is_nonneg_int(p.get("file_count")) and _is_nonneg_int(p.get("size")) and _is_nonneg_int(p.get("source_bytes"))):
        return False
    if not require_sha:
        return True
    files = p.get("files")
    if not isinstance(files, list) or not files:
        return False
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("name"), str) or not f["name"]:
            return False
        if not _is_nonneg_int(f.get("size")) or not (isinstance(f.get("sha256"), str) and HEX64_RE.fullmatch(f["sha256"])):
            return False
    return True
def _valid_pkg_names(pnames: object) -> bool:
    return isinstance(pnames, list) and bool(pnames) and all(isinstance(n, str) and n for n in pnames) and len(set(pnames)) == len(pnames)
def _valid_pkg_list(pnames: list[str], pkgs: object, *, require_sha: bool) -> bool:
    return isinstance(pkgs, list) and len(pkgs) == len(pnames) and all(_valid_pkg_metrics(p, require_sha=require_sha) for p in pkgs) and {p["name"] for p in pkgs} == set(pnames)
def _read_valid_last_receipt(rec_path: Path) -> tuple[dict | None, bool]:
    try:
        st = rec_path.lstat()
        data = json.loads(rec_path.read_text(encoding="utf-8")) if stat.S_ISREG(st.st_mode) else None
    except FileNotFoundError:
        return None, False
    except (OSError, ValueError):
        return None, True
    if not isinstance(data, dict) or data.get("tool") != TOOL_NAME or not isinstance(data.get("ok"), bool):
        return None, True
    if data.get("ok") is True and _valid_pkg_names(data.get("package_names")) and _valid_pkg_list(data["package_names"], data.get("packages"), require_sha=False):
        return data, False
    return None, False
def _inspect_local_index(index_path: Path, dest: Path) -> tuple[str, dict | None, str | None]:
    bad = "本機清單內容損毀，已當成沒有"
    try:
        st = index_path.lstat()
        if not stat.S_ISREG(st.st_mode):
            return "corrupt", None, "本機清單不是一般檔案，已當成沒有"
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "missing", None, None
    except OSError as exc:
        return "io_error", None, f"本機清單讀取失敗，已當成沒有：{type(exc).__name__}: {exc}"
    except ValueError as exc:
        return "corrupt", None, f"本機清單讀取失敗，已當成沒有：{type(exc).__name__}: {exc}"
    if not isinstance(data, dict) or data.get("tool") != TOOL_NAME or data.get("version") != 4 or not (isinstance(data.get("destination"), str) and data["destination"]):
        return "corrupt", None, "本機清單格式不符，已當成沒有"
    src, pnames, pkgs = data.get("source"), data.get("package_names"), data.get("packages")
    if not _valid_pkg_names(pnames):
        return "corrupt", None, bad
    if src == "run":
        rid_ok = isinstance(data.get("run_id"), str) and bool(RUN_DIR_RE.fullmatch(data["run_id"]))
        if not rid_ok or not (isinstance(data.get("finished_at"), str) and data["finished_at"]) or not _valid_pkg_list(pnames, pkgs, require_sha=True):
            return "corrupt", None, bad
    elif src == "last_receipt":
        rid = data.get("run_id")
        if (rid is not None and not (isinstance(rid, str) and RUN_DIR_RE.fullmatch(rid))) or not _valid_pkg_list(pnames, pkgs, require_sha=False):
            return "corrupt", None, bad
    else:
        return "corrupt", None, bad
    if data["destination"] != os.path.realpath(str(dest)):
        return "other_dest", None, "本機清單目的地不符，已當成沒有"
    return "ok", data, None
def _load_local_index(index_path: Path, dest: Path) -> tuple[dict | None, str | None]:
    _, data, warn = _inspect_local_index(index_path, dest)
    return data, warn
def _sync_local_index_from_receipt(rec_path: Path, dest: Path) -> tuple[dict | None, str | None, dict | None, bool] | None:
    index_path = _local_index_path(rec_path)
    idx_state, local_index, index_warn = _inspect_local_index(index_path, dest)
    last_ok_rec, rec_corrupt = _read_valid_last_receipt(rec_path)
    rec_rid = last_ok_rec.get("run_id") if last_ok_rec is not None else None
    rec_rid_ok = isinstance(rec_rid, str) and bool(RUN_DIR_RE.fullmatch(rec_rid))
    need_sync = False
    if last_ok_rec is not None and idx_state not in ("io_error", "other_dest"):
        if idx_state in ("missing", "corrupt"):
            need_sync = True
        else:
            idx_rid = local_index.get("run_id")
            if rec_rid_ok and (not (isinstance(idx_rid, str) and RUN_DIR_RE.fullmatch(idx_rid)) or idx_rid < rec_rid):
                need_sync = True
    if need_sync:
        seed_pkgs = [{"name": p["name"], "file_count": int(p["file_count"]), "size": int(p["size"]), "source_bytes": int(p["source_bytes"])} for p in last_ok_rec["packages"]]
        seed_doc = {"tool": TOOL_NAME, "version": 4, "destination": os.path.realpath(str(dest)), "source": "last_receipt", "package_names": list(last_ok_rec["package_names"]), "packages": seed_pkgs}
        if rec_rid_ok:
            seed_doc["run_id"] = rec_rid
        try:
            _write_json_atomic(index_path, seed_doc)
        except OSError as exc:
            print(f"ERROR: 本機清單初始化寫入失敗：{type(exc).__name__}: {exc}", file=sys.stderr)
            return None
        local_index, index_warn = seed_doc, None
    return local_index, index_warn, last_ok_rec, rec_corrupt
def _save_local_index(index_path: Path, dest: Path, run_id: str, finished_at: str, pkg_names: list[str], results: list[dict], file_shas: dict[str, dict[str, str]]) -> str | None:
    pkgs = []
    for p in results:
        shas = file_shas.get(p["name"], {})
        sb = p["source_bytes"] if _is_nonneg_int(p.get("source_bytes")) else int(p.get("size") or 0)
        files = [{"name": f["name"], "size": f["size"], "sha256": shas.get(f["name"], "")} for f in p.get("files") or ()]
        pkgs.append({"name": p["name"], "file_count": int(p.get("file_count") or 0), "size": int(p.get("size") or 0), "source_bytes": sb, "files": files})
    payload = {"tool": TOOL_NAME, "version": 4, "destination": os.path.realpath(str(dest)), "source": "run", "run_id": run_id, "finished_at": finished_at, "package_names": list(pkg_names), "packages": pkgs}
    try:
        _write_json_atomic(index_path, payload)
        return None
    except OSError as exc:
        return f"本機清單確認更新失敗：{type(exc).__name__}: {exc}"
def _count_completed_backups(dest: Path, *, dest_entries=_UNSET, timeout_sec: float = DEST_LIST_TIMEOUT, warnings: list[str] | None = None) -> int:
    entries = _list_dest_with_retry(dest, timeout_sec, warnings=warnings) if dest_entries is _UNSET else dest_entries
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
    with tmp.open("wb") as handle:
        handle.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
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
def _scan_dest_entries(dest: Path) -> list[tuple[str, bool, bool]]:
    out: list[tuple[str, bool, bool]] = []
    with os.scandir(dest) as it:
        for e in it:
            try:
                st = e.stat(follow_symlinks=False)
                is_dir, is_reg = stat.S_ISDIR(st.st_mode), stat.S_ISREG(st.st_mode)
            except OSError as exc:
                if RUN_DIR_RE.fullmatch(e.name) or RUNNING_DIR_RE.fullmatch(e.name) or FAILED_DIR_RE.fullmatch(e.name):
                    raise OSError(f"stat failed for {e.name}: {exc}")
                is_dir, is_reg = False, False
            out.append((e.name, is_dir, is_reg))
    return out
def _classify_backup(dir_path: Path) -> tuple[str, dict | None, str | None]:
    rec = dir_path / "backup-receipt.json"
    try:
        rst = rec.lstat()
    except OSError as exc:
        return "uncertain", None, f"無法讀取收據：{exc}"
    if not stat.S_ISREG(rst.st_mode):
        return "bad", None, "收據不是一般檔案"
    try:
        raw = rec.read_text(encoding="utf-8")
    except OSError as exc:
        return "uncertain", None, f"讀取收據失敗：{exc}"
    try:
        data = json.loads(raw)
    except ValueError as exc:
        return "uncertain", None, f"收據 JSON 損毀：{exc}"
    if not isinstance(data, dict) or data.get("tool") != TOOL_NAME:
        return "uncertain", None, "收據格式不明"
    if data.get("ok") is not True:
        return "bad", data, "收據標記失敗"
    pkgs, pkg_names = data.get("packages"), data.get("package_names")
    if not isinstance(pkgs, list) or not pkgs or not isinstance(pkg_names, list) or not pkg_names:
        return "bad", data, "收據包名清單不符"
    if not all(isinstance(n, str) and n for n in pkg_names) or len(pkgs) != len(pkg_names) or {p.get("name") for p in pkgs if isinstance(p, dict)} != set(pkg_names):
        return "bad", data, "收據包名清單不符"
    for pkg in pkgs:
        files = pkg.get("files") if isinstance(pkg, dict) and pkg.get("ok") is True else None
        if not isinstance(files, list) or not files:
            return "bad", data, "收據檔案欄位不符"
        for item in files:
            fname, fsize = (item.get("name"), item.get("size")) if isinstance(item, dict) else (None, None)
            if not isinstance(fname, str) or not fname or fname in (".", "..") or "/" in fname or "\\" in fname or not _is_nonneg_int(fsize):
                return "bad", data, "收據檔案欄位不符"
            try:
                fst = (dir_path / fname).lstat()
            except OSError as exc:
                return "uncertain", data, f"查詢檔案 {fname} 失敗：{exc}"
            if not stat.S_ISREG(fst.st_mode) or fst.st_size != fsize:
                return "bad", data, f"檔案大小不符 {fname}"
    return "good", data, None
def _baseline_worker_argv(dest: Path, pkg_names: list[str], expected_run_dirs: list[str] | None = None) -> list[str]:
    return [sys.executable, "-I", "-B", SCRIPT_REALPATH, "--baseline-worker", "--dest", str(dest), "--pkg-names", json.dumps(pkg_names, ensure_ascii=False), "--expected-dirs", json.dumps(list(expected_run_dirs or ()), ensure_ascii=False)]
def _baseline_worker_exec(dest: Path, pkg_names: list[str], expected_run_dirs: list[str] | None = None) -> dict:
    entries = _scan_dest_entries(dest)
    found_dirs = {name for name, is_dir, _ in entries if RUN_DIR_RE.fullmatch(name) and is_dir}
    missing = sorted({n for n in (expected_run_dirs or ()) if isinstance(n, str) and RUN_DIR_RE.fullmatch(n)} - found_dirs)
    if missing:
        return {"status": "uncertain", "reason": f"兩次列清單不一致，缺少既有備份：{', '.join(missing[:3])}", "scanned": 0}
    target_set = set(pkg_names)
    candidates = sorted(found_dirs, reverse=True)
    scanned, saw_same_bad = 0, False
    for name in candidates:
        scanned += 1
        state, doc, reason = _classify_backup(dest / name)
        if state == "uncertain":
            return {"status": "uncertain", "reason": f"雲端備份 {name} 收據無法確認：{reason}", "scanned": scanned}
        if state == "good":
            if set(doc["package_names"]) == target_set:
                return {"status": "found", "run_id": name, "packages": {p["name"]: p for p in doc["packages"]}, "scanned": scanned}
            continue
        rnames = doc.get("package_names") if isinstance(doc, dict) else None
        if isinstance(rnames, list) and rnames and all(isinstance(n, str) and n for n in rnames) and set(rnames) != target_set:
            continue
        saw_same_bad = True
    if saw_same_bad:
        return {"status": "uncertain", "reason": "雲端既有備份不完整且找不到有效基準", "scanned": scanned}
    return {"status": "none", "scanned": scanned}
def _resolve_shrink_baseline(rec_path: Path, dest: Path, pkg_names: list[str], *, local_index: dict | None, cloud_ok: bool, timeout_sec: float, warnings: list[str] | None = None, expected_run_dirs: list[str] | None = None, last_ok_rec=_UNSET, rec_corrupt: bool = False) -> tuple[dict[str, dict], str | None, bool]:
    target_set = set(pkg_names)
    if local_index is not None and set(local_index["package_names"]) == target_set:
        return {p["name"]: dict(p) for p in local_index["packages"]}, None, False
    if last_ok_rec is _UNSET:
        last_ok_rec, rec_corrupt = _read_valid_last_receipt(rec_path)
    if last_ok_rec is not None and set(last_ok_rec["package_names"]) == target_set:
        return {p["name"]: p for p in last_ok_rec["packages"]}, None, False
    if not cloud_ok or _kind_zombie("worker"):
        return {}, "雲端資料夾列不出來且無可用的本機基準", False
    try:
        rc, out, err = _run_bounded(_baseline_worker_argv(dest, pkg_names, expected_run_dirs), timeout_sec, "查詢雲端基準")
    except _SubprocessZombieError as exc:
        _record_zombie("worker", exc, warnings)
        return {}, f"雲端基準查詢子程序無法結束（PID {exc.pid}）", True
    except (TimeoutError, OSError) as exc:
        return {}, f"雲端既有備份無法確認（{exc}）", True
    if rc != 0:
        return {}, "雲端既有備份收據無法確認，且無可用的本機基準", True
    try:
        res = json.loads(out)
    except ValueError:
        return {}, "雲端基準查詢子程序輸出無效", True
    if not isinstance(res, dict):
        return {}, "雲端基準查詢子程序輸出無效", True
    status = res.get("status")
    if status == "found":
        pkgs = res.get("packages")
        if isinstance(pkgs, dict) and set(pkgs) == target_set and all(_valid_pkg_metrics(v, require_sha=False) for v in pkgs.values()):
            return pkgs, None, False
        return {}, "雲端基準查詢子程序輸出無效", True
    if status == "none":
        return ({}, "previous receipt is corrupt", False) if rec_corrupt else ({}, None, False)
    if status == "uncertain":
        return {}, str(res.get("reason") or "雲端有既有備份但收據無法讀取，且無可用的本機基準"), False
    return {}, "雲端基準查詢子程序輸出無效", True
def _check_shrink(pkg_name: str, info: dict, prev: dict | None, accept_shrink: set[str], unverifiable_reason: str | None, shrink_check: str | None = None) -> None:
    if pkg_name in accept_shrink:
        return
    if unverifiable_reason is not None:
        raise RuntimeError(f"{unverifiable_reason}; cannot verify shrink for {pkg_name} (可以用 --accept-shrink {pkg_name})")
    if prev is None:
        return
    pf, pb = int(prev.get("file_count") or 0), int(prev.get("source_bytes") if prev.get("source_bytes") is not None else (prev.get("size") or 0))
    cf, cb = int(info.get("file_count") or 0), int(info.get("source_bytes") if info.get("source_bytes") is not None else (info.get("size") or 0))
    if shrink_check != "bytes" and pf > 0 and cf < pf * 0.8:
        raise RuntimeError(f"package {pkg_name} shrunk >20% in file count: {pf} -> {cf} (pass --accept-shrink {pkg_name})")
    if pb > 0 and cb < pb * 0.8:
        raise RuntimeError(f"package {pkg_name} shrunk >20% in bytes: {pb} -> {cb} (pass --accept-shrink {pkg_name})")
def is_uploaded(path: Path) -> bool:
    if _kind_zombie("upload"):
        return False
    deadline = _ACTIVE_RUN["upload_deadline"] if _ACTIVE_RUN is not None else None
    try:
        xa_to = UPLOAD_XATTR_TIMEOUT if deadline is None else min(UPLOAD_XATTR_TIMEOUT, deadline - time.monotonic())
        if xa_to <= 0:
            return False
        xa_rc, xa_out, _ = _run_bounded(["xattr", "-p", "com.google.drivefs.item-id#S", str(path)], xa_to, "xattr")
        val = xa_out.strip()
        if xa_rc != 0 or not DRIVE_ID_RE.fullmatch(val) or val.lower().startswith("local"):
            return False
        fp_to = UPLOAD_FP_TIMEOUT if deadline is None else min(UPLOAD_FP_TIMEOUT, deadline - time.monotonic())
        if fp_to <= 0:
            return False
        fp_rc, fp_out, _ = _run_bounded(["fileproviderctl", "evaluate", str(path)], fp_to, "fileproviderctl")
        required = ("isUploaded = 1;", "isUploading = 0;", "hasUnresolvedConflicts = 0;", "isExcludedFromSync = 0;")
        return fp_rc == 0 and all(tok in fp_out for tok in required)
    except _SubprocessZombieError as exc:
        _record_zombie("upload", exc)
        return False
    except (FileNotFoundError, TimeoutError, OSError):
        return False
def wait_uploaded(paths: list[Path], timeout_sec: float, poll_sec: float) -> bool:
    deadline = time.monotonic() + timeout_sec
    prev_deadline = _ACTIVE_RUN["upload_deadline"] if _ACTIVE_RUN is not None else None
    if _ACTIVE_RUN is not None:
        _ACTIVE_RUN["upload_deadline"] = deadline
    try:
        while True:
            if _kind_zombie("upload"):
                return False
            if all(is_uploaded(p) for p in paths):
                return True
            if _kind_zombie("upload") or time.monotonic() >= deadline:
                return False
            time.sleep(min(poll_sec, max(0.0, deadline - time.monotonic())))
    finally:
        if _ACTIVE_RUN is not None:
            _ACTIVE_RUN["upload_deadline"] = prev_deadline
def _backup_all_uploaded(dir_path: Path, doc: dict, *, deadline: float | None = None) -> bool:
    paths = [dir_path / "backup-receipt.json"] + [dir_path / f["name"] for p in doc["packages"] for f in p["files"]]
    for p in paths:
        if _kind_zombie("upload") or (deadline is not None and time.monotonic() >= deadline):
            return False
        if not is_uploaded(p):
            return False
    return True
def _rename_failed_dir(dest: Path, src_dir: Path, base_id: str) -> str:
    if not os.path.lexists(src_dir) or src_dir.is_symlink() or not src_dir.is_dir():
        raise OSError(f"cannot rename non-directory: {src_dir}")
    target, idx = dest / f"{base_id}-FAILED", 1
    while os.path.lexists(target):
        target = dest / f"{base_id}-FAILED-{idx}"
        idx += 1
    os.replace(src_dir, target)
    if not FAILED_DIR_RE.fullmatch(target.name) or os.path.lexists(src_dir) or not target.is_dir():
        raise OSError(f"rename verification failed: {src_dir} -> {target}")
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
def _prune_worker_argv(dest: Path, keep: int, current_run_id: str, pkg_names: list[str], list_timeout: float) -> list[str]:
    return [sys.executable, "-I", "-B", SCRIPT_REALPATH, "--prune-worker", "--dest", str(dest), "--keep", str(keep), "--run-id", current_run_id, "--pkg-names", json.dumps(pkg_names, ensure_ascii=False), "--list-timeout", str(list_timeout)]
def _prune_worker_exec(dest: Path, keep: int, current_run_id: str, pkg_names: list[str], list_timeout: float = DEST_LIST_TIMEOUT) -> dict:
    global _ACTIVE_RUN
    warnings: list[str] = []
    created_ctx = _ACTIVE_RUN is None
    if created_ctx:
        _ACTIVE_RUN = {"list_zombie": False, "upload_zombie": False, "worker_zombie": False, "warnings": warnings, "upload_deadline": None}
    try:
        try:
            entries = _scan_dest_entries(dest)
        except OSError as exc:
            return {"pruned": [], "cleaned_failed": [], "other_sets": [], "warnings": [f"這次沒清舊份（雲端資料夾列不出來：{exc}）"], "prune_errors": [], "list_failed": True, "backup_count": None, "prune_completed": False}
        target_set, same_set, same_docs, other_sets, failed_dirs, uncertain, total_run_dirs = set(pkg_names), [], {}, [], [], [], 0
        for name, is_dir, _ in entries:
            if not is_dir:
                continue
            if FAILED_DIR_RE.fullmatch(name):
                failed_dirs.append(name)
            elif RUN_DIR_RE.fullmatch(name):
                total_run_dirs += 1
                state, doc, reason = _classify_backup(dest / name)
                if state == "uncertain":
                    uncertain.append(f"{name}（{reason}）")
                elif state == "good":
                    if set(doc["package_names"]) == target_set:
                        same_set.append(name)
                        same_docs[name] = doc
                    else:
                        other_sets.append(name)
        if uncertain:
            warnings.append(f"既有備份狀態不確定（{', '.join(uncertain[:3])}），本次不刪任何舊備份")
            return {"pruned": [], "cleaned_failed": [], "other_sets": sorted(other_sets), "warnings": warnings, "prune_errors": [], "list_failed": False, "backup_count": total_run_dirs, "prune_completed": len(same_set) <= keep}
        same_set.sort(reverse=True)
        to_prune = [] if len(same_set) <= keep else [d for d in same_set[keep:] if d != current_run_id]
        if to_prune or failed_dirs:
            to_keep = [d for d in same_set if d not in to_prune]
            for kid in to_keep:
                if _kind_zombie("upload") or not _backup_all_uploaded(dest / kid, same_docs[kid]):
                    warnings.append(f"保留備份 {kid} 上傳狀態未確認，本次不刪任何舊備份")
                    return {"pruned": [], "cleaned_failed": [], "other_sets": sorted(other_sets), "warnings": warnings, "prune_errors": [], "list_failed": False, "backup_count": total_run_dirs, "prune_completed": len(same_set) <= keep}
        pruned_ok, cleaned_ok, prune_errors = [], [], []
        for old in to_prune:
            try:
                moved_name = _rename_failed_dir(dest, dest / old, old)
                if not FAILED_DIR_RE.fullmatch(moved_name):
                    raise OSError(f"refuse to delete non-FAILED dir: {moved_name}")
                shutil.rmtree(dest / moved_name)
                pruned_ok.append(old)
            except OSError as exc:
                prune_errors.append(f"failed to prune {old}: {exc}")
        for bad in sorted(failed_dirs):
            if not FAILED_DIR_RE.fullmatch(bad):
                continue
            try:
                shutil.rmtree(dest / bad)
                cleaned_ok.append(bad)
            except OSError as exc:
                prune_errors.append(f"failed to remove {bad}: {exc}")
        warnings.extend(prune_errors)
        try:
            post_entries = _scan_dest_entries(dest)
            backup_count = sum(1 for name, is_dir, _ in post_entries if RUN_DIR_RE.fullmatch(name) and is_dir)
            list_failed = False
        except OSError as exc:
            warnings.append(f"count backups failed: {exc}")
            backup_count, list_failed = None, True
        return {"pruned": pruned_ok, "cleaned_failed": cleaned_ok, "other_sets": sorted(other_sets), "warnings": warnings, "prune_errors": prune_errors, "list_failed": list_failed, "backup_count": backup_count, "prune_completed": not prune_errors}
    finally:
        if created_ctx:
            _ACTIVE_RUN = None
def _run_prune_worker(dest: Path, keep: int, current_run_id: str, pkg_names: list[str], list_timeout: float, warnings: list[str], *, prune_errors_out: list[str] | None = None) -> tuple[list[str], list[str], list[str], int | None, bool]:
    if _kind_zombie("worker"):
        warnings.append("這次沒清舊份（前序子程序無法結束）")
        return [], [], [], None, True
    try:
        rc, out, err = _run_bounded(_prune_worker_argv(dest, keep, current_run_id, pkg_names, list_timeout), PRUNE_WORKER_TIMEOUT, "清理舊備份")
    except _SubprocessZombieError as exc:
        _record_zombie("worker", exc, warnings)
        warnings.append(f"這次沒清舊份（{exc}）")
        return [], [], [], None, True
    except (TimeoutError, OSError) as exc:
        warnings.append(f"這次沒清舊份（{exc}）")
        return [], [], [], None, True
    if rc != 0:
        lines = (err or "").strip().splitlines()
        detail = lines[-1] if lines else ""
        warnings.append(f"這次沒清舊份（exit {rc}{': ' + detail if detail else ''}）")
        return [], [], [], None, True
    try:
        res = json.loads(out)
    except ValueError:
        warnings.append("這次沒清舊份（清理子程序輸出無效）")
        return [], [], [], None, True
    if not isinstance(res, dict):
        warnings.append("這次沒清舊份（清理子程序輸出無效）")
        return [], [], [], None, True
    for k in ("pruned", "cleaned_failed", "other_sets", "warnings"):
        val = res.get(k)
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            warnings.append("這次沒清舊份（清理子程序輸出無效）")
            return [], [], [], None, True
    for w in res["warnings"]:
        if w not in warnings:
            warnings.append(w)
    raw_prune_errors = res.get("prune_errors", [])
    if not isinstance(raw_prune_errors, list) or not all(isinstance(x, str) for x in raw_prune_errors):
        warnings.append("這次沒清舊份（清理子程序輸出無效）")
        return [], [], [], None, True
    if prune_errors_out is not None: prune_errors_out.extend(raw_prune_errors)
    prune_done = res.get("prune_completed")
    bc = None if (res.get("list_failed") or type(prune_done) is not bool) else res.get("backup_count")
    return res["pruned"], res["cleaned_failed"], res["other_sets"], (bc if _is_nonneg_int(bc) else None), prune_done is not True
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
def _execute_run(cfg: dict, now: datetime, rec_path: Path, accept_shrink: set[str], *, synced: tuple[dict | None, str | None, dict | None, bool] | None = None) -> int:
    global _ACTIVE_RUN
    try:
        os.nice(10)
    except OSError:
        pass
    t0, started_iso, run_id, pkg_names = time.monotonic(), now.astimezone(TAIPEI).isoformat(), now.astimezone(TAIPEI).strftime("%Y-%m-%d-%H%M%S"), [p["name"] for p in cfg["packages"]]
    stage_root, dest = Path(cfg["staging_dir"]).expanduser(), Path(cfg["destination"]).expanduser()
    list_timeout = float(cfg.get("dest_list_timeout_sec", DEST_LIST_TIMEOUT))
    index_path = _local_index_path(rec_path)
    if synced is None:
        synced = _sync_local_index_from_receipt(rec_path, dest)
        if synced is None:
            return 1
    local_index, index_warn, last_ok_rec, rec_corrupt = synced
    _clean_staging_root(stage_root)
    results, all_ok, pruned, cleaned_failed, other_sets, warnings = [], True, [], [], [], []
    if index_warn:
        warnings.append(index_warn)
    prev_run = _ACTIVE_RUN
    _ACTIVE_RUN = {"list_zombie": False, "upload_zombie": False, "worker_zombie": False, "warnings": warnings, "upload_deadline": None}
    try:
        cloud_entries, list_error, stale_marked, any_list_failed = None, None, [], False
        try:
            cloud_entries = _list_dest_with_retry(dest, list_timeout, warnings=warnings)
        except OSError as exc:
            list_error, any_list_failed = str(exc), True
            warnings.append(f"這次沒列到雲端清單，份數不明（{list_error}）")
        if cloud_entries is not None:
            stale_marked = _mark_stale_running_failed(dest, dest_entries=cloud_entries, timeout_sec=list_timeout)
        initial_run_dirs = sorted(name for name, is_dir, _ in cloud_entries if RUN_DIR_RE.fullmatch(name) and is_dir) if cloud_entries is not None else None
        prev_pkgs, unverifiable_reason, base_list_failed = _resolve_shrink_baseline(rec_path, dest, pkg_names, local_index=local_index, cloud_ok=(cloud_entries is not None), timeout_sec=list_timeout, warnings=warnings, expected_run_dirs=initial_run_dirs, last_ok_rec=last_ok_rec, rec_corrupt=rec_corrupt)
        if base_list_failed:
            any_list_failed = True
        stage, running_dir, final_dir = stage_root / run_id, dest / f"{run_id}-RUNNING", dest / run_id
        _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": False, "result": "running", "run_id": run_id, "run_dir": running_dir.name, "started_at": started_iso, "finished_at": None, "package_names": pkg_names, "packages": [], "backup_count": None, "over_limit": None, "stale_running_marked": stale_marked})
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
                    if unverifiable_reason is not None and pkg["name"] not in accept_shrink:
                        raise RuntimeError(f"{unverifiable_reason}; cannot verify shrink for {pkg['name']} (可以用 --accept-shrink {pkg['name']})")
                    vanished: list[str] = []
                    src_ids = _source_ids(pkg)
                    entries, excluded, skipped_large = collect_entries(pkg, vanished)
                    _check_must_include(pkg, {rel for _, rel, _, _ in entries}, excluded=excluded, skipped_large=skipped_large, vanished=vanished)
                    arts, info = build_bundles(pkg, entries, stage) if pkg.get("type") == "git-bundle" else build_tar(pkg, entries, stage, excluded, skipped_large, vanished)
                    _verify_source_ids(pkg, src_ids)
                    _check_shrink(pkg["name"], info, prev_pkgs.get(pkg["name"]), accept_shrink, unverifiable_reason, pkg.get("shrink_check"))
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
                if _classify_backup(final_dir)[0] != "good":
                    raise RuntimeError("post-rename backup verification failed")
                final_files = [final_dir / "backup-receipt.json"] + [final_dir / f["name"] for p in results for f in p["files"]]
                if not wait_uploaded(final_files, timeout, poll):
                    raise RuntimeError("post-rename upload confirmation timed out")
            except Exception as exc:
                all_ok, top_error = False, f"{type(exc).__name__}: {exc}"
        keep_backups, has_notify, notify_limit = cfg.get("keep_backups", 4), "notify_over_backups" in cfg, cfg.get("notify_over_backups")
        backup_count, over_limit = None, None
        if all_ok:
            idx_save_warn = _save_local_index(index_path, dest, run_id, finished_iso, pkg_names, results, file_shas)
            if idx_save_warn:
                warnings.append(idx_save_warn)
            if keep_backups is None and not any_list_failed:
                try:
                    backup_count = _count_completed_backups(dest, timeout_sec=list_timeout, warnings=warnings)
                    over_limit = (backup_count > notify_limit) if has_notify else None
                except OSError as exc:
                    any_list_failed, backup_count, over_limit = True, None, None
                    warnings.append(f"count backups failed: {exc}")
            prune_warn = "舊份這次沒有自動清，雲端會一直變多"
            prune_skipped = keep_backups is not None
            if prune_skipped and prune_warn not in warnings:
                warnings.append(prune_warn)
            summary = {"tool": TOOL_NAME, "ok": True, "result": "ok", "run_id": run_id, "run_dir": final_run_dir, "started_at": started_iso, "finished_at": datetime.now(TAIPEI).isoformat(), "elapsed_sec": round(time.monotonic() - t0, 2), "package_names": pkg_names, "packages": results, "pruned": pruned, "cleaned_failed": cleaned_failed, "other_sets": other_sets, "warnings": warnings, "stale_running_marked": stale_marked, "backup_count": backup_count, "over_limit": over_limit, "prune_skipped": prune_skipped}
            if has_notify:
                summary["notify_over_backups"] = notify_limit
            _write_json_atomic(rec_path, summary)
            if keep_backups is not None and not any_list_failed:
                try:
                    prune_errors: list[str] = []
                    pruned, cleaned_failed, other_sets, worker_count, worker_failed = _run_prune_worker(dest, keep_backups, run_id, pkg_names, list_timeout, warnings, prune_errors_out=prune_errors)
                    backup_count = worker_count
                    over_limit = (backup_count > notify_limit) if (has_notify and backup_count is not None) else None
                    if worker_failed:
                        any_list_failed, prune_skipped = True, True
                    else:
                        prune_skipped = False
                        warnings[:] = [w for w in warnings if w != prune_warn]
                    updated = {**summary, "pruned": pruned, "cleaned_failed": cleaned_failed, "other_sets": other_sets, "warnings": warnings, "backup_count": backup_count, "over_limit": over_limit, "prune_skipped": prune_skipped, "finished_at": datetime.now(TAIPEI).isoformat(), "elapsed_sec": round(time.monotonic() - t0, 2), **({"prune_errors": prune_errors} if prune_errors else {})}
                    _write_json_atomic(rec_path, updated)
                except Exception as exc:
                    print(f"WARNING: post-success prune/receipt update failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 0
        if list_error:
            if top_error and "雲端資料夾列不出來" not in top_error:
                top_error = f"{list_error}; {top_error}"
            elif not top_error:
                top_error = list_error
        if renamed_to_final:
            if os.path.lexists(final_dir):
                try:
                    final_run_dir = _rename_failed_dir(dest, final_dir, run_id)
                except OSError:
                    pass
            if os.path.lexists(running_dir):
                try:
                    _rename_failed_dir(dest, running_dir, run_id)
                except OSError:
                    pass
        elif os.path.lexists(running_dir):
            try:
                final_run_dir = _rename_failed_dir(dest, running_dir, run_id)
            except OSError:
                pass
        summary = {"tool": TOOL_NAME, "ok": False, "result": "failed", "run_id": run_id, "run_dir": final_run_dir, "started_at": started_iso, "finished_at": datetime.now(TAIPEI).isoformat(), "elapsed_sec": round(time.monotonic() - t0, 2), "package_names": pkg_names, "packages": results, "pruned": pruned, "cleaned_failed": cleaned_failed, "other_sets": other_sets, "warnings": warnings, "stale_running_marked": stale_marked, "backup_count": None, "over_limit": None}
        if has_notify:
            summary["notify_over_backups"] = notify_limit
        if top_error:
            summary["error"] = top_error
        _write_json_atomic(rec_path, summary)
        return 1
    finally:
        _ACTIVE_RUN = prev_run
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--now")
    ap.add_argument("--accept-shrink", action="append", default=[])
    ap.add_argument("--prune-worker", action="store_true")
    ap.add_argument("--baseline-worker", action="store_true")
    ap.add_argument("--dest")
    ap.add_argument("--keep", type=int)
    ap.add_argument("--run-id")
    ap.add_argument("--pkg-names")
    ap.add_argument("--expected-dirs", default="[]")
    ap.add_argument("--list-timeout", type=float, default=DEST_LIST_TIMEOUT)
    args = ap.parse_args(argv)
    if args.prune_worker:
        if not args.dest or args.keep is None or not args.run_id or not args.pkg_names:
            ap.error("--prune-worker requires --dest, --keep, --run-id, and --pkg-names")
        res = _prune_worker_exec(Path(args.dest), args.keep, args.run_id, json.loads(args.pkg_names), args.list_timeout)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.baseline_worker:
        if not args.dest or not args.pkg_names:
            ap.error("--baseline-worker requires --dest and --pkg-names")
        res = _baseline_worker_exec(Path(args.dest), json.loads(args.pkg_names), json.loads(args.expected_dirs))
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if not args.config:
        ap.error("--config is required")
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
    dest = Path(cfg["destination"]).expanduser()
    lock_path = lock_path_for(dest)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("REFUSED: another drive-backup instance is already running", file=sys.stderr)
            return 1
        synced = _sync_local_index_from_receipt(rec_path, dest)
        if synced is None:
            return 1
        try:
            err = preflight(cfg, now, False, accept_shrink)
            if err:
                print(f"REFUSED: {err}", file=sys.stderr)
                if not is_blackout(now) and not err.startswith("unknown --accept-shrink"):
                    _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": False, "result": "preflight_failed", "error": err, "finished_at": now.astimezone(TAIPEI).isoformat(), "packages": [], "backup_count": None, "over_limit": None})
                return 1
            return _execute_run(cfg, now, rec_path, accept_shrink, synced=synced)
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            print(f"ERROR: {msg}", file=sys.stderr)
            _write_json_atomic(rec_path, {"tool": TOOL_NAME, "ok": False, "result": "failed", "error": msg, "finished_at": datetime.now(TAIPEI).isoformat(), "packages": [], "backup_count": None, "over_limit": None})
            return 1
    finally:
        os.close(lock_fd)
if __name__ == "__main__":
    sys.exit(main())
