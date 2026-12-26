#!/usr/bin/env python3
"""Read-only sparsebundle band zero-tail checker for macmini/prod-watch.

Standard library only, compatible with Python 3.9 and Linux CI.
Never writes to bundles or external disks.
"""
from __future__ import annotations

import ctypes
from datetime import datetime
import fcntl
import mmap
import os
from pathlib import Path
import stat
import time
import sys

DEFAULT_BUNDLES = (
    "/Volumes/T7 Shield/JCV-Projects.sparsebundle",
    "/Volumes/T7 Shield/JCV-Archive.sparsebundle",
)
BAND_BYTES = 8 * 1024 * 1024  # 8,388,608 bytes
TAIL_READ_BYTES = 256 * 1024  # 262,144 bytes
ZERO_TAIL_THRESHOLD = 4 * 1024  # 4,096 bytes
MIN_AGE_SECONDS = 30 * 60  # 1,800 seconds
F_NOCACHE = getattr(fcntl, "F_NOCACHE", 48)
_MS_INVALIDATE_SYNC = 0x0002 | 0x0010  # macOS MS_INVALIDATE | MS_SYNC
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)

_DARWIN_LIBC = None


def _get_darwin_libc():
    global _DARWIN_LIBC
    if _DARWIN_LIBC is None:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.mmap.restype = ctypes.c_void_p
        libc.mmap.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_longlong,
        ]
        libc.msync.restype = ctypes.c_int
        libc.msync.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        libc.mincore.restype = ctypes.c_int
        libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
        libc.munmap.restype = ctypes.c_int
        libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        _DARWIN_LIBC = libc
    return _DARWIN_LIBC


def bundle_name(bundle_path: str) -> str:
    name = Path(bundle_path).name
    if name.endswith(".sparsebundle"):
        return name[: -len(".sparsebundle")]
    return name or str(bundle_path)


def cold(fd: int, size: int) -> int:
    """Drop cached pages of fd; return how many pages are still in memory."""
    if size <= 0:
        return 0
    if sys.platform == "darwin":
        fcntl.fcntl(fd, F_NOCACHE, 1)
        libc = _get_darwin_libc()
        page = os.sysconf("SC_PAGESIZE")
        at = libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fd, 0)
        if at in (None, ctypes.c_void_p(-1).value):
            raise OSError(ctypes.get_errno(), "mmap")
        pages = (size + page - 1) // page
        seen = ctypes.create_string_buffer(pages)
        try:
            if libc.msync(at, size, _MS_INVALIDATE_SYNC) != 0:
                raise OSError(ctypes.get_errno(), "msync")
            if libc.mincore(at, size, seen) != 0:
                raise OSError(ctypes.get_errno(), "mincore")
        finally:
            libc.munmap(at, size)
        return sum(b & 1 for b in seen.raw)
    if hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED"):
        os.posix_fadvise(fd, 0, size, os.POSIX_FADV_DONTNEED)
    return 0


def _pread_exact(fd: int, length: int, offset: int) -> bytes:
    chunks = []
    remaining = length
    cur = offset
    while remaining > 0:
        data = os.pread(fd, remaining, cur)
        if not data:
            raise OSError("short read")
        chunks.append(data)
        read_len = len(data)
        cur += read_len
        remaining -= read_len
    return b"".join(chunks)


def _open_bands_dir(bundle_path: str) -> int:
    bundle_fd = os.open(bundle_path, _DIR_FLAGS)
    try:
        return os.open("bands", _DIR_FLAGS, dir_fd=bundle_fd)
    finally:
        os.close(bundle_fd)


def _resolve_now_ts(now) -> float:
    if isinstance(now, datetime):
        return now.timestamp()
    if now is not None:
        return float(now)
    return time.time()


def _format_oserror(exc: OSError) -> str:
    if exc.strerror:
        return f"{type(exc).__name__}: {exc.strerror}"
    return str(exc) or type(exc).__name__


