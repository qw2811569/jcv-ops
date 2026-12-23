#!/usr/bin/env python3
"""Exercise the report using only synthetic files under the worktree."""
from __future__ import annotations

import builtins
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ops_prod_check as check  # noqa: E402

NOW = datetime.fromisoformat("2026-12-14T12:00:00+08:00")
IDS = {"cd-puller", "prod-watch", "hygiene", "worker-stuck", "imap-backup", "imap-recovery-mount", "ssd-mount",
       "podcast-login", "ha-pending", "tool-cache", "transcripts", "main-ci-red", "deploy-drift",
       "podcast-drive-login", "prod-schedule-paths", "drive-backup"}
RUN = "20261213T232000+0800-abcd1234"
SHA = "a" * 40


def write(path, data, at=NOW):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    os.utime(path, (at.timestamp(), at.timestamp()))


class ProdCheckTests(unittest.TestCase):
    def setUp(self):
        base = HERE.parents[1] / ".tmp"
        base.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        p = self.paths = {key: self.root / key for key in check.PATHS}
        for key in ("ssd", "volumes", "receipts"):
            p[key].mkdir()
        self.recovery = p["volumes"] / "jcv-imap-recovery"
        self.recovery.mkdir()
        write(p["cd_log"], {"at_utc": "2026-12-14T04:00:00Z", "ok": True})
        write(p["cd_err"], "")
        write(p["receipts"] / "a.json", {"outcome": "DEPLOYED"})
        write(p["receipts"] / "b.json", {"outcome": "NO_CHANGE"})
        write(p["watch"], {"at_utc": NOW.isoformat()})
        write(p["watch_err"], "old", NOW - timedelta(days=8))
        write(p["hygiene"], {"last_complete_at_utc": NOW.isoformat(), "last_errors": []})
        write(p["worker"], {"updated_at_utc": NOW.isoformat()})
        write(p["mount_state"], {"updated_at_utc": "2026-12-14T04:00:00+00:00",
                                 "volumes": {"jcv_imap_recovery": {"mounted": True}}})
        write(p["imap"], json.dumps({"phase": "start", "runId": RUN}) + "\n" +
              json.dumps({"status": "RUN_OK", "runId": RUN}) + "\n")
        write(p["cd_state"], {"repos": {"org/jcv-ops": {"last_completed_sha": SHA}}})
        for key, filename in (("ha-pending", "ha_pending.py"), ("podcast-login", "set_podcast_password.py")):
            target = self.root / "releases" / key / SHA
            write(target / filename, "# synthetic")
            p[key].symlink_to(target)
        write(p["zshenv"], "# >>> jcv-tool-cache >>>\n")
        write(p["episodes"] / "ep99/published.mp3", "", NOW - timedelta(days=1))
        write(p["transcripts"] / "ep99.txt", "")
        for key in ("main-ci-red", "deploy-drift"):
            write(p[key], dict(status="ok", received_at=NOW.isoformat(), summary="MacBook",
                               consecutive_failures=0, interval_seconds=3300), NOW - timedelta(days=1))
        if "podcast_oauth" in p:
            write(p["podcast_oauth"], "{}", NOW - timedelta(days=1))
        if "launch_agents" in p:
            p["launch_agents"].mkdir(parents=True, exist_ok=True)
            sample_plist = plistlib.dumps({
                "Label": "local.jcv.sample",
                "ProgramArguments": ["/usr/bin/python3", "/Volumes/JCV-Projects/runtime/sample/run.py"],
                "WorkingDirectory": "/Volumes/JCV-Projects/runtime/sample",
            })
            (p["launch_agents"] / "local.jcv.sample.plist").write_bytes(sample_plist)
        if "drive_backup" in p:
            write(p["drive_backup"], {"finished_at": NOW.isoformat(), "ok": True})

    def items(self, now=NOW):
        return {i["id"]: i for i in check.report(self.paths, now)["items"]}

    def cli(self, now=NOW.isoformat(), paths=None):
        if paths is None:
            paths = json.dumps({k: str(v) for k, v in self.paths.items()})
        return subprocess.run(
            [sys.executable, "-I", "-B", str(HERE / "ops_prod_check.py"),
             "--paths", paths, "--now", now],
            cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            env={"HOME": str(self.root), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                 "LANG": "en_US.UTF-8", "TZ": "Asia/Taipei"},
        )

    def assert_contract(self, proc, now=NOW):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertLessEqual(len(proc.stdout), 65536)
        report = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(set(report), {"schema", "repo", "checked_at", "items"})
        self.assertEqual(report["schema"], "jcv.prod-check/v1")
        self.assertEqual(report["repo"], "jcv-ops")
        self.assertEqual(report["checked_at"], now.isoformat())
        items = report["items"]
        self.assertCountEqual([i["id"] for i in items], IDS)
        for i in items:
            self.assertEqual(set(i), {"id", "name", "status", "latest", "expected", "detail"})
            self.assertRegex(i["id"], r"^[a-z0-9-]{1,40}$")
            self.assertRegex(i["name"], r"[一-鿿]")
            self.assertLessEqual(len(i["name"]), 30)
            self.assertIn(i["status"], ("ok", "empty", "stale", "log_error"))
            for field in ("latest", "expected"):
                if i[field] is not None:
                    datetime.fromisoformat(i[field])
            self.assertIsInstance(i["detail"], str)
            self.assertLessEqual(len(i["detail"]), 200)
        return {i["id"]: i for i in items}

    def test_cli_contract_and_mount(self):
        items = self.assert_contract(self.cli())
        self.assertEqual(items.pop("imap-recovery-mount")["status"], "log_error")
        for key in items:
            self.assertEqual(items[key]["status"], "empty" if key == "ssd-mount" else "ok", key)
        # Both temp dirs live on one filesystem. Simulate only the two device numbers.
        with patch.object(Path, "stat", side_effect=[SimpleNamespace(st_dev=2), SimpleNamespace(st_dev=1)]):
            self.assertEqual(check.mount_check(self.paths["ssd"], self.paths["volumes"])["status"], "ok")

    def test_missing_files_and_bad_options(self):
        config = self.root / "paths.json"
        write(config, {k: str(self.root / "absent" / k) for k in self.paths})
        items = self.assert_contract(self.cli(paths=str(config)))
        self.assertEqual(items.pop("imap-recovery-mount")["status"], "log_error")
        db_item = items.pop("drive-backup")
        self.assertEqual(db_item["status"], "ok")
        self.assertIn("不適用", db_item["detail"])
        self.assertEqual({i["status"] for i in items.values()}, {"empty"})
        for proc in (self.cli(now="invalid"), self.cli(paths='{"bad_key":true}')):
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(proc.stdout)

    def test_cd_last_line_and_severity(self):
        p = self.paths
        for ok, minutes, status in ((True, 45, "ok"), (True, 46, "stale"), (False, 0, "stale"), (1, 0, "stale")):
            dt = NOW - timedelta(minutes=minutes)
            write(p["cd_log"], '{}\n' + json.dumps({"at_utc": dt.isoformat(), "ok": ok}) + '\n')
            self.assertEqual(self.items()["cd-puller"]["status"], status)
        write(p["cd_err"], "synthetic")
        self.assertEqual(self.items()["cd-puller"]["status"], "stale")
        write(p["cd_log"], "{broken")
        self.assertEqual(self.items()["cd-puller"]["status"], "empty")

    def test_error_logs_and_receipts(self):
        p = self.paths
        for key, err in (("prod-watch", "watch_err"), ("cd-puller", "cd_err")):
            write(p[err], "x", NOW - timedelta(days=7, seconds=1))
            self.assertEqual(self.items()[key]["status"], "ok")
            write(p[err], "x", NOW - timedelta(days=7))
            self.assertEqual(self.items()[key]["status"], "log_error")
            write(p[err], "")
            self.assertEqual(self.items()[key]["status"], "ok")
        failed = {"outcome": "FAILED", "component": "prod-watch"}
        write(p["receipts"] / "old.json", failed, NOW - timedelta(days=8))
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")
        write(p["receipts"] / "new.json", failed)
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("prod-watch", cd["detail"])
        write(p["receipts"] / "gate.json", {"outcome": "MANUAL_GATE", "repo": "org/jcv-ops"})
        self.assertIn("jcv-ops", self.items()["cd-puller"]["detail"])

    def test_receipt_recovery_uses_at_utc_even_when_failure_file_is_newer(self):
        receipts = self.paths["receipts"]
        for i, target in enumerate(({"component": "prod-watch"}, {"repo": "org/jcv-ops"})):
            write(receipts / f"failed-{i}.json",
                  dict(target, at_utc="2026-12-14T01:08:00Z", outcome="ROLLBACK_FAILED"))
            write(receipts / f"deployed-{i}.json",
                  dict(target, at_utc="2026-12-14T03:11:00Z", outcome="DEPLOYED"), NOW - timedelta(minutes=49))
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def test_receipt_failure_after_success(self):
        receipts = self.paths["receipts"]
        write(receipts / "a.json", dict(component="prod-watch", at_utc=NOW.isoformat(), outcome="FAILED"))
        write(receipts / "b.json", dict(component="prod-watch", at_utc="2026-12-14T03:00:00Z", outcome="DEPLOYED"))
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("prod-watch", cd["detail"])

    def test_receipt_no_change_clears_only_its_component(self):
        receipts = self.paths["receipts"]
        for name in ("prod-watch", "ha-pending"):
            write(receipts / f"{name}.json", dict(component=name, at_utc="2026-12-14T01:00:00Z", outcome="FAILED"))
        write(receipts / "ok.json", dict(component="ha-pending", at_utc=NOW.isoformat(), outcome="NO_CHANGE"))
        self.assertEqual(check.receipt_errors(receipts, NOW - timedelta(days=7), NOW), ["換版收據異常 prod-watch"])

    def test_receipt_bad_time_or_tied_failure_still_alerts(self):
        receipts = self.paths["receipts"]
        write(receipts / "ok.json", dict(component="prod-watch", at_utc=NOW.isoformat(), outcome="DEPLOYED"))
        for at in ("invalid", NOW.isoformat()):
            with self.subTest(at=at):
                write(receipts / "failed.json", dict(component="prod-watch", at_utc=at, outcome="FAILED"))
                self.assertEqual(check.receipt_errors(receipts, NOW - timedelta(days=7), NOW), ["換版收據異常 prod-watch"])

    def test_receipt_repo_gate_cleared_by_component_deploy(self):
        receipts = self.paths["receipts"]
        repo = "org/jcv-ops"
        write(receipts / "gate.json", dict(repo=repo, at_utc="2026-12-14T02:38:21Z", outcome="MANUAL_GATE"))
        write(receipts / "ok.json", dict(repo=repo, component="prod-watch",
                                         at_utc=NOW.isoformat(), outcome="DEPLOYED"))
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def test_receipt_repo_gate_needs_newer_success_in_same_repo(self):
        receipts = self.paths["receipts"]
        write(receipts / "gate.json", dict(repo="org/jcv-ops", at_utc="2026-12-14T02:38:21Z", outcome="MANUAL_GATE"))
        self.assertIn("換版收據異常 jcv-ops", self.items()["cd-puller"]["detail"])
        write(receipts / "old.json", dict(repo="org/jcv-ops", component="prod-watch",
                                          at_utc="2026-12-14T02:00:00Z", outcome="DEPLOYED"))
        write(receipts / "other.json", dict(repo="other/jcv-ops", at_utc=NOW.isoformat(), outcome="NO_CHANGE"))
        self.assertIn("換版收據異常 jcv-ops", self.items()["cd-puller"]["detail"])

    def test_receipt_repo_gate_wins_tie_with_component_success(self):
        receipts = self.paths["receipts"]
        repo = "org/jcv-ops"
        write(receipts / "gate.json", dict(repo=repo, at_utc=NOW.isoformat(), outcome="MANUAL_GATE"))
        write(receipts / "ok.json", dict(repo=repo, component="prod-watch",
                                         at_utc="2026-12-14T04:00:00Z", outcome="DEPLOYED"))
        self.assertIn("換版收據異常 jcv-ops", self.items()["cd-puller"]["detail"])

    def cd_run(self, status, at, repo="org/jcv-ops", **extra):
        write(self.paths["cd_log"], dict({"at_utc": at, "ok": True, "repos": [{"repo": repo, "status": status}]}, **extra))

    def test_receipt_repo_gate_cleared_by_later_run_without_receipt(self):
        write(self.paths["receipts"] / "gate.json",
              dict(repo="org/jcv-ops", at_utc="2026-12-14T02:38:21Z", outcome="MANUAL_GATE"))
        for status in ("NO_MATCHING_COMPONENTS", "NO_CHANGE"):
            with self.subTest(status=status):
                self.cd_run(status, "2026-12-14T03:55:00Z")
                self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def test_receipt_repo_gate_kept_when_the_run_does_not_prove_it_passed(self):
        write(self.paths["receipts"] / "gate.json",
              dict(repo="org/jcv-ops", at_utc="2026-12-14T03:50:00Z", outcome="MANUAL_GATE"))
        later = "2026-12-14T03:55:00Z"
        for name, args, extra in (
            ("still gated", ("MANUAL_GATE", later), {}),
            ("waiting for CI", ("WAIT_CI", later), {}),
            ("run before the gate", ("NO_CHANGE", "2026-12-14T03:45:00Z"), {}),
            ("run at the same second", ("NO_CHANGE", "2026-12-14T03:50:00Z"), {}),
            ("run from the future", ("NO_CHANGE", "2026-12-14T04:05:01Z"), {}),
            ("other repo", ("NO_CHANGE", later, "other/jcv-ops"), {}),
            ("dry run", ("NO_CHANGE", later), {"dry_run": True}),
            ("failed run", ("NO_CHANGE", later), {"ok": False}),
            ("broken repos field", ("NO_CHANGE", later), {"repos": ["org/jcv-ops", None, {"repo": ["x"], "status": []}]}),
            ("repos is not a list", ("NO_CHANGE", later), {"repos": "org/jcv-ops"}),
        ):
            with self.subTest(name):
                self.cd_run(*args, **extra)
                self.assertIn("換版收據異常 jcv-ops", self.items()["cd-puller"]["detail"])

    def test_receipt_later_run_does_not_hide_component_failure(self):
        write(self.paths["receipts"] / "bad.json",
              dict(repo="org/jcv-ops", component="prod-watch", at_utc="2026-12-14T02:00:00Z", outcome="FAILED"))
        self.cd_run("NO_CHANGE", "2026-12-14T03:55:00Z")
        self.assertIn("換版收據異常 prod-watch", self.items()["cd-puller"]["detail"])

    def test_receipt_unnamed_success_cannot_clear_failures(self):
        receipts = self.paths["receipts"]
        write(receipts / "bad.json", dict(component="Bad", at_utc="2026-12-14T02:00:00Z", outcome="FAILED"))
        write(receipts / "gate.json", dict(repo="org/jcv-ops", at_utc="2026-12-14T02:38:21Z", outcome="MANUAL_GATE"))
        write(receipts / "unknown.json", dict(at_utc=NOW.isoformat(), outcome="DEPLOYED"))
        write(receipts / "invalid.json", dict(repo="org/jcv-ops", component="Other",
                                              at_utc=NOW.isoformat(), outcome="NO_CHANGE"))
        self.assertIn("換版收據異常 jcv-ops、未標明元件", self.items()["cd-puller"]["detail"])

    def test_receipt_same_component_in_different_repos(self):
        receipts = self.paths["receipts"]
        write(receipts / "bad.json", dict(repo="org/jcv-ops", component="prod-watch",
                                          at_utc="2026-12-14T02:00:00Z", outcome="FAILED"))
        for repo in ("other/jcv-ops", None, ["invalid"]):
            with self.subTest(repo=repo):
                write(receipts / "ok.json", dict(repo=repo, component="prod-watch",
                                                 at_utc=NOW.isoformat(), outcome="DEPLOYED"))
                self.assertIn("換版收據異常 prod-watch", self.items()["cd-puller"]["detail"])

    def test_receipt_repo_recovery_does_not_hide_component_failure(self):
        receipts = self.paths["receipts"]
        repo = "org/jcv-ops"
        write(receipts / "gate.json", dict(repo=repo, at_utc="2026-12-14T02:38:21Z", outcome="MANUAL_GATE"))
        write(receipts / "ok.json", dict(repo=repo, component="ha-pending",
                                         at_utc="2026-12-14T03:00:00Z", outcome="NO_CHANGE"))
        write(receipts / "bad.json", dict(repo=repo, component="prod-watch",
                                          at_utc=NOW.isoformat(), outcome="FAILED"))
        self.assertIn("prod-watch", self.items()["cd-puller"]["detail"])
        write(receipts / "ok.json", dict(repo=repo, component="ha-pending",
                                         at_utc=(NOW + timedelta(seconds=1)).isoformat(), outcome="NO_CHANGE"))
        self.assertEqual(check.receipt_errors(receipts, NOW - timedelta(days=7), NOW), ["換版收據異常 prod-watch"])

    def test_receipt_future_success_cannot_clear_component_or_repo(self):
        receipts = self.paths["receipts"]
        repo = "org/jcv-ops"
        write(receipts / "gate.json", dict(repo=repo, at_utc="2026-12-14T02:38:21Z", outcome="MANUAL_GATE"))
        write(receipts / "bad.json", dict(repo=repo, component="prod-watch",
                                          at_utc=NOW.isoformat(), outcome="FAILED"))
        write(receipts / "future.json", dict(repo=repo, component="prod-watch", outcome="DEPLOYED",
                                             at_utc=(NOW + timedelta(minutes=5, seconds=1)).isoformat()))
        self.assertIn("換版收據異常 jcv-ops、prod-watch", self.items()["cd-puller"]["detail"])
        write(receipts / "future.json", dict(repo=repo, component="prod-watch", outcome="DEPLOYED",
                                             at_utc=(NOW + timedelta(minutes=5)).isoformat()))
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def test_state_ages_and_hygiene_errors(self):
        for key, src, field, minutes in (("prod-watch", "watch", "at_utc", 45),
                                         ("hygiene", "hygiene", "last_complete_at_utc", 780),
                                         ("worker-stuck", "worker", "updated_at_utc", 45)):
            for seconds, expected in ((0, "ok"), (1, "stale")):
                write(self.paths[src], {field: (NOW - timedelta(minutes=minutes, seconds=seconds)).isoformat()})
                self.assertEqual(self.items()[key]["status"], expected)
        write(self.paths["hygiene"], {"last_complete_at_utc": NOW.isoformat(), "last_errors": ["example"]})
        self.assertEqual(self.items()["hygiene"]["status"], "log_error")

    def test_hygiene_timeout_detail_even_before_expiry_and_with_legacy_state(self):
        root = "/Volumes/JCV-Projects/tmp"
        state = {"last_timed_out": True, "last_timeout_root": root, "consecutive_timeouts": 3}
        for age, status in ((None, "empty"), (14, "stale"), (6, "log_error")):
            if age is not None:
                state["last_complete_at_utc"] = (NOW - timedelta(hours=age)).isoformat()
            write(self.paths["hygiene"], state)
            result = self.items()["hygiene"]
            self.assertEqual(result["status"], status)
            self.assertIn(f"掃描逾時（根：{root}）", result["detail"])
            self.assertIn("連續 3 次", result["detail"])
        first = dict(state, consecutive_timeouts=1, temp_progress={"0": {"after": "a"}})
        write(self.paths["hygiene"], first)
        result = self.items()["hygiene"]
        self.assertEqual(result["status"], "ok")
        self.assertIn(f"掃描逾時（根：{root}），下輪續掃", result["detail"])
        write(self.paths["hygiene"], dict(first, consecutive_timeouts=2))
        self.assertEqual(self.items()["hygiene"]["status"], "log_error")
        write(self.paths["hygiene"], {"last_timed_out": True, "last_report": {"temp": {"roots": [
            {"path": "/other"}, {"timed_out": True, "path": root, "top5": [{"name": "private"}]},
        ]}}})
        detail = self.items()["hygiene"]["detail"]
        self.assertIn(f"掃描逾時（根：{root}）", detail)
        self.assertNotIn("private", detail)
        write(self.paths["hygiene"], {"last_timed_out": True, "last_report": None})
        self.assertIn("掃描逾時（根：未知）", self.items()["hygiene"]["detail"])
        write(self.paths["hygiene"], dict(state, last_timed_out=False))
        self.assertEqual(self.items()["hygiene"]["status"], "ok")

    def test_no_raw_input_in_details(self):
        bad = "https://example.invalid/?private=sample"
        write(self.paths["hygiene"], {"last_complete_at_utc": NOW.isoformat(), "last_errors": [bad],
                                      "last_timed_out": True, "last_timeout_root": bad})
        write(self.paths["cd_err"], bad)
        write(self.paths["receipts"] / "bad.json", {"component": bad, "outcome": bad})
        for n in range(20):
            write(self.paths["receipts"] / f"{n}.json", {"component": f"sample-component-{n}", "outcome": "FAIL"})
        proc = self.cli()
        self.assert_contract(proc)
        self.assertNotIn(b"private", proc.stdout)

    def test_imap_recovery_mounted_despite_old_conflicting_or_missing_state(self):
        original = Path.lstat

        def mounted(path):
            info = original(path)
            if path == self.recovery:
                return SimpleNamespace(st_dev=info.st_dev + 1, st_mode=info.st_mode)
            return info

        path = self.paths["mount_state"]
        for age in (3, 0, None):
            with self.subTest(age=age):
                if age is None:
                    path.unlink()
                else:
                    write(path, {"updated_at_utc": (NOW - timedelta(days=age)).isoformat(),
                                 "volumes": {"jcv_imap_recovery": {"mounted": False}}})
                with patch.object(Path, "lstat", mounted):
                    result = self.items()["imap-recovery-mount"]
                self.assertEqual(result["status"], "ok")
                self.assertIsNone(result["expected"])

    def test_imap_recovery_unmounted_cli(self):
        def assert_unmounted():
            result = self.assert_contract(self.cli())["imap-recovery-mount"]
            self.assertEqual(result["status"], "log_error")
            self.assertEqual(result["detail"], "加密卷沒掛，帳本備份會停；要本人用密碼掛上")

        assert_unmounted()  # Same device despite a fresh "mounted" snapshot.
        self.recovery.rmdir()
        assert_unmounted()
        self.paths["mount_state"].unlink()
        assert_unmounted()

    def test_imap_schedule_cli(self):
        yesterday = "2026-12-13T23:20:00+08:00"
        evening = "2026-12-14T17:05:00+08:00"
        night = "2026-12-14T23:20:00+08:00"
        for time, due in (("00:00:00", yesterday), ("17:04:59", yesterday), ("17:05:01", yesterday),
                          ("17:44:59", yesterday), ("17:45:00", evening), ("23:19:59", evening),
                          ("23:20:01", evening), ("23:59:59", evening), ("00:00:00", night)):
            date = "2026-12-15" if due == night else "2026-12-14"
            now = datetime.fromisoformat(f"{date}T{time}+08:00")
            with self.subTest(now=now):
                imap = self.assert_contract(self.cli(now.isoformat()), now)["imap-backup"]
                self.assertEqual(imap["expected"], due)
                self.assertEqual(imap["latest"], yesterday)
                self.assertEqual(imap["status"], "ok" if due == yesterday else "stale")

    def test_imap_final_status_and_timezone(self):
        path = self.paths["imap"]
        new = "20261214T040000+0000-98765432"
        def append(event):
            with path.open("a") as stream:
                print(json.dumps(event), file=stream)
            return self.items()["imap-backup"]

        # Failures before allocating a runId must not overwrite a previous RUN_OK.
        self.assertEqual(append({"status": "FAILED", "reasonCode": "overlap_refused"})["status"], "ok")
        for event in ({"phase": "start"}, {"status": "EXPORTED"}, {"status": "SEALED"}):
            imap = append(dict(event, runId=new))
            self.assertEqual(imap["status"], "log_error")
            self.assertIn("可能仍在執行", imap["detail"])
        failed = append({"status": "FAILED", "reasonCode": "push_failed"})
        self.assertEqual(failed["status"], "log_error")
        self.assertIn("最後一輪失敗", failed["detail"])
        self.assertNotIn("可能仍在執行", failed["detail"])
        self.assertEqual(failed["latest"], "2026-12-13T23:20:00+08:00")
        retry = "20261214T040000+0000-abcdabcd"
        append({"phase": "start", "runId": retry})
        success = append({"status": "RUN_OK", "runId": retry})
        self.assertEqual(success["status"], "ok")
        self.assertEqual(success["latest"], NOW.isoformat())

    def test_releases_and_tool_cache(self):
        write(self.paths["cd_state"], {"repos": {"org/jcv-ops": {"last_completed_sha": "b" * 40}}})
        for key in ("podcast-login", "ha-pending"):
            i = self.items()[key]
            self.assertEqual(i["status"], "ok")
            self.assertIn("不同", i["detail"])
            current = self.paths[key]
            (current / check.PROGRAMS[key]).unlink()
            self.assertEqual(self.items()[key]["status"], "empty")
            current.resolve().rmdir()
            self.assertEqual(self.items()[key]["status"], "empty")
        write(self.paths["zshenv"], "# no marker")
        self.assertEqual(self.items()["tool-cache"]["status"], "empty")

    def test_latest_published_numeric_episode_without_reading_audio(self):
        p = self.paths
        write(p["episodes"] / "ep101/draft", "")
        previous = self.items()["transcripts"]
        self.assertEqual(previous["status"], "ok")
        self.assertIn("ep99", previous["detail"])
        self.assertIn("無法確認 MacBook 排程", previous["detail"])
        audio = p["episodes"] / "ep100/published.mp3"
        write(audio, "", NOW - timedelta(hours=6))
        with patch.object(Path, "open", side_effect=AssertionError("metadata only")):
            exact = check.transcript_check(p["episodes"], p["transcripts"], NOW)
            late = check.transcript_check(p["episodes"], p["transcripts"], NOW + timedelta(seconds=1))
        self.assertEqual(exact["status"], "ok")
        self.assertEqual(late["status"], "stale")
        self.assertIn("ep100", late["detail"])
        write(p["transcripts"] / "ep100.txt", "")
        self.assertEqual(self.items(NOW + timedelta(days=1))["transcripts"]["status"], "ok")

    def test_monitor_latest_receipt_ignores_mtime(self):
        for key in ("main-ci-red", "deploy-drift"):
            self.assertEqual(self.items(NOW + timedelta(hours=2))[key]["status"], "ok")
            i = self.items(NOW + timedelta(hours=2, seconds=1))[key]
            self.assertEqual(i["status"], "stale")
            self.assertEqual(i["latest"], NOW.isoformat())
            self.assertIn("MacBook", i["detail"])

    def test_podcast_drive_login_boundaries_missing_and_never_reads_content(self):
        oauth = self.paths["podcast_oauth"]
        oauth.parent.mkdir(parents=True, exist_ok=True)
        raw_secret = b"\xff\xfe{secret=do_not_read"
        oauth.write_bytes(raw_secret)

        def _set_mtime(dt):
            os.utime(oauth, (dt.timestamp(), dt.timestamp()))

        def _forbid(*_args, **_kwargs):
            raise AssertionError("must not read oauth.json")

        for delta, expected_status, verb in (
            (timedelta(days=5) - timedelta(seconds=1), "ok", "將於"),
            (timedelta(days=5), "stale", "將於"),
            (timedelta(days=6), "stale", "將於"),
            (timedelta(days=8), "stale", "已於"),
        ):
            modified = NOW - delta
            expiry = modified + timedelta(days=7)
            _set_mtime(modified)
            with self.subTest(delta=delta):
                with patch.object(Path, "open", _forbid), \
                        patch.object(Path, "read_bytes", _forbid), \
                        patch.object(Path, "read_text", _forbid), \
                        patch.object(builtins, "open", _forbid):
                    result = check.podcast_drive_login_check(oauth, NOW)
                self.assertEqual(result["id"], "podcast-drive-login")
                self.assertEqual(result["status"], expected_status)
                self.assertEqual(result["latest"], modified.isoformat())
                self.assertIn(expiry.isoformat(), result["detail"])
                self.assertIn(verb, result["detail"])
                self.assertNotIn("do_not_read", json.dumps(result, ensure_ascii=False))

        # CLI must also never expose file content
        proc = self.cli()
        items = self.assert_contract(proc)
        self.assertNotIn(b"do_not_read", proc.stdout)
        self.assertEqual(items["podcast-drive-login"]["status"], "stale")

        # Unrepresentable mtime
        with patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_mtime=1e20)):
            bad_mtime = check.podcast_drive_login_check(oauth, NOW)
        self.assertEqual(bad_mtime["status"], "empty")

        # Missing file
        oauth.unlink()
        missing_res = check.podcast_drive_login_check(oauth, NOW)
        self.assertEqual(missing_res["status"], "empty")
        self.assertIn("找不到", missing_res["detail"])

        # Non-regular file: directory and symlink
        oauth.mkdir()
        dir_res = check.podcast_drive_login_check(oauth, NOW)
        self.assertEqual(dir_res["status"], "empty")
        self.assertIn("不是一般檔案", dir_res["detail"])
        oauth.rmdir()
        real_target = self.root / "real-oauth.json"
        write(real_target, "{}")
        oauth.symlink_to(real_target)
        link_res = check.podcast_drive_login_check(oauth, NOW)
        self.assertEqual(link_res["status"], "empty")
        self.assertIn("不是一般檔案", link_res["detail"])

    def test_prod_schedule_paths_boundaries_exceptions_corrupt_and_no_env_leak(self):
        la = self.paths["launch_agents"]
        env_secret = "synthetic_env_secret_xyz"

        def _write_plist(filename, payload):
            data = payload if isinstance(payload, bytes) else plistlib.dumps(payload)
            (la / filename).write_bytes(data)

        def _clear_la():
            for child in list(la.iterdir()):
                if child.is_dir() and not child.is_symlink():
                    for sub in child.iterdir():
                        sub.unlink()
                    child.rmdir()
                else:
                    child.unlink()

        # Normal cases, non-matching substrings, known Canva parse exception, and secret env var
        _write_plist("local.jcv.course.plist", {
            "Label": "local.jcv.course",
            "ProgramArguments": [
                "/usr/bin/node",
                "/Volumes/JCV-Projects/runtime/course/run.mjs",
                "--config",
                "/Users/example/app/jcv-course-site/etc/site-install.json",
                "--other",
                "/Volumes/JCV-Projects/app2/run.py",
                "/Volumes/JCV-Projects/runtime/app/run.py",
                "foo.worktrees.bak",
            ],
            "WorkingDirectory": "/Volumes/JCV-Projects/runtime/course",
            "EnvironmentVariables": {"API_TOKEN": env_secret},
        })
        _write_plist("com.canva.availability-check-agent.plist", b"not-valid-xml-plist")
        proc = self.cli()
        items = self.assert_contract(proc)
        self.assertEqual(items["prod-schedule-paths"]["status"], "ok")
        self.assertNotIn(env_secret.encode("utf-8"), proc.stdout)

        # Forbidden paths in ProgramArguments and WorkingDirectory
        bad_cases = (
            ("arg-app", {"Label": "local.jcv.bad-arg-app",
                         "ProgramArguments": ["/usr/bin/python3", "/Volumes/JCV-Projects/app/jcv-ops/x.py"],
                         "EnvironmentVariables": {"API_TOKEN": env_secret}},
             "/Volumes/JCV-Projects/app/jcv-ops/x.py"),
            ("arg-exact-app", {"Label": "local.jcv.bad-exact-app",
                               "ProgramArguments": ["/usr/bin/env", "/Volumes/JCV-Projects/app"],
                               "EnvironmentVariables": {"API_TOKEN": env_secret}},
             "/Volumes/JCV-Projects/app"),
            ("arg-eq-app", {"Label": "local.jcv.bad-eq-app",
                            "ProgramArguments": ["/usr/bin/python3", "--root=/Volumes/JCV-Projects/app/x"],
                            "EnvironmentVariables": {"API_TOKEN": env_secret}},
             "/Volumes/JCV-Projects/app/x"),
            ("arg-colon-app", {"Label": "local.jcv.bad-colon-app",
                               "ProgramArguments": ["/usr/bin/env", "PATH=/usr/bin:/Volumes/JCV-Projects/app/x/bin"],
                               "EnvironmentVariables": {"API_TOKEN": env_secret}},
             "/Volumes/JCV-Projects/app/x/bin"),
            ("arg-wt", {"Label": "local.jcv.bad-arg-wt",
                        "ProgramArguments": ["/bin/sh", "/any/dir/.worktrees/t1/run.sh"],
                        "EnvironmentVariables": {"API_TOKEN": env_secret}},
             "/any/dir/.worktrees/t1/run.sh"),
            ("wd-app", {"Label": "local.jcv.bad-wd-app",
                        "ProgramArguments": ["/usr/bin/python3", "/Volumes/JCV-Projects/runtime/ok.py"],
                        "WorkingDirectory": "/Volumes/JCV-Projects/app/repo",
                        "EnvironmentVariables": {"API_TOKEN": env_secret}},
             "/Volumes/JCV-Projects/app/repo"),
            ("wd-wt", {"Label": "local.jcv.bad-wd-wt",
                       "ProgramArguments": ["/usr/bin/python3", "/Volumes/JCV-Projects/runtime/ok.py"],
                       "WorkingDirectory": "/tmp/.worktrees/t2",
                       "EnvironmentVariables": {"API_TOKEN": env_secret}},
             "/tmp/.worktrees/t2"),
        )
        for name, payload, expected_path in bad_cases:
            with self.subTest(case=name):
                _clear_la()
                _write_plist(f"{name}.plist", payload)
                proc = self.cli()
                items = self.assert_contract(proc)
                res = items["prod-schedule-paths"]
                self.assertEqual(res["status"], "log_error")
                self.assertIn(payload["Label"], res["detail"])
                self.assertIn(expected_path, res["detail"])
                self.assertNotIn(env_secret, res["detail"])
                self.assertNotIn(env_secret.encode("utf-8"), proc.stdout)

        # Exception list skips flagged label
        _clear_la()
        _write_plist("local.jcv.exempt.plist", {
            "Label": "local.jcv.exempt",
            "ProgramArguments": ["/usr/bin/python3", "/Volumes/JCV-Projects/app/jcv-ops/x.py"],
        })
        with patch.dict(check.SCHEDULE_PATH_EXCEPTIONS, {"local.jcv.exempt": "test reason"}):
            self.assertEqual(check.prod_schedule_paths_check(la)["status"], "ok")

        # Symlinked plist pointing into /Volumes/JCV-Projects/app/
        _clear_la()
        symlink_target = Path("/Volumes/JCV-Projects/app/repo/job.plist")
        (la / "local.jcv.symlinked.plist").symlink_to(symlink_target)
        sym_res = check.prod_schedule_paths_check(la)
        self.assertEqual(sym_res["status"], "log_error")
        self.assertIn("local.jcv.symlinked", sym_res["detail"])
        self.assertIn("/Volumes/JCV-Projects/app/repo/job.plist", sym_res["detail"])

        # RecursionError from plistlib.load is caught as log_error
        _clear_la()
        _write_plist("deep.plist", {"Label": "local.jcv.deep"})
        with patch.object(check.plistlib, "load", side_effect=RecursionError("too deep")):
            rec_res = check.prod_schedule_paths_check(la)
        self.assertEqual(rec_res["status"], "log_error")
        self.assertIn("deep.plist", rec_res["detail"])

        # Corrupt XML plist (not in SCHEDULE_PARSE_EXCEPTIONS)
        _clear_la()
        _write_plist("broken.plist", b"<plist><broken")
        broken_res = check.prod_schedule_paths_check(la)
        self.assertEqual(broken_res["status"], "log_error")
        self.assertIn("broken.plist", broken_res["detail"])

        # Non-dict plist root
        _clear_la()
        _write_plist("array.plist", plistlib.dumps(["not", "a", "dict"]))
        arr_res = check.prod_schedule_paths_check(la)
        self.assertEqual(arr_res["status"], "log_error")
        self.assertIn("array.plist", arr_res["detail"])

        # Invalid ProgramArguments type
        _clear_la()
        _write_plist("badtype.plist", {"Label": "local.jcv.badtype", "ProgramArguments": "not-a-list"})
        bt_res = check.prod_schedule_paths_check(la)
        self.assertEqual(bt_res["status"], "log_error")
        self.assertIn("badtype.plist", bt_res["detail"])

        # Empty LaunchAgents dir
        _clear_la()
        self.assertEqual(check.prod_schedule_paths_check(la)["status"], "empty")

        # Missing LaunchAgents dir
        la.rmdir()
        self.assertEqual(check.prod_schedule_paths_check(la)["status"], "empty")

    def test_podcast_drive_login_future_mtime(self):
        oauth = self.paths["podcast_oauth"]
        oauth.parent.mkdir(parents=True, exist_ok=True)
        oauth.write_text("{}", encoding="utf-8")

        # Exact +5m boundary is still ok
        at_5m = NOW + timedelta(minutes=5)
        os.utime(oauth, (at_5m.timestamp(), at_5m.timestamp()))
        res_ok = check.podcast_drive_login_check(oauth, NOW)
        self.assertEqual(res_ok["status"], "ok")

        # +5m1s is abnormal (log_error)
        at_5m1s = NOW + timedelta(minutes=5, seconds=1)
        os.utime(oauth, (at_5m1s.timestamp(), at_5m1s.timestamp()))
        res_future = check.podcast_drive_login_check(oauth, NOW)
        self.assertEqual(res_future["status"], "log_error")
        self.assertIn("未來", res_future["detail"])

    def test_prod_schedule_paths_round2_realpath_normpath_program_and_multieq(self):
        la = self.paths["launch_agents"]

        def _clear_la():
            for child in list(la.iterdir()):
                child.unlink()

        def _write_plist(filename, payload):
            (la / filename).write_bytes(plistlib.dumps(payload))

        # 1. Symlink ("current") pointing into a real .worktrees directory.
        # Use a temp dir outside the checkout so the raw path has no /app/ or .worktrees/.
        with tempfile.TemporaryDirectory(prefix="jo52-link-") as ext_tmp:
            ext_root = Path(ext_tmp)
            wt_dir = ext_root / ".worktrees" / "t1"
            wt_dir.mkdir(parents=True)
            (wt_dir / "run.py").write_text("# synthetic\n", encoding="utf-8")
            current_link = ext_root / "current"
            current_link.symlink_to(wt_dir)

            _clear_la()
            _write_plist("local.jcv.via-link.plist", {
                "Label": "local.jcv.via-link",
                "ProgramArguments": ["/usr/bin/python3", str(current_link / "run.py")],
            })
            res_link = check.prod_schedule_paths_check(la)
            self.assertEqual(res_link["status"], "log_error")
            self.assertIn("local.jcv.via-link", res_link["detail"])
            self.assertIn(".worktrees/t1/run.py", res_link["detail"])

            # Symlink pointing into /Volumes/JCV-Projects/app/...
            app_link = ext_root / "app-current"
            app_link.symlink_to("/Volumes/JCV-Projects/app/jcv-ops")
            _clear_la()
            _write_plist("local.jcv.via-app-link.plist", {
                "Label": "local.jcv.via-app-link",
                "ProgramArguments": ["/usr/bin/python3", str(app_link / "run.py")],
            })
            res_app_link = check.prod_schedule_paths_check(la)
            self.assertEqual(res_app_link["status"], "log_error")
            self.assertIn("local.jcv.via-app-link", res_app_link["detail"])
            self.assertIn("/Volumes/JCV-Projects/app/jcv-ops/run.py", res_app_link["detail"])

        # 2. Normalization of .. and //
        for name, arg, expected in (
            ("dotdot-app", "/Volumes/JCV-Projects/runtime/../app/jcv-ops/run.py", "/Volumes/JCV-Projects/app/jcv-ops/run.py"),
            ("double-slash-app", "//Volumes/JCV-Projects//app///jcv-ops/run.py", "/Volumes/JCV-Projects/app/jcv-ops/run.py"),
            ("norm-wt", "/opt/runtime/x/..//.worktrees/t1/run.sh", "/opt/runtime/.worktrees/t1/run.sh"),
            ("multi-eq", "--set=ROOT=/Volumes/JCV-Projects/app/jcv-ops/run.py", "/Volumes/JCV-Projects/app/jcv-ops/run.py"),
        ):
            with self.subTest(case=name):
                _clear_la()
                _write_plist(f"{name}.plist", {
                    "Label": f"local.jcv.{name}",
                    "ProgramArguments": ["/usr/bin/python3", arg],
                })
                res = check.prod_schedule_paths_check(la)
                self.assertEqual(res["status"], "log_error")
                self.assertIn(f"local.jcv.{name}", res["detail"])
                self.assertIn(expected, res["detail"])

        # 3. Program-only plist (no ProgramArguments) and invalid Program type
        _clear_la()
        _write_plist("prog-only.plist", {
            "Label": "local.jcv.prog-only",
            "Program": "/Volumes/JCV-Projects/app/jcv-ops/run.sh",
        })
        res_prog = check.prod_schedule_paths_check(la)
        self.assertEqual(res_prog["status"], "log_error")
        self.assertIn("local.jcv.prog-only", res_prog["detail"])
        self.assertIn("/Volumes/JCV-Projects/app/jcv-ops/run.sh", res_prog["detail"])

        _clear_la()
        _write_plist("bad-prog.plist", {"Label": "local.jcv.bad-prog", "Program": 123})
        res_bad_prog = check.prod_schedule_paths_check(la)
        self.assertEqual(res_bad_prog["status"], "log_error")
        self.assertIn("bad-prog.plist", res_bad_prog["detail"])

    def test_drive_backup_check_states(self):
        rec = self.root / "db-last.json"
        la = self.root / "db-la"
        la.mkdir()
        # Neither plist nor receipt -> not applicable (ok)
        res = check.drive_backup_check(rec, la, NOW)
        self.assertEqual(res["status"], "ok")
        self.assertIn("不適用", res["detail"])
        # Plist installed, no receipt -> empty
        plist_path = la / check.DRIVE_BACKUP_PLIST
        write(plist_path, "stub")
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "empty")
        # Symlink or corrupt receipt -> empty
        rec.symlink_to(self.root / "missing-target")
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "empty")
        rec.unlink()
        write(rec, "{broken")
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "empty")
        # Future timestamp (> 5m) -> log_error
        write(rec, {"finished_at": (NOW + timedelta(minutes=6)).isoformat(), "ok": True})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "log_error")
        # Exactly 8 days -> ok; 8 days + 1s -> stale
        write(rec, {"finished_at": (NOW - timedelta(days=8)).isoformat(), "ok": True})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "ok")
        write(rec, {"finished_at": (NOW - timedelta(days=8, seconds=1)).isoformat(), "ok": True})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "stale")
        # Failed run (with failed package names) -> log_error
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": False,
            "packages": [{"name": "pd-data", "ok": False}, {"name": "imap", "ok": True}],
        })
        failed_res = check.drive_backup_check(rec, la, NOW)
        self.assertEqual(failed_res["status"], "log_error")
        self.assertIn("pd-data", failed_res["detail"])
        # Stale and failed -> log_error mentioning both
        write(rec, {"finished_at": (NOW - timedelta(days=9)).isoformat(), "ok": False, "error": "disk full"})
        both_res = check.drive_backup_check(rec, la, NOW)
        self.assertEqual(both_res["status"], "log_error")
        self.assertIn("超過 8 天", both_res["detail"])
        # Manual receipt without plist -> still checked normally
        plist_path.unlink()
        write(rec, {"finished_at": (NOW - timedelta(days=9)).isoformat(), "ok": True})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "stale")
        # Running receipt: <= 6h -> ok; > 6h -> log_error; missing/future started_at -> empty/log_error
        write(rec, {"result": "running", "ok": False, "started_at": (NOW - timedelta(hours=1)).isoformat()})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "ok")
        write(rec, {"result": "running", "ok": False, "started_at": (NOW - timedelta(hours=6)).isoformat()})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "ok")
        write(rec, {"result": "running", "ok": False, "started_at": (NOW - timedelta(hours=6, seconds=1)).isoformat()})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "log_error")
        write(rec, {"result": "running", "ok": False})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "empty")
        write(rec, {"result": "running", "ok": False, "started_at": (NOW + timedelta(minutes=6)).isoformat()})
        self.assertEqual(check.drive_backup_check(rec, la, NOW)["status"], "log_error")


if __name__ == "__main__":
    unittest.main()
