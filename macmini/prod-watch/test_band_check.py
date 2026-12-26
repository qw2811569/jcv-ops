#!/usr/bin/env python3
"""Isolated unit and release tests for macmini/prod-watch/band_check.py."""
from __future__ import annotations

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
    spec = importlib.util.spec_from_file_location("prod_watch_band_rel_test", str(script_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_band(
    bundle_dir: Path,
    name: str,
    size: int = BAND_BYTES,
    zero_tail: int = 0,
    mtime: float | None = None,
) -> Path:
    bands_dir = bundle_dir / "bands"
    bands_dir.mkdir(parents=True, exist_ok=True)
    path = bands_dir / name
    with path.open("wb") as handle:
        handle.truncate(size)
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

    def test_baseline_records_full_bands_and_ignores_dotfiles_and_short_bands(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "1a", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "1b", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "1c", size=BAND_BYTES - 1, zero_tail=0, mtime=self.old_mtime)
        (bundle / "bands" / ".DS_Store").write_bytes(b"ignore")

        with mock.patch.object(bc, "cold") as cold_mock:
            report = bc.scan([str(bundle)], {}, {}, now=self.now, baseline=True)

        cold_mock.assert_not_called()
        self.assertEqual(report["errors"], [])
        entry = report["bundles"][str(bundle)]
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["known"], ["1a", "1b"])
        self.assertEqual(entry["bad"], [])
        self.assertEqual(entry["new_bad"], [])
        self.assertEqual(entry["recovered"], [])
        self.assertEqual(entry["unchecked"], [])
        self.assertEqual(entry["skipped_immature"], 1)
        self.assertEqual(entry["checked"], 0)

    def test_tail_threshold_boundaries(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "b_ok", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "b_4095", size=BAND_BYTES, zero_tail=4095, mtime=self.old_mtime)
        write_band(bundle, "b_4096", size=BAND_BYTES, zero_tail=4096, mtime=self.old_mtime)
        write_band(bundle, "b_16k", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle, "b_allzero", size=BAND_BYTES, zero_tail=BAND_BYTES, mtime=self.old_mtime)

        report = bc.scan([str(bundle)], {}, {}, now=self.now, baseline=False)
        self.assertEqual(report["errors"], [])
        entry = report["bundles"][str(bundle)]
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["known"], ["b_4095", "b_ok"])
        self.assertEqual(entry["bad"], ["b_16k", "b_4096", "b_allzero"])
        self.assertEqual(entry["new_bad"], ["b_16k", "b_4096", "b_allzero"])
        self.assertEqual(entry["checked"], 5)

    def test_immature_bands_skipped_until_full_and_aged(self):
        bundle = self.root / "JCV-Archive.sparsebundle"
        short_band = write_band(bundle, "s1", size=BAND_BYTES - 4096, zero_tail=16384, mtime=self.old_mtime)
        recent_mtime = (self.now - timedelta(minutes=10)).timestamp()
        recent_band = write_band(bundle, "r1", size=BAND_BYTES, zero_tail=16384, mtime=recent_mtime)

        report1 = bc.scan([str(bundle)], {}, {}, now=self.now, baseline=False)
        entry1 = report1["bundles"][str(bundle)]
        self.assertTrue(entry1["ok"])
        self.assertEqual(entry1["known"], [])
        self.assertEqual(entry1["bad"], [])
        self.assertEqual(entry1["skipped_immature"], 2)

        next_day = self.now + timedelta(days=1)
        write_band(bundle, "s1", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        os.utime(recent_band, (self.old_mtime, self.old_mtime))
        self.assertTrue(short_band.exists())

        report2 = bc.scan([str(bundle)], {}, {}, now=next_day, baseline=False)
        entry2 = report2["bundles"][str(bundle)]
        self.assertTrue(entry2["ok"])
        self.assertEqual(entry2["known"], [])
        self.assertEqual(entry2["bad"], ["r1", "s1"])
        self.assertEqual(entry2["skipped_immature"], 0)

    def test_recheck_bad_band_stays_bad_then_recovers_when_fixed(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "good", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "bad1", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)

        r1 = bc.scan([str(bundle)], {str(bundle): ["good"]}, {str(bundle): ["bad1"]}, now=self.now)
        e1 = r1["bundles"][str(bundle)]
        self.assertEqual(e1["bad"], ["bad1"])
        self.assertEqual(e1["new_bad"], [])
        self.assertEqual(e1["recovered"], [])
        self.assertEqual(e1["checked"], 1)

        write_band(bundle, "bad1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        r2 = bc.scan([str(bundle)], {str(bundle): ["good"]}, {str(bundle): ["bad1"]}, now=self.now)
        e2 = r2["bundles"][str(bundle)]
        self.assertEqual(e2["bad"], [])
        self.assertEqual(e2["known"], ["bad1", "good"])
        self.assertEqual(e2["recovered"], ["bad1"])

    def test_cold_called_before_read_and_cache_drop_failure_marks_unchecked(self):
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
            report_ok = bc.scan([str(bundle)], {}, {}, now=self.now)

        self.assertTrue(report_ok["bundles"][str(bundle)]["ok"])
        self.assertGreaterEqual(len(order), 2)
        self.assertEqual(order[0], "cold")
        self.assertEqual(order[1], "pread")

        # Resident pages > 0 -> unchecked, NOT added to known, error reported.
        with mock.patch.object(bc, "cold", return_value=1):
            report_res = bc.scan([str(bundle)], {}, {}, now=self.now)
        entry_res = report_res["bundles"][str(bundle)]
        self.assertFalse(entry_res["ok"])
        self.assertEqual(entry_res["known"], [])
        self.assertEqual(len(entry_res["unchecked"]), 1)
        self.assertEqual(entry_res["unchecked"][0]["band"], "a1")
        self.assertTrue(report_res["errors"])

        # OSError in cold() -> unchecked, NOT added to known, error reported.
        with mock.patch.object(bc, "cold", side_effect=OSError(5, "EIO")):
            report_err = bc.scan([str(bundle)], {}, {}, now=self.now)
        entry_err = report_err["bundles"][str(bundle)]
        self.assertFalse(entry_err["ok"])
        self.assertEqual(entry_err["known"], [])
        self.assertEqual(len(entry_err["unchecked"]), 1)
        self.assertTrue(report_err["errors"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_real_cold_drops_cache_on_macos(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        band = write_band(bundle, "real1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        # Warm the page cache by reading the band once.
        with band.open("rb") as handle:
            _ = handle.read()

        fcntl_cmds = []
        orig_fcntl = fcntl.fcntl

        def spy_fcntl(fd, cmd, *args):
            fcntl_cmds.append(cmd)
            return orig_fcntl(fd, cmd, *args)

        with mock.patch.object(fcntl, "fcntl", side_effect=spy_fcntl):
            report = bc.scan([str(bundle)], {}, {}, now=self.now)

        self.assertIn(bc.F_NOCACHE, fcntl_cmds)
        entry = report["bundles"][str(bundle)]
        self.assertTrue(entry["ok"], entry)
        self.assertEqual(entry["unchecked"], [])
        self.assertEqual(entry["known"], ["real1"])
        self.assertEqual(report["errors"], [])

    def test_missing_bundle_reports_error_while_healthy_bundle_scans(self):
        healthy = self.root / "JCV-Projects.sparsebundle"
        missing = self.root / "JCV-Archive.sparsebundle"
        write_band(healthy, "ok1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(healthy, "bad1", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)

        report = bc.scan([str(healthy), str(missing)], {}, {}, now=self.now)
        e_ok = report["bundles"][str(healthy)]
        e_miss = report["bundles"][str(missing)]

        self.assertTrue(e_ok["ok"])
        self.assertEqual(e_ok["known"], ["ok1"])
        self.assertEqual(e_ok["bad"], ["bad1"])

        self.assertFalse(e_miss["ok"])
        self.assertIsNone(e_miss["total"])
        self.assertIn("JCV-Archive", e_miss["error"])
        self.assertTrue(report["errors"])
        self.assertTrue(any("JCV-Archive" in err for err in report["errors"]))

    def test_b2_vanished_bad_band_stays_bad_and_errors(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "a0", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle, "beef", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)

        # Case 1: "dead" was in prev_bad and is gone before listdir ("beef" on disk is also bad).
        r1 = bc.scan([str(bundle)], {str(bundle): ["a0"]}, {str(bundle): ["dead"]}, now=self.now)
        e1 = r1["bundles"][str(bundle)]
        self.assertFalse(e1["ok"])
        self.assertEqual(e1["bad"], ["beef", "dead"])
        self.assertTrue(any(item["band"] == "dead" for item in e1["unchecked"]))
        self.assertTrue(r1["errors"])

        # Case 2: "beef" is listed, then vanishes right before os.open.
        orig_open = os.open

        def vanish_open(path, flags, *args, **kwargs):
            if path == "beef":
                raise FileNotFoundError(2, "No such file or directory")
            return orig_open(path, flags, *args, **kwargs)

        with mock.patch.object(os, "open", side_effect=vanish_open):
            r2 = bc.scan([str(bundle)], {str(bundle): ["a0"]}, {str(bundle): ["beef"]}, now=self.now)
        e2 = r2["bundles"][str(bundle)]
        self.assertFalse(e2["ok"])
        self.assertEqual(e2["bad"], ["beef"])
        self.assertTrue(any(item["band"] == "beef" for item in e2["unchecked"]))
        self.assertTrue(r2["errors"])

    def test_m4_fstat_oserror_marks_only_that_band_unchecked(self):
        bundle_a = self.root / "JCV-Projects.sparsebundle"
        bundle_b = self.root / "JCV-Archive.sparsebundle"
        write_band(bundle_a, "a1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)
        write_band(bundle_a, "bad1", size=BAND_BYTES, zero_tail=16384, mtime=self.old_mtime)
        write_band(bundle_b, "b1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)

        orig_open = os.open
        orig_fstat = os.fstat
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
            report = bc.scan([str(bundle_a), str(bundle_b)], {}, {}, now=self.now)

        ea = report["bundles"][str(bundle_a)]
        eb = report["bundles"][str(bundle_b)]
        self.assertFalse(ea["ok"])
        self.assertEqual(ea["bad"], ["bad1"])
        self.assertEqual(ea["known"], [])
        self.assertTrue(any(item["band"] == "a1" for item in ea["unchecked"]))
        self.assertTrue(eb["ok"])
        self.assertEqual(eb["known"], ["b1"])
        self.assertTrue(report["errors"])

    def test_m1_linux_posix_fadvise_error_marks_unchecked(self):
        bundle = self.root / "JCV-Projects.sparsebundle"
        write_band(bundle, "a1", size=BAND_BYTES, zero_tail=0, mtime=self.old_mtime)

        with mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(os, "POSIX_FADV_DONTNEED", 4, create=True), \
             mock.patch.object(os, "posix_fadvise", side_effect=OSError(5, "EIO"), create=True):
            report = bc.scan([str(bundle)], {}, {}, now=self.now)

        entry = report["bundles"][str(bundle)]
        self.assertFalse(entry["ok"])
        self.assertEqual(entry["known"], [])
        self.assertTrue(any(item["band"] == "a1" for item in entry["unchecked"]))
        self.assertTrue(report["errors"])


class BandCheckReleaseTests(unittest.TestCase):
    def _make_fake_source(self, src_dir: Path, include_band_check: bool = True) -> None:
        pw_dir = src_dir / "macmini" / "prod-watch"
        pw_dir.mkdir(parents=True, exist_ok=True)
        names = ["prod_watch.py", "produce_check.py", "release.py", "config.json"]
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
            (runtime_root / "config.json").write_text(
                '{"schema": "jcv.prod-watch-config/v1"}\n',
                encoding="utf-8",
            )
            self._make_fake_source(src, include_band_check=True)

            pre = release.cmd_preflight(src, runtime_root)
            self.assertTrue(pre["ok"])

            sha = "e" * 40
            rel_dir = runtime_root / "releases" / sha
            prep = release.cmd_prepare(src, rel_dir, sha)
            self.assertTrue(prep["ok"])
            self.assertIn("band_check.py", prep["files"])
            self.assertTrue((rel_dir / "band_check.py").is_file())
            sums = (rel_dir / "SHA256SUMS").read_text(encoding="utf-8")
            self.assertIn("  band_check.py", sums)
            ok, err, _ = release.verify_release_dir(rel_dir)
            self.assertTrue(ok, err)

    def test_release_refuses_when_band_check_py_missing_or_syntax_broken(self):
        with tempfile.TemporaryDirectory(prefix="jo65-rel-bad-") as tmp:
            root = Path(tmp)
            runtime_root = root / "runtime" / "prod-watch"
            runtime_root.mkdir(parents=True)
            (runtime_root / "config.json").write_text(
                '{"schema": "jcv.prod-watch-config/v1"}\n',
                encoding="utf-8",
            )

            missing_src = root / "missing"
            self._make_fake_source(missing_src, include_band_check=False)
            with self.assertRaises(release.ReleaseError):
                release.cmd_preflight(missing_src, runtime_root)
            with self.assertRaises(release.ReleaseError):
                release.cmd_prepare(missing_src, runtime_root / "releases" / ("1" * 40), "1" * 40)

            broken_src = root / "broken"
            self._make_fake_source(broken_src, include_band_check=True)
            (broken_src / "macmini" / "prod-watch" / "band_check.py").write_text(
                "def broken(:\n",
                encoding="utf-8",
            )
            with self.assertRaises(release.ReleaseError):
                release.cmd_preflight(broken_src, runtime_root)
            with self.assertRaises(release.ReleaseError):
                release.cmd_prepare(broken_src, runtime_root / "releases" / ("2" * 40), "2" * 40)

    def test_healthcheck_verifies_band_check_py(self):
        with tempfile.TemporaryDirectory(prefix="jo65-health-") as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            state_dir = root / "state"
            cfg_path.write_text(
                '{"schema": "jcv.prod-watch-config/v1", "state_dir": "' + str(state_dir) + '"}\n',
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

    def test_m1_real_subprocess_scan_creates_no_pyc_in_release_dir(self):
        with tempfile.TemporaryDirectory(prefix="jo65-subproc-") as tmp:
            root = Path(tmp)
            src = root / "src"
            runtime_root = root / "runtime" / "prod-watch"
            runtime_root.mkdir(parents=True)
            (runtime_root / "config.json").write_text(
                '{"schema": "jcv.prod-watch-config/v1"}\n',
                encoding="utf-8",
            )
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
                result = pw._run_scan(
                    pw._band_scan,
                    pw.BAND_CHECK_SCAN_SECONDS,
                    bundles=[str(bundle)],
                    known={},
                    bad={},
                    now=now,
                    baseline=False,
                )

            entry = result["bundles"][str(bundle)]
            self.assertTrue(entry["ok"], entry)
            self.assertEqual(entry["known"], ["a0"])
            self.assertEqual(entry["bad"], ["b1"])
            self.assertEqual(result["errors"], [])

            pyc_files = list(rel_dir.rglob("*.pyc")) + list(rel_dir.rglob("__pycache__"))
            self.assertEqual(pyc_files, [])
            ok, err, _ = release.verify_release_dir(rel_dir)
            self.assertTrue(ok, err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