def scan(bundles=DEFAULT_BUNDLES, known=None, bad=None, now=None, baseline=False) -> dict:
    """Scan sparsebundle band files for trailing zero blocks (>= 4 KiB in last 256 KiB).

    `baseline` may be a bool or an iterable of bundle paths to baseline without reading tails.
    Returns {"bundles": {path: {...}}, "errors": [str, ...]}.
    """
    now_ts = _resolve_now_ts(now)
    known_map = known if isinstance(known, dict) else {}
    bad_map = bad if isinstance(bad, dict) else {}
    if isinstance(baseline, bool):
        baseline_set = {str(b) for b in bundles} if baseline else set()
    else:
        baseline_set = {str(b) for b in baseline}
    results = {}
    errors = []

    for bundle_path in bundles:
        bkey = str(bundle_path)
        label = bundle_name(bkey)
        is_baseline = bkey in baseline_set
        prev_known_raw = known_map.get(bkey, ())
        prev_bad_raw = bad_map.get(bkey, ())
        prev_known = set(prev_known_raw) if isinstance(prev_known_raw, (list, tuple, set, frozenset)) else set()
        prev_bad = set(prev_bad_raw) if isinstance(prev_bad_raw, (list, tuple, set, frozenset)) else set()

        try:
            bands_fd = _open_bands_dir(bkey)
        except OSError as exc:
            err_msg = f"{label} 無法讀取：{_format_oserror(exc)}"
            errors.append(err_msg)
            results[bkey] = {
                "name": label,
                "baseline": is_baseline,
                "ok": False,
                "error": err_msg,
                "total": None,
                "checked": 0,
                "skipped_immature": 0,
                "known": sorted(prev_known),
                "bad": sorted(prev_bad),
                "new_bad": [],
                "recovered": [],
                "unchecked": [],
            }
            continue

        try:
            if is_baseline:
                next_known = set()
                unchecked = []
                skipped_immature = 0
                total = 0
                try:
                    with os.scandir(bands_fd) as entries:
                        for entry in entries:
                            if entry.name.startswith("."):
                                continue
                            total += 1
                            try:
                                st = entry.stat(follow_symlinks=False)
                            except OSError as exc:
                                unchecked.append({"band": entry.name, "reason": _format_oserror(exc)})
                                continue
                            if not stat.S_ISREG(st.st_mode):
                                unchecked.append({"band": entry.name, "reason": "非一般檔案"})
                                continue
                            if st.st_size >= BAND_BYTES:
                                next_known.add(entry.name)
                            else:
                                skipped_immature += 1
                except OSError as exc:
                    err_msg = f"{label} 無法列出段檔：{_format_oserror(exc)}"
                    errors.append(err_msg)
                    results[bkey] = {
                        "name": label,
                        "baseline": True,
                        "ok": False,
                        "error": err_msg,
                        "total": None,
                        "checked": 0,
                        "skipped_immature": 0,
                        "known": sorted(prev_known),
                        "bad": sorted(prev_bad),
                        "new_bad": [],
                        "recovered": [],
                        "unchecked": [],
                    }
                    continue

                if unchecked:
                    err_msg = f"{label} 有 {len(unchecked)} 段未能確認"
                    errors.append(err_msg)
                    results[bkey] = {
                        "name": label,
                        "baseline": True,
                        "ok": False,
                        "error": err_msg,
                        "total": total,
                        "checked": 0,
                        "skipped_immature": skipped_immature,
                        "known": sorted(next_known),
                        "bad": [],
                        "new_bad": [],
                        "recovered": [],
                        "unchecked": unchecked,
                    }
                else:
                    results[bkey] = {
                        "name": label,
                        "baseline": True,
                        "ok": True,
                        "error": None,
                        "total": total,
                        "checked": 0,
                        "skipped_immature": skipped_immature,
                        "known": sorted(next_known),
                        "bad": [],
                        "new_bad": [],
                        "recovered": [],
                        "unchecked": [],
                    }
                continue

            try:
                listed_names = [name for name in os.listdir(bands_fd) if not name.startswith(".")]
            except OSError as exc:
                err_msg = f"{label} 無法列出段檔：{_format_oserror(exc)}"
                errors.append(err_msg)
                results[bkey] = {
                    "name": label,
                    "baseline": False,
                    "ok": False,
                    "error": err_msg,
                    "total": None,
                    "checked": 0,
                    "skipped_immature": 0,
                    "known": sorted(prev_known),
                    "bad": sorted(prev_bad),
                    "new_bad": [],
                    "recovered": [],
                    "unchecked": [],
                }
                continue

            listed_set = set(listed_names)
            next_known = prev_known & listed_set
            next_bad = set(prev_bad)
            unchecked = [
                {"band": bname, "reason": "壞段檔案消失"}
                for bname in sorted(prev_bad - listed_set)
            ]
            to_check = sorted((listed_set - next_known) | (prev_bad & listed_set))

            checked = 0
            skipped_immature = 0
            new_bad = []
            recovered = []

            for bname in to_check:
                try:
                    fd = os.open(bname, _FILE_FLAGS, dir_fd=bands_fd)
                except FileNotFoundError:
                    if bname in prev_bad:
                        unchecked.append({"band": bname, "reason": "壞段檔案消失"})
                    continue
                except OSError as exc:
                    unchecked.append({"band": bname, "reason": _format_oserror(exc)})
                    continue

                try:
                    try:
                        st = os.fstat(fd)
                    except OSError as exc:
                        unchecked.append({"band": bname, "reason": f"無法取得狀態：{_format_oserror(exc)}"})
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        unchecked.append({"band": bname, "reason": "非一般檔案"})
                        continue
                    if st.st_size < BAND_BYTES or (now_ts - st.st_mtime) < MIN_AGE_SECONDS:
                        skipped_immature += 1
                        continue
                    try:
                        resident = cold(fd, st.st_size)
                    except OSError as exc:
                        unchecked.append({"band": bname, "reason": f"清除快取失敗：{_format_oserror(exc)}"})
                        continue
                    if resident > 0:
                        unchecked.append({"band": bname, "reason": f"快取未完全清除（仍有 {resident} 頁）"})
                        continue
                    try:
                        tail = _pread_exact(fd, TAIL_READ_BYTES, st.st_size - TAIL_READ_BYTES)
                        after = os.fstat(fd)
                    except OSError as exc:
                        unchecked.append({"band": bname, "reason": f"讀取失敗：{_format_oserror(exc)}"})
                        continue
                    if after.st_mtime_ns != st.st_mtime_ns or after.st_size != st.st_size:
                        skipped_immature += 1
                        continue
                finally:
                    os.close(fd)

                checked += 1
                trailing_zeros = len(tail) - len(tail.rstrip(b"\x00"))
                if trailing_zeros >= ZERO_TAIL_THRESHOLD:
                    next_bad.add(bname)
                    if bname not in prev_bad:
                        new_bad.append(bname)
                else:
                    next_known.add(bname)
                    if bname in prev_bad:
                        next_bad.discard(bname)
                        recovered.append(bname)

            bundle_error = None
            if unchecked:
                bundle_error = f"{label} 有 {len(unchecked)} 段沒判到（{unchecked[0]['band']}：{unchecked[0]['reason']}）"
                errors.append(bundle_error)

            results[bkey] = {
                "name": label,
                "baseline": False,
                "ok": not unchecked,
                "error": bundle_error,
                "total": len(listed_set),
                "checked": checked,
                "skipped_immature": skipped_immature,
                "known": sorted(next_known),
                "bad": sorted(next_bad),
                "new_bad": sorted(new_bad),
                "recovered": sorted(recovered),
                "unchecked": unchecked,
            }
        finally:
            os.close(bands_fd)

    return {"bundles": results, "errors": errors}
