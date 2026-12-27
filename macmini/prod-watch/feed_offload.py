#!/usr/bin/env python3
"""Offload 14-day-old drive-feed snapshot/packet files to external disk safely."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import runpy
import stat
import subprocess
import sys
import time

TAIPEI = dt.timezone(dt.timedelta(hours=8))
DEFAULT_RUNS = "~/.local/state/jcv-podcast/drive-feed/runs"
DEFAULT_DEST = "/Volumes/JCV-Projects/offload/podcast-feed-runs"
DEFAULT_MOUNT = "/Volumes/JCV-Projects"
FEED_LABEL = "jcv-podcast-drive-feed"
MIN_FREE = 40 * 1024 ** 3
RETENTION_DAYS = 14
CHUNK = 1024 ** 2
MAX_MANIFEST_BYTES = 16 * 1024 ** 2
SCHEMA = "jcv.feed-offload-manifest/v1"
_DFL = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
_FFL = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
_WFL = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
RUN_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-.+")
SNAP_RE = re.compile(r"^\d+-snapshot\.json$")
PKT_RE = re.compile(r"^\d+-packet$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TOP_KV_RE = re.compile(r"^\t([a-z ]+) = (.+)$")


def _no_dup_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"重複的 JSON key：{k}")
        out[k] = v
    return out


def _is_offload_rel(rel: str) -> bool:
    try:
        parts = _safe_rel(rel)
    except ValueError:
        return False
    if "ambush-cache" in parts or len(parts) < 2 or not parts[0].endswith("Z"):
        return False
    return (len(parts) == 2 and bool(SNAP_RE.fullmatch(parts[1]))) or (len(parts) >= 3 and bool(PKT_RE.fullmatch(parts[1])))


def _get_cold():
    return runpy.run_path(str(pathlib.Path(__file__).resolve().with_name("band_check.py")))["cold"]


def _req_paths(runs, dest) -> tuple[str, str]:
    if not runs or not dest or not str(runs).strip() or not str(dest).strip():
        raise ValueError("runs and dest must be explicit non-empty paths")
    return os.fspath(runs), os.fspath(dest)


def _safe_rel(rel: str) -> tuple[str, ...]:
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel or rel.startswith("/"):
        raise ValueError(f"unsafe relative path: {rel!r}")
    parts = tuple(rel.split("/"))
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"unsafe relative path: {rel!r}")
    return parts


@contextlib.contextmanager
def _open_dir(root: str, parts=(), create: bool = False):
    if create and not os.path.exists(root):
        pathlib.Path(root).mkdir(parents=True, exist_ok=True)
    cur = os.open(root, _DFL)
    try:
        for seg in parts:
            if create:
                try:
                    os.mkdir(seg, 0o755, dir_fd=cur)
                except FileExistsError:
                    pass
            nxt = os.open(seg, _DFL, dir_fd=cur)
            os.close(cur)
            cur = nxt
        yield cur
    finally:
        os.close(cur)


def _fsync_dir(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError:
        pass


def _write_atomic(dir_fd: int, leaf: str, writer, mode: int = 0o644, mtime_ns=None):
    tmp = f".{leaf}.partial"
    wfd = os.open(tmp, _WFL, 0o600, dir_fd=dir_fd)
    try:
        res = writer(wfd)
        os.fchmod(wfd, mode)
        if mtime_ns is not None:
            os.utime(wfd, ns=(mtime_ns, mtime_ns))
        os.fsync(wfd)
        os.close(wfd)
        wfd = -1
        os.rename(tmp, leaf, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        _fsync_dir(dir_fd)
        return res
    except BaseException:
        if wfd >= 0:
            os.close(wfd)
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except OSError:
            pass
        raise


def _read_hash(root: str, run: str, rel: str, cold_fn=None):
    parts = _safe_rel(rel)
    with _open_dir(root, (run, *parts[:-1])) as dfd:
        fd = os.open(parts[-1], _FFL, dir_fd=dfd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ValueError(f"異常檔案：{rel}")
            if cold_fn is not None and (left := cold_fn(fd, st.st_size)) > 0:
                raise OSError(f"快取未清完（仍有 {left} 頁）")
            h = hashlib.sha256()
            while (chunk := os.read(fd, CHUNK)):
                h.update(chunk)
            after = os.fstat(fd)
            if after.st_size != st.st_size or after.st_mtime_ns != st.st_mtime_ns:
                raise OSError("讀取途中檔案被修改")
            return h.hexdigest(), st
        finally:
            os.close(fd)


def _copy_file(src_root: str, dst_root: str, run: str, rel: str, mode=None, mtime_ns=None):
    parts = _safe_rel(rel)
    with _open_dir(src_root, (run, *parts[:-1])) as sfd, _open_dir(dst_root, (run, *parts[:-1]), create=True) as dfd:
        fd = os.open(parts[-1], _FFL, dir_fd=sfd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ValueError(f"異常檔案：{rel}")

            def _pump(wfd: int) -> str:
                h, pos = hashlib.sha256(), 0
                while (chunk := os.pread(fd, CHUNK, pos)):
                    mv = memoryview(chunk)
                    while mv:
                        mv = mv[os.write(wfd, mv):]
                    h.update(chunk)
                    pos += len(chunk)
                after = os.fstat(fd)
                if after.st_size != st.st_size or after.st_mtime_ns != st.st_mtime_ns:
                    raise OSError("抄寫途中來源檔被修改")
                return h.hexdigest()

            sha = _write_atomic(
                dfd, parts[-1], _pump,
                stat.S_IMODE(st.st_mode) if mode is None else mode,
                st.st_mtime_ns if mtime_ns is None else mtime_ns,
            )
            return sha, st
        finally:
            os.close(fd)


def _write_manifest(dest: str, run: str, today: str, mfiles: dict) -> None:
    payload = json.dumps(
        {"schema": SCHEMA, "run": run, "copied_day": today, "files": mfiles},
        ensure_ascii=False, indent=2,
    ).encode("utf-8")

    def _dump(wfd: int) -> None:
        mv = memoryview(payload)
        while mv:
            mv = mv[os.write(wfd, mv):]

    with _open_dir(dest, (run,), create=True) as dfd:
        _write_atomic(dfd, "manifest.json", _dump, 0o644)


def _read_manifest(dest: str, run: str):
    try:
        with _open_dir(dest, (run,)) as fd:
            mfd = os.open("manifest.json", _FFL, dir_fd=fd)
            try:
                st = os.fstat(mfd)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    return None, "manifest.json 非一般檔案"
                if st.st_size > MAX_MANIFEST_BYTES:
                    return None, "manifest.json 過大"
                with os.fdopen(mfd, "rb", closefd=False) as stream:
                    raw = stream.read(MAX_MANIFEST_BYTES + 1)
                if len(raw) > MAX_MANIFEST_BYTES:
                    return None, "manifest.json 過大"
                doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dup_pairs)
            finally:
                os.close(mfd)
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return None, f"manifest.json 無法讀取：{exc}"
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != SCHEMA
        or doc.get("run") != run
        or not isinstance(doc.get("copied_day"), str)
        or not isinstance(doc.get("files"), dict)
        or not doc["files"]
    ):
        return None, "manifest.json 格式錯誤"
    try:
        dt.date.fromisoformat(doc["copied_day"])
    except ValueError:
        return None, "manifest.json copied_day 格式錯誤"
    seen_fold: set[str] = set()
    for rel, meta in doc["files"].items():
        if not _is_offload_rel(rel):
            return None, f"manifest.json 路徑不允許：{rel}"
        folded = rel.casefold()
        if folded in seen_fold:
            return None, f"manifest.json 路徑重複：{rel}"
        seen_fold.add(folded)
        if not isinstance(meta, dict):
            return None, f"manifest.json 項目格式錯誤：{rel}"
        sz, mt, md, sh = meta.get("size"), meta.get("mtime_ns"), meta.get("mode"), meta.get("sha256")
        if (
            not (isinstance(sz, int) and not isinstance(sz, bool) and sz >= 0)
            or not (isinstance(mt, int) and not isinstance(mt, bool))
            or not (isinstance(md, int) and not isinstance(md, bool) and 0 <= md <= 0o7777)
            or not (isinstance(sh, str) and SHA256_RE.fullmatch(sh))
        ):
            return None, f"manifest.json 欄位格式錯誤：{rel}"
    return doc, None


def _scan_dir(dir_fd: int, prefix: str, out: dict, in_pkt: bool = False) -> str | None:
    with os.scandir(dir_fd) as it:
        for e in sorted(it, key=lambda x: x.name):
            if not in_pkt and e.name == "ambush-cache":
                continue
            rel = f"{prefix}/{e.name}" if prefix else e.name
            if not prefix:
                if not e.name.endswith("Z"):
                    continue
                st = e.stat(follow_symlinks=False)
                if stat.S_ISLNK(st.st_mode):
                    return f"發現捷徑：{rel}"
                if stat.S_ISDIR(st.st_mode):
                    sub = os.open(e.name, _DFL, dir_fd=dir_fd)
                    try:
                        if (err := _scan_dir(sub, rel, out, False)):
                            return err
                    finally:
                        os.close(sub)
                continue
            is_snap = not in_pkt and bool(SNAP_RE.fullmatch(e.name))
            is_pkt = not in_pkt and bool(PKT_RE.fullmatch(e.name))
            if not (in_pkt or is_snap or is_pkt):
                continue
            st = e.stat(follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                return f"發現捷徑：{rel}"
            if stat.S_ISDIR(st.st_mode) and (in_pkt or is_pkt):
                sub = os.open(e.name, _DFL, dir_fd=dir_fd)
                try:
                    if (err := _scan_dir(sub, rel, out, True)):
                        return err
                finally:
                    os.close(sub)
            elif in_pkt or is_snap:
                if not stat.S_ISREG(st.st_mode):
                    return f"非一般檔案：{rel}"
                if st.st_nlink != 1:
                    return f"發現硬連結：{rel}"
                out[rel] = (st.st_size, st.st_mtime_ns, stat.S_IMODE(st.st_mode))
            elif is_pkt:
                return f"異常目錄：{rel}"
    return None


def _collect_run(runs: str, run: str):
    out: dict = {}
    try:
        with _open_dir(runs, (run,)) as fd:
            err = _scan_dir(fd, "", out)
    except OSError as exc:
        return {}, 0, f"無法讀取 {run}：{exc.strerror or exc}"
    return ({}, 0, err) if err else (out, sum(v[0] for v in out.values()), None)


def _check_dest(dest: str, mount: str, *, create: bool = False, fstat_fn=None) -> str | None:
    err_msg = f"目的地不在 {mount} 這顆碟上"
    m_abs = os.path.normpath(os.path.abspath(mount))
    d_abs = os.path.normpath(os.path.abspath(dest))
    if d_abs == m_abs:
        rel_parts: tuple[str, ...] = ()
    elif m_abs == "/":
        rel_parts = tuple(p for p in d_abs.lstrip("/").split("/") if p)
    elif d_abs.startswith(m_abs + "/"):
        rel_parts = tuple(p for p in d_abs[len(m_abs) + 1:].split("/") if p)
    else:
        return err_msg
    fstat = os.fstat if fstat_fn is None else fstat_fn
    try:
        cur = os.open(m_abs, _DFL)
    except OSError:
        return err_msg
    try:
        mount_dev = fstat(cur).st_dev
        for seg in rel_parts:
            try:
                nxt = os.open(seg, _DFL, dir_fd=cur)
            except FileNotFoundError:
                if not create:
                    break
                try:
                    os.mkdir(seg, 0o755, dir_fd=cur)
                    nxt = os.open(seg, _DFL, dir_fd=cur)
                except OSError:
                    return err_msg
            except OSError:
                return err_msg
            if fstat(nxt).st_dev != mount_dev:
                os.close(nxt)
                return err_msg
            os.close(cur)
            cur = nxt
    except OSError:
        return err_msg
    finally:
        os.close(cur)
    return None


def _mature_runs(runs: str, now: dt.datetime) -> tuple[list[str], str | None]:
    today, found = now.astimezone(TAIPEI).date(), []
    try:
        with _open_dir(runs) as fd, os.scandir(fd) as it:
            for e in it:
                if not (m := RUN_RE.fullmatch(e.name)):
                    continue
                try:
                    d = dt.date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                if (today - d).days >= RETENTION_DAYS:
                    st = e.stat(follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                        found.append(e.name)
    except OSError as exc:
        return [], f"無法讀取放料目錄：{exc.strerror or type(exc).__name__}"
    return sorted(found), None


def _feed_launchd_state(run_cmd=subprocess.run) -> str:
    try:
        res = run_cmd(
            ["/bin/launchctl", "print", f"gui/{os.getuid()}/{FEED_LABEL}"],
            capture_output=True, text=True, check=False, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if res.returncode != 0:
        return "unknown"
    kv = {m.group(1).strip(): m.group(2).strip() for ln in res.stdout.splitlines() if (m := _TOP_KV_RE.match(ln))}
    if kv.get("state") == "running" or kv.get("pid") not in (None, "", "0"):
        return "running"
    return "idle" if kv.get("state") in ("not running", "waiting") else "unknown"


def _any_manifest_copied_today(dest: str, today: str) -> bool:
    try:
        with _open_dir(dest) as dfd, os.scandir(dfd) as it:
            for e in it:
                if not RUN_RE.fullmatch(e.name):
                    continue
                st = e.stat(follow_symlinks=False)
                if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
                    continue
                m, merr = _read_manifest(dest, e.name)
                if not merr and m is not None and m["copied_day"] == today:
                    return True
    except OSError:
        return False
    return False


def _verify_pair(runs: str, dest: str, run: str, mfiles: dict, cold_fn):
    present, missing, seen_phys = [], [], set()
    for rel, meta in sorted(mfiles.items()):
        if not isinstance(meta, dict):
            return None, None, (rel, "manifest 項目格式錯誤")
        try:
            dsha, dst = _read_hash(dest, run, rel, cold_fn)
        except (OSError, ValueError) as exc:
            return None, None, (rel, f"外接碟讀取失敗：{exc}")
        if dsha != meta.get("sha256") or dst.st_size != meta.get("size"):
            return None, None, (rel, "外接碟 SHA-256 或大小不一致")
        try:
            ssha, sst = _read_hash(runs, run, rel, cold_fn)
        except FileNotFoundError:
            missing.append((rel, meta))
            continue
        except (OSError, ValueError) as exc:
            return None, None, (rel, f"內碟讀取失敗：{exc}")
        if ssha != meta.get("sha256") or sst.st_size != meta.get("size"):
            return None, None, (rel, "內碟 SHA-256 或大小不一致")
        phys = (sst.st_dev, sst.st_ino)
        if phys in seen_phys:
            return None, None, (rel, "內碟有別名指向同一檔案")
        seen_phys.add(phys)
        present.append((rel, _safe_rel(rel), sst.st_size, sst.st_mtime_ns))
    return present, missing, None


def step(runs, dest, now, *, mount=DEFAULT_MOUNT, ismount=os.path.ismount, statvfs=os.statvfs, feed_state=None, cold_fn=None, fstat=None, copied_today: bool = False, deleted_today: bool = False, skip_runs=()) -> dict:
    runs, dest = _req_paths(runs, dest)
    today, t0 = now.astimezone(TAIPEI).date().isoformat(), time.monotonic()
    mature, runs_err = _mature_runs(runs, now)
    if runs_err:
        return {"action": "blocked", "run": "", "reason": runs_err}
    skip_set = set(skip_runs or ())
    cands = [(rn, *c) for rn in mature if rn not in skip_set and ((c := _collect_run(runs, rn))[0] or c[2])]
    if not cands:
        return {"action": "idle"}
    rn0 = cands[0][0]
    fs = (feed_state() if callable(feed_state) else feed_state) if feed_state is not None else _feed_launchd_state()
    if fs != "idle":
        return {"action": "skip", "run": rn0, "reason": "放料排程正在跑" if fs == "running" else "看不到放料排程狀態"}
    if not ismount(mount):
        return {"action": "skip", "run": rn0, "reason": f"{mount} 不是掛載點"}
    try:
        stv = statvfs(mount)
        if stv.f_bavail * (stv.f_frsize or stv.f_bsize) < MIN_FREE:
            return {"action": "skip", "run": rn0, "reason": "外接碟剩餘空間不足 40 GiB"}
    except OSError:
        return {"action": "skip", "run": rn0, "reason": "無法讀取外接碟空間"}
    if (dest_err := _check_dest(dest, mount, create=False, fstat_fn=fstat)):
        return {"action": "skip", "run": rn0, "reason": dest_err}
    cold = _get_cold() if cold_fn is None else cold_fn
    loaded = [(rn, sfiles, sbytes, serr, *_read_manifest(dest, rn)) for rn, sfiles, sbytes, serr in cands]
    if not deleted_today:
        for rn, sfiles, sbytes, serr, manifest, merr in loaded:
            if merr:
                return {"action": "mismatch", "run": rn, "file": "manifest.json", "reason": merr}
            if manifest is None or manifest["copied_day"] == today:
                continue
            if manifest["copied_day"] > today:
                return {"action": "mismatch", "run": rn, "file": "manifest.json", "reason": f"manifest.json copied_day 在未來（{manifest['copied_day']}）"}
            if serr:
                return {"action": "blocked", "run": rn, "reason": serr}
            if (extra := sorted(set(sfiles) - set(manifest["files"]))):
                return {"action": "mismatch", "run": rn, "file": extra[0], "reason": "內碟多出清單外的檔案"}
            present, _, err = _verify_pair(runs, dest, rn, manifest["files"], cold)
            if err:
                return {"action": "mismatch", "run": rn, "file": err[0], "reason": err[1]}
            dbytes = 0
            for rel, parts, exp_size, exp_mtime in present:
                with _open_dir(runs, (rn, *parts[:-1])) as sfd:
                    st = os.lstat(parts[-1], dir_fd=sfd)
                    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size != exp_size or st.st_mtime_ns != exp_mtime:
                        return {"action": "mismatch", "run": rn, "file": rel, "reason": "刪除前檔案已變動"}
                    os.unlink(parts[-1], dir_fd=sfd)
                    _fsync_dir(sfd)
                    dbytes += exp_size
            return {"action": "delete", "run": rn, "files": len(present), "bytes": dbytes, "seconds": round(time.monotonic() - t0, 2)}
    already_copied = bool(copied_today) or _any_manifest_copied_today(dest, today)
    if not already_copied:
        for rn, sfiles, sbytes, serr, manifest, merr in loaded:
            if manifest is not None or merr:
                continue
            if serr:
                return {"action": "blocked", "run": rn, "reason": serr}
            if (dest_err := _check_dest(dest, mount, create=True, fstat_fn=fstat)):
                return {"action": "skip", "run": rn, "reason": dest_err}
            mfiles = {}
            for rel in sorted(sfiles):
                try:
                    dsha, dst = _read_hash(dest, rn, rel, cold)
                except FileNotFoundError:
                    try:
                        sha, st = _copy_file(runs, dest, rn, rel)
                    except (OSError, ValueError) as exc:
                        return {"action": "blocked", "run": rn, "reason": f"{rel}：{exc}"}
                except (OSError, ValueError) as exc:
                    return {"action": "conflict", "run": rn, "file": rel, "reason": str(exc)}
                else:
                    try:
                        ssha, sst = _read_hash(runs, rn, rel, cold)
                    except (OSError, ValueError) as exc:
                        return {"action": "blocked", "run": rn, "reason": f"{rel}：{exc}"}
                    if dsha != ssha or dst.st_size != sst.st_size:
                        return {"action": "conflict", "run": rn, "file": rel, "reason": "外接碟已有內容不同的同名檔"}
                    sha, st = ssha, sst
                mfiles[rel] = {
                    "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                    "mode": stat.S_IMODE(st.st_mode), "sha256": sha,
                }
            _write_manifest(dest, rn, today, mfiles)
            return {"action": "copy", "run": rn, "files": len(mfiles), "bytes": sbytes, "seconds": round(time.monotonic() - t0, 2)}
    wait_rn = next((rn for rn, _, _, _, m, merr in loaded if not merr and ((m is not None and m["copied_day"] == today) or (already_copied and m is None))), None)
    return {"action": "wait_next_day", "run": wait_rn} if wait_rn else {"action": "idle"}


def plan(runs, dest, now=None) -> dict:
    runs, dest = _req_paths(runs, dest)
    mature, runs_err = _mature_runs(runs, now or dt.datetime.now(TAIPEI))
    if runs_err:
        return {"runs": [], "total_bytes": 0, "error": runs_err}
    items = []
    for rn in mature:
        sfiles, sbytes, serr = _collect_run(runs, rn)
        if serr or sfiles:
            m, _ = _read_manifest(dest, rn)
            items.append({
                "run": rn, "files": len(sfiles), "bytes": sbytes,
                "copied_day": m["copied_day"] if m else None, "error": serr,
            })
    return {"runs": items, "total_bytes": sum(i["bytes"] for i in items)}


def restore(runs, dest, run: str, *, mount=DEFAULT_MOUNT, cold_fn=None, fstat=None) -> dict:
    runs, dest = _req_paths(runs, dest)
    if not run or "/" in run or "\\" in run or run in (".", "..") or "\x00" in run:
        raise ValueError(f"invalid run name: {run!r}")
    if (dest_err := _check_dest(dest, mount, create=False, fstat_fn=fstat)):
        raise RuntimeError(dest_err)
    manifest, merr = _read_manifest(dest, run)
    if merr or manifest is None:
        raise RuntimeError(merr or f"找不到 {run}/manifest.json")
    _, missing, err = _verify_pair(runs, dest, run, manifest["files"], _get_cold() if cold_fn is None else cold_fn)
    if err:
        raise RuntimeError(f"無法還原 {run}/{err[0]}：{err[1]}")
    for rel, meta in missing:
        if not isinstance(meta, dict) or not isinstance(meta.get("mtime_ns"), int):
            raise RuntimeError(f"manifest 項目缺少時間：{run}/{rel}")
    rbytes = 0
    for rel, meta in missing:
        sha, st = _copy_file(dest, runs, run, rel, int(meta.get("mode", 0o644)), meta["mtime_ns"])
        if sha != meta["sha256"]:
            raise RuntimeError(f"還原後核對不對：{run}/{rel}")
        rbytes += st.st_size
    return {"action": "restore", "run": run, "files": len(missing), "bytes": rbytes}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Drive-feed 14-day offload helper")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan", action="store_true")
    g.add_argument("--restore", metavar="RUN")
    p.add_argument("--runs", default=None)
    p.add_argument("--dest", default=None)
    p.add_argument("--mount", default=None)
    args = p.parse_args(argv)
    try:
        r = args.runs or os.path.expanduser(DEFAULT_RUNS)
        d = args.dest or DEFAULT_DEST
        m = args.mount or DEFAULT_MOUNT
        out = plan(r, d) if args.plan else restore(r, d, args.restore, mount=m)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
