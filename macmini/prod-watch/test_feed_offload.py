#!/usr/bin/env python3
"""Isolated unit, subprocess-kill, CLI, and integration tests for JO-64 feed_offload.py."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import release  # noqa: E402

TAIPEI_TZ = timezone(timedelta(hours=8))
GIB = 1024 ** 3


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tw(year: int, month: int, day: int, hour: int = 4, minute: int = 30) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=TAIPEI_TZ)


def _statvfs(free_gib: float = 100.0):
    frsize = 4096
    free_blocks = int(free_gib * GIB // frsize)
    return types.SimpleNamespace(
        f_frsize=frsize,
        f_bsize=frsize,
        f_blocks=free_blocks * 2,
        f_bfree=free_blocks,
        f_bavail=free_blocks,
    )


def _write_file(path: Path, data: bytes, mode: int = 0o644, mtime_ns: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, mode)
    if mtime_ns is not None:
        os.utime(path, ns=(mtime_ns, mtime_ns))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_run(runs: Path, run_name: str, stamp: str = "080000Z", files=None, extras=True) -> dict[str, tuple[bytes, int, int]]:
    """Create a synthetic run directory and return {rel: (content, mode, mtime_ns)} for offloadable files."""
    if files is None:
        files = {
            f"{stamp}/01-snapshot.json": (b'{"snap":1}' * 600, 0o640, 1735000001_123456000),
            f"{stamp}/02-packet/a.json": (b'{"pkt":"a"}' * 500, 0o600, 1735000002_234567000),
            f"{stamp}/02-packet/sub/b.bin": (os.urandom(8192) if False else (bytes(range(256)) * 32), 0o644, 1735000003_345678000),
        }
    run_dir = runs / run_name
    for rel, (data, mode, mtime_ns) in files.items():
        _write_file(run_dir / rel, data, mode=mode, mtime_ns=mtime_ns)
    if extras:
        _write_file(run_dir / stamp / "readback.json", b'{"checked_at":"2026-12-10T08:00:00Z"}\n')
        _write_file(run_dir / stamp / "02-other.json", b'{"small":true}\n')
        _write_file(run_dir / "meta.json", b'{"keep":true}\n')
        _write_file(run_dir / "ambush-cache" / "03-snapshot.json", b'{"never":true}\n')
        _write_file(run_dir / stamp / "ambush-cache" / "04-snapshot.json", b'{"never2":true}\n')
    return files


class FeedOffloadCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jo64-")
        self.root = Path(self.tmp.name)
        self.runs = self.root / "runs"
        self.dest = self.root / "dest"
        self.runs.mkdir()
        self.dest.mkdir()
        self.fo = _load_module("feed_offload", HERE / "feed_offload.py")
        self.cold_calls: list[tuple[int, int]] = []

    def tearDown(self):
        self.tmp.cleanup()

    def _spy_cold(self, fd: int, size: int) -> int:
        self.cold_calls.append((fd, size))
        return 0

    def _step(self, now, **kw):
        kw.setdefault("mount", str(self.root))
        kw.setdefault("ismount", lambda p: True)
        kw.setdefault("statvfs", lambda p: _statvfs(100.0))
        kw.setdefault("feed_state", "idle")
        kw.setdefault("cold_fn", self._spy_cold)
        return self.fo.step(self.runs, self.dest, now, **kw)

    def test_no_path_never_touches_real_home(self):
        with mock.patch.object(Path, "home", side_effect=AssertionError("Path.home touched")), \
             mock.patch("os.path.expanduser", side_effect=AssertionError("expanduser touched")):
            with self.assertRaises(TypeError):
                self.fo.step()
            with self.assertRaises(TypeError):
                self.fo.plan()
            with self.assertRaises(TypeError):
                self.fo.restore()
            for bad in (None, ""):
                with self.assertRaises(ValueError):
                    self.fo.step(bad, self.dest, _tw(2027, 1, 8))
                with self.assertRaises(ValueError):
                    self.fo.step(self.runs, bad, _tw(2027, 1, 8))
                with self.assertRaises(ValueError):
                    self.fo.plan(bad, self.dest, _tw(2027, 1, 8))
                with self.assertRaises(ValueError):
                    self.fo.restore(bad, self.dest, "2026-12-25-fri-1")
            with mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    self.fo.main([])
                self.assertNotEqual(cm.exception.code, 0)

    def test_default_cold_comes_from_band_check(self):
        cold = self.fo._get_cold()
        self.assertTrue(callable(cold))
        self.assertTrue(str(cold.__code__.co_filename).endswith("band_check.py"))

    def test_age_cutoff_cross_year_and_ignore_non_date_dirs(self):
        _make_run(self.runs, "2026-12-25-fri-1")
        _make_run(self.runs, "ambush-cache")
        _make_run(self.runs, "latest")
        _make_run(self.runs, "2026-99-99-bad")

        # 13 days: 2026-12-25 -> 2027-01-07
        r13 = self._step(_tw(2027, 1, 7))
        self.assertEqual(r13["action"], "idle")
        self.assertEqual(list(self.dest.iterdir()), [])

        # 14 days cross-year: 2026-12-25 -> 2027-01-08
        r14 = self._step(_tw(2027, 1, 8))
        self.assertEqual(r14["action"], "copy")
        self.assertEqual(r14["run"], "2026-12-25-fri-1")
        self.assertFalse((self.dest / "ambush-cache").exists())
        self.assertFalse((self.dest / "latest").exists())
        self.assertFalse((self.dest / "2026-99-99-bad").exists())

    def test_three_mature_runs_one_per_day_oldest_first(self):
        _make_run(self.runs, "2026-12-12-c")
        _make_run(self.runs, "2026-12-10-a")
        _make_run(self.runs, "2026-12-11-b")

        r1 = self._step(_tw(2026, 12, 28, 4, 15))
        self.assertEqual((r1["action"], r1["run"]), ("copy", "2026-12-10-a"))
        self.assertFalse((self.dest / "2026-12-11-b").exists())

        # Same day second call: wait_next_day, do NOT delete today's copy or copy a 2nd run
        r1b = self._step(_tw(2026, 12, 28, 4, 45), copied_today=True)
        self.assertEqual((r1b["action"], r1b["run"]), ("wait_next_day", "2026-12-10-a"))
        self.assertTrue((self.runs / "2026-12-10-a" / "080000Z" / "01-snapshot.json").exists())
        self.assertFalse((self.dest / "2026-12-11-b").exists())

        # Day 2 call 1: delete oldest only (one step at a time)
        r2 = self._step(_tw(2026, 12, 29, 4, 15))
        self.assertEqual((r2["action"], r2["run"]), ("delete", "2026-12-10-a"))
        self.assertFalse((self.runs / "2026-12-10-a" / "080000Z" / "01-snapshot.json").exists())
        self.assertFalse((self.dest / "2026-12-11-b").exists())

        # Day 2 call 2: copy second oldest (1 delete + 1 copy allowed per day)
        r2b = self._step(_tw(2026, 12, 29, 4, 30), deleted_today=True)
        self.assertEqual((r2b["action"], r2b["run"]), ("copy", "2026-12-11-b"))
        self.assertFalse((self.dest / "2026-12-12-c").exists())

        # Day 2 call 3: already copied and deleted today -> wait_next_day
        r2c = self._step(_tw(2026, 12, 29, 4, 45), copied_today=True, deleted_today=True)
        self.assertEqual((r2c["action"], r2c["run"]), ("wait_next_day", "2026-12-11-b"))
        self.assertTrue((self.runs / "2026-12-11-b" / "080000Z" / "01-snapshot.json").exists())

        # Day 3 call 1: delete second oldest
        r3 = self._step(_tw(2026, 12, 30, 4, 15))
        self.assertEqual((r3["action"], r3["run"]), ("delete", "2026-12-11-b"))

    def test_day1_copy_keeps_all_day2_cold_verifies_both_sides_then_deletes_only_targets(self):
        files = _make_run(self.runs, "2026-12-10-wed")
        total_bytes = sum(len(d) for d, _, _ in files.values())

        r1 = self._step(_tw(2026, 12, 28, 4, 20))
        self.assertEqual(r1["action"], "copy")
        self.assertEqual(r1["files"], len(files))
        self.assertEqual(r1["bytes"], total_bytes)
        self.assertIn("seconds", r1)

        # Manifest exists, no .partial left, internal intact, small files NOT copied
        manifest_path = self.dest / "2026-12-10-wed" / "manifest.json"
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["copied_day"], "2026-12-28")
        self.assertEqual(list(self.dest.rglob("*.partial")), [])
        for rel, (data, _, _) in files.items():
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())
            self.assertEqual((self.dest / "2026-12-10-wed" / rel).read_bytes(), data)
            self.assertEqual(manifest["files"][rel]["sha256"], _sha(data))
        self.assertFalse((self.dest / "2026-12-10-wed" / "080000Z" / "readback.json").exists())
        self.assertFalse((self.dest / "2026-12-10-wed" / "ambush-cache").exists())

        # Same day again -> no delete
        self.assertEqual(self._step(_tw(2026, 12, 28, 5, 10))["action"], "wait_next_day")
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())

        # Day 2 -> cold() called on BOTH dest and runs files before deletion
        self.cold_calls.clear()
        r2 = self._step(_tw(2026, 12, 29, 4, 20))
        self.assertEqual(r2["action"], "delete")
        self.assertEqual(r2["files"], len(files))
        self.assertEqual(r2["bytes"], total_bytes)
        self.assertEqual(len(self.cold_calls), len(files) * 2)

        for rel in files:
            self.assertFalse((self.runs / "2026-12-10-wed" / rel).exists())
        # Small files & ambush-cache untouched
        for keep in (
            "080000Z/readback.json",
            "080000Z/02-other.json",
            "meta.json",
            "ambush-cache/03-snapshot.json",
            "080000Z/ambush-cache/04-snapshot.json",
        ):
            self.assertTrue((self.runs / "2026-12-10-wed" / keep).is_file(), keep)

    def test_day2_cold_failure_or_resident_pages_aborts_delete(self):
        files = _make_run(self.runs, "2026-12-10-wed")
        self._step(_tw(2026, 12, 28))

        r_res = self._step(_tw(2026, 12, 29), cold_fn=lambda fd, sz: 1)
        self.assertEqual(r_res["action"], "mismatch")
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())

        def boom_cold(fd, sz):
            raise OSError("msync failed")

        r_err = self._step(_tw(2026, 12, 29), cold_fn=boom_cold)
        self.assertEqual(r_err["action"], "mismatch")
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())

    def test_day2_zero_tail_corruption_and_source_modification_abort_all_deletes(self):
        files = _make_run(self.runs, "2026-12-10-wed")
        self._step(_tw(2026, 12, 28))

        target_rel = "080000Z/02-packet/sub/b.bin"
        dst_file = self.dest / "2026-12-10-wed" / target_rel
        orig = dst_file.read_bytes()
        dst_file.write_bytes(orig[:-4096] + b"\x00" * 4096)

        r2 = self._step(_tw(2026, 12, 29))
        self.assertEqual(r2["action"], "mismatch")
        self.assertEqual(r2["run"], "2026-12-10-wed")
        self.assertEqual(r2["file"], target_rel)
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())

        # Restore dest, corrupt source -> still aborts all deletes
        dst_file.write_bytes(orig)
        src_file = self.runs / "2026-12-10-wed" / target_rel
        src_file.write_bytes(orig[:-1] + b"X")
        r3 = self._step(_tw(2026, 12, 30))
        self.assertEqual(r3["action"], "mismatch")
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())

    def test_dest_existing_conflicting_file_not_overwritten_or_deleted(self):
        files = _make_run(self.runs, "2026-12-10-wed")
        conflict_rel = "080000Z/01-snapshot.json"
        conflict_dst = self.dest / "2026-12-10-wed" / conflict_rel
        _write_file(conflict_dst, b"OTHER-CONTENT-DO-NOT-OVERWRITE")

        r = self._step(_tw(2026, 12, 28))
        self.assertEqual(r["action"], "conflict")
        self.assertEqual(r["run"], "2026-12-10-wed")
        self.assertEqual(r["file"], conflict_rel)
        self.assertEqual(conflict_dst.read_bytes(), b"OTHER-CONTENT-DO-NOT-OVERWRITE")
        self.assertFalse((self.dest / "2026-12-10-wed" / "manifest.json").exists())
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())

    def test_symlink_hardlink_and_fifo_block_entire_run_without_hanging(self):
        # 1. Symlink inside packet
        _make_run(self.runs, "2026-12-10-sym")
        target = self.root / "outside.txt"
        target.write_bytes(b"secret")
        os.symlink(target, self.runs / "2026-12-10-sym" / "080000Z" / "02-packet" / "link.json")
        r_sym = self._step(_tw(2026, 12, 28))
        self.assertEqual(r_sym["action"], "blocked")
        self.assertEqual(r_sym["run"], "2026-12-10-sym")
        self.assertFalse((self.dest / "2026-12-10-sym").exists())

        # 2. Hardlink
        shutil.rmtree(self.runs / "2026-12-10-sym")
        _make_run(self.runs, "2026-12-10-hl")
        hl_src = self.runs / "2026-12-10-hl" / "080000Z" / "01-snapshot.json"
        os.link(hl_src, self.root / "hardlink-copy.json")
        r_hl = self._step(_tw(2026, 12, 28))
        self.assertEqual(r_hl["action"], "blocked")
        self.assertEqual(r_hl["run"], "2026-12-10-hl")
        self.assertFalse((self.dest / "2026-12-10-hl").exists())

        # 3. FIFO
        shutil.rmtree(self.runs / "2026-12-10-hl")
        _make_run(self.runs, "2026-12-10-fifo")
        os.mkfifo(self.runs / "2026-12-10-fifo" / "080000Z" / "02-packet" / "pipe")
        r_fifo = self._step(_tw(2026, 12, 28))
        self.assertEqual(r_fifo["action"], "blocked")
        self.assertEqual(r_fifo["run"], "2026-12-10-fifo")
        self.assertFalse((self.dest / "2026-12-10-fifo").exists())

    def test_preconditions_skip_and_launchd_state_parser(self):
        _make_run(self.runs, "2026-12-10-wed")
        self.assertEqual(self._step(_tw(2026, 12, 28), feed_state="running")["action"], "skip")
        self.assertEqual(self._step(_tw(2026, 12, 28), feed_state="unknown")["action"], "skip")
        self.assertEqual(self._step(_tw(2026, 12, 28), ismount=lambda p: False)["action"], "skip")
        self.assertEqual(self._step(_tw(2026, 12, 28), statvfs=lambda p: _statvfs(39.9))["action"], "skip")
        self.assertEqual(list(self.dest.iterdir()), [])

        def mk_cmd(rc: int, stdout: str):
            return lambda argv, **kw: types.SimpleNamespace(returncode=rc, stdout=stdout)

        self.assertEqual(self.fo._feed_launchd_state(mk_cmd(0, "\tstate = not running\n\truns = 5\n")), "idle")
        self.assertEqual(self.fo._feed_launchd_state(mk_cmd(0, "\tstate = waiting\n")), "idle")
        self.assertEqual(self.fo._feed_launchd_state(mk_cmd(0, "\tstate = running\n\tpid = 42\n")), "running")
        self.assertEqual(self.fo._feed_launchd_state(mk_cmd(0, "\tstate = waiting\n\tpid = 42\n")), "running")
        self.assertEqual(self.fo._feed_launchd_state(mk_cmd(113, "")), "unknown")

        # M2: nested "\t\tstate = active" from existing make_fake_launchctl must not shadow top-level state
        tpw = _load_module("tpw_fake_launchctl", HERE / "test_prod_watch.py")
        for cfg_entry, expected in (
            ({"pid": None, "list_status": 0, "state": "not running", "runs": 5}, "idle"),
            ({"pid": None, "list_status": 0, "state": "waiting", "runs": 5}, "idle"),
            ({"pid": 42, "list_status": None, "state": "running", "print_pid": 42}, "running"),
            ({"pid": None, "list_status": 0, "state": "waiting", "print_pid": 42}, "running"),
            ({"print_rc": 113}, "unknown"),
        ):
            runner = tpw.make_fake_launchctl({self.fo.FEED_LABEL: cfg_entry})
            self.assertEqual(self.fo._feed_launchd_state(lambda argv, **kw: runner(argv, kw.get("timeout", 5))), expected, cfg_entry)

    def test_real_sigkill_mid_copy_and_mid_delete_resume_exact(self):
        files = _make_run(
            self.runs,
            "2026-12-10-kill",
            files={
                "080000Z/01-snapshot.json": (b"A" * 16384, 0o640, 1735000010_111111000),
                "080000Z/02-packet/p1.bin": (b"B" * 16384, 0o600, 1735000011_222222000),
                "080000Z/02-packet/p2.bin": (b"C" * 16384, 0o644, 1735000012_333333000),
                "080000Z/02-packet/p3.bin": (b"D" * 16384, 0o644, 1735000013_444444000),
            },
        )
        # --- Mid-copy SIGKILL after first file copied ---
        copy_marker = self.root / "copy-ready"
        copy_script = f"""
