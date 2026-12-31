#!/usr/bin/env python3
"""Read-only single-bundle sparsebundle band zero-tail checker for macmini/prod-watch.

Standard library only, compatible with Python 3.9 and Linux CI.
Never writes to bundles or external disks.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
from datetime import datetime
import fcntl
import mmap
import os
import re
import stat
import sys
import time

DEFAULT_BUNDLES = (
    "/Volumes/T7 Shield/JCV-Projects.sparsebundle",
    "/Volumes/T7 Shield/JCV-Archive.sparsebundle",
)
BAND_BYTES = 8 * 1024 * 1024  # 8,388,608 bytes
TAIL_READ_BYTES = 256 * 1024  # 262,144 bytes
ZERO_TAIL_THRESHOLD = 4 * 1024  # 4,096 bytes
ZERO_BLOCK_BYTES = 4 * 1024  # 4,096 bytes
ZERO_MULTIPLE_BYTES = 16 * 1024  # 16,384 bytes
NEXT_HEAD_BYTES = 4 * 1024  # 4,096 bytes
_ZERO_HEAD = b"\x00" * NEXT_HEAD_BYTES
MIN_AGE_SECONDS = 30 * 60  # 1,800 seconds
MID_SCAN_GRACE_SECONDS = 2
BASELINE_WORKERS = 6
F_NOCACHE = getattr(fcntl, "F_NOCACHE", 48)
_MS_INVALIDATE_SYNC = 0x0002 | 0x0010  # macOS MS_INVALIDATE | MS_SYNC
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
HEX_BAND_RE = re.compile(r"^[0-9a-f]+$")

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


def _open_bands_dir(bundle: str) -> int:
    bundle_fd = os.open(str(bundle), _DIR_FLAGS)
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


def full_bands(bundle: str) -> list:
    """List full (>= 8 MiB) regular lowercase-hex band names without reading contents."""
    bands_fd = _open_bands_dir(bundle)
    try:
        found = []
        with os.scandir(bands_fd) as entries:
            for entry in entries:
                if not HEX_BAND_RE.fullmatch(entry.name):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_size >= BAND_BYTES:
                    found.append(entry.name)
        found.sort()
        return found
    finally:
        os.close(bands_fd)


def _enable_nocache(fd: int) -> None:
    if sys.platform == "darwin":
        fcntl.fcntl(fd, F_NOCACHE, 1)
    elif hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_NOREUSE"):
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_NOREUSE)


def _drop_tail_cache_linux(fd: int, offset: int, length: int) -> None:
    if sys.platform != "darwin" and hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED"):
        os.posix_fadvise(fd, offset, length, os.POSIX_FADV_DONTNEED)


def _next_band_name(bname: str) -> str:
    return format(int(bname, 16) + 1, "x")


def _trailing_zero_blocks(tail: bytes) -> int:
    return (len(tail) - len(tail.rstrip(b"\x00"))) // ZERO_BLOCK_BYTES


def _is_zero_tail_16k_multiple(zero_blocks: int) -> bool:
    return zero_blocks > 0 and (zero_blocks * ZERO_BLOCK_BYTES) % ZERO_MULTIPLE_BYTES == 0


def _check_next_band_head_cold(bands_fd: int, bname: str) -> str:
    """Read first 4 KiB of the next hex band bypassing cache.

    Returns "zero", "data" (including missing/short/unreadable to fail-open), or "mid_write".
    """
    next_name = _next_band_name(bname)
    try:
        fd = os.open(next_name, _FILE_FLAGS, dir_fd=bands_fd)
    except OSError:
        return "data"
    try:
        try:
            st = os.fstat(fd)
        except OSError:
            return "data"
        if not stat.S_ISREG(st.st_mode) or st.st_size < NEXT_HEAD_BYTES:
            return "data"
        try:
            resident = cold(fd, NEXT_HEAD_BYTES)
        except OSError:
            return "data"
        if resident > 0:
            return "data"
        try:
            head = _pread_exact(fd, NEXT_HEAD_BYTES, 0)
            after = os.fstat(fd)
        except OSError:
            return "data"
        if after.st_mtime_ns != st.st_mtime_ns or after.st_size != st.st_size:
            return "mid_write"
    finally:
        os.close(fd)
    return "zero" if head == _ZERO_HEAD else "data"


def _check_next_band_head_nocache(bands_fd: int, bname: str) -> str:
    """Read first 4 KiB of the next hex band using non-caching reads (without cold()).

    Returns "zero", "data" (including missing/short/unreadable to fail-open), or "mid_write".
    """
    next_name = _next_band_name(bname)
    try:
        fd = os.open(next_name, _FILE_FLAGS, dir_fd=bands_fd)
    except OSError:
        return "data"
    try:
        try:
            st = os.fstat(fd)
        except OSError:
            return "data"
        if not stat.S_ISREG(st.st_mode) or st.st_size < NEXT_HEAD_BYTES:
            return "data"
        try:
            _enable_nocache(fd)
            head = _pread_exact(fd, NEXT_HEAD_BYTES, 0)
            _drop_tail_cache_linux(fd, 0, NEXT_HEAD_BYTES)
            after = os.fstat(fd)
        except OSError:
            return "data"
        if after.st_mtime_ns != st.st_mtime_ns or after.st_size != st.st_size:
            return "mid_write"
    finally:
        os.close(fd)
    return "zero" if head == _ZERO_HEAD else "data"


def _band_changed_after_next(bands_fd: int, bname: str, orig_st) -> bool:
    """Re-stat bname after reading the next band to detect mid-scan writes or replacements."""
    try:
        cur = os.stat(bname, dir_fd=bands_fd, follow_symlinks=False)
    except OSError:
        return True
    return (
        not stat.S_ISREG(cur.st_mode)
        or cur.st_dev != orig_st.st_dev
        or cur.st_ino != orig_st.st_ino
        or cur.st_mtime_ns != orig_st.st_mtime_ns
        or cur.st_size != orig_st.st_size
    )


def _read_tail_nocache(bands_fd: int, bname: str, start_ts: float):
    try:
        fd = os.open(bname, _FILE_FLAGS, dir_fd=bands_fd)
    except FileNotFoundError:
        return ("skip", bname)
    except OSError as exc:
        return ("unchecked", {"band": bname, "reason": _format_oserror(exc)})

    try:
        try:
            st = os.fstat(fd)
        except OSError as exc:
            return ("unchecked", {"band": bname, "reason": f"無法取得狀態：{_format_oserror(exc)}"})
        if not stat.S_ISREG(st.st_mode) or st.st_size < BAND_BYTES:
            return ("skip", bname)
        try:
            _enable_nocache(fd)
            offset = st.st_size - TAIL_READ_BYTES
            tail = _pread_exact(fd, TAIL_READ_BYTES, offset)
            _drop_tail_cache_linux(fd, offset, TAIL_READ_BYTES)
            after = os.fstat(fd)
        except OSError as exc:
            return ("unchecked", {"band": bname, "reason": f"讀取失敗：{_format_oserror(exc)}"})
        if after.st_mtime_ns != st.st_mtime_ns or after.st_size != st.st_size:
            return ("unchecked", {"band": bname, "reason": "掃描途中又被寫過"})
    finally:
        os.close(fd)

    zero_blocks = _trailing_zero_blocks(tail)
    if zero_blocks >= 1:
        if st.st_mtime > start_ts - MID_SCAN_GRACE_SECONDS:
            return ("unchecked", {"band": bname, "reason": "掃描途中又被寫過"})
        if not _is_zero_tail_16k_multiple(zero_blocks):
            return ("natural", bname)
        next_status = _check_next_band_head_nocache(bands_fd, bname)
        if next_status == "mid_write" or _band_changed_after_next(bands_fd, bname, st):
            return ("unchecked", {"band": bname, "reason": "掃描途中又被寫過"})
        if next_status == "zero":
            return ("natural", bname)
        return ("zero", bname)
    return ("nonzero", bname)


def _scan_zero_tails_fd(bands_fd: int, names: list, workers: int = BASELINE_WORKERS, start_ts=None):
    if not names:
        return [], [], []
    resolved_start = _resolve_now_ts(start_ts)
    n_workers = max(1, min(int(workers), len(names)))
    chunk_size = max(1, min(64, (len(names) + n_workers - 1) // n_workers))
    chunks = [names[i:i + chunk_size] for i in range(0, len(names), chunk_size)]

    def run_chunk(chunk):
        return [_read_tail_nocache(bands_fd, name, resolved_start) for name in chunk]

    if n_workers == 1 or len(chunks) == 1:
        chunk_results = [run_chunk(chunk) for chunk in chunks]
    else:
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            chunk_results = list(pool.map(run_chunk, chunks))

    full = []
    zero = []
    unchecked = []
    for results in chunk_results:
        for kind, val in results:
            if kind == "zero":
                full.append(val)
                zero.append(val)
            elif kind in ("nonzero", "natural"):
                full.append(val)
            elif kind == "unchecked":
                unchecked.append(val)
    full.sort()
    zero.sort()
    unchecked.sort(key=lambda item: item["band"])
    return full, zero, unchecked


def _check_one_band_cold(bands_fd: int, bname: str, now_ts: float, check_next: bool = True):
    try:
        fd = os.open(bname, _FILE_FLAGS, dir_fd=bands_fd)
    except FileNotFoundError:
        return ("skip", bname)
    except OSError as exc:
        return ("unchecked", {"band": bname, "reason": _format_oserror(exc)})

    try:
        try:
            st = os.fstat(fd)
        except OSError as exc:
            return ("unchecked", {"band": bname, "reason": f"無法取得狀態：{_format_oserror(exc)}"})
        if not stat.S_ISREG(st.st_mode):
            return ("unchecked", {"band": bname, "reason": "非一般檔案"})
        if st.st_size < BAND_BYTES or (now_ts - st.st_mtime) < MIN_AGE_SECONDS:
            return ("skip", bname)
        try:
            resident = cold(fd, st.st_size)
        except OSError as exc:
            return ("unchecked", {"band": bname, "reason": f"清除快取失敗：{_format_oserror(exc)}"})
        if resident > 0:
            return ("unchecked", {"band": bname, "reason": f"快取未完全清除（仍有 {resident} 頁）"})
        try:
            tail = _pread_exact(fd, TAIL_READ_BYTES, st.st_size - TAIL_READ_BYTES)
            after = os.fstat(fd)
        except OSError as exc:
            return ("unchecked", {"band": bname, "reason": f"讀取失敗：{_format_oserror(exc)}"})
        if after.st_mtime_ns != st.st_mtime_ns or after.st_size != st.st_size:
            return ("skip", bname)
    finally:
        os.close(fd)

    zero_blocks = _trailing_zero_blocks(tail)
    if zero_blocks == 0:
        return ("nonzero", bname)
    if not check_next:
        return ("bad", bname)
    if not _is_zero_tail_16k_multiple(zero_blocks):
        return ("natural", bname)
    next_status = _check_next_band_head_cold(bands_fd, bname)
    if next_status == "mid_write" or _band_changed_after_next(bands_fd, bname, st):
        return ("unchecked", {"band": bname, "reason": "掃描途中又被寫過"})
    if next_status == "zero":
        return ("natural", bname)
    return ("bad", bname)


def scan_baseline(bundle: str, workers: int = BASELINE_WORKERS, scan_start=None) -> dict:
    """Scan all full regular lowercase-hex bands using non-caching reads to build baseline and zero list.

    Returns {"full": [...], "zero": [...], "unchecked": [{"band": ..., "reason": ...}]}.
    """
    start_ts = _resolve_now_ts(scan_start)
    bands_fd = _open_bands_dir(bundle)
    try:
        candidates = []
        unchecked = []
        with os.scandir(bands_fd) as entries:
            for entry in entries:
                if not HEX_BAND_RE.fullmatch(entry.name):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    unchecked.append({"band": entry.name, "reason": _format_oserror(exc)})
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_size >= BAND_BYTES:
                    candidates.append(entry.name)
        candidates.sort()
        full, zero, read_unck = _scan_zero_tails_fd(bands_fd, candidates, workers=workers, start_ts=start_ts)
        unchecked.extend(read_unck)
        unchecked.sort(key=lambda item: item["band"])
        return {"full": full, "zero": zero, "unchecked": unchecked}
    finally:
        os.close(bands_fd)


def scan_upgrade(bundle: str, seen, now=None, on_bad=None, workers: int = BASELINE_WORKERS, scan_start=None) -> dict:
    """Upgrade an existing bundle state: check unseen bands strictly, then record zero tails of seen bands.

    Returns {"good": [...], "bad": [...], "natural": [...], "recheck": [...], "zero": [...], "unchecked": [...], "total": int}.
    """
    start_ts = _resolve_now_ts(scan_start)
    now_ts = _resolve_now_ts(now)
    seen_set = set(seen or ())
    bands_fd = _open_bands_dir(bundle)
    try:
        unseen_to_check = []
        seen_candidates = []
        unchecked = []
        total = 0
        with os.scandir(bands_fd) as entries:
            for entry in entries:
                if not HEX_BAND_RE.fullmatch(entry.name):
                    continue
                total += 1
                if entry.name not in seen_set:
                    unseen_to_check.append(entry.name)
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    unchecked.append({"band": entry.name, "reason": _format_oserror(exc)})
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_size >= BAND_BYTES:
                    seen_candidates.append(entry.name)

        good = []
        bad = []
        natural = []
        next_recheck = []
        for bname in sorted(unseen_to_check):
            kind, val = _check_one_band_cold(bands_fd, bname, now_ts)
            if kind == "bad":
                bad.append(bname)
                if on_bad is not None:
                    on_bad(list(bad))
            elif kind == "natural":
                natural.append(bname)
                next_recheck.append(bname)
            elif kind == "nonzero":
                good.append(bname)
                next_recheck.append(bname)
            elif kind == "unchecked":
                unchecked.append(val)

        _, zero, read_unck = _scan_zero_tails_fd(bands_fd, sorted(seen_candidates), workers=workers, start_ts=start_ts)
        unchecked.extend(read_unck)
        unchecked.sort(key=lambda item: item["band"])
        return {
            "good": good,
            "bad": bad,
            "natural": natural,
            "recheck": next_recheck,
            "zero": zero,
            "unchecked": unchecked,
            "total": total,
        }
    finally:
        os.close(bands_fd)


def scan(bundle: str, seen, now=None, on_bad=None, zero=None, checked_at=None, on_progress=None, recheck=None) -> dict:
    """Scan one sparsebundle for unseen, recently modified, or recheck-listed full/aged bands.

    Returns {"good": [...], "bad": [...], "natural": [...], "recheck": [...], "unchecked": [...], "total": int}.
    """
    now_ts = _resolve_now_ts(now)
    seen_set = set(seen or ())
    zero_set = set(zero or ())
    recheck_set = {x for x in (recheck or ()) if isinstance(x, str) and HEX_BAND_RE.fullmatch(x)}
    bands_fd = _open_bands_dir(bundle)
    try:
        to_check = []
        fresh_set = set()
        unchecked = []
        total = 0
        with os.scandir(bands_fd) as entries:
            for entry in entries:
                if not HEX_BAND_RE.fullmatch(entry.name):
                    continue
                total += 1
                if entry.name not in seen_set:
                    to_check.append(entry.name)
                    fresh_set.add(entry.name)
                    continue
                in_recheck = entry.name in recheck_set
                if checked_at is None and not in_recheck:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    unchecked.append({"band": entry.name, "reason": _format_oserror(exc)})
                    continue
                if not stat.S_ISREG(st.st_mode):
                    if (checked_at is not None and st.st_mtime > checked_at) or in_recheck:
                        unchecked.append({"band": entry.name, "reason": "非一般檔案"})
                    continue
                if st.st_size < BAND_BYTES:
                    continue
                modified = checked_at is not None and st.st_mtime > checked_at
                if modified:
                    if (now_ts - st.st_mtime) >= MIN_AGE_SECONDS:
                        to_check.append(entry.name)
                        fresh_set.add(entry.name)
                elif in_recheck:
                    if (now_ts - st.st_mtime) >= MIN_AGE_SECONDS:
                        to_check.append(entry.name)

        good = []
        bad = []
        natural = []
        next_recheck = []
        resolved_recheck = set()
        cleared = []
        for bname in sorted(to_check):
            is_fresh = bname in fresh_set
            already_zero = bname in seen_set and bname in zero_set
            kind, val = _check_one_band_cold(bands_fd, bname, now_ts, check_next=not already_zero)
            if kind == "unchecked":
                unchecked.append(val)
            elif kind == "bad":
                resolved_recheck.add(bname)
                if already_zero:
                    continue
                bad.append(bname)
                if on_bad is not None:
                    on_bad(list(bad))
                if on_progress is not None:
                    on_progress(list(bad), list(cleared))
            elif kind == "natural":
                resolved_recheck.add(bname)
                if already_zero:
                    continue
                if is_fresh:
                    natural.append(bname)
                    next_recheck.append(bname)
            elif kind == "nonzero":
                resolved_recheck.add(bname)
                good.append(bname)
                if is_fresh:
                    next_recheck.append(bname)
                if bname in zero_set:
                    cleared.append(bname)
                    if on_progress is not None:
                        on_progress(list(bad), list(cleared))

        next_recheck = sorted(set(next_recheck) | (recheck_set - resolved_recheck))
        unchecked.sort(key=lambda item: item["band"])
        return {
            "good": good,
            "bad": bad,
            "natural": natural,
            "recheck": next_recheck,
            "unchecked": unchecked,
            "total": total,
        }
    finally:
        os.close(bands_fd)
