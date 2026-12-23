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
        # Real production filename patterns: flat (__/.gcsmeta/-index.) + folder categories.
        self.entries: list[dict] = []
        crit_map = {
            "runtime/portfolio-dashboard/data/holdings.json": b"{}",
            "runtime/portfolio-dashboard/data/holdings.json.gcsmeta": b"m",
            "runtime/portfolio-dashboard/data/holdings-backup__2026-12-23.json": b"{\"h\":1}",
            "runtime/portfolio-dashboard/data/portfolio-snapshots/s1.json": b"{\"s\":1}",
            "runtime/portfolio-dashboard/data/holdings-evidence/e1.json": b"{\"e\":1}",
            "runtime/portfolio-dashboard/data/analysis-history__2026__08__21-a.json": b"{\"a\":1}",
            "runtime/portfolio-dashboard/data/analysis-history-index.json": b"[]",
            "runtime/portfolio-dashboard/data/persistent-state-backup__strategy-brain__01.json": b"{\"p\":1}",
            "runtime/portfolio-dashboard/data/shared-knowledge__abc123.json": b"k",
            "runtime/portfolio-dashboard/data/strategy-brain.json": b"{\"sb\":1}",
            "runtime/portfolio-dashboard/data/events.json": b"[]",
            "runtime/portfolio-dashboard/data/events.json.gcsmeta": b"m2",
            "runtime/portfolio-dashboard/data/research__PORTFOLIO__01.json": b"r",
            "runtime/portfolio-dashboard/data/research-index.json": b"[]",
            "runtime/portfolio-dashboard/data/tracked-stocks__me__latest.json": b"[]",
            "runtime/portfolio-dashboard/data/tdcc-large-holder/w1.json": b"{}",
            "runtime/portfolio-dashboard/data/news-feed/n1.json": b"{}",
            "runtime/portfolio-dashboard/data/target-prices/tp1.json": b"{}",
            "runtime/portfolio-dashboard/data/analyst-reports/ar1.json": b"{}",
            "runtime/portfolio-dashboard/data/daily-events/de1.json": b"{}",
            "runtime/portfolio-dashboard/data/snapshot/sn1.json": b"{}",
            # Non-matching names that must NOT be misclassified as critical categories
            "runtime/portfolio-dashboard/data/snapshots-old/x.json": b"x",
            "runtime/portfolio-dashboard/data/researcher.json": b"y",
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
        receipt_ok: bool = True,
        run_dir: str = "2026-12-26-033000",
        pkg_ok: bool = True,
        pkg_uploaded: bool = True,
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
            "ok": receipt_ok,
            "run_dir": run_dir,
            "started_at": (started_at or self.started_at).isoformat(),
            "packages": [{"name": "pd-data", "sha256": receipt_sha, "ok": pkg_ok, "uploaded": pkg_uploaded}],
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

    def test_full_pass_real_flat_names_non_matching_and_trade_audit_zero_allowed(self):
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("same=24", proc.stdout)
        self.assertIn("in_backup_only=0", proc.stdout)
        self.assertIn("missing_before_start=0", proc.stdout)
        self.assertIn("mismatch_before_start=0", proc.stdout)
        self.assertIn("new_after_start=0", proc.stdout)
        self.assertIn("critical holdings.json: live=1 backed=2 not_backed=0 modified=0", proc.stdout)
        self.assertIn("critical holdings-backup: live=1 backed=1 not_backed=0 modified=0", proc.stdout)
        self.assertIn("critical persistent-state-backup: live=1 backed=1 not_backed=0 modified=0", proc.stdout)
        self.assertIn("critical shared-knowledge: live=1 backed=1 not_backed=0 modified=0", proc.stdout)
        self.assertIn("critical analysis-history: live=1 backed=2 not_backed=0 modified=0", proc.stdout)
        self.assertIn("critical research: live=1 backed=2 not_backed=0 modified=0", proc.stdout)
        self.assertIn("critical tracked-stocks: live=1 backed=1 not_backed=0 modified=0", proc.stdout)
        self.assertIn("critical events.json: live=1 backed=2 not_backed=0 modified=0", proc.stdout)
        self.assertIn("critical snapshot: live=1 backed=1 not_backed=0 modified=0", proc.stdout)
        # 18th category trade-audit may have live=0 without failing
        self.assertIn("critical trade-audit: live=0 backed=0 not_backed=0 modified=0", proc.stdout)
        self.assertEqual(proc.stdout.strip().splitlines()[-1], "PASS")
        self.assertNotIn("path [", proc.stdout)

    def test_non_matching_filenames_do_not_trigger_critical_failure(self):
        # snapshots-old/x.json and researcher.json are NOT critical categories
        self._put("runtime/portfolio-dashboard/data/snapshots-old/x.json", b"updated")
        self._put("runtime/portfolio-dashboard/data/researcher.json", b"updated2")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("modified_after_start=2", proc.stdout)
        self.assertEqual(proc.stdout.strip().splitlines()[-1], "PASS")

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

    def test_critical_modified_after_start_fails(self):
        # holdings.json modified after start must FAIL
        self._put("runtime/portfolio-dashboard/data/holdings.json", b"{\"updated\":true}")
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("modified_after_start=1", proc.stdout)
        self.assertIn("critical holdings.json: live=1 backed=2 not_backed=0 modified=1", proc.stdout)
        self.assertIn("關鍵類有新檔或改過(holdings.json)，再備份一次再比", proc.stdout)

    def test_trade_audit_new_or_modified_after_start_fails(self):
        # New trade-audit file after start -> FAIL
        ta = self._put("runtime/portfolio-dashboard/logs/trade-audit-2026-12.jsonl", b"{\"t\":1}\n")
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("critical trade-audit: live=1 backed=0 not_backed=1 modified=0", proc.stdout)
        self.assertIn("關鍵類有新檔或改過(trade-audit)，再備份一次再比", proc.stdout)
        # Backed trade-audit file modified after start -> FAIL
        self.entries.append({"path": "runtime/portfolio-dashboard/logs/trade-audit-2026-12.jsonl", "type": "file", "size": 8, "sha256": _sha256(b"{\"t\":1}\n")})
        self._write_meta()
        ta.write_bytes(b"{\"t\":2}\n")
        proc2 = self._run()
        self.assertEqual(proc2.returncode, 1)
        self.assertIn("critical trade-audit: live=1 backed=1 not_backed=0 modified=1", proc2.stdout)
        self.assertIn("關鍵類有新檔或改過(trade-audit)，再備份一次再比", proc2.stdout)

    def test_fail_critical_live_zero(self):
        (self.data / "tdcc-large-holder/w1.json").unlink()
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("關鍵類 live=0(tdcc-large-holder)", proc.stdout)

    def test_fail_bad_receipt_states(self):
        for label, kwargs in (
            ("receipt_ok_false", {"receipt_ok": False}),
            ("pkg_ok_false", {"pkg_ok": False}),
            ("pkg_uploaded_false", {"pkg_uploaded": False}),
            ("run_dir_failed", {"run_dir": "2026-12-26-033000-FAILED"}),
            ("run_dir_failed_n", {"run_dir": "2026-12-26-033000-FAILED-1"}),
            ("run_dir_running", {"run_dir": "2026-12-26-033000-RUNNING"}),
            ("sha_mismatch", {"receipt_sha": "b" * 64}),
        ):
            with self.subTest(case=label):
                self._write_meta(**kwargs)
                proc = self._run()
                self.assertEqual(proc.returncode, 1)
                self.assertIn("FAIL:", proc.stdout)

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
        self._put("runtime/portfolio-dashboard/data/token-note.txt", b"not-ignored", mtime=(self.started_at + timedelta(minutes=5)).timestamp())
        later_start = datetime.now(TAIPEI) + timedelta(seconds=1)
        self._write_meta(started_at=later_start)
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing_before_start=1", proc.stdout)
        self.assertIn("FAIL:", proc.stdout)

    def test_vanished_gone_non_critical_passes_but_critical_and_still_live_fail(self):
        # Non-critical vanished and gone from disk -> PASS with vanished_gone=1
        self._write_meta(vanished=["runtime/portfolio-dashboard/data/misc/temp.tmp"])
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("vanished_gone=1", proc.stdout)
        self.assertEqual(proc.stdout.strip().splitlines()[-1], "PASS")
        # Non-critical vanished but STILL live on disk -> FAIL (vanished_still_live=1)
        fp = self._put("runtime/portfolio-dashboard/data/misc/temp.tmp", b"still-here")
        try:
            proc2 = self._run()
            self.assertEqual(proc2.returncode, 1)
            self.assertIn("vanished_still_live=1", proc2.stdout)
        finally:
            fp.unlink()
        # Critical vanished even when gone from disk -> FAIL (vanished_critical=1)
        self._write_meta(vanished=["runtime/portfolio-dashboard/data/holdings-backup__gone.json"])
        proc3 = self._run()
        self.assertEqual(proc3.returncode, 1)
        self.assertIn("vanished_critical=1", proc3.stdout)

    def test_skipped_large_and_skipped_secrets_always_fail_distinct_reasons(self):
        for field, val in (
            ("skipped_large", [{"path": "runtime/portfolio-dashboard/data/misc/big.bin", "size": 99}]),
            ("skipped_secrets", [{"path": "runtime/portfolio-dashboard/logs/trade-audit-2027-01.jsonl", "kind": "k"}]),
        ):
            with self.subTest(field=field):
                path_str = val[0]["path"]
                fp = self._put(path_str, b"x")
                try:
                    self._write_meta(**{field: val})
                    proc = self._run()
                    self.assertEqual(proc.returncode, 1)
                    self.assertIn(f"{field}=1", proc.stdout)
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

    def test_fail_unbacked_dir_symlink(self):
        extra_dir = self.root / "extra_dir"
        extra_dir.mkdir()
        (self.data / "unbacked-link").symlink_to(extra_dir)
        later_start = datetime.now(TAIPEI) + timedelta(seconds=1)
        self._write_meta(started_at=later_start)
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing_before_start=1", proc.stdout)

    def test_disappeared_during_compare_non_critical_passes_critical_fails(self):
        sys.path.insert(0, str(HERE))
        import compare_live as cl  # noqa: E402
        from unittest.mock import patch
        import io
        orig_lstat = Path.lstat
        # Non-critical file disappears during compare -> PASS
        misc = self._put("runtime/portfolio-dashboard/data/misc/ephemeral.tmp", b"e")
        dropped = {"done": False}

        def drop_misc(self_path):
            if not dropped["done"] and self_path == misc:
                dropped["done"] = True
                misc.unlink()
                raise FileNotFoundError(2, "No such file", str(self_path))
            return orig_lstat(self_path)

        buf = io.StringIO()
        with patch.object(Path, "lstat", autospec=True, side_effect=drop_misc), patch.object(sys, "stdout", buf):
            rc = cl.compare(self.manifest_path, self.receipt_path, self.base)
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertIn("disappeared_during_compare=1", buf.getvalue())
        self.assertIn("walk_errors=0", buf.getvalue())
        # Critical file disappears during compare -> FAIL
        crit = self.data / "holdings-backup__2026-12-23.json"
        dropped2 = {"done": False}

        def drop_crit(self_path):
            if not dropped2["done"] and self_path == crit:
                dropped2["done"] = True
                raise FileNotFoundError(2, "No such file", str(self_path))
            return orig_lstat(self_path)

        buf2 = io.StringIO()
        with patch.object(Path, "lstat", autospec=True, side_effect=drop_crit), patch.object(sys, "stdout", buf2):
            rc2 = cl.compare(self.manifest_path, self.receipt_path, self.base)
        self.assertEqual(rc2, 1, buf2.getvalue())
        self.assertIn("比對途中關鍵類消失(1)", buf2.getvalue())

    def test_vanished_recreated_dir_fails(self):
        self._put("runtime/portfolio-dashboard/data/misc/rebuilt-dir/fresh.json", b"{\"new\":1}")
        self._write_meta(vanished=["runtime/portfolio-dashboard/data/misc/rebuilt-dir"])
        proc = self._run()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("vanished_still_live=1", proc.stdout)
        self.assertIn("missing_before_start=1", proc.stdout)
        self.assertIn("vanished_gone=0", proc.stdout)
        self.assertIn("FAIL:", proc.stdout)

    def test_fail_only_aux_files_remaining_and_aux_mod_still_fails(self):
        with self.subTest(case="events_only_gcsmeta"):
            ev = self.data / "events.json"
            bak = ev.read_bytes()
            ev.unlink()
            try:
                filtered = [e for e in self.entries if e["path"] != "runtime/portfolio-dashboard/data/events.json"]
                self._write_meta(entries=filtered)
                proc = self._run()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("critical events.json: live=0 ", proc.stdout)
                self.assertIn("關鍵類 live=0(events.json)", proc.stdout)
            finally:
                ev.write_bytes(bak)
                self._write_meta()
        with self.subTest(case="analysis_history_only_index"):
            ah = self.data / "analysis-history__2026__08__21-a.json"
            bak = ah.read_bytes()
            ah.unlink()
            try:
                filtered = [e for e in self.entries if e["path"] != "runtime/portfolio-dashboard/data/analysis-history__2026__08__21-a.json"]
                self._write_meta(entries=filtered)
                proc = self._run()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("critical analysis-history: live=0 ", proc.stdout)
                self.assertIn("關鍵類 live=0(analysis-history)", proc.stdout)
            finally:
                ah.write_bytes(bak)
                self._write_meta()
        with self.subTest(case="aux_gcsmeta_modified_after_start"):
            meta = self.data / "events.json.gcsmeta"
            bak = meta.read_bytes()
            meta.write_bytes(b"m2-changed")
            try:
                proc = self._run()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("modified=1", next(line for line in proc.stdout.splitlines() if line.startswith("critical events.json:")))
                self.assertIn("關鍵類有新檔或改過(events.json)，再備份一次再比", proc.stdout)
            finally:
                meta.write_bytes(bak)

    def test_fail_critical_symlink(self):
        with self.subTest(case="category_itself_is_symlink"):
            nf = self.data / "news-feed"
            n1 = nf / "n1.json"
            n1_bytes = n1.read_bytes()
            n1.unlink()
            nf.rmdir()
            ext_news = self.root / "ext-news"
            ext_news.mkdir()
            nf.symlink_to(ext_news)
            try:
                entries = [e for e in self.entries if e["path"] != "runtime/portfolio-dashboard/data/news-feed/n1.json"]
                entries.append({"path": "runtime/portfolio-dashboard/data/news-feed", "type": "symlink", "size": 0, "linkname": str(ext_news)})
                self._write_meta(entries=entries)
                proc = self._run()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("關鍵類含捷徑(news-feed=1)", proc.stdout)
            finally:
                nf.unlink()
                nf.mkdir()
                n1.write_bytes(n1_bytes)
                self._write_meta()
        with self.subTest(case="symlink_inside_category"):
            ext_file = self.root / "ext-tp.json"
            ext_file.write_bytes(b"{}")
            tp_link = self.data / "target-prices/tp-link.json"
            tp_link.symlink_to(ext_file)
            try:
                entries = list(self.entries) + [
                    {"path": "runtime/portfolio-dashboard/data/target-prices/tp-link.json", "type": "symlink", "size": 0, "linkname": str(ext_file)}
                ]
                self._write_meta(entries=entries)
                proc = self._run()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("關鍵類含捷徑(target-prices=1)", proc.stdout)
            finally:
                tp_link.unlink()
                self._write_meta()


if __name__ == "__main__":
    unittest.main()