import os, sys, time
from pathlib import Path
from datetime import datetime, timedelta, timezone
sys.path.insert(0, {str(HERE)!r})
import feed_offload as fo
orig_rename = os.rename
count = 0
def hook_rename(src, dst, *a, **kw):
    global count
    orig_rename(src, dst, *a, **kw)
    count += 1
    if count == 1:
        Path({str(copy_marker)!r}).write_text("1")
        time.sleep(30)
os.rename = hook_rename
fo.step({str(self.runs)!r}, {str(self.dest)!r}, datetime(2026, 12, 28, 4, 20, tzinfo=timezone(timedelta(hours=8))),
        mount={str(self.root)!r}, ismount=lambda p: True, statvfs=lambda p: type("S", (), dict(f_frsize=4096, f_bavail=10**8))(),
        feed_state="idle", cold_fn=lambda fd, sz: 0)
"""
        proc = subprocess.Popen([sys.executable, "-B", "-c", copy_script])
        for _ in range(200):
            if copy_marker.exists():
                break
            import time
            time.sleep(0.02)
        self.assertTrue(copy_marker.exists(), "copy child never reached first replace")
        proc.kill()
        proc.wait(timeout=5)
        self.assertFalse((self.dest / "2026-12-10-kill" / "manifest.json").exists())

        # Resume Day 1: must recompute hash of already-present file (cold_fn called on it!)
        self.cold_calls.clear()
        r_copy = self._step(_tw(2026, 12, 28, 4, 35))
        self.assertEqual(r_copy["action"], "copy")
        self.assertGreaterEqual(len(self.cold_calls), 2)  # src + dst of the already-present file
        for rel, (data, _, _) in files.items():
            self.assertEqual((self.dest / "2026-12-10-kill" / rel).read_bytes(), data)
            self.assertTrue((self.runs / "2026-12-10-kill" / rel).is_file())

        # --- Mid-delete SIGKILL after first file unlinked ---
        del_marker = self.root / "del-ready"
        del_script = f"""
