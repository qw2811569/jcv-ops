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

    trailing_zeros = len(tail) - len(tail.rstrip(b"\x00"))
    if trailing_zeros >= ZERO_TAIL_THRESHOLD:
        if st.st_mtime > start_ts - MID_SCAN_GRACE_SECONDS:
            return ("unchecked", {"band": bname, "reason": "掃描途中又被寫過"})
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
            elif kind == "nonzero":
                full.append(val)
            elif kind == "unchecked":
                unchecked.append(val)
    full.sort()
    zero.sort()
    unchecked.sort(key=lambda item: item["band"])
    return full, zero, unchecked


def _check_one_band_cold(bands_fd: int, bname: str, now_ts: float):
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

    trailing_zeros = len(tail) - len(tail.rstrip(b"\x00"))
    return ("zero" if trailing_zeros >= ZERO_TAIL_THRESHOLD else "nonzero", bname)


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

    Returns {"good": [...], "bad": [...], "zero": [...], "unchecked": [...], "total": int}.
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
        for bname in sorted(unseen_to_check):
            kind, val = _check_one_band_cold(bands_fd, bname, now_ts)
            if kind == "zero":
                bad.append(bname)
                if on_bad is not None:
                    on_bad(list(bad))
            elif kind == "nonzero":
                good.append(bname)
            elif kind == "unchecked":
                unchecked.append(val)

        _, zero, read_unck = _scan_zero_tails_fd(bands_fd, sorted(seen_candidates), workers=workers, start_ts=start_ts)
        unchecked.extend(read_unck)
        unchecked.sort(key=lambda item: item["band"])
        return {"good": good, "bad": bad, "zero": zero, "unchecked": unchecked, "total": total}
    finally:
        os.close(bands_fd)


def scan(bundle: str, seen, now=None, on_bad=None, zero=None, checked_at=None, on_progress=None) -> dict:
    """Scan one sparsebundle for unseen or recently modified full/aged bands with >= 4 KiB trailing zeros.

    Returns {"good": [...], "bad": [...], "unchecked": [{"band": ..., "reason": ...}], "total": int}.
    """
    now_ts = _resolve_now_ts(now)
    seen_set = set(seen or ())
    zero_set = set(zero or ())
    bands_fd = _open_bands_dir(bundle)
    try:
        to_check = []
        unchecked = []
        total = 0
        with os.scandir(bands_fd) as entries:
            for entry in entries:
                if not HEX_BAND_RE.fullmatch(entry.name):
                    continue
                total += 1
                if entry.name not in seen_set:
                    to_check.append(entry.name)
                elif checked_at is not None:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        unchecked.append({"band": entry.name, "reason": _format_oserror(exc)})
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        if st.st_mtime > checked_at:
                            unchecked.append({"band": entry.name, "reason": "非一般檔案"})
                        continue
                    if (
                        st.st_size >= BAND_BYTES
                        and st.st_mtime > checked_at
                        and (now_ts - st.st_mtime) >= MIN_AGE_SECONDS
                    ):
                        to_check.append(entry.name)

        good = []
        bad = []
        cleared = []
        for bname in sorted(to_check):
            kind, val = _check_one_band_cold(bands_fd, bname, now_ts)
            if kind == "unchecked":
                unchecked.append(val)
            elif kind == "zero":
                if bname in seen_set and bname in zero_set:
                    continue
                bad.append(bname)
                if on_bad is not None:
                    on_bad(list(bad))
                if on_progress is not None:
                    on_progress(list(bad), list(cleared))
            elif kind == "nonzero":
                good.append(bname)
                if bname in zero_set:
                    cleared.append(bname)
                    if on_progress is not None:
                        on_progress(list(bad), list(cleared))

        unchecked.sort(key=lambda item: item["band"])
        return {"good": good, "bad": bad, "unchecked": unchecked, "total": total}
    finally:
        os.close(bands_fd)
