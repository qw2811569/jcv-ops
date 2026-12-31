#!/usr/bin/env python3
"""Isolated unit and release tests for JO-65 v2 macmini/prod-watch/band_check.py."""
from __future__ import annotations

import ctypes
from datetime import datetime, timedelta, timezone
import fcntl
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import band_check as bc  # noqa: E402
import release  # noqa: E402

BAND_BYTES = 8 * 1024 * 1024
TAIPEI_TZ = timezone(timedelta(hours=8))


def load_prod_watch(script_path: Path):
    spec = importlib.util.spec_from_file_location("prod_watch_band_v2_test", str(script_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_band(
    bundle_dir: Path,
    name: str,
    size: int = BAND_BYTES,
    zero_tail: int = 0,
    mtime: float | None = None,
    head_zero: bool = False,
) -> Path:
    bands_dir = bundle_dir / "bands"
    bands_dir.mkdir(parents=True, exist_ok=True)
    path = bands_dir / name
    with path.open("wb") as handle:
        handle.truncate(size)
        if not head_zero and size > 0 and zero_tail < size:
            handle.seek(0)
            handle.write(b"\x5a")
        if size > 0 and zero_tail < size:
            handle.seek(size - zero_tail - 1)
            handle.write(b"\x5a")
        handle.flush()
        os.fsync(handle.fileno())
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


class BandCheckUnitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="jo65-band-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = datetime(2026, 12, 27, 7, 5, tzinfo=TAIPEI_TZ)
        self.old_mtime = (self.now - timedelta(hours=2)).timestamp()

    def test_full_bands_lists_only_full_hex_bands_without_reading(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "1a", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "1b", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "1c", size=BAND_BYTES - 1, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "copy", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "1A", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        (bundle / "bands" / ".DS_Store").write_bytes(b"ignore")
        os.mkfifo(str(bundle / "bands" / "dead"))

        with mock.patch.object(bc, "cold") as cold_mock, mock.patch.object(os, "pread") as pread_mock:
            full = bc.full_bands(str(bundle))

        cold_mock.assert_not_called()
        pread_mock.assert_not_called()
        self.assertEqual(full, ["1a", "1b"])

    def test_full_bands_propagates_stat_oserror(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "aa", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)

        class BadEntry:
            name = "aa"
            def stat(self, follow_symlinks=False):
                raise OSError(5, "EIO")

        class MissingEntry:
            name = "bb"
            def stat(self, follow_symlinks=False):
                raise FileNotFoundError(2, "gone")

        class FakeScandir:
            def __init__(self, entries):
                self._entries = entries
            def __enter__(self):
                return iter(self._entries)
            def __exit__(self, *args):
                return False

        with mock.patch.object(os, "scandir", return_value=FakeScandir([BadEntry()])):
            with self.assertRaises(OSError):
                bc.full_bands(str(bundle))
        with mock.patch.object(os, "scandir", return_value=FakeScandir([MissingEntry()])):
            self.assertEqual(bc.full_bands(str(bundle)), [])

    def test_scan_calls_on_bad_callback_incrementally(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "a0", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "b0", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "c0", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        seen_snapshots = []
        res = bc.scan(str(bundle), seen=[], now=self.now, on_bad=lambda items: seen_snapshots.append(items))
        self.assertEqual(res["bad"], ["a0", "c0"])
        self.assertEqual(seen_snapshots, [["a0"], ["a0", "c0"]])

    def test_tail_threshold_boundaries_and_seen_skipped(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "a0", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "a1", size=BAND_BYTES, zero_tail=4095, mtime=self.old_mtime)
        write_band(bundle, "b0", size=BAND_BYTES, zero_tail=4096, mtime=self.old_mtime)
        write_band(bundle, "b1", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "b2", size=BAND_BYTES, zero_tail=BAND_BYTES, mtime=self.old_mtime)
        write_band(bundle, "c0", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "nothex", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)

        res = bc.scan(str(bundle), seen=["c0"], now=self.now)
        self.assertEqual(res["total"], 6)
        self.assertEqual(res["good"], ["a0", "a1"])
        self.assertEqual(res["natural"], ["b0", "b1"])
        self.assertEqual(res["bad"], ["b2"])
        self.assertEqual(res["recheck"], ["a0", "a1", "b0", "b1"])
        self.assertEqual(res["unchecked"], [])

    def test_immature_bands_skipped_until_full_and_aged(self):
        bundle = self.root / "JCV-Archive.sparsebundle"
        write_band(bundle, "a0", size=BAND_BYTES - 4096, zero_tail=16384, mtime=self.old_mtime)
        recent = write_band(bundle, "a1", size=BAND_BYTES, zero_tail=16384,
                            mtime=(self.now - timedelta(minutes=10)).timestamp())

        r1 = bc.scan(str(bundle), seen=[], now=self.now)
        self.assertEqual(r1, {"good": [], "bad": [], "natural": [], "recheck": [], "unchecked": [], "total": 2})

        write_band(bundle, "a0", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        os.utime(recent, (self.old_mtime, self.old_mtime))
        r2 = bc.scan(str(bundle), seen=[], now=self.now + timedelta(days=1))
        self.assertEqual(r2, {"good": [], "bad": ["a0", "a1"], "natural": [], "recheck": [], "unchecked": [], "total": 2})

    def test_fifo_nonblocking_unchecked_and_non_hex_ignored(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "1a", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "copy", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        (bundle / "bands" / ".hidden").write_bytes(b"x")
        os.mkfifo(str(bundle / "bands" / "dead"))

        res = bc.scan(str(bundle), seen=[], now=self.now)
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["good"], ["1a"])
        self.assertEqual(res["bad"], [])
        self.assertEqual(len(res["unchecked"]), 1)
        self.assertEqual(res["unchecked"][0]["band"], "dead")

    def test_fstat_oserror_marks_only_that_band_unchecked(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "a1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "b1", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)

        orig_open, orig_fstat = os.open, os.fstat
        target_fds = set()

        def track_open(path, flags, *args, **kwargs):
            fd = orig_open(path, flags, *args, **kwargs)
            if path == "a1":
                target_fds.add(fd)
            return fd

        def fail_fstat(fd):
            if fd in target_fds:
                target_fds.discard(fd)
                raise OSError(5, "EIO")
            return orig_fstat(fd)

        with mock.patch.object(os, "open", side_effect=track_open), \
             mock.patch.object(os, "fstat", side_effect=fail_fstat):
            res = bc.scan(str(bundle), seen=[], now=self.now)

        self.assertEqual(res["good"], [])
        self.assertEqual(res["bad"], ["b1"])
        self.assertEqual(len(res["unchecked"]), 1)
        self.assertEqual(res["unchecked"][0]["band"], "a1")

    def test_cold_called_before_read_and_cache_failure_unchecked(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "a1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)

        order = []
        orig_pread = os.pread

        def spy_cold(fd, size):
            order.append("cold")
            return 0

        def spy_pread(fd, n, offset):
            order.append("pread")
            return orig_pread(fd, n, offset)

        with mock.patch.object(bc, "cold", side_effect=spy_cold), \
             mock.patch.object(os, "pread", side_effect=spy_pread):
            r_ok = bc.scan(str(bundle), seen=[], now=self.now)
        self.assertEqual(r_ok["good"], ["a1"])
        self.assertGreaterEqual(len(order), 2)
        self.assertEqual(order[0], "cold")
        self.assertEqual(order[1], "pread")

        with mock.patch.object(bc, "cold", return_value=1):
            r_res = bc.scan(str(bundle), seen=[], now=self.now)
        self.assertEqual(r_res["good"], [])
        self.assertEqual(len(r_res["unchecked"]), 1)
        self.assertEqual(r_res["unchecked"][0]["band"], "a1")

        with mock.patch.object(bc, "cold", side_effect=OSError(5, "EIO")):
            r_err = bc.scan(str(bundle), seen=[], now=self.now)
        self.assertEqual(r_err["good"], [])
        self.assertEqual(len(r_err["unchecked"]), 1)

    def test_linux_posix_fadvise_error_marks_unchecked(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "a1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)

        with mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(os, "POSIX_FADV_DONTNEED", 4, create=True), \
             mock.patch.object(os, "posix_fadvise", side_effect=OSError(5, "EIO"), create=True):
            res = bc.scan(str(bundle), seen=[], now=self.now)

        self.assertEqual(res["good"], [])
        self.assertEqual(len(res["unchecked"]), 1)
        self.assertEqual(res["unchecked"][0]["band"], "a1")

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_macos_cold_calls_msync_and_mincore_and_checks_failures(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        band = write_band(bundle, "aa", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        with band.open("rb") as handle:
            _ = handle.read()

        real_libc = bc._get_darwin_libc()

        class LibcProxy:
            def __init__(self, msync_rc=None, mincore_rc=None, force_resident=False):
                self.calls = []
                self.msync_rc = msync_rc
                self.mincore_rc = mincore_rc
                self.force_resident = force_resident

            def mmap(self, *args):
                return real_libc.mmap(*args)

            def munmap(self, *args):
                return real_libc.munmap(*args)

            def msync(self, *args):
                self.calls.append("msync")
                if self.msync_rc is not None:
                    ctypes.set_errno(5)
                    return self.msync_rc
                return real_libc.msync(*args)

            def mincore(self, addr, length, vec):
                self.calls.append("mincore")
                if self.mincore_rc is not None:
                    ctypes.set_errno(5)
                    return self.mincore_rc
                rc = real_libc.mincore(addr, length, vec)
                if self.force_resident:
                    vec[0] = b"\x01"
                return rc

        fcntl_cmds = []
        orig_fcntl = fcntl.fcntl

        def spy_fcntl(fd, cmd, *args):
            fcntl_cmds.append(cmd)
            return orig_fcntl(fd, cmd, *args)

        proxy_ok = LibcProxy()
        with mock.patch.object(bc, "_get_darwin_libc", return_value=proxy_ok), \
             mock.patch.object(fcntl, "fcntl", side_effect=spy_fcntl):
            r_ok = bc.scan(str(bundle), seen=[], now=self.now)
        self.assertIn(bc.F_NOCACHE, fcntl_cmds)
        self.assertIn("msync", proxy_ok.calls)
        self.assertIn("mincore", proxy_ok.calls)
        self.assertEqual(r_ok["good"], ["aa"])
        self.assertEqual(r_ok["unchecked"], [])

        for kwargs in ({"msync_rc": -1}, {"mincore_rc": -1}, {"force_resident": True}):
            with mock.patch.object(bc, "_get_darwin_libc", return_value=LibcProxy(**kwargs)):
                r_fail = bc.scan(str(bundle), seen=[], now=self.now)
            self.assertEqual(r_fail["good"], [], kwargs)
            self.assertEqual(len(r_fail["unchecked"]), 1, kwargs)
            self.assertEqual(r_fail["unchecked"][0]["band"], "aa", kwargs)

    def test_scan_rechecks_modified_seen_and_respects_zero_list(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        checked_at = (self.now - timedelta(hours=4)).timestamp()
        unchanged_mtime = (self.now - timedelta(hours=5)).timestamp()
        changed_mtime = (self.now - timedelta(hours=2)).timestamp()
        recent_mtime = (self.now - timedelta(minutes=10)).timestamp()

        write_band(bundle, "00", size=BAND_BYTES, zero_tail=16384, mtime=unchanged_mtime)  # seen, unchanged
        write_band(bundle, "01", size=BAND_BYTES, zero_tail=16384, mtime=changed_mtime)    # seen, not in zero -> bad
        write_band(bundle, "02", size=BAND_BYTES, zero_tail=16384, mtime=changed_mtime)    # seen, in zero, still zero -> skip
        write_band(bundle, "03", size=BAND_BYTES, zero_tail=0, mtime=changed_mtime)        # seen, in zero, now nonzero -> good
        write_band(bundle, "04", size=BAND_BYTES, zero_tail=16384, mtime=recent_mtime)     # seen, modified <30m -> skip
        write_band(bundle, "05", size=BAND_BYTES, zero_tail=16384, mtime=changed_mtime)    # unseen even if in zero -> bad

        res = bc.scan(
            str(bundle),
            seen=["00", "01", "02", "03", "04"],
            now=self.now,
            zero=["02", "03", "05"],
            checked_at=checked_at,
        )
        self.assertEqual(res["total"], 6)
        self.assertEqual(res["good"], ["03"])
        self.assertEqual(res["bad"], ["01", "05"])
        self.assertEqual(res["unchecked"], [])

    def test_scan_seen_stat_oserror_marks_unchecked(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        checked_at = (self.now - timedelta(hours=4)).timestamp()
        write_band(bundle, "01", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "02", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)

        class BadSeenEntry:
            name = "01"
            def stat(self, follow_symlinks=False):
                raise OSError(5, "EIO")

        class GoodSeenEntry:
            name = "02"
            def stat(self, follow_symlinks=False):
                return os.stat(bundle / "bands" / "02", follow_symlinks=False)

        class FakeScandir:
            def __enter__(self):
                return iter([BadSeenEntry(), GoodSeenEntry()])
            def __exit__(self, *args):
                return False

        with mock.patch.object(os, "scandir", return_value=FakeScandir()):
            res = bc.scan(str(bundle), seen=["01", "02"], now=self.now, checked_at=checked_at)

        self.assertEqual(res["bad"], ["02"])
        self.assertEqual(res["good"], [])
        self.assertEqual(len(res["unchecked"]), 1)
        self.assertEqual(res["unchecked"][0]["band"], "01")

    def test_scan_baseline_and_upgrade_use_nocache_without_cold(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        for idx in range(12):
            name = f"{idx:02x}"
            write_band(bundle, name, size=BAND_BYTES, zero_tail=16384 if idx % 3 == 0 else 0, mtime=self.old_mtime)
        write_band(bundle, "ff", size=BAND_BYTES - 1, zero_tail=16384, mtime=self.old_mtime)

        fcntl_cmds = []
        orig_fcntl = fcntl.fcntl

        def spy_fcntl(fd, cmd, *args):
            fcntl_cmds.append(cmd)
            return orig_fcntl(fd, cmd, *args)

        with mock.patch.object(bc, "cold", side_effect=AssertionError("baseline must not call cold")), \
             mock.patch.object(fcntl, "fcntl", side_effect=spy_fcntl):
            base = bc.scan_baseline(str(bundle), workers=6)

        self.assertEqual(base["full"], [f"{idx:02x}" for idx in range(12)])
        self.assertEqual(base["zero"], ["00", "03", "06", "09"])
        self.assertEqual(base["unchecked"], [])
        if sys.platform == "darwin":
            self.assertIn(bc.F_NOCACHE, fcntl_cmds)

        # Upgrade: unseen bad band "ee" is checked with cold() and reported via on_bad;
        # seen zero bands are recorded in zero without entering bad.
        write_band(bundle, "ee", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        cold_calls = []
        bad_snapshots = []

        def spy_cold(fd, size):
            cold_calls.append(size)
            return 0

        with mock.patch.object(bc, "cold", side_effect=spy_cold):
            upg = bc.scan_upgrade(
                str(bundle),
                seen=[f"{idx:02x}" for idx in range(12)],
                now=self.now,
                on_bad=lambda items: bad_snapshots.append(items),
                workers=6,
            )

        self.assertEqual(len(cold_calls), 1)
        self.assertEqual(upg["bad"], ["ee"])
        self.assertEqual(bad_snapshots, [["ee"]])
        self.assertEqual(upg["good"], [])
        self.assertEqual(upg["zero"], ["00", "03", "06", "09"])
        self.assertEqual(upg["unchecked"], [])

    def test_scan_baseline_handles_linux_fadvise_error_and_mid_read_change(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "a1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)

        with mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(os, "POSIX_FADV_NOREUSE", 5, create=True), \
             mock.patch.object(os, "posix_fadvise", side_effect=OSError(5, "EIO"), create=True):
            res_err = bc.scan_baseline(str(bundle), workers=2)
        self.assertEqual(res_err["full"], [])
        self.assertEqual(res_err["zero"], [])
        self.assertEqual(len(res_err["unchecked"]), 1)
        self.assertEqual(res_err["unchecked"][0]["band"], "a1")

        # Mid-read modification skips the band cleanly
        orig_fstat = os.fstat
        calls = {"n": 0}

        def shifting_fstat(fd):
            st = orig_fstat(fd)
            calls["n"] += 1
            if calls["n"] >= 2:
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size + 1, st.st_atime, st.st_mtime, st.st_ctime))
            return st

        with mock.patch.object(os, "fstat", side_effect=shifting_fstat):
            res_shift = bc.scan_baseline(str(bundle), workers=1)
        self.assertEqual(
            res_shift,
            {"full": [], "zero": [], "unchecked": [{"band": "a1", "reason": "掃描途中又被寫過"}]},
        )

    def test_scan_baseline_and_upgrade_mid_scan_writes(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        start_ts = self.now.timestamp()
        write_band(bundle, "00", size=BAND_BYTES, zero_tail=16384, mtime=start_ts - 2)  # exact grace boundary -> zero
        write_band(bundle, "01", size=BAND_BYTES, zero_tail=16384, mtime=start_ts - 1)  # written near start -> unchecked
        write_band(bundle, "02", size=BAND_BYTES, zero_tail=0, mtime=start_ts + 5)      # non-zero written mid-scan -> ok

        base = bc.scan_baseline(str(bundle), workers=2, scan_start=start_ts)
        self.assertEqual(base["full"], ["00", "02"])
        self.assertEqual(base["zero"], ["00"])
        self.assertEqual(base["unchecked"], [{"band": "01", "reason": "掃描途中又被寫過"}])

        upg = bc.scan_upgrade(str(bundle), seen=["00", "01", "02"], now=self.now, workers=2, scan_start=start_ts)
        self.assertEqual(upg["good"], [])
        self.assertEqual(upg["bad"], [])
        self.assertEqual(upg["zero"], ["00"])
        self.assertEqual(upg["unchecked"], [{"band": "01", "reason": "掃描途中又被寫過"}])

        # Mid-read fstat change in scan_upgrade must also be reported as unchecked
        orig_fstat = os.fstat
        calls = {"n": 0}

        def shifting_fstat(fd):
            st = orig_fstat(fd)
            calls["n"] += 1
            if calls["n"] >= 2:
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime + 1, st.st_ctime))
            return st

        bundle2 = self.root / "JCV-Archive.sparsebundle"
        write_band(bundle2, "aa", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        with mock.patch.object(os, "fstat", side_effect=shifting_fstat):
            upg_shift = bc.scan_upgrade(str(bundle2), seen=["aa"], now=self.now, workers=1, scan_start=start_ts)
        self.assertEqual(upg_shift["unchecked"], [{"band": "aa", "reason": "掃描途中又被寫過"}])

    def test_scan_on_progress_and_exact_30_minute_boundary(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        now_ts = self.now.timestamp()
        checked_at = now_ts - 3600
        # 00: exact 30m boundary (now - 1800) -> checked, normal non-zero (not in zero) -> no on_progress
        # 01: 1s short of 30m (now - 1799) -> skipped
        # 02: in zero, now non-zero -> on_progress with cleared=["02"]
        # 03: not in zero, now zero -> on_progress with bad=["03"], cleared=["02"]
        write_band(bundle, "00", size=BAND_BYTES, zero_tail=0, mtime=now_ts - 1800)
        write_band(bundle, "01", size=BAND_BYTES, zero_tail=16384, mtime=now_ts - 1799)
        write_band(bundle, "02", size=BAND_BYTES, zero_tail=0, mtime=now_ts - 1800)
        write_band(bundle, "03", size=BAND_BYTES, zero_tail=16384, mtime=now_ts - 1800)

        events = []
        res = bc.scan(
            str(bundle),
            seen=["00", "01", "02", "03"],
            now=self.now,
            zero=["02"],
            checked_at=checked_at,
            on_progress=lambda b, c: events.append((b, c)),
        )
        self.assertEqual(res["good"], ["00", "02"])
        self.assertEqual(res["bad"], ["03"])
        self.assertEqual(res["unchecked"], [])
        self.assertEqual(events, [([], ["02"]), (["03"], ["02"])])

    def test_three_conditions_matrix_and_block_rounding(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        # Missing cond 1 only: 4095 trailing zeros + next band has data -> good
        write_band(bundle, "10", zero_tail=4095, mtime=self.old_mtime)
        write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime)
        # Missing cond 2 only: 8 KiB zeros + next band has data -> natural
        write_band(bundle, "20", zero_tail=8192, mtime=self.old_mtime)
        write_band(bundle, "21", zero_tail=0, mtime=self.old_mtime)
        # Missing cond 3 only: 16 KiB zeros + next band first 4 KiB all zero -> natural
        write_band(bundle, "30", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "31", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        # All 3 met: 16 KiB zeros + next band has non-zero byte at offset 4095 -> bad
        write_band(bundle, "40", zero_tail=16384, mtime=self.old_mtime)
        p41 = write_band(bundle, "41", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        with p41.open("r+b") as handle:
            handle.seek(4095)
            handle.write(b"\x01")
        os.utime(p41, (self.old_mtime, self.old_mtime))
        # Whole 4 KiB block rounding: 16384 + 100 -> 4 whole blocks (16 KiB) -> bad
        write_band(bundle, "50", zero_tail=16384 + 100, mtime=self.old_mtime)
        write_band(bundle, "51", zero_tail=0, mtime=self.old_mtime)
        # Whole 4 KiB block rounding: 16384 - 1 -> 3 whole blocks (12 KiB) -> natural
        write_band(bundle, "60", zero_tail=16384 - 1, mtime=self.old_mtime)
        write_band(bundle, "61", zero_tail=0, mtime=self.old_mtime)

        res = bc.scan(str(bundle), seen=[], now=self.now)
        self.assertEqual(res["bad"], ["40", "50"])
        self.assertEqual(res["natural"], ["20", "30", "60"])
        self.assertEqual(res["good"], ["10", "11", "21", "31", "41", "51", "61"])
        self.assertEqual(res["unchecked"], [])

    def test_brief_table_samples(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        # 112 KiB tail + next band has data -> bad
        write_band(bundle, "10", zero_tail=112 * 1024, mtime=self.old_mtime)
        write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime)
        # 52 KiB tail + next band head is 0 -> natural (not bad)
        write_band(bundle, "20", zero_tail=52 * 1024, mtime=self.old_mtime)
        write_band(bundle, "21", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        # 8 KiB tail + next band has data -> natural (not bad)
        write_band(bundle, "30", zero_tail=8 * 1024, mtime=self.old_mtime)
        write_band(bundle, "31", zero_tail=0, mtime=self.old_mtime)
        # 256 KiB all 0 + next band has data -> bad
        write_band(bundle, "40", zero_tail=256 * 1024, mtime=self.old_mtime)
        write_band(bundle, "41", zero_tail=0, mtime=self.old_mtime)

        res = bc.scan(str(bundle), seen=[], now=self.now)
        self.assertEqual(res["bad"], ["10", "40"])
        self.assertEqual(res["natural"], ["20", "30"])
        self.assertEqual(res["good"], ["11", "21", "31", "41"])
        self.assertEqual(res["unchecked"], [])

    def test_next_band_edge_cases_and_cache_bypass(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        # Missing next band -> bad
        write_band(bundle, "10", zero_tail=16384, mtime=self.old_mtime)
        # Next band < 4 KiB (4095 bytes, all zero) -> bad
        write_band(bundle, "20", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "21", size=4095, zero_tail=4095, mtime=self.old_mtime, head_zero=True)
        # Next band exact 4096 bytes all zero -> natural
        write_band(bundle, "30", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "31", size=4096, zero_tail=4096, mtime=self.old_mtime, head_zero=True)

        # Next band unreadable (EACCES) -> bad
        write_band(bundle, "40", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "41", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        # Next band FIFO -> bad
        write_band(bundle, "50", zero_tail=16384, mtime=self.old_mtime)
        os.mkfifo(str(bundle / "bands" / "51"))
        # Next band cold() raises OSError -> bad
        write_band(bundle, "60", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "61", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        # Next band cold() returns resident > 0 -> bad
        write_band(bundle, "70", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "71", zero_tail=0, mtime=self.old_mtime, head_zero=True)

        orig_open = os.open
        orig_cold = bc.cold
        orig_pread = os.pread
        fd_to_name = {}
        events = []

        def spy_open(path, flags, *args, **kwargs):
            if path == "41":
                raise PermissionError(13, "denied")
            fd = orig_open(path, flags, *args, **kwargs)
            if isinstance(path, str):
                fd_to_name[fd] = path
            return fd

        def spy_cold(fd, size):
            name = fd_to_name.get(fd)
            events.append(("cold", name, size))
            if name == "61":
                raise OSError(5, "EIO")
            if name == "71":
                return 1
            return orig_cold(fd, size)

        def spy_pread(fd, length, offset):
            events.append(("pread", fd_to_name.get(fd), offset, length))
            return orig_pread(fd, length, offset)

        with mock.patch.object(os, "open", side_effect=spy_open), \
             mock.patch.object(bc, "cold", side_effect=spy_cold), \
             mock.patch.object(os, "pread", side_effect=spy_pread):
            res = bc.scan(str(bundle), seen=["41", "51", "61", "71"], now=self.now)

        self.assertEqual(res["bad"], ["10", "20", "40", "50", "60", "70"])
        self.assertEqual(res["natural"], ["30"])
        self.assertEqual(res["unchecked"], [])
        # Verify cold() was called for next band "31" BEFORE pread("31", 0, 4096)
        cold_31_idx = next(i for i, e in enumerate(events) if e[:2] == ("cold", "31"))
        pread_31_idx = next(i for i, e in enumerate(events) if e[:2] == ("pread", "31"))
        self.assertLess(cold_31_idx, pread_31_idx)

    def test_next_band_mid_read_write_marks_unchecked(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "10", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime, head_zero=True)

        orig_open = os.open
        orig_fstat = os.fstat
        target_fds = {}

        def track_open(path, flags, *args, **kwargs):
            fd = orig_open(path, flags, *args, **kwargs)
            if path == "11":
                target_fds[fd] = 0
            return fd

        def shifting_fstat(fd):
            st = orig_fstat(fd)
            if fd in target_fds:
                target_fds[fd] += 1
                if target_fds[fd] >= 2:
                    return os.stat_result((
                        st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid,
                        st.st_size, st.st_atime, st.st_mtime + 1, st.st_ctime,
                    ))
            return st

        with mock.patch.object(os, "open", side_effect=track_open), \
             mock.patch.object(os, "fstat", side_effect=shifting_fstat):
            res = bc.scan(str(bundle), seen=["11"], now=self.now)

        self.assertEqual(res["bad"], [])
        self.assertEqual(res["natural"], [])
        self.assertEqual(res["unchecked"], [{"band": "10", "reason": "掃描途中又被寫過"}])

    def test_hex_carry_without_zero_padding(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        # "9" -> "a" (head zero -> natural)
        write_band(bundle, "9", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "a", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        # "f" -> "10" (head zero -> natural)
        write_band(bundle, "f", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "10", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        # "ff" -> "100" (head zero -> natural)
        write_band(bundle, "ff", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "100", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        # Put a misleading zero-padded "00a" with data to ensure it's NOT used
        write_band(bundle, "00a", zero_tail=0, mtime=self.old_mtime)

        r_nat = bc.scan(str(bundle), seen=["a", "10", "100", "00a"], now=self.now)
        self.assertEqual(r_nat["bad"], [])
        self.assertEqual(r_nat["natural"], ["9", "f", "ff"])

        # Now flip "100" to have non-zero head -> "ff" MUST be bad
        write_band(bundle, "100", zero_tail=0, mtime=self.old_mtime, head_zero=False)
        r_bad = bc.scan(str(bundle), seen=["a", "10", "100", "00a"], now=self.now)
        self.assertEqual(r_bad["bad"], ["ff"])
        self.assertEqual(r_bad["natural"], ["9", "f"])

    def test_scan_recheck_lifecycle_and_natural_not_in_zero(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        checked_at = (self.now - timedelta(hours=4)).timestamp()
        unchanged_mtime = (self.now - timedelta(hours=5)).timestamp()
        modified_mtime = (self.now - timedelta(hours=2)).timestamp()

        write_band(bundle, "a0", zero_tail=0, mtime=unchanged_mtime)        # recheck, unchanged, good -> dropped
        write_band(bundle, "b0", zero_tail=8192, mtime=unchanged_mtime)     # recheck, unchanged, natural -> dropped, not counted as new natural
        write_band(bundle, "c0", zero_tail=16384, mtime=unchanged_mtime)    # recheck, unchanged, silently turned bad -> caught!
        write_band(bundle, "d0", zero_tail=0, mtime=modified_mtime)         # recheck + modified, good -> stays in recheck
        write_band(bundle, "e0", zero_tail=8192, mtime=modified_mtime)      # seen + modified, natural -> natural & recheck
        write_band(bundle, "f0", zero_tail=8192, mtime=unchanged_mtime)     # unseen, natural -> natural & recheck

        res = bc.scan(
            str(bundle),
            seen=["a0", "b0", "c0", "d0", "e0"],
            now=self.now,
            zero=[],
            checked_at=checked_at,
            recheck=["a0", "b0", "c0", "d0"],
        )
        self.assertEqual(res["bad"], ["c0"])
        self.assertEqual(res["good"], ["a0", "d0"])
        self.assertEqual(res["natural"], ["e0", "f0"])
        self.assertEqual(res["recheck"], ["d0", "e0", "f0"])
        self.assertEqual(res["unchecked"], [])

        # scan_baseline and scan_upgrade must NOT put natural holes in zero
        base = bc.scan_baseline(str(bundle), workers=2)
        self.assertIn("b0", base["full"])
        self.assertNotIn("b0", base["zero"])
        self.assertNotIn("e0", base["zero"])
        self.assertNotIn("f0", base["zero"])
        self.assertIn("c0", base["zero"])

        upg = bc.scan_upgrade(str(bundle), seen=["a0", "b0", "c0", "d0", "e0"], now=self.now, workers=2)
        self.assertEqual(upg["bad"], [])
        self.assertEqual(upg["natural"], ["f0"])
        self.assertEqual(upg["recheck"], ["f0"])
        self.assertNotIn("b0", upg["zero"])
        self.assertNotIn("e0", upg["zero"])
        self.assertIn("c0", upg["zero"])

    def test_cross_band_write_after_tail_read_marks_unchecked(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "10", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime, head_zero=True)

        # Case 1: scan() detects mtime/content write to both 10 and 11 after tail read
        orig_cold = bc._check_next_band_head_cold

        def rewrite_both_cold(bands_fd, bname):
            if bname == "10":
                write_band(bundle, "10", zero_tail=0, mtime=self.old_mtime + 10)
                write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime + 10, head_zero=False)
            return orig_cold(bands_fd, bname)

        with mock.patch.object(bc, "_check_next_band_head_cold", side_effect=rewrite_both_cold):
            r_write = bc.scan(str(bundle), seen=["11"], now=self.now)
        self.assertEqual(r_write["bad"], [])
        self.assertEqual(r_write["natural"], [])
        self.assertEqual(r_write["unchecked"], [{"band": "10", "reason": "掃描途中又被寫過"}])

        # Case 2: scan() detects file identity (inode) replacement even with identical size & mtime
        write_band(bundle, "10", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime, head_zero=True)

        def replace_inode_cold(bands_fd, bname):
            if bname == "10":
                tmp_path = bundle / "bands" / ".10.tmp"
                with tmp_path.open("wb") as handle:
                    handle.truncate(BAND_BYTES)
                    handle.seek(0)
                    handle.write(b"\x5a")
                    handle.seek(BAND_BYTES - 1)
                    handle.write(b"\x5a")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.utime(tmp_path, (self.old_mtime, self.old_mtime))
                os.replace(tmp_path, bundle / "bands" / "10")
                write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime, head_zero=False)
            return orig_cold(bands_fd, bname)

        with mock.patch.object(bc, "_check_next_band_head_cold", side_effect=replace_inode_cold):
            r_ino = bc.scan(str(bundle), seen=["11"], now=self.now)
        self.assertEqual(r_ino["bad"], [])
        self.assertEqual(r_ino["natural"], [])
        self.assertEqual(r_ino["unchecked"], [{"band": "10", "reason": "掃描途中又被寫過"}])

        # Case 3: scan_baseline() also catches cross-band write after tail read
        write_band(bundle, "10", zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime, head_zero=True)
        orig_nocache = bc._check_next_band_head_nocache

        def rewrite_both_nocache(bands_fd, bname):
            if bname == "10":
                write_band(bundle, "10", zero_tail=0, mtime=self.old_mtime + 10)
                write_band(bundle, "11", zero_tail=0, mtime=self.old_mtime + 10, head_zero=False)
            return orig_nocache(bands_fd, bname)

        with mock.patch.object(bc, "_check_next_band_head_nocache", side_effect=rewrite_both_nocache):
            r_base = bc.scan_baseline(str(bundle), workers=1, scan_start=self.now.timestamp())
        self.assertNotIn("10", r_base["zero"])
        self.assertEqual(r_base["unchecked"], [{"band": "10", "reason": "掃描途中又被寫過"}])

    def test_recheck_missing_or_skipped_stays_in_recheck(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        checked_at = (self.now - timedelta(hours=4)).timestamp()
        unchanged_mtime = (self.now - timedelta(hours=5)).timestamp()
        recent_mtime = (self.now - timedelta(minutes=10)).timestamp()

        # a0: in recheck, missing on disk -> keep in recheck
        # b0: in recheck, temporarily < BAND_BYTES -> keep in recheck
        write_band(bundle, "b0", size=BAND_BYTES - 4096, zero_tail=0, mtime=unchanged_mtime)
        # c0: in recheck, modified < 30m ago -> keep in recheck
        write_band(bundle, "c0", size=BAND_BYTES, zero_tail=0, mtime=recent_mtime)
        # d0: in recheck, actually checked clean -> drop from recheck
        write_band(bundle, "d0", size=BAND_BYTES, zero_tail=0, mtime=unchanged_mtime)

        res = bc.scan(
            str(bundle),
            seen=["a0", "b0", "c0", "d0"],
            now=self.now,
            zero=[],
            checked_at=checked_at,
            recheck=["a0", "b0", "c0", "d0"],
        )
        self.assertEqual(res["unchecked"], [])
        self.assertEqual(res["bad"], [])
        self.assertEqual(res["good"], ["d0"])
        self.assertEqual(res["recheck"], ["a0", "b0", "c0"])


class BandCheckReleaseTests(unittest.TestCase):
    def _make_fake_source(self, src_dir: Path, include_band_check: bool = True) -> None:
        pw_dir = src_dir / "macmini" / "prod-watch"
        pw_dir.mkdir(parents=True, exist_ok=True)
        names = ["prod_watch.py", "produce_check.py", "feed_offload.py", "release.py", "config.json"]
        if include_band_check:
            names.append("band_check.py")
        for name in names:
            shutil.copy2(HERE / name, pw_dir / name)

    def test_release_prepare_includes_band_check_py(self):
        with tempfile.TemporaryDirectory(prefix="jo65-rel-") as tmp:
            root = Path(tmp)
            src = root / "src"
            runtime_root = root / "runtime" / "prod-watch"
            runtime_root.mkdir(parents=True)
            (runtime_root / "config.json").write_text('{"schema": "jcv.prod-watch-config/v1"}\n', encoding="utf-8")
            self._make_fake_source(src, include_band_check=True)

            self.assertTrue(release.cmd_preflight(src, runtime_root)["ok"])
            sha = "e" * 40
            rel_dir = runtime_root / "releases" / sha
            prep = release.cmd_prepare(src, rel_dir, sha)
            self.assertIn("band_check.py", prep["files"])
            self.assertTrue((rel_dir / "band_check.py").is_file())
            ok, err, _ = release.verify_release_dir(rel_dir)
            self.assertTrue(ok, err)

    def test_release_refuses_when_band_check_py_missing_or_syntax_broken(self):
        with tempfile.TemporaryDirectory(prefix="jo65-rel-bad-") as tmp:
            root = Path(tmp)
            runtime_root = root / "runtime" / "prod-watch"
            runtime_root.mkdir(parents=True)
            (runtime_root / "config.json").write_text('{"schema": "jcv.prod-watch-config/v1"}\n', encoding="utf-8")

            missing_src = root / "missing"
            self._make_fake_source(missing_src, include_band_check=False)
            with self.assertRaises(release.ReleaseError):
                release.cmd_preflight(missing_src, runtime_root)
            with self.assertRaises(release.ReleaseError):
                release.cmd_prepare(missing_src, runtime_root / "releases" / ("1" * 40), "1" * 40)

            broken_src = root / "broken"
            self._make_fake_source(broken_src, include_band_check=True)
            (broken_src / "macmini" / "prod-watch" / "band_check.py").write_text("def broken(:\n", encoding="utf-8")
            with self.assertRaises(release.ReleaseError):
                release.cmd_preflight(broken_src, runtime_root)
            with self.assertRaises(release.ReleaseError):
                release.cmd_prepare(broken_src, runtime_root / "releases" / ("2" * 40), "2" * 40)

    def test_healthcheck_verifies_band_check_py(self):
        with tempfile.TemporaryDirectory(prefix="jo65-health-") as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(
                '{"schema": "jcv.prod-watch-config/v1", "state_dir": "' + str(root / "state") + '"}\n',
                encoding="utf-8",
            )
            pw = load_prod_watch(HERE / "prod_watch.py")
            ok_res = pw.check_health(cfg_path)
            self.assertTrue(ok_res["ok"], ok_res)
            self.assertIn("band_check", ok_res["skipped"])

            rel_copy = root / "rel"
            rel_copy.mkdir()
            shutil.copy2(HERE / "prod_watch.py", rel_copy / "prod_watch.py")
            with mock.patch.object(pw, "WORKER_SCRIPT", str(rel_copy / "prod_watch.py")):
                bad_res = pw.check_health(cfg_path)
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["error"], "band_check_unavailable")

    def test_real_subprocess_scan_creates_no_pyc_in_release_dir(self):
        with tempfile.TemporaryDirectory(prefix="jo65-subproc-") as tmp:
            root = Path(tmp)
            src = root / "src"
            runtime_root = root / "runtime" / "prod-watch"
            runtime_root.mkdir(parents=True)
            (runtime_root / "config.json").write_text('{"schema": "jcv.prod-watch-config/v1"}\n', encoding="utf-8")
            self._make_fake_source(src, include_band_check=True)
            sha = "f" * 40
            rel_dir = runtime_root / "releases" / sha
            release.cmd_prepare(src, rel_dir, sha)

            bundle = root / "JCV-Projects.sparsebundle"
            now = datetime(2026, 12, 27, 7, 5, tzinfo=TAIPEI_TZ)
            old_mtime = (now - timedelta(hours=2)).timestamp()
            write_band(bundle, "a0", size=BAND_BYTES, zero_tail=0, mtime=old_mtime)
            write_band(bundle, "b1", size=BAND_BYTES, zero_tail=16384, mtime=old_mtime)

            pw = load_prod_watch(rel_dir / "prod_watch.py")
            with mock.patch.dict(os.environ):
                os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
                result = pw._run_scan(pw._band_scan, pw.BAND_SCAN_SECONDS, bundle=str(bundle), seen=[], now=now)

            self.assertEqual(result["good"], ["a0"])
            self.assertEqual(result["bad"], ["b1"])
            self.assertEqual(result["unchecked"], [])
            self.assertEqual(list(rel_dir.rglob("*.pyc")) + list(rel_dir.rglob("__pycache__")), [])
            ok, err, _ = release.verify_release_dir(rel_dir)
            self.assertTrue(ok, err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