import os, sys, time
from pathlib import Path
from datetime import datetime, timedelta, timezone
sys.path.insert(0, {str(HERE)!r})
import feed_offload as fo
orig_unlink = os.unlink
count = 0
def hook_unlink(path, *a, **kw):
    global count
    orig_unlink(path, *a, **kw)
    count += 1
    if count == 1:
        Path({str(del_marker)!r}).write_text("1")
        time.sleep(30)
os.unlink = hook_unlink
fo.step({str(self.runs)!r}, {str(self.dest)!r}, datetime(2026, 12, 29, 4, 20, tzinfo=timezone(timedelta(hours=8))),
        mount={str(self.root)!r}, ismount=lambda p: True, statvfs=lambda p: type("S", (), dict(f_frsize=4096, f_bavail=10**8))(),
        feed_state="idle", cold_fn=lambda fd, sz: 0)
"""
        proc2 = subprocess.Popen([sys.executable, "-B", "-c", del_script])
        for _ in range(200):
            if del_marker.exists():
                break
            import time
            time.sleep(0.02)
        self.assertTrue(del_marker.exists(), "delete child never reached first unlink")
        proc2.kill()
        proc2.wait(timeout=5)
        remaining = [rel for rel in files if (self.runs / "2026-12-10-kill" / rel).exists()]
        self.assertEqual(len(remaining), 3)

        # Resume Day 2: finishes deleting remaining 3 files; dest byte-for-byte intact
        r_del = self._step(_tw(2026, 12, 29, 4, 35))
        self.assertEqual(r_del["action"], "delete")
        for rel, (data, _, _) in files.items():
            self.assertFalse((self.runs / "2026-12-10-kill" / rel).exists())
            self.assertEqual((self.dest / "2026-12-10-kill" / rel).read_bytes(), data)

    def test_plan_and_restore_cli_exact_bytes_mode_mtime_and_conflict(self):
        files = _make_run(self.runs, "2026-12-10-wed")
        # --plan lists mature run and total bytes without writing
        proc_plan = subprocess.run(
            [sys.executable, "-B", str(HERE / "feed_offload.py"), "--plan", "--runs", str(self.runs), "--dest", str(self.dest)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_plan.returncode, 0, proc_plan.stderr)
        plan_doc = json.loads(proc_plan.stdout)
        self.assertIsInstance(plan_doc["runs"], list)
        self.assertEqual(list(self.dest.iterdir()), [])

        # Copy Day 1 + Delete Day 2
        self._step(_tw(2026, 12, 28))
        self._step(_tw(2026, 12, 29))
        for rel in files:
            self.assertFalse((self.runs / "2026-12-10-wed" / rel).exists())

        # --restore brings back exact content, mode, and mtime_ns
        proc_res = subprocess.run(
            [sys.executable, "-B", str(HERE / "feed_offload.py"), "--restore", "2026-12-10-wed",
             "--runs", str(self.runs), "--dest", str(self.dest), "--mount", str(self.root)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_res.returncode, 0, proc_res.stderr)
        for rel, (data, mode, mtime_ns) in files.items():
            p = self.runs / "2026-12-10-wed" / rel
            st = p.stat()
            self.assertEqual(p.read_bytes(), data)
            self.assertEqual(st.st_mode & 0o777, mode)
            self.assertEqual(st.st_mtime_ns, mtime_ns)

        # Conflict on internal disk stops --restore without overwriting
        conflict_p = self.runs / "2026-12-10-wed" / "080000Z/01-snapshot.json"
        conflict_p.write_bytes(b"DIFFERENT-LOCAL")
        proc_bad = subprocess.run(
            [sys.executable, "-B", str(HERE / "feed_offload.py"), "--restore", "2026-12-10-wed",
             "--runs", str(self.runs), "--dest", str(self.dest), "--mount", str(self.root)],
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(proc_bad.returncode, 0)
        self.assertEqual(conflict_p.read_bytes(), b"DIFFERENT-LOCAL")

    def test_dest_constants_match_prod_watch(self):
        pw = _load_module("prod_watch_const", HERE / "prod_watch.py")
        self.assertEqual(self.fo.DEFAULT_DEST, "/Volumes/JCV-Projects/offload/podcast-feed-runs")
        self.assertEqual(self.fo.DEFAULT_DEST, pw.FEED_OFFLOAD_DEST)
        self.assertEqual(self.fo.DEFAULT_RUNS, pw.FEED_OFFLOAD_RUNS)
        self.assertEqual(self.fo.DEFAULT_MOUNT, pw.FEED_OFFLOAD_MOUNT)
        self.assertEqual(self.fo.DEFAULT_MOUNT, "/Volumes/JCV-Projects")

    def test_dest_symlink_outside_mount_and_cross_device_block_copy_delete_restore(self):
        files = _make_run(self.runs, "2026-12-10-wed")
        outside = self.root / "outside-archive"
        outside.mkdir()
        other_root = self.root.parent / (self.root.name + "-other")
        other_root.mkdir()
        self.addCleanup(lambda: shutil.rmtree(other_root, ignore_errors=True))
        expected_reason = f"目的地不在 {self.root} 這顆碟上"

        # 1. Middle segment is symlink
        mid_mount = self.root / "m1"
        mid_mount.mkdir()
        os.symlink(outside, mid_mount / "offload")
        mid_dest = mid_mount / "offload" / "podcast-feed-runs"
        r_mid = self.fo.step(
            self.runs, mid_dest, _tw(2026, 12, 28),
            mount=str(mid_mount), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
            feed_state="idle", cold_fn=self._spy_cold,
        )
        self.assertEqual((r_mid["action"], r_mid["reason"]), ("skip", expected_reason.replace(str(self.root), str(mid_mount))))
        self.assertEqual(list(outside.iterdir()), [])
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())
        with self.assertRaises(RuntimeError):
            self.fo.restore(self.runs, mid_dest, "2026-12-10-wed", mount=str(mid_mount), cold_fn=self._spy_cold)

        # 2. Final segment is symlink (Day 1 copy blocked, nothing created in outside)
        leaf_mount = self.root / "m2"
        (leaf_mount / "offload").mkdir(parents=True)
        leaf_dest = leaf_mount / "offload" / "podcast-feed-runs"
        os.symlink(outside, leaf_dest)
        r_leaf = self.fo.step(
            self.runs, leaf_dest, _tw(2026, 12, 28),
            mount=str(leaf_mount), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
            feed_state="idle", cold_fn=self._spy_cold,
        )
        self.assertEqual((r_leaf["action"], r_leaf["reason"]), ("skip", f"目的地不在 {leaf_mount} 這顆碟上"))
        self.assertEqual(list(outside.iterdir()), [])
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())
        with self.assertRaises(RuntimeError):
            self.fo.restore(self.runs, leaf_dest, "2026-12-10-wed", mount=str(leaf_mount), cold_fn=self._spy_cold)

        # 3. Destination outside mount (never created, nothing deleted)
        out_dest = other_root / "podcast-feed-runs"
        r_out = self.fo.step(
            self.runs, out_dest, _tw(2026, 12, 28),
            mount=str(self.root), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
            feed_state="idle", cold_fn=self._spy_cold,
        )
        self.assertEqual((r_out["action"], r_out["reason"]), ("skip", expected_reason))
        self.assertFalse(out_dest.exists())
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())
        with self.assertRaises(RuntimeError):
            self.fo.restore(self.runs, out_dest, "2026-12-10-wed", mount=str(self.root), cold_fn=self._spy_cold)

        # 4. Different st_dev (fake fstat)
        dev_mount = self.root / "m4"
        dev_dest = dev_mount / "offload" / "podcast-feed-runs"
        dev_dest.mkdir(parents=True)
        real_fstat = os.fstat
        calls = [0]

        def fake_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            fake_dev = st.st_dev + (1 if calls[0] >= 2 else 0)
            return types.SimpleNamespace(st_dev=fake_dev, st_mode=st.st_mode, st_nlink=st.st_nlink, st_size=st.st_size, st_mtime_ns=st.st_mtime_ns)

        r_dev = self.fo.step(
            self.runs, dev_dest, _tw(2026, 12, 28),
            mount=str(dev_mount), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
            feed_state="idle", cold_fn=self._spy_cold, fstat=fake_fstat,
        )
        self.assertEqual((r_dev["action"], r_dev["reason"]), ("skip", f"目的地不在 {dev_mount} 這顆碟上"))
        self.assertEqual(list(dev_dest.iterdir()), [])
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())
        calls[0] = 0
        with self.assertRaises(RuntimeError):
            self.fo.restore(self.runs, dev_dest, "2026-12-10-wed", mount=str(dev_mount), cold_fn=self._spy_cold, fstat=fake_fstat)

        # 5. Non-existent trailing dir under valid mount creates cleanly and copies; Day 2 symlink blocks delete
        good_mount = self.root / "m5"
        (good_mount / "offload").mkdir(parents=True)
        good_dest = good_mount / "offload" / "podcast-feed-runs"
        r_ok = self.fo.step(
            self.runs, good_dest, _tw(2026, 12, 28),
            mount=str(good_mount), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
            feed_state="idle", cold_fn=self._spy_cold,
        )
        self.assertEqual(r_ok["action"], "copy")
        self.assertTrue((good_dest / "2026-12-10-wed" / "manifest.json").is_file())

        shutil.rmtree(good_dest)
        os.symlink(outside, good_dest)
        r_day2 = self.fo.step(
            self.runs, good_dest, _tw(2026, 12, 29),
            mount=str(good_mount), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
            feed_state="idle", cold_fn=self._spy_cold,
        )
        self.assertEqual((r_day2["action"], r_day2["reason"]), ("skip", f"目的地不在 {good_mount} 這顆碟上"))
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-wed" / rel).is_file())

    def test_missing_or_unreadable_runs_blocks_instead_of_idle(self):
        missing = self.root / "no-such-runs"
        r = self.fo.step(
            missing, self.dest, _tw(2026, 12, 28),
            mount=str(self.root), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
            feed_state="idle", cold_fn=self._spy_cold,
        )
        self.assertEqual(r["action"], "blocked")
        self.assertIn("無法讀取放料目錄", r["reason"])

    def test_crash_before_state_save_cannot_copy_two_runs_same_day(self):
        _make_run(self.runs, "2026-12-10-a")
        _make_run(self.runs, "2026-12-11-b")
        r1 = self._step(_tw(2026, 12, 28, 4, 15))
        self.assertEqual((r1["action"], r1["run"]), ("copy", "2026-12-10-a"))
        # Simulate SIGKILL before state file recorded copied_day: copied_today=False!
        r2 = self._step(_tw(2026, 12, 28, 4, 30), copied_today=False)
        self.assertEqual(r2["action"], "wait_next_day")
        self.assertFalse((self.dest / "2026-12-11-b").exists())

    def test_future_copied_day_returns_mismatch(self):
        files = _make_run(self.runs, "2026-12-10-a")
        self._step(_tw(2026, 12, 28, 4, 15))
        mp = self.dest / "2026-12-10-a" / "manifest.json"
        doc = json.loads(mp.read_text(encoding="utf-8"))
        doc["copied_day"] = "2097-01-08"
        mp.write_text(json.dumps(doc), encoding="utf-8")
        r = self._step(_tw(2026, 12, 29, 4, 15))
        self.assertEqual((r["action"], r["run"], r["file"]), ("mismatch", "2026-12-10-a", "manifest.json"))
        self.assertIn("未來", r["reason"])
        for rel in files:
            self.assertTrue((self.runs / "2026-12-10-a" / rel).is_file())

    def test_manifest_validation_rejects_bad_fields_paths_duplicates_and_case_aliases(self):
        files = _make_run(self.runs, "2026-12-10-a")
        receipt = self.runs / "2026-12-10-a" / "receipt.json"
        receipt_bytes = b'{"keep":"receipt"}\n'
        receipt.write_bytes(receipt_bytes)
        self._step(_tw(2026, 12, 28, 4, 15))
        mp = self.dest / "2026-12-10-a" / "manifest.json"
        base_doc = json.loads(mp.read_text(encoding="utf-8"))
        sample_rel = "080000Z/01-snapshot.json"

        def write_raw(raw_text: str):
            mp.write_text(raw_text, encoding="utf-8")
            r = self._step(_tw(2026, 12, 29, 4, 15))
            self.assertEqual(r["action"], "mismatch", raw_text[:120])
            self.assertTrue(receipt.is_file())
            for rel in files:
                self.assertTrue((self.runs / "2026-12-10-a" / rel).is_file())

        # Missing mtime_ns
        d = json.loads(json.dumps(base_doc))
        d["files"][sample_rel].pop("mtime_ns")
        write_raw(json.dumps(d))
        # Missing mode
        d = json.loads(json.dumps(base_doc))
        d["files"][sample_rel].pop("mode")
        write_raw(json.dumps(d))
        # Bool size
        d = json.loads(json.dumps(base_doc))
        d["files"][sample_rel]["size"] = True
        write_raw(json.dumps(d))
        # Bad sha256
        d = json.loads(json.dumps(base_doc))
        d["files"][sample_rel]["sha256"] = "not-a-sha"
        write_raw(json.dumps(d))
        # Disallowed path receipt.json with matching copy on dest
        _write_file(self.dest / "2026-12-10-a" / "receipt.json", receipt_bytes)
        d = json.loads(json.dumps(base_doc))
        d["files"]["receipt.json"] = {"size": len(receipt_bytes), "mtime_ns": 1, "mode": 0o644, "sha256": _sha(receipt_bytes)}
        write_raw(json.dumps(d))
        # Disallowed readback.json under stamp dir
        d = json.loads(json.dumps(base_doc))
        d["files"]["080000Z/readback.json"] = dict(d["files"][sample_rel])
        write_raw(json.dumps(d))
        # Duplicate JSON key
        dup_key = f'{{"schema":"{self.fo.SCHEMA}","run":"2026-12-10-a","copied_day":"2026-12-28","copied_day":"2026-12-28","files":{json.dumps(base_doc["files"])}}}'
        write_raw(dup_key)
        # Case-colliding key
        d = json.loads(json.dumps(base_doc))
        d["files"]["080000Z/01-SNAPSHOT.JSON"] = dict(d["files"][sample_rel])
        write_raw(json.dumps(d))


class ProdWatchFeedOffloadIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jo64-pw-")
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / "state"
        self.runs = self.root / "runs"
        self.dest = self.root / "dest"
        self.runs.mkdir()
        self.dest.mkdir()
        self.pw = _load_module("prod_watch", HERE / "prod_watch.py")
        self.sent: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def _dispatch(self, text: str, ok: bool = True):
        if ok:
            self.sent.append(text)
            return True, "sent"
        return False, "error"

    def _watch(self, now: datetime, *, check_only: bool = False, no_notify: bool = False,
               dispatch=None, config=None, scan_fn=None):
        cfg = {} if config is None else config
        sender = self._dispatch if dispatch is None else dispatch
        with mock.patch.object(self.pw, "FEED_OFFLOAD_RUNS", str(self.runs)), \
             mock.patch.object(self.pw, "FEED_OFFLOAD_DEST", str(self.dest)), \
             mock.patch.object(self.pw, "FEED_OFFLOAD_MOUNT", str(self.root)):
            if scan_fn is not None:
                with mock.patch.object(self.pw, "_run_scan", side_effect=scan_fn):
                    return self.pw._feed_offload_watch(cfg, self.state_dir, now, check_only, no_notify, sender)
            return self.pw._feed_offload_watch(cfg, self.state_dir, now, check_only, no_notify, sender)

    def test_window_bounds_and_check_only_and_same_day_done(self):
        _make_run(self.runs, "2026-12-10-wed")
        # 04:14 and 05:31 do not run
        with mock.patch.object(self.pw, "_run_scan", side_effect=AssertionError("must not run outside window")):
            self.assertEqual(self._watch(_tw(2026, 12, 28, 4, 14))["status"], "outside_window")
            self.assertEqual(self._watch(_tw(2026, 12, 28, 5, 31))["status"], "outside_window")
        # --check-only writes nothing
        rc = self._watch(_tw(2026, 12, 28, 4, 30), check_only=True)
        self.assertEqual(rc["status"], "check_only")
        self.assertFalse(self.state_dir.exists())
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertEqual(self.sent, [])

        # 04:15 runs and completes copy step -> copied_day set (NOT done_day!), no notification, summary recorded
        r1 = self._watch(
            _tw(2026, 12, 28, 4, 15),
            scan_fn=lambda fn, sec, **kw: {"action": "copy", "run": "2026-12-10-wed", "files": 3, "bytes": 1024, "seconds": 1.2},
        )
        self.assertEqual(r1["action"], "copy")
        self.assertIn("2026-12-10-wed", r1["summary"])
        self.assertIn("抄", r1["summary"])
        self.assertEqual(self.sent, [])
        saved1 = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertIsNone(saved1["done_day"])
        self.assertEqual(saved1["copied_day"], "2026-12-28")
        # Next call returns wait_next_day -> sets done_day, then subsequent call same day is skipped
        r2 = self._watch(_tw(2026, 12, 28, 4, 30), scan_fn=lambda fn, sec, **kw: {"action": "wait_next_day", "run": "2026-12-10-wed"})
        self.assertEqual(r2["action"], "wait_next_day")
        with mock.patch.object(self.pw, "_run_scan", side_effect=AssertionError("already done today")):
            self.assertEqual(self._watch(_tw(2026, 12, 28, 5, 30))["status"], "done_today")

    def test_mismatch_alert_exact_text_once_and_only_recorded_when_sent(self):
        res = {"action": "mismatch", "run": "2026-12-10-wed", "file": "080000Z/01-snapshot.json", "reason": "SHA-256 不一致"}
        # Failed dispatch -> saved in pending_mismatch, not told_mismatch
        self._watch(_tw(2026, 12, 29, 4, 20), dispatch=lambda t: self._dispatch(t, ok=False),
                    scan_fn=lambda fn, sec, **kw: res)
        saved = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["told_mismatch"], [])
        self.assertEqual(saved["pending_mismatch"], {"2026-12-10-wed/080000Z/01-snapshot.json": "2026-12-29"})
        # --no-notify -> suppressed, neither sends nor clears pending_mismatch
        self._watch(_tw(2026, 12, 29, 4, 35), no_notify=True, scan_fn=lambda fn, sec, **kw: res)
        self.assertEqual(self.sent, [])
        saved2 = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(saved2["pending_mismatch"], {"2026-12-10-wed/080000Z/01-snapshot.json": "2026-12-29"})
        # Successful send on retry -> sends dated retry text once, moves key to told_mismatch and clears pending
        self._watch(_tw(2026, 12, 29, 4, 50), scan_fn=lambda fn, sec, **kw: res)
        self.assertEqual(
            self.sent,
            ["放料暫存搬去外接碟後核對不對：2026-12-10-wed/080000Z/01-snapshot.json（2026-12-29 發現）。已經停下來，沒有再刪。叫 t8 看。"],
        )
        saved3 = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(saved3["told_mismatch"], ["2026-12-10-wed/080000Z/01-snapshot.json"])
        self.assertEqual(saved3["pending_mismatch"], {})
        # Next day -> still no resend of mismatch text
        self._watch(_tw(2026, 12, 30, 4, 20), scan_fn=lambda fn, sec, **kw: res)
        self.assertEqual(len(self.sent), 1)
        # Immediate first-time send on a fresh key -> exact original text without discovery date
        res2 = {"action": "mismatch", "run": "2026-12-11-thu", "file": "080000Z/01-snapshot.json", "reason": "SHA-256 不一致"}
        self._watch(_tw(2026, 12, 30, 4, 35), scan_fn=lambda fn, sec, **kw: res2)
        self.assertEqual(
            self.sent[-1],
            "放料暫存搬去外接碟後核對不對：2026-12-11-thu/080000Z/01-snapshot.json。已經停下來，沒有再刪。叫 t8 看。",
        )

    def test_mismatch_failed_at_0415_retried_once_at_0430_and_cross_day_when_next_day_passes(self):
        # Scenario A: same day 04:15 fails -> 04:30 succeeds (bad_run skipped, scan returns idle) -> retries once
        res = {"action": "mismatch", "run": "2026-12-10-wed", "file": "080000Z/01-snapshot.json", "reason": "SHA-256 不一致"}
        key = "2026-12-10-wed/080000Z/01-snapshot.json"
        self._watch(_tw(2026, 12, 29, 4, 15), dispatch=lambda t: self._dispatch(t, ok=False),
                    scan_fn=lambda fn, sec, **kw: res)
        saved = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertIn("2026-12-10-wed", saved["bad_runs"])
        self.assertEqual(saved["pending_mismatch"], {key: "2026-12-29"})
        self.assertEqual(saved["told_mismatch"], [])

        self._watch(_tw(2026, 12, 29, 4, 30), scan_fn=lambda fn, sec, **kw: {"action": "idle"})
        self.assertEqual(
            self.sent,
            [f"放料暫存搬去外接碟後核對不對：{key}（2026-12-29 發現）。已經停下來，沒有再刪。叫 t8 看。"],
        )
        saved_after = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_after["told_mismatch"], [key])
        self.assertEqual(saved_after["pending_mismatch"], {})
        self._watch(_tw(2026, 12, 29, 4, 45), scan_fn=lambda fn, sec, **kw: {"action": "idle"})
        self.assertEqual(len(self.sent), 1)

        # Scenario B: cross day, next day verifies OK -> STILL retries with yesterday's discovery date
        self.sent.clear()
        self.state_dir.joinpath("feed-offload.json").unlink()
        self._watch(_tw(2026, 12, 29, 4, 15), dispatch=lambda t: self._dispatch(t, ok=False),
                    scan_fn=lambda fn, sec, **kw: res)
        self._watch(
            _tw(2026, 12, 30, 4, 15),
            scan_fn=lambda fn, sec, **kw: {"action": "delete", "run": "2026-12-10-wed", "files": 1, "bytes": 1024, "seconds": 0.5},
        )
        self.assertEqual(len(self.sent), 1)
        self.assertIn(key, self.sent[0])
        self.assertIn("2026-12-29", self.sent[0])
        self.assertNotIn("2026-12-30", self.sent[0])
        saved_b = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_b["told_mismatch"], [key])
        self.assertEqual(saved_b["pending_mismatch"], {})
        self._watch(_tw(2026, 12, 30, 4, 30), scan_fn=lambda fn, sec, **kw: {"action": "idle"})
        self.assertEqual(len(self.sent), 1)

    def test_pending_mismatch_retried_outside_window_and_done_today_and_respects_suppression(self):
        res = {"action": "mismatch", "run": "2026-12-10-wed", "file": "080000Z/01-snapshot.json", "reason": "SHA-256 不一致"}
        key = "2026-12-10-wed/080000Z/01-snapshot.json"
        self._watch(_tw(2026, 12, 29, 4, 15), dispatch=lambda t: self._dispatch(t, ok=False),
                    scan_fn=lambda fn, sec, **kw: res)
        # feed_offload=False -> no send, not cleared
        self._watch(_tw(2026, 12, 29, 10, 0), config={"feed_offload": False},
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        # check_only -> no send, not cleared, file untouched
        before = (self.state_dir / "feed-offload.json").read_text(encoding="utf-8")
        self._watch(_tw(2026, 12, 29, 10, 15), check_only=True,
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"), before)
        # no_notify -> no send, not cleared
        self._watch(_tw(2026, 12, 29, 10, 30), no_notify=True,
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(self.sent, [])
        self.assertEqual(
            json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))["pending_mismatch"],
            {key: "2026-12-29"},
        )
        # Outside window normal -> retries once without calling _run_scan
        self._watch(_tw(2026, 12, 29, 10, 45),
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("2026-12-29", self.sent[0])
        # Subsequent outside-window patrol -> no resend, no scan
        self._watch(_tw(2026, 12, 29, 11, 0),
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(len(self.sent), 1)
        # done_today with pending_mismatch -> retries without calling _run_scan
        self.sent.clear()
        (self.state_dir / "feed-offload.json").write_text(json.dumps({
            "done_day": "2026-12-30",
            "pending_mismatch": {key: "2026-12-29"},
            "told_mismatch": [],
        }), encoding="utf-8")
        r_done = self._watch(_tw(2026, 12, 30, 5, 0),
                             scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(r_done["status"], "done_today")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(
            json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))["pending_mismatch"],
            {},
        )

    def test_pending_mismatch_multiple_keys_combined_and_capped_at_50(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        k1, k2 = "2026-12-09-tue/080000Z/01-snapshot.json", "2026-12-10-wed/080000Z/01-snapshot.json"
        (self.state_dir / "feed-offload.json").write_text(json.dumps({
            "pending_mismatch": {k1: "2026-12-28", k2: "2026-12-29"},
            "told_mismatch": [],
        }), encoding="utf-8")
        self._watch(_tw(2026, 12, 29, 12, 0),
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(len(self.sent), 1)
        msg = self.sent[0]
        self.assertIn("放料暫存搬去外接碟後核對不對", msg)
        self.assertIn("已經停下來，沒有再刪。叫 t8 看。", msg)
        self.assertIn(k1, msg)
        self.assertIn("2026-12-28", msg)
        self.assertIn(k2, msg)
        self.assertIn("2026-12-29", msg)
        saved = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["pending_mismatch"], {})
        self.assertEqual(set(saved["told_mismatch"]), {k1, k2})

        # Cap at 50 entries and values are YYYY-MM-DD only (never full alert text)
        self.sent.clear()
        for i in range(55):
            res_i = {"action": "mismatch", "run": f"2026-12-{1 + (i % 28):02d}-r{i}", "file": "01-snapshot.json", "reason": "bad"}
            self._watch(_tw(2026, 12, 30, 4, 20), dispatch=lambda t: self._dispatch(t, ok=False),
                        scan_fn=lambda fn, sec, r=res_i, **kw: r)
        saved_cap = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved_cap["pending_mismatch"]), 50)
        for v in saved_cap["pending_mismatch"].values():
            self.assertEqual(v, "2026-12-30")

    def test_legacy_and_corrupt_pending_mismatch_state_handled_safely(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # Legacy state without pending_mismatch key
        (self.state_dir / "feed-offload.json").write_text(json.dumps({
            "done_day": None, "told_mismatch": [],
        }), encoding="utf-8")
        self._watch(_tw(2026, 12, 29, 10, 0),
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(self.sent, [])

        # Corrupt types for pending_mismatch
        for bad_val in ("str", ["list"], 123, None):
            (self.state_dir / "feed-offload.json").write_text(json.dumps({
                "pending_mismatch": bad_val, "told_mismatch": [],
            }), encoding="utf-8")
            self._watch(_tw(2026, 12, 29, 10, 0),
                        scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(self.sent, [])

        # Mixed valid/invalid dict entries + already told entry
        (self.state_dir / "feed-offload.json").write_text(json.dumps({
            "told_mismatch": ["already/told"],
            "pending_mismatch": {
                "": "2026-12-29",
                "bad/1": "not-a-date",
                "bad/2": 999,
                "bad/3": None,
                "already/told": "2026-12-29",
                "valid/key": "2026-12-28",
            },
        }), encoding="utf-8")
        self._watch(_tw(2026, 12, 29, 10, 0),
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("valid/key", self.sent[0])
        self.assertIn("2026-12-28", self.sent[0])
        self.assertNotIn("already/told", self.sent[0])
        self.assertNotIn("bad/1", self.sent[0])

        # Dict with 60 valid entries truncated to 50
        self.sent.clear()
        big_pending = {f"run-{i:02d}/file.json": "2026-12-28" for i in range(60)}
        (self.state_dir / "feed-offload.json").write_text(json.dumps({
            "pending_mismatch": big_pending, "told_mismatch": [],
        }), encoding="utf-8")
        self._watch(_tw(2026, 12, 29, 10, 0), dispatch=lambda t: self._dispatch(t, ok=False),
                    scan_fn=lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan")))
        self.assertEqual(self.sent, [])
        # Trigger a save via idle inside window and confirm capped at 50
        self._watch(_tw(2026, 12, 29, 4, 20), dispatch=lambda t: self._dispatch(t, ok=False),
                    scan_fn=lambda fn, sec, **kw: {"action": "idle"})
        saved_big = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved_big["pending_mismatch"]), 50)

    def test_pending_mismatch_unwritable_state_dir_skips_send_until_writable(self):
        res = {"action": "mismatch", "run": "2026-12-10-wed", "file": "080000Z/01-snapshot.json", "reason": "SHA-256 不一致"}
        key = "2026-12-10-wed/080000Z/01-snapshot.json"
        self._watch(_tw(2026, 12, 29, 4, 15), dispatch=lambda t: self._dispatch(t, ok=False),
                    scan_fn=lambda fn, sec, **kw: res)
        no_scan = lambda fn, sec, **kw: (_ for _ in ()).throw(AssertionError("must not scan"))
        os.chmod(self.state_dir, 0o555)
        try:
            for minute in (0, 15, 30):
                out = self._watch(_tw(2026, 12, 29, 10, minute), scan_fn=no_scan)
                self.assertIn("state_error", out)
                self.assertEqual(out["state_error"], "PermissionError")
            self.assertEqual(self.sent, [])
            self.assertEqual(sorted(p.name for p in self.state_dir.iterdir()), ["feed-offload.json"])
            saved_locked = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_locked["pending_mismatch"], {key: "2026-12-29"})
            self.assertEqual(saved_locked["told_mismatch"], [])
        finally:
            os.chmod(self.state_dir, 0o755)

        out_ok = self._watch(_tw(2026, 12, 29, 10, 45), scan_fn=no_scan)
        self.assertNotIn("state_error", out_ok)
        self.assertEqual(len(self.sent), 1)
        self.assertIn(key, self.sent[0])
        self.assertIn("2026-12-29", self.sent[0])
        self.assertEqual(sorted(p.name for p in self.state_dir.iterdir()), ["feed-offload.json"])
        saved_ok = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_ok["pending_mismatch"], {})
        self.assertEqual(saved_ok["told_mismatch"], [key])

        self._watch(_tw(2026, 12, 29, 11, 0), scan_fn=no_scan)
        self.assertEqual(len(self.sent), 1)

    def test_replay_28_days_keeps_at_most_two_mature_runs(self):
        fo = _load_module("fo_replay", HERE / "feed_offload.py")
        start = datetime(2027, 1, 1, tzinfo=TAIPEI_TZ).date()
        # Seed 28 days of runs: 5 runs/week (weekdays) starting 20 days before start so runs mature immediately
        all_runs = []
        for offset in range(-20, 28):
            d = start + timedelta(days=offset)
            if d.weekday() < 5:
                rn = f"{d.isoformat()}-ep"
                _make_run(self.runs, rn, files={f"080000Z/01-snapshot.json": (b"X" * 4096, 0o644, 1735000001_000000000)}, extras=False)
                all_runs.append((d, rn))

        def real_scan(fn, sec, **kw):
            return fo.step(
                str(self.runs), str(self.dest), kw["now"],
                mount=str(self.root), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
                feed_state="idle", cold_fn=lambda fd, sz: 0,
                copied_today=kw["copied_today"], deleted_today=kw["deleted_today"], skip_runs=kw["skip_runs"],
            )

        for day_i in range(28):
            day = start + timedelta(days=day_i)
            copies, deletes = 0, 0
            for p_i in range(5):
                now = datetime(day.year, day.month, day.day, 4, 15, tzinfo=TAIPEI_TZ) + timedelta(minutes=p_i * 15)
                res = self._watch(now, scan_fn=real_scan)
                if res.get("action") == "copy":
                    copies += 1
                    copied_rn = res["run"]
                    self.assertTrue((self.runs / copied_rn / "080000Z/01-snapshot.json").exists())
                elif res.get("action") == "delete":
                    deletes += 1
                    m = json.loads((self.dest / res["run"] / "manifest.json").read_text(encoding="utf-8"))
                    self.assertLess(m["copied_day"], day.isoformat())
            self.assertLessEqual(copies, 1, day)
            self.assertLessEqual(deletes, 1, day)

        final_day = start + timedelta(days=27)
        remaining_mature = [
            rn for d, rn in all_runs
            if (final_day - d).days >= 14 and (self.runs / rn / "080000Z/01-snapshot.json").exists()
        ]
        self.assertLessEqual(len(remaining_mature), 2, remaining_mature)

    def test_mismatch_skips_bad_run_today_continues_others_and_alerts_day3(self):
        fo = _load_module("fo_m2", HERE / "feed_offload.py")
        _make_run(self.runs, "2026-12-10-bad")
        _make_run(self.runs, "2026-12-11-ok")
        calls = []

        def real_scan(fn, sec, **kw):
            calls.append((kw["now"].date().isoformat(), list(kw["skip_runs"])))
            return fo.step(
                str(self.runs), str(self.dest), kw["now"],
                mount=str(self.root), ismount=lambda p: True, statvfs=lambda p: _statvfs(100.0),
                feed_state="idle", cold_fn=lambda fd, sz: 0,
                copied_today=kw["copied_today"], deleted_today=kw["deleted_today"], skip_runs=kw["skip_runs"],
            )

        # Day 1: copy 2026-12-10-bad
        self._watch(_tw(2026, 12, 28, 4, 15), scan_fn=real_scan)
        # Corrupt dest of 2026-12-10-bad
        dst_f = self.dest / "2026-12-10-bad" / "080000Z/02-packet/sub/b.bin"
        dst_f.write_bytes(b"\x00" * dst_f.stat().st_size)

        # Day 2: patrol 1 mismatches bad & notifies; patrol 2 skips bad & copies 2026-12-11-ok
        r_d2_1 = self._watch(_tw(2026, 12, 29, 4, 15), scan_fn=real_scan)
        self.assertEqual((r_d2_1["action"], r_d2_1["run"]), ("mismatch", "2026-12-10-bad"))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("已經停下來，沒有再刪", self.sent[0])
        r_d2_2 = self._watch(_tw(2026, 12, 29, 4, 30), scan_fn=real_scan)
        self.assertEqual((r_d2_2["action"], r_d2_2["run"]), ("copy", "2026-12-11-ok"))
        self.assertIn("2026-12-10-bad", calls[-1][1])
        self.assertEqual(len(self.sent), 1)

        # Day 3: bad mismatches again (no resend of mismatch text), deletes 2026-12-11-ok
        self._watch(_tw(2026, 12, 30, 4, 15), scan_fn=real_scan)
        self._watch(_tw(2026, 12, 30, 4, 30), scan_fn=real_scan)
        self.assertEqual(len(self.sent), 1)

        # Day 4: 3rd consecutive day with unresolved mismatch -> sends 3-day stalled alert once
        self._watch(_tw(2026, 12, 31, 4, 15), scan_fn=real_scan)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("放料暫存三天沒搬成：", self.sent[1])

    def test_corrupt_state_dates_discarded_safely(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "feed-offload.json").write_text(json.dumps({
            "done_day": "not-a-date",
            "copied_day": "2026-99-99",
            "deleted_day": 123,
            "bad_runs_day": "bad",
            "bad_runs": ["x"],
            "stalled_days": ["bad", "2026-13-01", 99],
            "told_stalled": "nope",
            "told_mismatch": [],
        }), encoding="utf-8")
        skip_res = {"action": "skip", "run": "2026-12-10-wed", "reason": "外接碟剩餘空間不足 40 GiB"}
        self._watch(_tw(2026, 12, 28, 4, 15), scan_fn=lambda fn, sec, **kw: skip_res)
        self._watch(_tw(2026, 12, 29, 4, 15), scan_fn=lambda fn, sec, **kw: skip_res)
        self.assertEqual(self.sent, [])
        self._watch(_tw(2026, 12, 30, 4, 15), scan_fn=lambda fn, sec, **kw: skip_res)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("放料暫存三天沒搬成：", self.sent[0])

    def test_three_consecutive_stalled_days_alert_once_and_idle_never_alerts(self):
        skip_res = {"action": "skip", "run": "2026-12-10-wed", "reason": "放料排程正在跑"}
        # Day 1 & Day 2: no alert
        self._watch(_tw(2026, 12, 28, 4, 20), scan_fn=lambda fn, sec, **kw: skip_res)
        self._watch(_tw(2026, 12, 28, 4, 35), scan_fn=lambda fn, sec, **kw: skip_res)  # same day still counts as 1
        self._watch(_tw(2026, 12, 29, 4, 20), scan_fn=lambda fn, sec, **kw: skip_res)
        self.assertEqual(self.sent, [])
        # Day 3: alert exactly once
        self._watch(_tw(2026, 12, 30, 4, 20), scan_fn=lambda fn, sec, **kw: skip_res)
        self.assertEqual(self.sent, ["放料暫存三天沒搬成：放料排程正在跑。內碟會慢慢變滿，叫 t8 看。"])
        # Day 4: no resend
        self._watch(_tw(2026, 12, 31, 4, 20), scan_fn=lambda fn, sec, **kw: skip_res)
        self.assertEqual(len(self.sent), 1)

        # Idle resets streak and never alerts
        self._watch(_tw(2027, 1, 1, 4, 20), scan_fn=lambda fn, sec, **kw: {"action": "idle"})
        saved = json.loads((self.state_dir / "feed-offload.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["stalled_days"], [])

    def test_unreadable_runs_and_bad_dest_alert_after_three_days(self):
        missing = self.root / "missing-runs"
        real_scan = self.pw._feed_offload_scan

        def call_scan(fn, sec, **kw):
            return real_scan(str(missing), str(self.dest), kw["now"], mount=str(self.root), feed_state="idle")

        self._watch(_tw(2026, 12, 28, 4, 20), scan_fn=call_scan)
        self._watch(_tw(2026, 12, 29, 4, 20), scan_fn=call_scan)
        self.assertEqual(self.sent, [])
        self._watch(_tw(2026, 12, 30, 4, 20), scan_fn=call_scan)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("放料暫存三天沒搬成：無法讀取放料目錄", self.sent[0])

        # Also verify bad-dest skip alerts after 3 days
        self.sent.clear()
        self.state_dir.joinpath("feed-offload.json").unlink()
        bad_res = {"action": "skip", "run": "2026-12-10-wed", "reason": "目的地不在 /Volumes/JCV-Projects 這顆碟上"}
        self._watch(_tw(2026, 12, 28, 4, 20), scan_fn=lambda fn, sec, **kw: bad_res)
        self._watch(_tw(2026, 12, 29, 4, 20), scan_fn=lambda fn, sec, **kw: bad_res)
        self.assertEqual(self.sent, [])
        self._watch(_tw(2026, 12, 30, 4, 20), scan_fn=lambda fn, sec, **kw: bad_res)
        self.assertEqual(
            self.sent,
            ["放料暫存三天沒搬成：目的地不在 /Volumes/JCV-Projects 這顆碟上。內碟會慢慢變滿，叫 t8 看。"],
        )

    def test_exception_isolated_from_run_once_and_disabled_never_touches_home(self):
        cfg_base = {
            "schema": "jcv.prod-watch-config/v1",
            "host_label": "t",
            "state_dir": str(self.root / "s-off"),
            "produce_check": {"enabled": False},
            "band_check": {"bundles": []},
            "feed_offload": False,
            "disk": {"volumes": [], "track_caches": False},
            "http_checks": [],
            "imap": {"data_root": str(self.root / "imap"), "logs_dir": str(self.root / "imap-logs")},
            "launchd": {"services": []},
            "telegram": {"env_file": str(self.root / "missing.env")},
        }
        now = _tw(2026, 12, 28, 4, 30)
        with mock.patch.object(self.pw, "check_disk", return_value=({"volumes": [], "sample": {}}, [])), \
             mock.patch.object(self.pw, "check_launchd", return_value=({}, [], {})), \
             mock.patch.object(self.pw, "check_http", return_value=({}, [])), \
             mock.patch.object(self.pw, "check_imap", return_value=({}, [])), \
             mock.patch.object(self.pw, "_run_scan", side_effect=lambda fn, sec, **kw: fn(**kw)):
            with mock.patch.object(Path, "home", side_effect=AssertionError("Path.home touched")), \
                 mock.patch("os.path.expanduser", side_effect=lambda p: p if p == str(cfg_base["state_dir"]) or str(p).startswith(str(self.root)) else (_ for _ in ()).throw(AssertionError(f"expanduser({p})"))):
                r_off = self.pw.run_once(cfg_base, now=now, no_notify=True, osascript_sender=lambda t, b: True)
            cfg_boom = dict(cfg_base, state_dir=str(self.root / "s-boom"))
            cfg_boom.pop("feed_offload")
            with mock.patch.object(self.pw, "_feed_offload_watch", side_effect=RuntimeError("boom")):
                r_boom = self.pw.run_once(cfg_boom, now=now, no_notify=True, osascript_sender=lambda t, b: True)
        self.assertEqual(r_boom["ok"], r_off["ok"])
        self.assertEqual(r_boom["issue_count"], r_off["issue_count"])
        self.assertEqual(r_boom["issues"], r_off["issues"])
        self.assertIn("RuntimeError: boom", r_boom["feed_offload"]["error"])


class FeedOffloadReleaseTests(unittest.TestCase):
    def _make_fake_source(self, src_dir: Path, include_feed_offload: bool = True) -> None:
        pw_dir = src_dir / "macmini" / "prod-watch"
        pw_dir.mkdir(parents=True, exist_ok=True)
        names = ["prod_watch.py", "produce_check.py", "band_check.py", "release.py", "config.json"]
        if include_feed_offload:
            names.append("feed_offload.py")
        for name in names:
            shutil.copy2(HERE / name, pw_dir / name)

    def test_release_and_healthcheck_and_no_pyc_in_release_dir(self):
        with tempfile.TemporaryDirectory(prefix="jo64-rel-") as tmp:
            root = Path(tmp)
            runtime_root = root / "runtime" / "prod-watch"
            runtime_root.mkdir(parents=True)
            cfg_path = runtime_root / "config.json"
            cfg_path.write_text(
                json.dumps({"schema": "jcv.prod-watch-config/v1", "state_dir": str(root / "state")}) + "\n",
                encoding="utf-8",
            )
            missing_src = root / "missing"
            self._make_fake_source(missing_src, include_feed_offload=False)
            with self.assertRaises(release.ReleaseError):
                release.cmd_preflight(missing_src, runtime_root)
            with self.assertRaises(release.ReleaseError):
                release.cmd_prepare(missing_src, runtime_root / "releases" / ("1" * 40), "1" * 40)

            broken_src = root / "broken"
            self._make_fake_source(broken_src, include_feed_offload=True)
            (broken_src / "macmini" / "prod-watch" / "feed_offload.py").write_text("def bad(:\n", encoding="utf-8")
            with self.assertRaises(release.ReleaseError):
                release.cmd_preflight(broken_src, runtime_root)

            good_src = root / "good"
            self._make_fake_source(good_src, include_feed_offload=True)
            sha = "a" * 40
            rel_dir = runtime_root / "releases" / sha
            prep = release.cmd_prepare(good_src, rel_dir, sha)
            self.assertIn("feed_offload.py", prep["files"])

            pw = _load_module("pw_rel", rel_dir / "prod_watch.py")
            ok_res = pw.check_health(cfg_path)
            self.assertTrue(ok_res["ok"], ok_res)
            self.assertIn("feed_offload", ok_res["skipped"])

            bad_rel = root / "bad-rel"
            bad_rel.mkdir()
            shutil.copy2(HERE / "prod_watch.py", bad_rel / "prod_watch.py")
            shutil.copy2(HERE / "band_check.py", bad_rel / "band_check.py")
            with mock.patch.object(pw, "WORKER_SCRIPT", str(bad_rel / "prod_watch.py")):
                bad_res = pw.check_health(cfg_path)
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["error"], "feed_offload_unavailable")

            # Real subprocess scan creates zero .pyc / __pycache__ inside release_dir
            runs = root / "runs"
            dest = root / "dest"
            runs.mkdir()
            dest.mkdir()
            _make_run(runs, "2026-12-10-wed")
            with mock.patch.dict(os.environ):
                os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
                res = pw._run_scan(
                    pw._feed_offload_scan, pw.FEED_OFFLOAD_SECONDS,
                    runs=str(runs), dest=str(dest), now=_tw(2026, 12, 28, 4, 20),
                    mount=str(root), feed_state="idle",
                )
            self.assertEqual(res["action"], "skip")
            self.assertIn("不是掛載點", res["reason"])
            self.assertEqual(list(rel_dir.rglob("*.pyc")) + list(rel_dir.rglob("__pycache__")), [])
            ok, err, _ = release.verify_release_dir(rel_dir)
            self.assertTrue(ok, err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
