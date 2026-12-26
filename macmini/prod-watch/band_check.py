#!/usr/bin/env python3
"""Read-only single-bundle sparsebundle band zero-tail checker for macmini/prod-watch.

Standard library only, compatible with Python 3.9 and Linux CI.
Never writes to bundles or external disks.
"""
from __future__ import annotations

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


def scan(bundle: str, seen, now=None, on_bad=None) -> dict:
    """Scan one sparsebundle for unseen full/aged bands with >= 4 KiB trailing zeros.

    Returns {"good": [...], "bad": [...], "unchecked": [{"band": ..., "reason": ...}], "total": int}.
    """
    now_ts = _resolve_now_ts(now)
    seen_set = set(seen or ())
    bands_fd = _open_bands_dir(bundle)
    try:
        listed = [name for name in os.listdir(bands_fd) if HEX_BAND_RE.fullmatch(name)]
        to_check = sorted(name for name in listed if name not in seen_set)
        good = []
        bad = []
        unchecked = []

        for bname in to_check:
            try:
                fd = os.open(bname, _FILE_FLAGS, dir_fd=bands_fd)
            except FileNotFoundError:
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
                    continue
            finally:
                os.close(fd)

            trailing_zeros = len(tail) - len(tail.rstrip(b"\x00"))
            if trailing_zeros >= ZERO_TAIL_THRESHOLD:
                bad.append(bname)
                if on_bad is not None:
                    on_bad(list(bad))
            else:
                good.append(bname)

        return {"good": good, "bad": bad, "unchecked": unchecked, "total": len(listed)}
    finally:
        os.close(bands_fd)
