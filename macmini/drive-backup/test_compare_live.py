#!/usr/bin/env python3
"""Offline tests for macmini/drive-backup/compare_live.py."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "compare_live.py"
TAIPEI = timezone(timedelta(hours=8))
ARC_SHA = "a" * 64


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class CompareLiveTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="jo57-cmp-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.base = self.root / "base"
        self.data = self.base / "runtime/portfolio-dashboard/data"
        self.logs = self.base / "runtime/portfolio-dashboard/logs"
        self.data.mkdir(parents=True)
        self.logs.mkdir(parents=True)
        # Create baseline files BEFORE recording started_at so real st_birthtime < started_at.
        self.entries: list[dict] = []
        crit_map = {
            "runtime/portfolio-dashboard/data/holdings.json": b"{}",
            "runtime/portfolio-dashboard/data/holdings-backup/h1.json": b"{\"h\":1}",
            "runtime/portfolio-dashboard/data/portfolio-snapshots/s1.json": b"{\"s\":1}",
            "runtime/portfolio-dashboard/data/holdings-evidence/e1.json": b"{\"e\":1}",
            "runtime/portfolio-dashboard/data/analysis-history/a1.json": b"{\"a\":1}",
            "runtime/portfolio-dashboard/data/analysis-history-index.json": b"[]",
            "runtime/portfolio-dashboard/data/persistent-state-backup/p1.json": b"{\"p\":1}",
            "runtime/portfolio-dashboard/data/shared-knowledge/k1.md": b"k",
            "runtime/portfolio-dashboard/data/strategy-brain.json": b"{\"sb\":1}",
            "runtime/portfolio-dashboard/data/events.json": b"[]",
            "runtime/portfolio-dashboard/data/research/r1.md": b"r",
            "runtime/portfolio-dashboard/data/research-index.json": b"[]",
            "runtime/portfolio-dashboard/data/tracked-stocks/t1.json": b"[]",
            "runtime/portfolio-dashboard/data/tdcc-large-holder/w1.json": b"{}",
            "runtime/portfolio-dashboard/data/news-feed/n1.json": b"{}",
            "runtime/portfolio-dashboard/data/target-prices/tp1.json": b"{}",
            "runtime/portfolio-dashboard/data/analyst-reports/ar1.json": b"{}",
            "runtime/portfolio-dashboard/data/daily-events/de1.json": b"{}",
            "runtime/portfolio-dashboard/data/snapshot/sn1.json": b"{}",
            "runtime/portfolio-dashboard/logs/trade-audit-2026-12.jsonl": b"{\"ok\":true}\n",
        }
        for rel, body in crit_map.items():
            self._put(rel, body)
            self.entries.append({"path": rel, "type": "file", "size": len(body), "sha256": _sha256(body)})
        # Exempt files must never fail comparison
        self._put("runtime/portfolio-dashboard/logs/sched.log", b"log")
        self._put("runtime/portfolio-dashboard/data/.DS_Store", b"ds")
        self._put("runtime/portfolio-dashboard/data/._apple", b"ad")
        # Symlink to directory inside data/
        target_dir = self.root / "outside_dir"
        target_dir.mkdir()
        link_rel = "runtime/portfolio-dashboard/data/ext-link"
        (self.base / link_rel).symlink_to(target_dir)
        self.entries.append({"path": link_rel, "type": "symlink", "size": 0, "linkname": str(target_dir)})
        time.sleep(0.05)
        self.started_at = datetime.now(TAIPEI)
        time.sleep(0.05)
        self.manifest_path = self.root / "pd-data.manifest.json"
        self.receipt_path = self.root / "pd-daily.json"
        self._write_meta()

    def _put(self, rel: str, body: bytes, mtime: float | None = None) -> Path:
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return p

    def _write_meta(
        self,
        *,
        entries: list[dict] | None = None,
        vanished: list[str] | None = None,
        skipped_large: list[dict] | None = None,
        skipped_secrets: list[dict] | None = None,
        receipt_sha: str = ARC_SHA,
        started_at: datetime | None = None,
    ) -> None:
        man = {
            "package": "pd-data",
            "archive_sha256": ARC_SHA,
            "entries": self.entries if entries is None else entries,
            "vanished": vanished or [],
            "skipped_large": skipped_large or [],
            "skipped_secrets": skipped_secrets or [],
        }
        rec = {
            "started_at": (started_at or self.started_at).isoformat(),
            "packages": [{"name": "pd-data", "sha256": receipt_sha}],
        }
        self.manifest_path.write_text(json.dumps(man), encoding="utf-8")
        self.receipt_path.write_text(json.dumps(rec), encoding="utf-8")

    def _run(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable, "-I", "-B", str(SCRIPT),
                "--manifest", str(self.manifest_path),
                "--receipt", str(self.receipt_path),
                "--base", str(self.base),
                *extra,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            env={"HOME": str(self.root), "PATH": "/usr/bin:/bin", "TZ": "Asia/Taipei"},
        )

    def test_full_pass_and_dir_symlink_and_no_paths_by_default(self):
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("same=21", proc.stdout)
        self.assertIn("in_backup_only=0", proc.stdout)
        self.assertIn("missing_before_start=0", proc.stdout)
        self.assertIn("mismatch_before_start=0", proc.stdout)
        self.assertIn("new_after_start=0", proc.stdout)
        self.assertIn("critical holdings.json: live=1 backed=1 not_backed=0", proc.stdout)
        self.assertEqual(proc.stdout.strip().splitlines()[-1], "PASS")
        self.assertNotIn("path [", proc.stdout)

    def test_new_non_critical_file_after_start_passes_and_show_paths(self):
        self._put("runtime/portfolio-dashboard/data/misc/fresh.txt", b"new")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("new_after_start=1", proc.stdout)
        self.assertNotIn("fresh.txt", proc.stdout)
        self.assertEqual(proc.stdout.strip().splitlines()[-1], "PASS")
        proc_paths = self._run("--show-paths")
        self.assertEqual(proc_paths.returncode, 0)
        self.assertIn("path [new_after_start] runtime/portfolio-dashboard/data/misc/fresh.txt", proc_paths.stdout)

    def test_modified_after_start_passes(self):
        self._put("runtime/portfolio-dashboard/data/holdings.json", b"{\"updated\":true}")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("modified_after_start=1", proc.stdout)
        self.assertIn("mismatch_before_start=0", proc.stdout)
        self.assertEqual(proc.stdout.strip().splitlines()[-1], "PASS")

    def test_fail_missing_source(self):
        for rel in ("runtime/portfolio-dashboard/data", "runtime/portfolio-dashboard/logs"):
            with self.subTest(source=rel):
                src_dir = self.base / rel
                bak_dir = self.root / ("bak-" + Path(rel).name)
                src_dir.rename(bak_dir)
                try:
                    proc = self._run()
                    self.assertEqual(proc.returncode, 1)
                    self.assertIn("FAIL:", proc.stdout)
                    self.assertIn(rel, proc.stdout)
                finally:
                    bak_dir.rename(src_dir)

    def test_fail_walk_error(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses chmod 000")
        locked = self.data / "locked-sub"
        locked.mkdir()
        (locked / "secret.txt").write_text("x", encoding="utf-8")
        locked.chmod(0o000)
        self.addCleanup(lambda: locked.chmod(0o755))
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("walk_errors=1", proc.stdout)
        self.assertIn("FAIL:", proc.stdout)

    def test_fail_same_zero(self):
        self._write_meta(entries=[])
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("same=0", proc.stdout)
        self.assertIn("same == 0", proc.stdout)

    def test_fail_missing_before_start_even_if_modified_after_start_or_token_name(self):
        # File created BEFORE start (self._put ran before self.started_at), touched with later mtime
        missed = self.root / "tmp-before"
        self._put("runtime/portfolio-dashboard/data/token-note.txt", b"not-ignored", mtime=(self.started_at + timedelta(minutes=5)).timestamp())
        # Recreate with an older started_at so birthtime of token-note.txt is before started_at
        del missed
        later_start = datetime.now(TAIPEI) + timedelta(seconds=1)
        self._write_meta(started_at=later_start)
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing_before_start=1", proc.stdout)
        self.assertIn("FAIL:", proc.stdout)

    def test_fail_manifest_vanished_skipped_large_and_skipped_secrets_always_missing(self):
        for field, val in (
            ("vanished", ["runtime/portfolio-dashboard/data/misc/gone.txt"]),
            ("skipped_large", [{"path": "runtime/portfolio-dashboard/data/misc/big.bin", "size": 99}]),
            ("skipped_secrets", [{"path": "runtime/portfolio-dashboard/logs/trade-audit-2027-01.jsonl", "kind": "k"}]),
        ):
            with self.subTest(field=field):
                path_str = val[0] if isinstance(val[0], str) else val[0]["path"]
                # Even if created AFTER started_at, must count as missing_before_start
                fp = self._put(path_str, b"x")
                try:
                    self._write_meta(**{field: val})
                    proc = self._run()
                    self.assertEqual(proc.returncode, 1)
                    self.assertIn("missing_before_start=1", proc.stdout)
                    self.assertIn(f"manifest_{field}=1", proc.stdout)
                    self.assertIn("FAIL:", proc.stdout)
                finally:
                    fp.unlink()

    def test_fail_mismatch_before_start(self):
        old_mtime = (self.started_at - timedelta(hours=1)).timestamp()
        self._put("runtime/portfolio-dashboard/data/holdings.json", b"{\"diff\":1}", mtime=old_mtime)
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("mismatch_before_start=1", proc.stdout)
        self.assertIn("FAIL:", proc.stdout)

    def test_fail_critical_new_file_after_start(self):
        self._put("runtime/portfolio-dashboard/data/holdings-backup/new.json", b"{\"n\":1}")
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("new_after_start=1", proc.stdout)
        self.assertIn("critical holdings-backup: live=2 backed=1 not_backed=1", proc.stdout)
        self.assertIn("有新檔，再備份一次再比", proc.stdout)

    def test_fail_receipt_manifest_sha_mismatch(self):
        self._write_meta(receipt_sha="b" * 64)
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAIL:", proc.stdout)

    def test_fail_unbacked_dir_symlink(self):
        extra_dir = self.root / "extra_dir"
        extra_dir.mkdir()
        (self.data / "unbacked-link").symlink_to(extra_dir)
        later_start = datetime.now(TAIPEI) + timedelta(seconds=1)
        self._write_meta(started_at=later_start)
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing_before_start=1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
