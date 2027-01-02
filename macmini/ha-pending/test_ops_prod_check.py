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
       "podcast-drive-login", "prod-schedule-paths", "drive-backup", "drive-backup-pd", "manual-installs",
       "band-check", "band-check-archive"}
RUN = "20261213T232000+0800-abcd1234"
OLD_SHA = "b" * 40
SOURCES = [f"{folder}/{name}" for _, folder, names in check.MANUAL_INSTALLS for name in names]
# Set by setUpModule: a synthetic bare mirror with main, approved, and missing-file commits.
MIRROR = SHA = APPROVED_SHA = MISSING_FILE_SHA = None


def source_text(path, tag="synthetic"):
    return f"# {tag} {path}\n"


def setUpModule():
    global MIRROR, SHA, APPROVED_SHA, MISSING_FILE_SHA
    base = HERE.parents[1] / ".tmp"
    base.mkdir(exist_ok=True)
    tmp = tempfile.TemporaryDirectory(dir=base)
    unittest.addModuleCleanup(tmp.cleanup)
    MIRROR = Path(tmp.name) / "mirror.git"
    stream = "commit refs/remotes/cd/main\nmark :1\ncommitter test <test@example.com> 1 +0000\ndata 0\n"
    for path in SOURCES:
        text = source_text(path)
        stream += f"M 100644 inline {path}\ndata {len(text)}\n{text}\n"
    approved_file = "macmini/cd-puller/cd_puller.py"
    approved_text = source_text(approved_file, "approved")
    stream += (
        "commit refs/remotes/cd/approved\nmark :2\ncommitter test <test@example.com> 2 +0000\ndata 0\n"
        "from :1\n"
        f"M 100644 inline {approved_file}\ndata {len(approved_text)}\n{approved_text}\n"
        "commit refs/remotes/cd/missing-file\nmark :3\ncommitter test <test@example.com> 3 +0000\ndata 0\n"
    )
    for path in SOURCES:
        if path != "macmini/mount/mount-jcv-projects.sh":
            text = source_text(path)
            stream += f"M 100644 inline {path}\ndata {len(text)}\n{text}\n"

    def git(*args, **kwargs):
        env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
        return subprocess.run(["/usr/bin/git", *args], check=True, capture_output=True, text=True,
                              env=env, timeout=30, **kwargs).stdout.strip()

    git("init", "-q", "--bare", str(MIRROR))
    git(f"--git-dir={MIRROR}", "fast-import", "--quiet", input=stream)
    SHA = git(f"--git-dir={MIRROR}", "rev-parse", "refs/remotes/cd/main")
    APPROVED_SHA = git(f"--git-dir={MIRROR}", "rev-parse", "refs/remotes/cd/approved")
    MISSING_FILE_SHA = git(f"--git-dir={MIRROR}", "rev-parse", "refs/remotes/cd/missing-file")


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
        p["bands"] = self.root / "bands-dir/bands.json"
        p["bands_handled"] = self.root / "bands-dir/bands-handled.json"
        write(p["bands"], {
            "schema": "jcv.prod-watch-bands/v2",
            "bundles": {
                b: {
                    "seen": ["0", "1"],
                    "bad": [],
                    "told": [],
                    "day": "2026-12-14",
                    "error_day": None,
                }
                for b in check.BANDS_EXPECTED_BUNDLES
            },
            "pending_error_day": {},
        })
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
        write(p["transcripts"] / "ep99.txt", "逐字稿內容")
        for key in ("main-ci-red", "deploy-drift"):
            write(p[key], dict(status="ok", received_at=NOW.isoformat(), summary="MacBook",
                               consecutive_failures=0, interval_seconds=3300), NOW - timedelta(days=1))
        if "podcast_oauth" in p:
            write(p["podcast_oauth"], "{}", NOW - timedelta(days=1))
        if "podcast_batch_receipts" in p:
            write(p["podcast_batch_receipts"] / "ep100/receipt-1.json", {
                "schema": "drive-batch-receipt/v1",
                "mode": "live",
                "checked_at_utc": (NOW - timedelta(hours=1)).isoformat(),
                "listing": {"source": "drive-api", "direct_files": 3},
            })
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
        if "drive_backup_pd" in p:
            write(p["drive_backup_pd"], {"finished_at": NOW.isoformat(), "ok": True, "backup_count": 1, "notify_over_backups": 60, "over_limit": False, "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [], "skipped_large": []}]})
        p["cd_mirror"] = MIRROR
        # An older release with the same contents is still up to date.
        p["installed-cd-puller"].symlink_to(self.root / "releases/cd-puller" / OLD_SHA)
        # Not installed until its runtime directory exists.
        p["installed-drive-backup"] = self.root / "drive-backup-runtime/current"
        for component, _, _ in check.MANUAL_INSTALLS:
            if component != "drive-backup":
                self.install(component)

    def install(self, component):
        folder, names = next((f, n) for c, f, n in check.MANUAL_INSTALLS if c == component)
        directory = Path(os.path.realpath(self.paths["installed-" + component]))
        for name in names:
            write(directory / name, source_text(f"{folder}/{name}"))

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
        db_pd_item = items.pop("drive-backup-pd")
        self.assertEqual(db_pd_item["status"], "ok")
        self.assertIn("不適用", db_pd_item["detail"])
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

    def cd_log(self, *runs):
        write(self.paths["cd_log"], "".join(json.dumps(run) + "\n" for run in runs))

    def gate(self, name, at, sha):
        write(self.paths["receipts"] / f"{name}.json",
              dict(repo="org/jcv-ops", at_utc=at, sha=sha, outcome="MANUAL_GATE"))

    def test_receipt_repo_gate_stays_cleared_whatever_later_runs_say(self):
        self.gate("gate", "2026-12-14T02:38:21Z", "c" * 40)
        passed = {"at_utc": "2026-12-14T02:50:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "status": "NO_CHANGE"}]}
        for status, repos in (
            ("WAIT_CI", None),
            ("WAIT_WINDOW", None),
            ("GIT_LS_REMOTE_FAILED", None),
            ("GIT_FETCH_FAILED", None),
            ("LOCK_BUSY", []),
        ):
            with self.subTest(status):
                later = [{"repo": "org/jcv-ops", "status": status}] if repos is None else repos
                self.cd_log(passed, *({"at_utc": f"2026-12-14T03:{m}:00Z", "ok": True, "status": status, "repos": later}
                                      for m in (30, 45)))
                self.assertEqual(self.items()["cd-puller"]["status"], "ok")
        # A failed last run is an alert of its own, but does not bring the gate back.
        self.cd_log(passed, {"at_utc": "2026-12-14T03:45:00Z", "ok": False, "status": "SSD_PREFLIGHT_FAILED", "repos": []})
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "stale")
        self.assertNotIn("換版收據異常", cd["detail"])

    def test_receipt_new_gate_after_a_cleared_one_still_alerts(self):
        gate_sha = "d" * 40
        self.gate("a", "2026-12-14T02:38:21Z", "c" * 40)
        passed = {"at_utc": "2026-12-14T02:50:00Z", "ok": True,
                  "repos": [{"repo": "org/jcv-ops", "sha": SHA, "status": "NO_CHANGE"}]}
        waiting = {"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                   "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]}
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "path"}}}}})
        self.cd_log(passed, waiting)
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("換版卡在閘門或封鎖 jcv-ops", cd["detail"])
        self.gate("b", "2026-12-14T03:30:00Z", gate_sha)
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("換版卡在閘門或封鎖 jcv-ops", cd["detail"])
        for later in (
            {"at_utc": "2026-12-14T03:50:00Z", "ok": True, "status": "LOCK_BUSY", "repos": []},
            {"at_utc": "2026-12-14T03:51:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "status": "GIT_LS_REMOTE_FAILED"}]},
            {"at_utc": "2026-12-14T03:52:00Z", "ok": True, "dry_run": True,
             "repos": [{"repo": "org/jcv-ops", "sha": SHA, "status": "NO_CHANGE"}]},
            {"at_utc": "2026-12-14T03:53:00Z", "ok": False,
             "repos": [{"repo": "org/jcv-ops", "sha": SHA, "status": "NO_CHANGE"}]},
        ):
            with self.subTest(later=later):
                self.cd_log(passed, waiting, later)
                cd = self.items()["cd-puller"]
                self.assertIn("換版卡在閘門或封鎖 jcv-ops", cd["detail"])

    def test_contract_approval_and_revert_clear_gate_during_wait_window(self):
        gate_sha = "d" * 40
        next_gate = "e" * 40
        reverted_sha = "f" * 40
        another_gate = "9" * 40
        # Subcase 1: approve-contract clears manual_gate_shas without approved_gate_sha.
        self.gate("contract", "2026-12-14T03:15:00Z", gate_sha)
        write(self.paths["cd_state"], {"repos": {"org/jcv-ops": {"last_completed_sha": SHA}}})
        for run in (
            {"at_utc": "2026-12-14T03:30:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "WAIT_WINDOW"}]},
            {"at_utc": "2026-12-14T03:30:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "DEFERRED_SINGLE_COMPONENT_LIMIT"}]},
        ):
            with self.subTest(run=run):
                self.cd_log(run)
                self.assertEqual(self.items()["cd-puller"]["status"], "ok")
        self.gate("after-contract", "2026-12-14T03:50:00Z", next_gate)
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("jcv-ops", cd["detail"])
        (self.paths["receipts"] / "after-contract.json").unlink()
        # Subcase 2: unapproved gate reverted by normal commit, then component waits window.
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "path"}}}}})
        self.cd_log(
            {"at_utc": "2026-12-14T03:15:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]},
            {"at_utc": "2026-12-14T03:30:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": reverted_sha, "component": "prod-watch", "status": "WAIT_WINDOW"}]},
        )
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")
        self.gate("after-revert", "2026-12-14T03:50:00Z", another_gate)
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("jcv-ops", cd["detail"])

    def test_disabled_repo_clears_active_gate_but_lock_busy_keeps_it(self):
        gate_sha = "d" * 40
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "path"}}}}})
        stuck = {"at_utc": "2026-12-14T03:30:00Z", "ok": True,
                 "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]}
        self.cd_log(stuck, {"at_utc": "2026-12-14T03:45:00Z", "ok": True, "status": "LOCK_BUSY", "repos": []})
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("換版卡在閘門或封鎖 jcv-ops", cd["detail"])
        self.cd_log(stuck, {"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                            "repos": [{"repo": "org/other", "sha": "e" * 40, "status": "NO_CHANGE"}]})
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")
        self.cd_log(stuck, {"at_utc": "2026-12-14T03:45:00Z", "ok": True, "repos": []})
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def test_active_gate_alerts_after_clock_jump_backward(self):
        gate_sha = "d" * 40
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "path"}}}}})
        self.gate("gate", "2026-12-14T02:45:00Z", gate_sha)
        self.cd_log(
            {"at_utc": "2026-12-14T03:15:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "sha": SHA, "status": "NO_CHANGE"}]},
            {"at_utc": "2026-12-14T02:45:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]},
            {"at_utc": "2026-12-14T03:45:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]},
        )
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("jcv-ops", cd["detail"])

    def test_active_gate_alerts_after_main_revert_and_repush(self):
        gate_sha = "d" * 40
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "path"}}}}})
        self.gate("gate", "2026-12-14T02:15:00Z", gate_sha)
        self.cd_log(
            {"at_utc": "2026-12-14T02:15:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]},
            {"at_utc": "2026-12-14T02:30:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "sha": SHA, "status": "NO_CHANGE"}]},
            {"at_utc": "2026-12-14T02:45:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]},
            {"at_utc": "2026-12-14T03:45:00Z", "ok": True, "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]},
        )
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("jcv-ops", cd["detail"])

    def test_active_gate_and_blocked_sha_alert_past_7_days(self):
        gate_sha = "d" * 40
        blocked_sha = "e" * 40
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]})
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "path"}}}}})
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("jcv-ops", cd["detail"])
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": blocked_sha, "status": "BLOCKED_SHA"}]})
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "blocked_shas": {blocked_sha: {"reason": "failed"}}}}})
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("jcv-ops", cd["detail"])
        # Completed SHA listed in manual_gate_shas does not alert when main is at last_completed_sha.
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": SHA, "status": "NO_CHANGE"}]})
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {SHA: {"reason": "stale"}}}}})
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def test_paused_component_circuit_open_alerts_past_7_days(self):
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA}},
            "components": {"prod-watch": {"paused": True}},
        })
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("prod-watch", cd["detail"])
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA}},
            "components": {"prod-watch": {"paused": False}},
        })
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def test_corrupt_state_json_falls_back_to_receipts_without_crashing(self):
        self.gate("gate", "2026-12-14T02:38:21Z", "c" * 40)
        for content in ("{broken", json.dumps({"repos": "bad", "components": []}),
                        json.dumps({"repos": {"org/jcv-ops": {"manual_gate_shas": ["x"]}},
                                    "components": {"prod-watch": "bad"}})):
            with self.subTest(content=content):
                write(self.paths["cd_state"], content)
                items = self.items()
                self.assertEqual(items["cd-puller"]["status"], "log_error")
                self.assertIn("換版收據異常 jcv-ops", items["cd-puller"]["detail"])
                self.assertEqual(items["manual-installs"]["status"], "empty")
                self.assertIn("無法比對", items["manual-installs"]["detail"])

    def test_approved_gate_waiting_window_and_manual_installs(self):
        self.gate("gate", "2026-12-14T02:38:21Z", APPROVED_SHA)
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": APPROVED_SHA, "status": "WAIT_WINDOW"}]})
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "approved_gate_sha": APPROVED_SHA}}})
        items = self.items()
        self.assertEqual(items["cd-puller"]["status"], "ok")
        manual = items["manual-installs"]
        self.assertEqual(manual["status"], "stale")
        self.assertIn("內容不同：cd-puller", manual["detail"])
        self.assertIn(f"要和已放行的 {APPROVED_SHA[:7]} 一樣", manual["detail"])
        self.assertNotIn("還在等放行", manual["detail"])
        self.assertNotIn("main 有更新", manual["detail"])
        write(self.paths["installed-cd-puller"] / "cd_puller.py",
              source_text("macmini/cd-puller/cd_puller.py", "approved"))
        items = self.items()
        self.assertEqual(items["cd-puller"]["status"], "ok")
        self.assertEqual(items["manual-installs"]["status"], "ok")
        self.assertIn(f"與已放行的 {APPROVED_SHA[:7]} 相同", items["manual-installs"]["detail"])

    def test_mistaken_approve_gate_reblocked_same_sha_still_alerts(self):
        self.gate("gate", "2026-12-14T02:38:21Z", APPROVED_SHA)
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": APPROVED_SHA, "status": "MANUAL_GATE"}]})
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {
                "last_completed_sha": SHA,
                "approved_gate_sha": APPROVED_SHA,
                "manual_gate_shas": {APPROVED_SHA: {"gate_kind": "CONTRACT_CHANGED"}},
            }}})
        items = self.items()
        self.assertEqual(items["cd-puller"]["status"], "log_error")
        self.assertIn("jcv-ops", items["cd-puller"]["detail"])
        self.assertEqual(items["manual-installs"]["status"], "stale")
        self.assertIn("；最新版還在等放行，也可能是先裝了", items["manual-installs"]["detail"])

    def test_main_reverted_to_completed_ignores_stale_approved_gate_sha(self):
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "approved_gate_sha": APPROVED_SHA}}})
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": APPROVED_SHA, "status": "WAIT_WINDOW"}]})
        self.assertEqual(self.items()["manual-installs"]["status"], "stale")
        self.cd_log({"at_utc": "2026-12-14T03:55:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": SHA, "status": "NO_CHANGE"}]})
        items = self.items()
        self.assertEqual(items["cd-puller"]["status"], "ok")
        self.assertEqual(items["manual-installs"]["status"], "ok")
        self.assertIn(f"與 CD 完成版 {SHA[:7]} 相同", items["manual-installs"]["detail"])

    def test_receipt_repo_gate_cleared_by_deploy_stays_cleared_after_a_component_failure(self):
        receipts = self.paths["receipts"]
        self.gate("gate", "2026-12-14T02:38:21Z", "c" * 40)
        write(receipts / "ok.json", dict(repo="org/jcv-ops", component="ha-pending",
                                         at_utc="2026-12-14T03:00:00Z", outcome="DEPLOYED"))
        write(receipts / "bad.json", dict(repo="org/jcv-ops", component="prod-watch",
                                          at_utc="2026-12-14T03:15:00Z", outcome="FAILED"))
        self.assertEqual(check.receipt_errors(receipts, NOW - timedelta(days=7), NOW), ["換版收據異常 prod-watch"])

    def test_receipt_repo_gate_cleared_when_state_says_its_commit_completed(self):
        # A run started by hand completes the commit without a line in the log.
        self.gate("older", "2026-12-14T02:00:00Z", "c" * 40)
        self.gate("gate", "2026-12-14T02:38:21Z", SHA)
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")
        self.gate("newer", "2026-12-14T03:30:00Z", "d" * 40)
        self.assertIn("換版收據異常 jcv-ops", self.items()["cd-puller"]["detail"])
        (self.paths["receipts"] / "newer.json").unlink()
        write(self.paths["cd_state"], {"repos": {"other/jcv-ops": {"last_completed_sha": SHA}, "org/jcv-ops": None}})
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
        write(p["transcripts"] / "ep100.txt", "逐字稿內容")
        self.assertEqual(self.items(NOW + timedelta(days=1))["transcripts"]["status"], "ok")

    def test_monitor_latest_receipt_ignores_mtime(self):
        for key in ("main-ci-red", "deploy-drift"):
            self.assertEqual(self.items(NOW + timedelta(hours=2))[key]["status"], "ok")
            i = self.items(NOW + timedelta(hours=2, seconds=1))[key]
            self.assertEqual(i["status"], "stale")
            self.assertEqual(i["latest"], NOW.isoformat())
            self.assertIn("MacBook", i["detail"])

    def _write_receipt(self, episode, filename, payload, at=NOW):
        path = self.paths["podcast_batch_receipts"] / episode / filename
        write(path, payload, at)
        return path

    def _valid_receipt(self, at, *, direct_files=3, mode="live", source="drive-api", schema="drive-batch-receipt/v1"):
        return {
            "schema": schema,
            "mode": mode,
            "checked_at_utc": at.isoformat() if isinstance(at, datetime) else at,
            "listing": {"source": source, "direct_files": direct_files},
        }

    def test_podcast_drive_login_boundaries_missing_and_never_reads_content(self):
        oauth = self.paths["podcast_oauth"]
        receipts = self.paths["podcast_batch_receipts"]
        probe = self.paths["podcast_drive_probe"]
        oauth.parent.mkdir(parents=True, exist_ok=True)
        raw_secret = b"\xff\xfe{secret=do_not_read"
        oauth.write_bytes(raw_secret)
        old_mtime = NOW - timedelta(days=30)
        os.utime(oauth, (old_mtime.timestamp(), old_mtime.timestamp()))

        # Clear default receipt
        for f in receipts.rglob("*.json"):
            f.unlink()

        real_open = builtins.open
        real_path_open = Path.open
        real_read_bytes = Path.read_bytes
        real_read_text = Path.read_text
        oauth_resolved = oauth.resolve()

        def _guard_path(path):
            try:
                if Path(path) == oauth or Path(path).resolve() == oauth_resolved:
                    raise AssertionError("must not read oauth.json")
            except OSError:
                pass

        def _guarded_open(file, *args, **kwargs):
            if not isinstance(file, int):
                _guard_path(file)
            return real_open(file, *args, **kwargs)

        def _guarded_path_open(self_path, *args, **kwargs):
            _guard_path(self_path)
            return real_path_open(self_path, *args, **kwargs)

        def _guarded_read_bytes(self_path):
            _guard_path(self_path)
            return real_read_bytes(self_path)

        def _guarded_read_text(self_path, *args, **kwargs):
            _guard_path(self_path)
            return real_read_text(self_path, *args, **kwargs)

        # oauth.json 30 days old, receipt yesterday -> ok (and oauth.json is never opened).
        yesterday = NOW - timedelta(days=1)
        self._write_receipt("ep101", "r1.json", self._valid_receipt(yesterday))
        with patch.object(Path, "open", _guarded_path_open), \
                patch.object(Path, "read_bytes", _guarded_read_bytes), \
                patch.object(Path, "read_text", _guarded_read_text), \
                patch.object(builtins, "open", _guarded_open):
            result = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(result["id"], "podcast-drive-login")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["latest"], yesterday.isoformat())
        self.assertIn(f"最近一次真的連上：{yesterday.isoformat()}", result["detail"])
        self.assertNotIn("登入檔之後換過", result["detail"])
        self.assertNotIn("do_not_read", json.dumps(result, ensure_ascii=False))

        # CLI must also never expose oauth.json content
        proc = self.cli()
        items = self.assert_contract(proc)
        self.assertNotIn(b"do_not_read", proc.stdout)
        self.assertEqual(items["podcast-drive-login"]["status"], "ok")

        # Exact 8d boundary is ok; 8d+1s and 9d are stale.
        at_8d = NOW - timedelta(days=8)
        self._write_receipt("ep101", "r1.json", self._valid_receipt(at_8d))
        self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["status"], "ok")
        for delta in (timedelta(days=8, seconds=1), timedelta(days=9)):
            conn = NOW - delta
            self._write_receipt("ep101", "r1.json", self._valid_receipt(conn))
            stale_res = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
            self.assertEqual(stale_res["status"], "stale")
            self.assertEqual(stale_res["latest"], conn.isoformat())

        # oauth.json newer than latest connection -> status unchanged, appends relogin note.
        recent_oauth = NOW - timedelta(minutes=10)
        os.utime(oauth, (recent_oauth.timestamp(), recent_oauth.timestamp()))
        self._write_receipt("ep101", "r1.json", self._valid_receipt(yesterday))
        relogin_ok = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(relogin_ok["status"], "ok")
        self.assertIn("登入檔之後換過，還沒連過", relogin_ok["detail"])
        self._write_receipt("ep101", "r1.json", self._valid_receipt(NOW - timedelta(days=9)))
        relogin_stale = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(relogin_stale["status"], "stale")
        self.assertIn("登入檔之後換過，還沒連過", relogin_stale["detail"])
        os.utime(oauth, (old_mtime.timestamp(), old_mtime.timestamp()))

        # Unrepresentable mtime
        with patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_mtime=1e20)):
            bad_mtime = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(bad_mtime["status"], "empty")

        # Missing file
        oauth.unlink()
        missing_res = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(missing_res["status"], "empty")
        self.assertIn("oauth.json", missing_res["detail"])
        self.assertIn("找不到", missing_res["detail"])

        # Non-regular file: directory and symlink
        oauth.mkdir()
        dir_res = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(dir_res["status"], "empty")
        self.assertIn("不是一般檔案", dir_res["detail"])
        oauth.rmdir()
        real_target = self.root / "real-oauth.json"
        write(real_target, "{}")
        oauth.symlink_to(real_target)
        link_res = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(link_res["status"], "empty")
        self.assertIn("不是一般檔案", link_res["detail"])

    def test_podcast_drive_login_probe_receipt_validation_and_limits(self):
        oauth = self.paths["podcast_oauth"]
        receipts = self.paths["podcast_batch_receipts"]
        probe = self.paths["podcast_drive_probe"]
        old_mtime = NOW - timedelta(days=30)
        os.utime(oauth, (old_mtime.timestamp(), old_mtime.timestamp()))
        for f in receipts.rglob("*.json"):
            f.unlink()

        # Corrupt / invalid / future receipts are skipped, falling back to older valid receipt.
        valid_time = NOW - timedelta(days=2)
        self._write_receipt("ep100", "01-valid.json", self._valid_receipt(valid_time), at=NOW - timedelta(days=2))
        bad_payloads = [
            ("half-written", "{broken"),
            ("wrong-mode", self._valid_receipt(NOW - timedelta(hours=1), mode="dry-run")),
            ("wrong-source", self._valid_receipt(NOW - timedelta(hours=1), source="cache")),
            ("zero-files", self._valid_receipt(NOW - timedelta(hours=1), direct_files=0)),
            ("neg-files", self._valid_receipt(NOW - timedelta(hours=1), direct_files=-1)),
            ("bool-files", self._valid_receipt(NOW - timedelta(hours=1), direct_files=True)),
            ("missing-schema", self._valid_receipt(NOW - timedelta(hours=1), schema="")),
            ("wrong-schema-old", self._valid_receipt(NOW - timedelta(hours=1), schema="jcv.drive-feed-batch/v1")),
            ("wrong-schema-other", self._valid_receipt(NOW - timedelta(hours=1), schema="other/v1")),
            ("date-only-time", self._valid_receipt("2026-12-14")),
            ("naive-time", self._valid_receipt("2026-12-14T11:00:00")),
            ("bad-time", self._valid_receipt("not-a-time")),
            ("future-time", self._valid_receipt(NOW + timedelta(minutes=5, seconds=1))),
        ]
        for idx, (label, payload) in enumerate(bad_payloads):
            self._write_receipt("ep101", f"{idx:02d}-{label}.json", payload, at=NOW - timedelta(minutes=idx))
        res = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["latest"], valid_time.isoformat())

        # Exact +5m future skew is accepted.
        at_5m = NOW + timedelta(minutes=5)
        self._write_receipt("ep102", "at-5m.json", self._valid_receipt(at_5m))
        self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["latest"], at_5m.isoformat())
        (receipts / "ep102/at-5m.json").unlink()

        # Probe file newer and ok:false -> log_error with redacted reason.
        probe_time = NOW - timedelta(minutes=30)
        write(probe, {
            "schema": "jcv.drive-login-probe/v1",
            "checked_at_utc": probe_time.isoformat(),
            "ok": False,
            "reason": "token=supersecret expired",
        })
        res_fail = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(res_fail["status"], "log_error")
        self.assertEqual(res_fail["latest"], probe_time.isoformat())
        self.assertNotIn("supersecret", res_fail["detail"])
        self.assertIn("[REDACTED]", res_fail["detail"])

        # Probe ok:false with oauth newer than latest successful receipt -> log_error + relogin note.
        newer_oauth = NOW - timedelta(minutes=5)
        os.utime(oauth, (newer_oauth.timestamp(), newer_oauth.timestamp()))
        res_fail_relogin = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(res_fail_relogin["status"], "log_error")
        self.assertIn("登入檔之後換過，還沒連過", res_fail_relogin["detail"])

        # Fix 5: receipt ok at T1 (NOW-2d), oauth replaced at T2 (NOW-1h), probe ok:false at T3 (NOW-30m)
        # -> oauth is newer than T1 (last connection), so relogin note MUST appear even though oauth < T3.
        between_oauth = NOW - timedelta(hours=1)
        os.utime(oauth, (between_oauth.timestamp(), between_oauth.timestamp()))
        res_between_relogin = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(res_between_relogin["status"], "log_error")
        self.assertIn("登入檔之後換過，還沒連過", res_between_relogin["detail"])

        # oauth older than T1 (NOW-3d) with probe ok:false at T3 -> no relogin note.
        before_receipt_oauth = NOW - timedelta(days=3)
        os.utime(oauth, (before_receipt_oauth.timestamp(), before_receipt_oauth.timestamp()))
        res_no_relogin = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(res_no_relogin["status"], "log_error")
        self.assertNotIn("登入檔之後換過，還沒連過", res_no_relogin["detail"])
        os.utime(oauth, (old_mtime.timestamp(), old_mtime.timestamp()))

        # Fix 4: probe rejects date-only and naive checked_at_utc.
        for bad_pat in ("2026-12-14", "2026-12-14T11:30:00"):
            write(probe, {
                "schema": "jcv.drive-login-probe/v1",
                "checked_at_utc": bad_pat,
                "ok": False,
                "reason": "bad ts",
            })
            self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["status"], "ok")

        # Fix 3: probe reason containing lone surrogate must not crash CLI JSON output.
        write(
            probe,
            '{"schema":"jcv.drive-login-probe/v1","checked_at_utc":"'
            + probe_time.isoformat()
            + '","ok":false,"reason":"auth fail \\ud800 end"}',
        )
        proc = self.cli()
        cli_items = self.assert_contract(proc)
        self.assertEqual(cli_items["podcast-drive-login"]["status"], "log_error")
        self.assertIn("auth fail", cli_items["podcast-drive-login"]["detail"])
        self.assertIn("end", cli_items["podcast-drive-login"]["detail"])

        # Probe ok:true newer than receipt -> ok with probe time.
        probe_ok_time = NOW - timedelta(minutes=20)
        write(probe, {
            "schema": "jcv.drive-login-probe/v1",
            "checked_at_utc": probe_ok_time.isoformat(),
            "ok": True,
            "reason": "",
        })
        res_probe_ok = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(res_probe_ok["status"], "ok")
        self.assertEqual(res_probe_ok["latest"], probe_ok_time.isoformat())
        self.assertIn(f"最近一次真的連上：{probe_ok_time.isoformat()}", res_probe_ok["detail"])

        # Probe older than receipt (ok:false) -> receipt wins (ok).
        self._write_receipt("ep103", "newest.json", self._valid_receipt(NOW - timedelta(minutes=10)))
        write(probe, {
            "schema": "jcv.drive-login-probe/v1",
            "checked_at_utc": (NOW - timedelta(minutes=30)).isoformat(),
            "ok": False,
            "reason": "old failure",
        })
        self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["status"], "ok")

        # Exact timestamp tie between probe ok:false and receipt ok:true -> log_error wins.
        tie_time = NOW - timedelta(minutes=10)
        write(probe, {
            "schema": "jcv.drive-login-probe/v1",
            "checked_at_utc": tie_time.isoformat(),
            "ok": False,
            "reason": "tie failure",
        })
        res_tie = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(res_tie["status"], "log_error")
        self.assertIn("tie failure", res_tie["detail"])

        # Future probe time is ignored (receipt wins).
        write(probe, {
            "schema": "jcv.drive-login-probe/v1",
            "checked_at_utc": (NOW + timedelta(minutes=6)).isoformat(),
            "ok": False,
            "reason": "future failure",
        })
        self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["status"], "ok")
        probe.unlink()

        # Oversized VALID receipt (> 2 MiB via trailing whitespace) is skipped; exact 2 MiB is accepted.
        for f in receipts.rglob("*.json"):
            f.unlink()
        oversized = receipts / "ep200/big.json"
        oversized.parent.mkdir(parents=True, exist_ok=True)
        limit = 2 * 1024 * 1024
        base_bytes = json.dumps(self._valid_receipt(NOW - timedelta(hours=1))).encode("utf-8")
        self.assertLess(len(base_bytes), limit)
        oversized.write_bytes(base_bytes + b" " * (limit + 1 - len(base_bytes)))
        self.assertEqual(oversized.stat().st_size, limit + 1)
        self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["status"], "stale")
        oversized.write_bytes(base_bytes + b" " * (limit - len(base_bytes)))
        self.assertEqual(oversized.stat().st_size, limit)
        self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["status"], "ok")
        oversized.write_bytes(base_bytes + b" " * (limit + 1 - len(base_bytes)))
        self._write_receipt("ep200", "ok.json", self._valid_receipt(NOW - timedelta(hours=2)), at=NOW - timedelta(hours=2))
        self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["status"], "ok")

        # Only newest 20 files by mtime are inspected: valid #21 older file is ignored -> stale.
        for f in receipts.rglob("*.json"):
            f.unlink()
        self._write_receipt("ep300", "old-valid.json", self._valid_receipt(NOW - timedelta(hours=1)), at=NOW - timedelta(hours=30))
        for i in range(20):
            self._write_receipt("ep300", f"newer-bad-{i:02d}.json", "{broken", at=NOW - timedelta(minutes=i))
        self.assertEqual(check.podcast_drive_login_check(oauth, receipts, probe, NOW)["status"], "stale")

        # Missing / non-directory / unreadable batch-receipts -> empty naming batch-receipts.
        empty_dir = self.root / "no-such-batch-receipts"
        res_missing_dir = check.podcast_drive_login_check(oauth, empty_dir, probe, NOW)
        self.assertEqual(res_missing_dir["status"], "empty")
        self.assertIn("batch-receipts", res_missing_dir["detail"])
        not_a_dir = self.root / "batch-receipts-file"
        write(not_a_dir, "x")
        res_not_dir = check.podcast_drive_login_check(oauth, not_a_dir, probe, NOW)
        self.assertEqual(res_not_dir["status"], "empty")
        self.assertIn("batch-receipts", res_not_dir["detail"])
        unreadable_dir = self.root / "batch-receipts-unreadable"
        unreadable_dir.mkdir()
        unreadable_dir.chmod(0o000)
        self.addCleanup(unreadable_dir.chmod, 0o755)
        res_unreadable_dir = check.podcast_drive_login_check(oauth, unreadable_dir, probe, NOW)
        self.assertEqual(res_unreadable_dir["status"], "empty")
        self.assertIn("batch-receipts", res_unreadable_dir["detail"])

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
        receipts = self.paths["podcast_batch_receipts"]
        probe = self.paths["podcast_drive_probe"]
        oauth.parent.mkdir(parents=True, exist_ok=True)
        oauth.write_text("{}", encoding="utf-8")

        # Exact +5m boundary is still ok
        at_5m = NOW + timedelta(minutes=5)
        os.utime(oauth, (at_5m.timestamp(), at_5m.timestamp()))
        res_ok = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
        self.assertEqual(res_ok["status"], "ok")

        # +5m1s is abnormal (log_error)
        at_5m1s = NOW + timedelta(minutes=5, seconds=1)
        os.utime(oauth, (at_5m1s.timestamp(), at_5m1s.timestamp()))
        res_future = check.podcast_drive_login_check(oauth, receipts, probe, NOW)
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

    def test_drive_backup_weekly_exact_wording_unchanged(self):
        rec = self.root / "wk-last.json"
        la = self.root / "wk-la"
        la.mkdir()
        expected = [
            ("not_installed", lambda: None, "ok", "不適用（尚未安裝）"),
            ("plist_only", lambda: write(la / check.DRIVE_BACKUP_PLIST, "stub"), "empty", "排程已安裝但找不到備份收據"),
            ("symlink", lambda: rec.symlink_to(self.root / "missing"), "empty", "備份收據不是一般檔案"),
            ("corrupt", lambda: write(rec, "{broken"), "empty", "備份收據缺少有效時間"),
            ("running_missing_start", lambda: write(rec, {"result": "running", "ok": False}), "empty", "備份執行中收據缺少有效開始時間"),
            ("running_future", lambda: write(rec, {"result": "running", "ok": False, "started_at": (NOW + timedelta(minutes=6)).isoformat()}), "log_error", "最新 2026-12-14T12:06:00+08:00，備份開始時間位於未來（超過 5 分鐘）"),
            ("running_6h", lambda: write(rec, {"result": "running", "ok": False, "started_at": (NOW - timedelta(hours=6)).isoformat()}), "ok", "最新 2026-12-14T06:00:00+08:00，備份正在執行中"),
            ("running_over_6h", lambda: write(rec, {"result": "running", "ok": False, "started_at": (NOW - timedelta(hours=6, seconds=1)).isoformat()}), "log_error", "最新 2026-12-14T05:59:59+08:00，備份執行中已超過 6 小時（可能中斷或卡住，早於 2026-12-14T06:00:00+08:00）"),
            ("missing_time", lambda: write(rec, {"ok": True}), "empty", "備份收據缺少有效時間"),
            ("future", lambda: write(rec, {"finished_at": (NOW + timedelta(minutes=6)).isoformat(), "ok": True}), "log_error", "最新 2026-12-14T12:06:00+08:00，備份收據時間位於未來（超過 5 分鐘）"),
            ("ok_8d", lambda: write(rec, {"finished_at": (NOW - timedelta(days=8)).isoformat(), "ok": True}), "ok", "最新 2026-12-06T12:00:00+08:00，最近一次備份成功"),
            ("ok_over_8d", lambda: write(rec, {"finished_at": (NOW - timedelta(days=8, seconds=1)).isoformat(), "ok": True}), "stale", "最新 2026-12-06T11:59:59+08:00，超過 8 天未成功備份（早於 2026-12-06T12:00:00+08:00）"),
            ("failed_pkgs", lambda: write(rec, {"finished_at": NOW.isoformat(), "ok": False, "packages": [{"name": "pd-data", "ok": False}, {"name": "imap", "ok": True}]}), "log_error", "最新 2026-12-14T12:00:00+08:00，最近一次備份失敗：pd-data"),
            ("failed_over_8d", lambda: write(rec, {"finished_at": (NOW - timedelta(days=9)).isoformat(), "ok": False, "error": "disk full"}), "log_error", "最新 2026-12-05T12:00:00+08:00，共 2 個問題：最近一次備份失敗：disk full，且超過 8 天（應於 2026-12-06T12:00:00+08:00 後）"),
        ]
        for label, setup, exp_status, exp_detail in expected:
            with self.subTest(case=label):
                if rec.exists() or rec.is_symlink():
                    rec.unlink()
                setup()
                res = check.drive_backup_check(rec, la, NOW)
                self.assertEqual(res["status"], exp_status)
                self.assertEqual(res["detail"], exp_detail)
        # Weekly check now alerts on skipped_secrets and skipped_large (HA r1b item 4)
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": True,
            "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [{"path": "x"}], "skipped_large": [{"path": "y"}]}],
        })
        res = check.drive_backup_check(rec, la, NOW)
        self.assertEqual(res["status"], "log_error")
        self.assertEqual(res["detail"], "最新 2026-12-14T12:00:00+08:00，備份成功，但有 2 個檔沒收進去，檔名在收據")
        # Weekly stale + skipped -> stale with both messages
        write(rec, {
            "finished_at": (NOW - timedelta(days=9)).isoformat(),
            "ok": True,
            "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [{"path": "x"}], "skipped_large": []}],
        })
        res_stale = check.drive_backup_check(rec, la, NOW)
        self.assertEqual(res_stale["status"], "stale")
        self.assertIn("超過 8 天", res_stale["detail"])
        self.assertIn("有 1 個檔沒收進去，檔名在收據", res_stale["detail"])
        # Weekly check still ignores over_limit, backup_count, and vanished
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": True,
            "backup_count": None,
            "over_limit": True,
            "notify_over_backups": 60,
            "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [], "skipped_large": [], "vanished": ["gone"]}],
        })
        res_ok = check.drive_backup_check(rec, la, NOW)
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(res_ok["detail"], "最新 2026-12-14T12:00:00+08:00，最近一次備份成功")

    def test_drive_backup_wiring_daily_vs_weekly(self):
        self.paths["drive_backup"].unlink()
        self.paths["drive_backup_pd"].unlink()
        # Only daily plist installed
        daily_plist = self.paths["launch_agents"] / check.DRIVE_BACKUP_PD_PLIST
        weekly_plist = self.paths["launch_agents"] / check.DRIVE_BACKUP_PLIST
        write(daily_plist, "stub")
        items = self.items()
        self.assertEqual(items["drive-backup-pd"]["status"], "empty")
        self.assertEqual(items["drive-backup-pd"]["detail"], "排程已安裝但找不到備份收據")
        self.assertEqual(items["drive-backup"]["status"], "ok")
        self.assertEqual(items["drive-backup"]["detail"], "不適用（尚未安裝）")
        # Only weekly plist installed
        daily_plist.unlink()
        write(weekly_plist, "stub")
        items = self.items()
        self.assertEqual(items["drive-backup"]["status"], "empty")
        self.assertEqual(items["drive-backup"]["detail"], "排程已安裝但找不到備份收據")
        self.assertEqual(items["drive-backup-pd"]["status"], "ok")
        self.assertEqual(items["drive-backup-pd"]["detail"], "不適用（尚未安裝）")

    def test_drive_backup_pd_states_and_combined_messages(self):
        rec = self.paths["drive_backup_pd"]
        rec.unlink()
        la = self.paths["launch_agents"]

        def run():
            return self.items()["drive-backup-pd"]

        # Not installed
        res = run()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["detail"], "不適用（尚未安裝）")
        # Fresh ok with count
        write(rec, {"finished_at": (NOW - timedelta(hours=26)).isoformat(), "ok": True, "backup_count": 12, "notify_over_backups": 60, "over_limit": False, "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [], "skipped_large": []}]})
        res = run()
        self.assertEqual(res["status"], "ok")
        self.assertIn("最近一次備份成功，已留 12 份", res["detail"])
        # Stale > 26h
        write(rec, {"finished_at": (NOW - timedelta(hours=26, seconds=1)).isoformat(), "ok": True, "backup_count": 12, "notify_over_backups": 60, "over_limit": False, "packages": []})
        res = run()
        self.assertEqual(res["status"], "stale")
        self.assertIn("超過 26 小時", res["detail"])
        # Over limit within 26h (reads count and limit from receipt)
        write(rec, {"finished_at": NOW.isoformat(), "ok": True, "backup_count": 65, "notify_over_backups": 60, "over_limit": True, "packages": []})
        res = run()
        self.assertEqual(res["status"], "log_error")
        self.assertIn("備份成功，但雲端已留 65 份（上限 60），要決定清哪些；程式不會自己刪", res["detail"])
        # Over limit AND stale -> stale with BOTH messages
        write(rec, {"finished_at": (NOW - timedelta(hours=27)).isoformat(), "ok": True, "backup_count": 65, "notify_over_backups": 60, "over_limit": True, "packages": []})
        res = run()
        self.assertEqual(res["status"], "stale")
        self.assertIn("超過 26 小時", res["detail"])
        self.assertIn("雲端已留 65 份（上限 60）", res["detail"])
        # Over limit AND skipped inside packages (summed across packages) -> both sentences present
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": True,
            "backup_count": 61,
            "notify_over_backups": 60,
            "over_limit": True,
            "packages": [
                {"name": "p1", "ok": True, "skipped_secrets": [{"path": "a"}], "skipped_large": [{"path": "b"}]},
                {"name": "p2", "ok": True, "skipped_secrets": [{"path": "c"}], "skipped_large": []},
            ],
        })
        res = run()
        self.assertEqual(res["status"], "log_error")
        self.assertIn("雲端已留 61 份（上限 60）", res["detail"])
        self.assertIn("有 3 個檔沒收進去，檔名在收據", res["detail"])
        # Stale + over_limit + skipped -> all three present
        write(rec, {
            "finished_at": (NOW - timedelta(hours=27)).isoformat(),
            "ok": True,
            "backup_count": 61,
            "notify_over_backups": 60,
            "over_limit": True,
            "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [{"path": "a"}], "skipped_large": []}],
        })
        res = run()
        self.assertEqual(res["status"], "stale")
        self.assertIn("超過 26 小時", res["detail"])
        self.assertIn("雲端已留 61 份（上限 60）", res["detail"])
        self.assertIn("有 1 個檔沒收進去，檔名在收據", res["detail"])
        # backup_count is null AND skipped -> both sentences present
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": True,
            "backup_count": None,
            "notify_over_backups": 60,
            "over_limit": None,
            "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [], "skipped_large": [{"path": "z"}]}],
        })
        res = run()
        self.assertEqual(res["status"], "log_error")
        self.assertIn("份數沒數到", res["detail"])
        self.assertIn("有 1 個檔沒收進去，檔名在收據", res["detail"])
        # Failed <= 26h and > 26h
        write(rec, {"finished_at": NOW.isoformat(), "ok": False, "packages": [{"name": "pd-data", "ok": False}]})
        self.assertEqual(run()["status"], "log_error")
        self.assertIn("pd-data", run()["detail"])
        write(rec, {"finished_at": (NOW - timedelta(hours=27)).isoformat(), "ok": False, "error": "boom"})
        self.assertEqual(run()["status"], "log_error")
        self.assertIn("超過 26 小時", run()["detail"])
        # Running <= 2h ok, > 2h log_error
        write(rec, {"result": "running", "ok": False, "started_at": (NOW - timedelta(hours=2)).isoformat()})
        self.assertEqual(run()["status"], "ok")
        write(rec, {"result": "running", "ok": False, "started_at": (NOW - timedelta(hours=2, seconds=1)).isoformat()})
        res = run()
        self.assertEqual(res["status"], "log_error")
        self.assertIn("超過 2 小時", res["detail"])
        # Future timestamp
        write(rec, {"finished_at": (NOW + timedelta(minutes=6)).isoformat(), "ok": True})
        self.assertEqual(run()["status"], "log_error")
        # Corrupt receipt
        write(rec, "{broken")
        self.assertEqual(run()["status"], "empty")
        # Top-level skipped_secrets must NOT trigger (real format is inside packages[])
        write(rec, {"finished_at": NOW.isoformat(), "ok": True, "backup_count": 2, "notify_over_backups": 60, "over_limit": False, "skipped_secrets": [{"path": "wrong-level"}], "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [], "skipped_large": []}]})
        self.assertEqual(run()["status"], "ok")
        self.assertIn("已留 2 份", run()["detail"])
        # Non-empty vanished must NOT alert or add text
        write(rec, {"finished_at": NOW.isoformat(), "ok": True, "backup_count": 2, "notify_over_backups": 60, "over_limit": False, "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [], "skipped_large": [], "vanished": ["runtime/portfolio-dashboard/data/gone.json"]}]})
        res_v = run()
        self.assertEqual(res_v["status"], "ok")
        self.assertEqual(res_v["detail"], f"最新 {NOW.isoformat()}，最近一次備份成功，已留 2 份")

    def test_drive_backup_pd_with_real_drive_backup_receipt_format(self):
        sys.path.insert(0, str(HERE.parent / "drive-backup"))
        import drive_backup as db  # noqa: E402
        with tempfile.TemporaryDirectory(prefix="jo57-e2e-") as td:
            e2e = Path(td)
            src = e2e / "pd-src"
            data_dir = src / "runtime/portfolio-dashboard/data"
            logs_dir = src / "runtime/portfolio-dashboard/logs"
            data_dir.mkdir(parents=True)
            logs_dir.mkdir(parents=True)
            (data_dir / "state.json").write_text("{}", encoding="utf-8")
            fake_tok = "sk-" + "ant-" + "api03-" + "A1B2C3D4E5F6G7H8I9J0"
            (logs_dir / "trade-audit-2026-12.jsonl").write_text(f'{{"k":"{fake_tok}"}}\n', encoding="utf-8")
            dest = e2e / "pd-dest"
            dest.mkdir()
            stage = e2e / "pd-stage"
            rec_path = self.paths["drive_backup_pd"]
            rec_path.unlink()
            cfg = e2e / "pd-cfg.json"
            write(cfg, {
                "destination": str(dest),
                "staging_dir": str(stage),
                "receipt_path": str(rec_path),
                "internal_disk_path": str(e2e),
                "external_disk_path": str(e2e),
                "min_internal_gib": 0,
                "min_external_gib": 0,
                "keep_backups": None,
                "notify_over_backups": 60,
                "upload_timeout_sec": 5,
                "upload_poll_sec": 0.05,
                "packages": [{
                    "name": "pd-data",
                    "base": str(src),
                    "paths": ["runtime/portfolio-dashboard/data", "runtime/portfolio-dashboard/logs"],
                    "exclude": ["*.log"],
                    "shrink_check": "bytes",
                }],
            })
            with patch.dict(os.environ, {"HOME": str(e2e)}), patch.object(db, "wait_uploaded", return_value=True):
                rc = db.main(["--config", str(cfg), "--now", NOW.isoformat()])
            self.assertEqual(rc, 0)
            finished = check.parse_time(json.loads(rec_path.read_text(encoding="utf-8"))["finished_at"])
            res = self.items(now=finished)["drive-backup-pd"]
            self.assertEqual(res["status"], "log_error")
            self.assertIn("備份成功，但有 1 個檔沒收進去，檔名在收據", res["detail"])

    def test_drive_backup_prune_skipped_weekly_daily_and_combined(self):
        msg = "舊份沒清（雲端清單列不出來），雲端會一直變多"
        wk_rec = self.paths["drive_backup"]
        pd_rec = self.paths["drive_backup_pd"]
        wk_rec.unlink()
        pd_rec.unlink()
        la = self.paths["launch_agents"]
        write(la / check.DRIVE_BACKUP_PLIST, "stub")
        write(la / check.DRIVE_BACKUP_PD_PLIST, "stub")

        # (1) prune_skipped: True turns both weekly and daily cells red with exact text
        for cell_id, rec in (("drive-backup", wk_rec), ("drive-backup-pd", pd_rec)):
            with self.subTest(cell=cell_id, case="true"):
                write(rec, {"finished_at": NOW.isoformat(), "ok": True, "prune_skipped": True, "backup_count": None, "packages": []})
                res = self.items()[cell_id]
                self.assertEqual(res["status"], "log_error")
                if cell_id == "drive-backup":
                    self.assertEqual(res["detail"], f"最新 {NOW.isoformat()}，備份成功，但{msg}")
                else:
                    self.assertIn(msg, res["detail"])
                    self.assertIn("份數沒數到", res["detail"])
                    self.assertIn("共 2 個問題：", res["detail"])

        write(pd_rec, {"finished_at": NOW.isoformat(), "ok": True, "prune_skipped": True, "packages": []})
        pd_only = self.items()["drive-backup-pd"]
        self.assertEqual(pd_only["status"], "log_error")
        self.assertEqual(pd_only["detail"], f"最新 {NOW.isoformat()}，備份成功，但{msg}")

        # (2) False, missing (legacy), and non-bool truthy values keep existing behavior
        for val_label, extra in (
            ("false", {"prune_skipped": False}),
            ("missing", {}),
            ("int_1", {"prune_skipped": 1}),
            ("str_true", {"prune_skipped": "true"}),
        ):
            with self.subTest(case=val_label):
                write(wk_rec, {"finished_at": NOW.isoformat(), "ok": True, **extra})
                wk_res = self.items()["drive-backup"]
                self.assertEqual(wk_res["status"], "ok")
                self.assertEqual(wk_res["detail"], f"最新 {NOW.isoformat()}，最近一次備份成功")
                write(pd_rec, {"finished_at": NOW.isoformat(), "ok": True, "backup_count": 12, "notify_over_backups": 60, "over_limit": False, **extra})
                pd_res = self.items()["drive-backup-pd"]
                self.assertEqual(pd_res["status"], "ok")
                self.assertEqual(pd_res["detail"], f"最新 {NOW.isoformat()}，最近一次備份成功，已留 12 份")

        # (3) Combined with stale and skipped files
        write(wk_rec, {"finished_at": (NOW - timedelta(days=9)).isoformat(), "ok": True, "prune_skipped": True, "packages": []})
        wk_stale = self.items()["drive-backup"]
        self.assertEqual(wk_stale["status"], "stale")
        self.assertIn("共 2 個問題：", wk_stale["detail"])
        self.assertIn("超過 8 天未成功備份", wk_stale["detail"])
        self.assertIn(msg, wk_stale["detail"])

        write(wk_rec, {
            "finished_at": NOW.isoformat(),
            "ok": True,
            "prune_skipped": True,
            "packages": [{"name": "p1", "ok": True, "skipped_secrets": [{"path": "s"}], "skipped_large": [{"path": "l"}]}],
        })
        wk_skip = self.items()["drive-backup"]
        self.assertEqual(wk_skip["status"], "log_error")
        self.assertIn("共 2 個問題：", wk_skip["detail"])
        self.assertIn(msg, wk_skip["detail"])
        self.assertIn("有 2 個檔沒收進去，檔名在收據", wk_skip["detail"])

        write(wk_rec, {
            "finished_at": (NOW - timedelta(days=9)).isoformat(),
            "ok": True,
            "prune_skipped": True,
            "packages": [{"name": "p1", "ok": True, "skipped_secrets": [], "skipped_large": [{"path": "l"}]}],
        })
        wk_all = self.items()["drive-backup"]
        self.assertEqual(wk_all["status"], "stale")
        self.assertIn("共 3 個問題：", wk_all["detail"])
        self.assertIn("超過 8 天未成功備份", wk_all["detail"])
        self.assertIn(msg, wk_all["detail"])
        self.assertIn("有 1 個檔沒收進去，檔名在收據", wk_all["detail"])

        write(pd_rec, {
            "finished_at": (NOW - timedelta(hours=27)).isoformat(),
            "ok": True,
            "prune_skipped": True,
            "packages": [{"name": "pd-data", "ok": True, "skipped_secrets": [{"path": "a"}], "skipped_large": []}],
        })
        pd_all = self.items()["drive-backup-pd"]
        self.assertEqual(pd_all["status"], "stale")
        self.assertIn("共 3 個問題：", pd_all["detail"])
        self.assertIn("超過 26 小時未成功備份", pd_all["detail"])
        self.assertIn(msg, pd_all["detail"])
        self.assertIn("有 1 個檔沒收進去，檔名在收據", pd_all["detail"])

        # (4) End-to-end with real drive_backup.py receipt on weekly list timeout
        sys.path.insert(0, str(HERE.parent / "drive-backup"))
        import drive_backup as db  # noqa: E402
        with tempfile.TemporaryDirectory(prefix="jo86-e2e-") as td:
            e2e = Path(td)
            src = e2e / "wk-src"
            src.mkdir()
            (src / "data.txt").write_text("hello", encoding="utf-8")
            dest = e2e / "wk-dest"
            dest.mkdir()
            cfg = e2e / "wk-cfg.json"
            write(cfg, {
                "destination": str(dest),
                "staging_dir": str(e2e / "wk-stage"),
                "receipt_path": str(wk_rec),
                "internal_disk_path": str(e2e),
                "external_disk_path": str(e2e),
                "min_internal_gib": 0,
                "min_external_gib": 0,
                "keep_backups": 2,
                "upload_timeout_sec": 5,
                "upload_poll_sec": 0.05,
                "packages": [{"name": "p", "base": str(src), "paths": ["data.txt"], "exclude": []}],
            })
            with patch.dict(os.environ, {"HOME": str(e2e)}), \
                 patch.object(db, "wait_uploaded", return_value=True), \
                 patch.object(db, "_list_dest_once", side_effect=TimeoutError("list timed out")):
                rc = db.main(["--config", str(cfg), "--now", NOW.isoformat(), "--accept-shrink", "p"])
            self.assertEqual(rc, 0)
            finished = check.parse_time(json.loads(wk_rec.read_text(encoding="utf-8"))["finished_at"])
            e2e_res = self.items(now=finished)["drive-backup"]
            self.assertEqual(e2e_res["status"], "log_error")
            self.assertEqual(e2e_res["detail"], f"最新 {finished.isoformat()}，備份成功，但{msg}")

    def test_cd_puller_release_exists_refused_and_repos_not_list(self):
        gate_sha = "d" * 40
        # 1. After approve-contract
        self.gate("contract", "2026-12-14T03:00:00Z", gate_sha)
        self.cd_log({
            "at_utc": "2026-12-14T03:45:00Z",
            "ok": True,
            "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "RELEASE_EXISTS_REFUSED"}],
        })
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("換版被拒 ha-pending", cd["detail"])
        # LOCK_BUSY does not clear alert
        self.cd_log(
            {"at_utc": "2026-12-14T03:45:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "RELEASE_EXISTS_REFUSED"}]},
            {"at_utc": "2026-12-14T03:50:00Z", "ok": True, "status": "LOCK_BUSY", "repos": []},
        )
        self.assertIn("換版被拒 ha-pending", self.items()["cd-puller"]["detail"])
        # 2. After approve-gate (inside skipped_components)
        write(self.paths["cd_state"], {"repos": {"org/jcv-ops": {"last_completed_sha": SHA, "approved_gate_sha": gate_sha}}})
        self.cd_log({
            "at_utc": "2026-12-14T03:55:00Z",
            "ok": True,
            "repos": [{
                "repo": "org/jcv-ops",
                "sha": gate_sha,
                "component": "prod-watch",
                "status": "WAIT_WINDOW",
                "skipped_components": [{"repo": "org/jcv-ops", "component": "ha-pending", "status": "RELEASE_EXISTS_REFUSED"}],
            }],
        })
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("換版被拒 ha-pending", cd["detail"])
        # 3. No gate at all
        (self.paths["receipts"] / "contract.json").unlink()
        write(self.paths["cd_state"], {"repos": {"org/jcv-ops": {"last_completed_sha": SHA}}})
        self.cd_log({
            "at_utc": "2026-12-14T03:55:00Z",
            "ok": True,
            "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "RELEASE_EXISTS_REFUSED"}],
        })
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("換版被拒 ha-pending", cd["detail"])
        # Next normal run deployed -> back to ok
        self.cd_log({
            "at_utc": "2026-12-14T03:58:00Z",
            "ok": True,
            "repos": [{"repo": "org/jcv-ops", "sha": "e" * 40, "component": "ha-pending", "status": "DEPLOYED"}],
        })
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")
        # RELEASE_EXISTS_REFUSED followed by WAIT_WINDOW (same sha) -> still alerts
        self.cd_log(
            {"at_utc": "2026-12-14T03:45:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "RELEASE_EXISTS_REFUSED"}]},
            {"at_utc": "2026-12-14T03:50:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "WAIT_WINDOW", "detail": "黑窗"}]},
        )
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("換版被拒 ha-pending", cd["detail"])
        # RELEASE_EXISTS_REFUSED followed by external lock busy (same sha) -> still alerts
        self.cd_log(
            {"at_utc": "2026-12-14T03:45:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "RELEASE_EXISTS_REFUSED"}]},
            {"at_utc": "2026-12-14T03:50:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "WAIT_WINDOW", "detail": "外部鎖定忙碌中：/tmp/x.lock"}]},
        )
        cd = self.items()["cd-puller"]
        self.assertEqual(cd["status"], "log_error")
        self.assertIn("換版被拒 ha-pending", cd["detail"])
        # RELEASE_EXISTS_REFUSED followed by a new sha (even WAIT_WINDOW) -> cleared
        self.cd_log(
            {"at_utc": "2026-12-14T03:45:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "component": "ha-pending", "status": "RELEASE_EXISTS_REFUSED"}]},
            {"at_utc": "2026-12-14T03:55:00Z", "ok": True,
             "repos": [{"repo": "org/jcv-ops", "sha": "e" * 40, "component": "ha-pending", "status": "WAIT_WINDOW"}]},
        )
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")
        # Non-list repos (e.g. integer 5) must not crash
        self.cd_log({"at_utc": "2026-12-14T03:59:00Z", "ok": True, "repos": 5})
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def manual(self):
        return self.items()["manual-installs"]

    def test_manual_installs_match_the_completed_commit(self):
        result = self.manual()
        self.assertEqual(result["status"], "ok")
        self.assertIn(SHA[:7], result["detail"])
        self.assertIn("drive-backup 不適用", result["detail"])
        self.install("drive-backup")
        result = self.manual()
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("不適用", result["detail"])

    def test_manual_installs_one_byte_off_names_the_component(self):
        self.install("drive-backup")
        for component, folder, names in check.MANUAL_INSTALLS:
            for name in names:
                with self.subTest(component=component, name=name):
                    text = source_text(f"{folder}/{name}")
                    # Same length, so the size alone cannot reveal it.
                    write(self.paths["installed-" + component] / name, text.replace("synthetic", "Synthetic"))
                    result = self.manual()
                    self.assertEqual(result["status"], "stale")
                    self.assertIn("內容不同：" + component, result["detail"])
                    self.assertIn(SHA[:7], result["detail"])
                    self.assertNotIn("ynthetic", result["detail"])
                    for other, _, _ in check.MANUAL_INSTALLS:
                        if other != component:
                            self.assertNotIn(other, result["detail"])
                    self.install(component)
        self.assertEqual(self.manual()["status"], "ok")

    def test_manual_installs_show_the_installed_version_when_known(self):
        write(self.paths["installed-cd-puller"] / "cd_puller.py", "changed")
        write(self.paths["installed-imap-backup"] / "macos-backup.py", "changed")
        detail = self.manual()["detail"]
        self.assertIn(f"cd-puller（裝的是 {OLD_SHA[:7]}，cd_puller.py）、imap-backup", detail)

    def test_manual_installs_report_every_component_within_the_detail_limit(self):
        self.install("drive-backup")
        for component, _, names in check.MANUAL_INSTALLS:
            for name in names:
                write(self.paths["installed-" + component] / name, "changed")
        result = self.manual()
        self.assertEqual(result["status"], "stale")
        self.assertLess(len(result["detail"]), 200)
        for component, _, _ in check.MANUAL_INSTALLS:
            self.assertIn(component, result["detail"])

    def test_manual_installs_missing_files(self):
        script = self.paths["installed-mount"] / "mount-jcv-projects.sh"
        script.unlink()
        self.assertIn("檔案不見：mount", self.manual()["detail"])
        self.assertEqual(self.manual()["status"], "stale")
        # A link to a matching file is not a copied program.
        write(self.root / "elsewhere", source_text("macmini/mount/mount-jcv-projects.sh"))
        script.symlink_to(self.root / "elsewhere")
        self.assertIn("檔案不見：mount", self.manual()["detail"])
        script.unlink()
        self.install("mount")
        # Only a component that was never installed may be absent altogether.
        self.paths["installed-cd-puller"].unlink()
        result = self.manual()
        self.assertEqual(result["status"], "stale")
        self.assertIn("檔案不見：cd-puller", result["detail"])
        self.assertIn("4 檔", result["detail"])
        self.paths["installed-cd-puller"].symlink_to(self.root / "releases/cd-puller" / OLD_SHA)
        self.assertEqual(self.manual()["status"], "ok")
        self.paths["installed-drive-backup"].parent.mkdir()
        self.assertIn("檔案不見：drive-backup", self.manual()["detail"])

    def test_manual_installs_cannot_compare_is_never_ok_and_keeps_other_items(self):
        before = self.items()
        empty = self.root / "empty.git"
        empty.mkdir()
        slow = self.root / "slow-git"
        write(slow, "#!/bin/sh\nexec sleep 30\n")
        slow.chmod(0o755)
        broken = self.root / "broken-git"
        write(broken, "#!/bin/sh\nexit 0\n")
        broken.chmod(0o755)
        for name, mirror, sha, git in (
            ("no mirror", self.root / "absent.git", SHA, check.GIT),
            ("not a repository", empty, SHA, check.GIT),
            ("unknown commit", MIRROR, "e" * 40, check.GIT),
            ("no completed commit", MIRROR, None, check.GIT),
            ("not a commit id", MIRROR, "HEAD", check.GIT),
            ("git timeout", MIRROR, SHA, str(slow)),
            ("no git", MIRROR, SHA, str(self.root / "absent-git")),
            ("no output", MIRROR, SHA, str(broken)),
        ):
            with self.subTest(name), patch.object(check, "GIT", git), patch.object(
                    check, "GIT_TIMEOUT", 0.3 if name == "git timeout" else check.GIT_TIMEOUT):
                self.paths["cd_mirror"] = mirror
                write(self.paths["cd_state"], {"repos": {"org/jcv-ops": {"last_completed_sha": sha}}})
                after = self.items()
                self.assertEqual(after["manual-installs"]["status"], "empty")
                self.assertIn("無法比對", after["manual-installs"]["detail"])
                self.assertEqual({k: v["status"] for k, v in after.items() if k != "manual-installs"},
                                 {k: v["status"] for k, v in before.items() if k != "manual-installs"})
        self.paths["cd_mirror"] = self.root / "absent.git"
        self.assertIn("無法比對", self.assert_contract(self.cli())["manual-installs"]["detail"])

    def test_manual_installs_ignore_the_callers_git_settings(self):
        write(self.root / ".gitconfig", "[broken")
        with patch.dict(os.environ, {"HOME": str(self.root), "GIT_DIR": str(self.root / "absent.git"),
                                     "GIT_CONFIG_GLOBAL": str(self.root / ".gitconfig")}):
            self.assertEqual(self.manual()["status"], "ok")

    def test_manual_installs_sources_exist_in_this_repo(self):
        for path in SOURCES:
            self.assertTrue((HERE.parents[1] / path).is_file(), path)

    def test_manual_installs_wording_gated_vs_ungated(self):
        write(self.paths["installed-tool-cache"] / "tool-cache.zsh", "changed")
        detail = self.manual()["detail"]
        self.assertIn(f"要和 CD 完成版 {SHA[:7]} 一樣", detail)
        self.assertNotIn("放行後待安裝", detail)
        self.assertNotIn("還在等放行", detail)
        self.assertNotIn("main 有更新", detail)
        gate_sha = "d" * 40
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]})
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "path"}}}}})
        detail = self.manual()["detail"]
        self.assertIn(f"要和 CD 完成版 {SHA[:7]} 一樣；最新版還在等放行，也可能是先裝了", detail)

    def test_manual_installs_ahead_on_main_ungated_note(self):
        newer_sha = "f" * 40
        write(self.paths["installed-tool-cache"] / "tool-cache.zsh", "changed")
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": newer_sha, "component": "ha-pending",
                                "status": "WAIT_WINDOW"}]})
        self.assertEqual(self.manual()["status"], "stale")
        detail = self.manual()["detail"]
        self.assertIn(f"要和 CD 完成版 {SHA[:7]} 一樣；main 有更新的版本還沒換完，也可能是先裝了", detail)
        self.assertNotIn("還在等放行", detail)
        write(self.paths["cd_state"], {"repos": {
            "org/jcv-ops": {"last_completed_sha": SHA, "approved_gate_sha": APPROVED_SHA}}})
        detail = self.manual()["detail"]
        self.assertIn(f"要和已放行的 {APPROVED_SHA[:7]} 一樣；main 有更新的版本還沒換完，也可能是先裝了", detail)
        self.assertNotIn("還在等放行", detail)

    def test_manual_installs_drive_backup_plist_present_not_optional(self):
        (self.paths["launch_agents"] / check.DRIVE_BACKUP_PLIST).write_text("plist")
        result = self.manual()
        self.assertEqual(result["status"], "stale")
        self.assertIn("檔案不見：drive-backup", result["detail"])
        self.assertNotIn("不適用", result["detail"])

    def test_manual_installs_includes_live_edit(self):
        mapping = {c: (f, n) for c, f, n in check.MANUAL_INSTALLS}
        self.assertIn("live-edit", mapping)
        self.assertEqual(mapping["live-edit"], (
            "live-edit",
            ("store.py", "lock_handoff.py", "mcp_server.py", "public_router.py", "deploy.py"),
        ))
        self.assertEqual(check.PATHS["installed-live-edit"], "/Volumes/JCV-Projects/runtime/live-edit/ops-app")

    def test_manual_installs_missing_blob_in_mirror(self):
        write(self.paths["cd_state"], {"repos": {"org/jcv-ops": {"last_completed_sha": MISSING_FILE_SHA}}})
        result = self.manual()
        self.assertEqual(result["status"], "stale")
        self.assertIn("mirror 讀不到這個檔（檔案壞掉，或 main 已刪掉）：mount", result["detail"])

    def test_manual_installs_unreadable_same_size_file(self):
        script = self.paths["installed-mount"] / "mount-jcv-projects.sh"
        self.assertEqual(script.stat().st_size, len(source_text("macmini/mount/mount-jcv-projects.sh")))
        script.chmod(0o000)
        self.addCleanup(script.chmod, 0o644)
        result = self.manual()
        self.assertEqual(result["status"], "stale")
        self.assertIn("無法讀取：mount", result["detail"])

    def test_manual_installs_git_offline_flags_and_clean_env(self):
        record = self.root / "git-call.txt"
        wrapper = self.root / "record-git"
        write(wrapper, (
            "#!/bin/sh\n"
            f'printf "%s\\n" "$@" > "{record}"\n'
            f'printf "ENV:GIT_NO_LAZY_FETCH=%s\\n" "$GIT_NO_LAZY_FETCH" >> "{record}"\n'
            f'printf "ENV:GIT_CONFIG_NOSYSTEM=%s\\n" "$GIT_CONFIG_NOSYSTEM" >> "{record}"\n'
            f'printf "ENV:GIT_CONFIG_GLOBAL=%s\\n" "$GIT_CONFIG_GLOBAL" >> "{record}"\n'
            f'printf "ENV:GIT_TERMINAL_PROMPT=%s\\n" "$GIT_TERMINAL_PROMPT" >> "{record}"\n'
            f'if [ "${{HOME+x}}" = x ]; then printf "ENV:HOME_SET=1\\n" >> "{record}"; else printf "ENV:HOME_SET=0\\n" >> "{record}"; fi\n'
            'exec /usr/bin/git "$@"\n'
        ))
        wrapper.chmod(0o755)
        with patch.object(check, "GIT", str(wrapper)):
            self.assertEqual(self.manual()["status"], "ok")
        lines = record.read_text(encoding="utf-8").splitlines()
        idx = lines.index("-c")
        self.assertEqual(lines[idx + 1], "protocol.allow=never")
        self.assertIn("ENV:GIT_NO_LAZY_FETCH=1", lines)
        self.assertIn("ENV:GIT_CONFIG_NOSYSTEM=1", lines)
        self.assertIn("ENV:GIT_CONFIG_GLOBAL=/dev/null", lines)
        self.assertIn("ENV:GIT_TERMINAL_PROMPT=0", lines)
        self.assertIn("ENV:HOME_SET=0", lines)

    def test_manual_installs_nonzero_git_exit_with_valid_output_cannot_compare(self):
        wrapper = self.root / "fail-after-output-git"
        write(wrapper, '#!/bin/sh\n/usr/bin/git "$@"\nexit 1\n')
        wrapper.chmod(0o755)
        with patch.object(check, "GIT", str(wrapper)):
            result = self.manual()
        self.assertEqual(result["status"], "empty")
        self.assertIn("無法比對", result["detail"])

    def test_prod_watch_reports_produce_check_delivery_and_state_errors(self):
        for tg in ("failed", "HTTP_500_API_NOT_OK", "disabled", "env_missing"):
            with self.subTest(telegram=tg):
                write(self.paths["watch"], {"at_utc": NOW.isoformat(), "produce_check": {"telegram": tg}})
                res = self.items()["prod-watch"]
                self.assertEqual(res["status"], "log_error")
                self.assertIn("產出巡檢的通知送不出去", res["detail"])
        write(self.paths["watch"], {"at_utc": NOW.isoformat(), "produce_check": {"enabled": False}})
        res = self.items()["prod-watch"]
        self.assertEqual(res["status"], "log_error")
        self.assertIn("產出巡檢被關掉", res["detail"])
        write(self.paths["watch"], {"at_utc": NOW.isoformat(), "produce_check": {"state_error": "無法儲存通知紀錄"}})
        res = self.items()["prod-watch"]
        self.assertEqual(res["status"], "log_error")
        self.assertIn("通知紀錄存不進去，會重複發", res["detail"])
        for payload in (
            {"at_utc": NOW.isoformat()},
            {"at_utc": NOW.isoformat(), "produce_check": {}},
            {"at_utc": NOW.isoformat(), "produce_check": {"telegram": "none"}},
            {"at_utc": NOW.isoformat(), "produce_check": {"telegram": "sent"}},
            {"at_utc": NOW.isoformat(), "produce_check": {"telegram": "suppressed"}},
        ):
            with self.subTest(ok_payload=payload):
                write(self.paths["watch"], payload)
                self.assertEqual(self.items()["prod-watch"]["status"], "ok")

    def test_manual_installs_tracks_optional_deadman(self):
        mapping = {c: (f, n) for c, f, n in check.MANUAL_INSTALLS}
        self.assertIn("deadman", mapping)
        self.assertEqual(mapping["deadman"], ("macmini/prod-watch", ("deadman.py",)))
        self.assertIn("installed-deadman", check.PATHS)
        # Shared dir exists (for mount) — deadman is still skipped when neither deadman.py nor plist exists.
        self.assertEqual(self.paths["installed-deadman"], self.root / "installed-deadman")
        self.paths["installed-deadman"] = self.paths["installed-mount"]
        self.assertTrue(self.paths["installed-deadman"].exists())
        res = self.manual()
        self.assertEqual(res["status"], "ok")
        self.assertIn("deadman 不適用", res["detail"])
        # Plist present without deadman.py -> stale missing file.
        plist = self.paths["launch_agents"] / check.DEADMAN_PLIST
        plist.write_text("plist", encoding="utf-8")
        res = self.manual()
        self.assertEqual(res["status"], "stale")
        self.assertIn("檔案不見：deadman", res["detail"])
        # Matching deadman.py -> ok and not skipped.
        self.install("deadman")
        res = self.manual()
        self.assertEqual(res["status"], "ok")
        self.assertNotIn("deadman 不適用", res["detail"])
        # One byte off -> stale naming deadman.
        write(self.paths["installed-deadman"] / "deadman.py",
              source_text("macmini/prod-watch/deadman.py").replace("synthetic", "Synthetic"))
        res = self.manual()
        self.assertEqual(res["status"], "stale")
        self.assertIn("內容不同：deadman", res["detail"])

    def _write_bands(self, bundles, schema="jcv.prod-watch-bands/v2", extra=None):
        doc = {"schema": schema, "bundles": bundles, "pending_error_day": {}}
        if extra:
            doc.update(extra)
        write(self.paths["bands"], doc)

    def _bundle_entry(self, *, bad=(), day="2026-12-14", seen=("0", "1"), told=(), error_day=None):
        return {"seen": list(seen), "bad": list(bad), "told": list(told), "day": day, "error_day": error_day}

    def test_band_check_ok_and_never_prints_seen(self):
        self.assertEqual(check.PATHS["bands"], "~/Library/Logs/jiucai-disk-watch/bands.json")
        self.assertEqual(check.PATHS["bands_handled"], "~/Library/Logs/jiucai-disk-watch/bands-handled.json")
        p1, p2 = check.BANDS_EXPECTED_BUNDLES
        self._write_bands({
            p1: self._bundle_entry(seen=["seen-only-marker", "42"]),
            p2: self._bundle_entry(seen=["archive-seen-marker"]),
        })
        items = self.items()
        proj = items["band-check"]
        arch = items["band-check-archive"]
        self.assertEqual(proj["name"], "外接碟檢查：正式碟")
        self.assertEqual(arch["name"], "外接碟檢查：封存碟")
        for res, marker in ((proj, "seen-only-marker"), (arch, "archive-seen-marker")):
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["latest"], "2026-12-14T07:00:00+08:00")
            self.assertEqual(res["expected"], "2026-12-14T07:00:00+08:00")
            self.assertNotIn(marker, res["detail"])

    def test_band_check_missing_expected_bundle_isolated_per_cell(self):
        projects, archive = check.BANDS_EXPECTED_BUNDLES
        self._write_bands({projects: self._bundle_entry(day="2026-12-14")})
        items = self.items()
        self.assertEqual(items["band-check"]["status"], "ok")
        arch = items["band-check-archive"]
        self.assertEqual(arch["status"], "stale")
        self.assertIsNone(arch["latest"])
        self.assertIn("太久沒查成", arch["detail"])
        self.assertIn("JCV-Archive 沒有紀錄", arch["detail"])

        # Bad band on projects + missing archive -> projects log_error, archive stale.
        self._write_bands({projects: self._bundle_entry(bad=["b1"], day="2026-12-14")})
        items = self.items()
        proj = items["band-check"]
        arch = items["band-check-archive"]
        self.assertEqual(proj["status"], "log_error")
        self.assertIn("新出現 1 段（b1）", proj["detail"])
        self.assertIn("叫 t8", proj["detail"])
        self.assertEqual(arch["status"], "stale")
        self.assertIsNone(arch["latest"])
        self.assertIn("JCV-Archive 沒有紀錄", arch["detail"])

        # Both expected bundles present -> both ok.
        self._write_bands({
            projects: self._bundle_entry(day="2026-12-14"),
            archive: self._bundle_entry(day="2026-12-14"),
        })
        items = self.items()
        self.assertEqual(items["band-check"]["status"], "ok")
        self.assertEqual(items["band-check-archive"]["status"], "ok")

    def test_band_check_unresolved_separate_from_new_and_isolated(self):
        projects, archive = check.BANDS_EXPECTED_BUNDLES
        # Archive has 2 "未解決：" bands, Projects has 0 -> Projects ok, Archive stale.
        self._write_bands({
            projects: self._bundle_entry(bad=[], day="2026-12-14"),
            archive: self._bundle_entry(bad=["a1", "a2"], day="2026-12-14"),
        })
        write(self.paths["bands_handled"], {
            "schema": "jcv.bands-handled/v1",
            "bundles": {archive: {"a1": "未解決：等確認", "a2": "未解決：觀察中"}},
        })
        items = self.items()
        self.assertEqual(items["band-check"]["status"], "ok")
        arch = items["band-check-archive"]
        self.assertEqual(arch["status"], "stale")
        self.assertIn("2 段已知、等處理（a1,a2）", arch["detail"])
        self.assertNotIn("新出現", arch["detail"])

        # Projects gets 1 new bad band -> Projects log_error, Archive stays stale unchanged.
        self._write_bands({
            projects: self._bundle_entry(bad=["p1"], day="2026-12-14"),
            archive: self._bundle_entry(bad=["a1", "a2"], day="2026-12-14"),
        })
        items = self.items()
        proj = items["band-check"]
        arch_after = items["band-check-archive"]
        self.assertEqual(proj["status"], "log_error")
        self.assertIn("新出現 1 段（p1）", proj["detail"])
        self.assertEqual(arch_after, arch)

        # Archive gets 1 new bad band on top of 2 "未解決：" -> log_error, new listed BEFORE known.
        self._write_bands({
            projects: self._bundle_entry(bad=[], day="2026-12-14"),
            archive: self._bundle_entry(bad=["a1", "a2", "a3"], day="2026-12-14"),
        })
        items = self.items()
        self.assertEqual(items["band-check"]["status"], "ok")
        arch = items["band-check-archive"]
        self.assertEqual(arch["status"], "log_error")
        self.assertIn("新出現 1 段（a3）", arch["detail"])
        self.assertIn("另有 2 段已知、等處理", arch["detail"])
        self.assertLess(arch["detail"].index("新出現 1 段"), arch["detail"].index("另有 2 段已知、等處理"))

    def test_band_check_bad_stays_red_until_handled_then_new_bad_only_reports_new(self):
        bundle, bundle2 = check.BANDS_EXPECTED_BUNDLES
        self._write_bands({
            bundle: self._bundle_entry(bad=["b1"], day="2026-12-14"),
            bundle2: self._bundle_entry(day="2026-12-14"),
        })
        items = self.items()
        res = items["band-check"]
        self.assertEqual(res["status"], "log_error")
        self.assertIn("新出現 1 段（b1）", res["detail"])
        self.assertIn("叫 t8", res["detail"])
        self.assertEqual(items["band-check-archive"]["status"], "ok")

        for offset_days in (1, 7):
            later = NOW + timedelta(days=offset_days)
            self._write_bands({
                bundle: self._bundle_entry(bad=["b1"], day=later.date().isoformat()),
                bundle2: self._bundle_entry(day=later.date().isoformat()),
            })
            res = self.items(later)["band-check"]
            self.assertEqual(res["status"], "log_error")
            self.assertIn("b1", res["detail"])
            self.assertIn("叫 t8", res["detail"])

        self._write_bands({
            bundle: self._bundle_entry(bad=["b1"], day="2026-12-14"),
            bundle2: self._bundle_entry(day="2026-12-14"),
        })
        write(self.paths["bands_handled"], {
            "schema": "jcv.bands-handled/v1",
            "bundles": {bundle: {"b1": "已重建確認沒影響"}},
        })
        self.assertEqual(self.items()["band-check"]["status"], "ok")

        self._write_bands({
            bundle: self._bundle_entry(bad=["b1", "b2"], day="2026-12-14"),
            bundle2: self._bundle_entry(day="2026-12-14"),
        })
        res = self.items()["band-check"]
        self.assertEqual(res["status"], "log_error")
        self.assertIn("新出現 1 段（b2）", res["detail"])
        self.assertNotIn("b1", res["detail"])

        # More than 3 bad bands shows only first 3 plus 等.
        self._write_bands({
            bundle: self._bundle_entry(bad=["b1", "b2", "b3", "b4", "b5"], day="2026-12-14"),
            bundle2: self._bundle_entry(day="2026-12-14"),
        })
        res = self.items()["band-check"]
        self.assertEqual(res["status"], "log_error")
        self.assertIn("新出現 4 段（b2,b3,b4等）", res["detail"])
        self.assertNotIn("b5", res["detail"])

        # Two bundles both having bad bands report independently in their own cells.
        self._write_bands({
            bundle: self._bundle_entry(bad=["b1", "x1"], day="2026-12-14"),
            bundle2: self._bundle_entry(bad=["y1"], day="2026-12-14"),
        })
        items = self.items()
        proj = items["band-check"]
        arch = items["band-check-archive"]
        self.assertEqual(proj["status"], "log_error")
        self.assertIn("x1", proj["detail"])
        self.assertNotIn("y1", proj["detail"])
        self.assertEqual(arch["status"], "log_error")
        self.assertIn("y1", arch["detail"])
        self.assertNotIn("x1", arch["detail"])

    def test_band_check_empty_note_or_other_bundle_still_red(self):
        bundle, other = check.BANDS_EXPECTED_BUNDLES
        self._write_bands({
            bundle: self._bundle_entry(bad=["b1"], day="2026-12-14"),
            other: self._bundle_entry(day="2026-12-14"),
        })
        for handled_bundles in (
            {bundle: {"b1": ""}},
            {bundle: {"b1": "   "}},
            {other: {"b1": "寫在別的 bundle 底下"}},
        ):
            with self.subTest(handled_bundles=handled_bundles):
                write(self.paths["bands_handled"], {
                    "schema": "jcv.bands-handled/v1",
                    "bundles": handled_bundles,
                })
                items = self.items()
                res = items["band-check"]
                self.assertEqual(res["status"], "log_error")
                self.assertIn("新出現 1 段（b1）", res["detail"])
                self.assertIn("叫 t8", res["detail"])
                self.assertEqual(items["band-check-archive"]["status"], "ok")

    def test_band_check_bad_backup_file_alerts_both_until_moved(self):
        bad_file = self.paths["bands"].parent / "bands.20261214.bad"
        write(bad_file, "{broken")
        items = self.items()
        for key in ("band-check", "band-check-archive"):
            self.assertEqual(items[key]["status"], "log_error")
            self.assertIn("紀錄壞過", items[key]["detail"])
            self.assertIn("bands.20261214.bad", items[key]["detail"])

        moved = self.paths["bands"].parent / "handled" / "bands.20261214.bad"
        moved.parent.mkdir(parents=True, exist_ok=True)
        bad_file.rename(moved)
        items = self.items()
        self.assertEqual(items["band-check"]["status"], "ok")
        self.assertEqual(items["band-check-archive"]["status"], "ok")

        unrelated = self.paths["bands"].parent / "bands.bad"
        write(unrelated, "ignored")
        items = self.items()
        self.assertEqual(items["band-check"]["status"], "ok")
        self.assertEqual(items["band-check-archive"]["status"], "ok")

        real_scandir = os.scandir

        def fail_scandir(path):
            if Path(path) == self.paths["bands"].parent:
                raise PermissionError("denied")
            return real_scandir(path)

        with patch.object(check.os, "scandir", side_effect=fail_scandir):
            items = self.items()
        for key in ("band-check", "band-check-archive"):
            self.assertEqual(items[key]["status"], "log_error")
            self.assertIn("查不了 .bad 檔", items[key]["detail"])

    def test_band_check_corrupt_or_unreadable_handled_json_alerts_both(self):
        bundle, other = check.BANDS_EXPECTED_BUNDLES
        handled = self.paths["bands_handled"]
        self._write_bands({
            bundle: self._bundle_entry(bad=["b1"], day="2026-12-14"),
            other: self._bundle_entry(day="2026-12-14"),
        })
        for content in (
            "{broken",
            json.dumps({"schema": "wrong", "bundles": {bundle: {"b1": "done"}}}),
            json.dumps({"schema": "jcv.bands-handled/v1", "bundles": []}),
            json.dumps({"schema": "jcv.bands-handled/v1", "bundles": {bundle: "bad"}}),
            json.dumps({"schema": "jcv.bands-handled/v1", "bundles": {bundle: {"b1": "done", "b2": 123}}}),
            json.dumps({"schema": "jcv.bands-handled/v1", "bundles": {"": {"b1": "done"}}}),
        ):
            with self.subTest(content=content):
                write(handled, content)
                items = self.items()
                for key in ("band-check", "band-check-archive"):
                    self.assertEqual(items[key]["status"], "log_error")
                    self.assertIn("處理紀錄讀不懂", items[key]["detail"])
                self.assertIn("b1", items["band-check"]["detail"])

        # Raw surrogate UTF-8 bytes or escaped lone surrogate in a note still count as handled.
        handled.write_bytes(
            b'{"schema":"jcv.bands-handled/v1","bundles":{"' + bundle.encode("utf-8") + b'":{"b1":"\xed\xa0\x80"}}}'
        )
        self.assertEqual(self.items()["band-check"]["status"], "ok")

        write(handled, '{"schema":"jcv.bands-handled/v1","bundles":{"' + bundle + '":{"b1":"\\ud800"}}}')
        self.assertEqual(self.items()["band-check"]["status"], "ok")

        # Symlink at bands-handled.json -> treated as unreadable on both cells.
        handled.unlink()
        target = self.root / "real-handled.json"
        write(target, {"schema": "jcv.bands-handled/v1", "bundles": {bundle: {"b1": "done"}}})
        handled.symlink_to(target)
        items = self.items()
        for key in ("band-check", "band-check-archive"):
            self.assertEqual(items[key]["status"], "log_error")
            self.assertIn("處理紀錄讀不懂", items[key]["detail"])

        # Directory at bands-handled.json -> treated as unreadable on both cells.
        handled.unlink()
        handled.mkdir()
        items = self.items()
        for key in ("band-check", "band-check-archive"):
            self.assertEqual(items[key]["status"], "log_error")
            self.assertIn("處理紀錄讀不懂", items[key]["detail"])
        handled.rmdir()

        # Unreadable permissions -> treated as unreadable without raising on both cells.
        write(handled, {"schema": "jcv.bands-handled/v1", "bundles": {bundle: {"b1": "done"}}})
        handled.chmod(0o000)
        self.addCleanup(handled.chmod, 0o644)
        items = self.items()
        for key in ("band-check", "band-check-archive"):
            self.assertEqual(items[key]["status"], "log_error")
            self.assertIn("處理紀錄讀不懂", items[key]["detail"])
        self.assertIn("b1", items["band-check"]["detail"])

    def test_band_check_noon_boundary_multi_bundle_and_null_day(self):
        bundle1, bundle2 = check.BANDS_EXPECTED_BUNDLES
        self._write_bands({
            bundle1: self._bundle_entry(day="2026-12-13"),
            bundle2: self._bundle_entry(day="2026-12-13"),
        })

        before_noon = datetime.fromisoformat("2026-12-14T11:59:59+08:00")
        items = self.items(before_noon)
        for key in ("band-check", "band-check-archive"):
            self.assertEqual(items[key]["status"], "ok")
            self.assertEqual(items[key]["expected"], "2026-12-13T07:00:00+08:00")
            self.assertEqual(items[key]["latest"], "2026-12-13T07:00:00+08:00")

        at_noon = datetime.fromisoformat("2026-12-14T12:00:00+08:00")
        items = self.items(at_noon)
        for key, lbl in (("band-check", "JCV-Projects"), ("band-check-archive", "JCV-Archive")):
            self.assertEqual(items[key]["status"], "stale")
            self.assertEqual(items[key]["expected"], "2026-12-14T07:00:00+08:00")
            self.assertEqual(items[key]["latest"], "2026-12-13T07:00:00+08:00")
            self.assertIn(lbl, items[key]["detail"])
            self.assertIn("2026-12-13", items[key]["detail"])

        # Two bundles: projects today (ok), archive yesterday (stale) at 12:00.
        self._write_bands({
            bundle1: self._bundle_entry(day="2026-12-14"),
            bundle2: self._bundle_entry(day="2026-12-13"),
        })
        items = self.items(at_noon)
        self.assertEqual(items["band-check"]["status"], "ok")
        self.assertEqual(items["band-check-archive"]["status"], "stale")
        self.assertEqual(items["band-check-archive"]["latest"], "2026-12-13T07:00:00+08:00")
        self.assertIn("JCV-Archive", items["band-check-archive"]["detail"])
        self.assertIn("2026-12-13", items["band-check-archive"]["detail"])

        # day is null (single and mixed).
        self._write_bands({
            bundle1: self._bundle_entry(day=None),
            bundle2: self._bundle_entry(day=None),
        })
        items = self.items(at_noon)
        for key, lbl in (("band-check", "JCV-Projects"), ("band-check-archive", "JCV-Archive")):
            self.assertEqual(items[key]["status"], "stale")
            self.assertIsNone(items[key]["latest"])
            self.assertIn(lbl, items[key]["detail"])
            self.assertIn("尚未查成", items[key]["detail"])

        self._write_bands({
            bundle1: self._bundle_entry(day="2026-12-14"),
            bundle2: self._bundle_entry(day=None),
        })
        items = self.items(at_noon)
        self.assertEqual(items["band-check"]["status"], "ok")
        self.assertEqual(items["band-check-archive"]["status"], "stale")
        self.assertIsNone(items["band-check-archive"]["latest"])
        self.assertIn("JCV-Archive", items["band-check-archive"]["detail"])

        # Combined bad band and stale on projects -> projects log_error, archive ok.
        self._write_bands({
            bundle1: self._bundle_entry(bad=["b9"], day="2026-12-12"),
            bundle2: self._bundle_entry(day="2026-12-14"),
        })
        items = self.items(at_noon)
        res = items["band-check"]
        self.assertEqual(res["status"], "log_error")
        self.assertIn("新出現 1 段（b9）", res["detail"])
        self.assertIn("叫 t8", res["detail"])
        self.assertIn("太久沒查成", res["detail"])
        self.assertIn("JCV-Projects", res["detail"])
        self.assertIn("2026-12-12", res["detail"])
        self.assertEqual(items["band-check-archive"]["status"], "ok")

    def test_band_check_empty_cases_affect_both_and_other_items_unaffected(self):
        before = {k: v["status"] for k, v in self.items().items() if k not in ("band-check", "band-check-archive")}
        bands = self.paths["bands"]
        bundle = "/Volumes/Backup/alpha.sparsebundle"

        def assert_empty():
            after = self.items()
            self.assertEqual(after["band-check"]["status"], "empty")
            self.assertEqual(after["band-check-archive"]["status"], "empty")
            self.assertEqual(
                {k: v["status"] for k, v in after.items() if k not in ("band-check", "band-check-archive")},
                before,
            )

        # Missing file.
        bands.unlink()
        assert_empty()

        # Directory.
        bands.mkdir()
        assert_empty()
        bands.rmdir()

        # Symlink.
        target = self.root / "real-bands.json"
        write(target, {"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: self._bundle_entry()}})
        bands.symlink_to(target)
        assert_empty()
        bands.unlink()

        # Unreadable file.
        write(bands, {"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: self._bundle_entry()}})
        bands.chmod(0o000)
        self.addCleanup(bands.chmod, 0o644)
        assert_empty()
        bands.chmod(0o644)

        for name, raw in (
            ("empty object", "{}"),
            ("broken json", "{broken"),
            ("wrong schema", json.dumps({"schema": "v1", "bundles": {bundle: self._bundle_entry()}})),
            ("empty bundles", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {}})),
            ("bundles not dict", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": []})),
            ("bad is string", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: dict(self._bundle_entry(), bad="x")}})),
            ("bad is int", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: dict(self._bundle_entry(), bad=123)}})),
            ("bad missing", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: {k: v for k, v in self._bundle_entry().items() if k != "bad"}}})),
            ("invalid day date", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: self._bundle_entry(day="2026-99-99")}})),
            ("invalid day type", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: self._bundle_entry(day=123)}})),
            ("seen missing", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: {k: v for k, v in self._bundle_entry().items() if k != "seen"}}})),
            ("seen not list", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: dict(self._bundle_entry(), seen="0")}})),
            ("seen non-str elem", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: dict(self._bundle_entry(), seen=[1])}})),
            ("told missing", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: {k: v for k, v in self._bundle_entry().items() if k != "told"}}})),
            ("told not list", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: dict(self._bundle_entry(), told=123)}})),
            ("told non-str elem", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: dict(self._bundle_entry(), told=[None])}})),
            ("pending_error_day not dict", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: self._bundle_entry()}, "pending_error_day": []})),
            ("pending_error_day non-str val", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: self._bundle_entry()}, "pending_error_day": {"k": 1}})),
            ("error_day invalid type", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: self._bundle_entry(error_day=123)}})),
            ("manual_day invalid type", json.dumps({"schema": "jcv.prod-watch-bands/v2", "bundles": {bundle: dict(self._bundle_entry(), manual_day=123)}})),
        ):
            with self.subTest(case=name):
                write(bands, raw)
                assert_empty()

        # Fix 6: .bad file must STILL be reported on both cells even when bands.json is missing or corrupt.
        bad_file = self.paths["bands"].parent / "bands.20261214.bad"
        write(bad_file, "{broken")
        for label, setup in (
            ("missing", lambda: bands.unlink(missing_ok=True)),
            ("corrupt", lambda: write(bands, "{broken")),
        ):
            with self.subTest(bad_with_bands=label):
                setup()
                after = self.items()
                for key in ("band-check", "band-check-archive"):
                    self.assertEqual(after[key]["status"], "log_error")
                    self.assertIn("紀錄壞過", after[key]["detail"])
                    self.assertIn("bands.20261214.bad", after[key]["detail"])
                    self.assertIn("bands.json", after[key]["detail"])
        bad_file.unlink()

    def test_band_check_multi_alert_budget_preserves_dates_and_all_sections(self):
        bundle1 = "/Volumes/T7 Shield/JCV-Archive.sparsebundle"
        bundle2 = "/Volumes/T7 Shield/JCV-Projects.sparsebundle"
        self._write_bands({
            bundle1: self._bundle_entry(bad=["10b5", "10bc", "10c3", "10d0", "10d1"], day="2026-12-12"),
            bundle2: self._bundle_entry(bad=["20a1", "20a2", "20a3", "20a4", "20a5"], day="2026-12-13"),
        })
        write(self.paths["bands"].parent / "bands.1798200000123456789.bad", "{broken")
        write(self.paths["bands"].parent / "bands.1798200000999999999.bad", "{broken")
        write(self.paths["bands_handled"], "{broken")
        items = self.items()
        proj = items["band-check"]
        arch = items["band-check-archive"]
        for res, lbl, band_tok, date_tok in (
            (proj, "JCV-Projects", "20a1", "2026-12-13"),
            (arch, "JCV-Archive", "10b5", "2026-12-12"),
        ):
            self.assertEqual(res["status"], "log_error")
            self.assertLessEqual(len(res["detail"]), 200)
            for token in (
                lbl, band_tok, "新出現 5 段", "叫 t8",
                "紀錄壞過", "bands.1798200000999999999.bad", "等2檔",
                "處理紀錄讀不懂", "太久沒查成", date_tok,
            ):
                self.assertIn(token, res["detail"], token)

    def test_band_check_cli_survives_surrogate_in_bad_and_bad_filename(self):
        projects, archive = check.BANDS_EXPECTED_BUNDLES
        write(
            self.paths["bands"],
            '{"schema":"jcv.prod-watch-bands/v2","bundles":{'
            '"' + projects + '":{"seen":[],"bad":["\\ud800"],"told":[],"day":"2026-12-14","error_day":null},'
            '"' + archive + '":{"seen":[],"bad":[],"told":[],"day":"2026-12-14","error_day":null}'
            '}}',
        )
        proc = self.cli()
        items = self.assert_contract(proc)
        self.assertEqual(items["band-check"]["status"], "log_error")
        self.assertEqual(items["band-check-archive"]["status"], "ok")

        self._write_bands({
            projects: self._bundle_entry(day="2026-12-14"),
            archive: self._bundle_entry(day="2026-12-14"),
        })
        fake_entry = SimpleNamespace(name="bands.\ud800.bad")
        real_scandir = os.scandir

        class _FakeScan:
            def __enter__(self):
                return iter([fake_entry])

            def __exit__(self, *args):
                return False

        with patch.object(check.os, "scandir", side_effect=lambda p: _FakeScan() if Path(p) == self.paths["bands"].parent else real_scandir(p)):
            res = check.report(self.paths, NOW)["items"]
            for key in ("band-check", "band-check-archive"):
                bc = next(i for i in res if i["id"] == key)
                self.assertEqual(bc["status"], "log_error")
                json.dumps(bc, ensure_ascii=False).encode("utf-8")

    def test_band_check_redacts_sensitive_names(self):
        projects, archive = check.BANDS_EXPECTED_BUNDLES
        secret_band = "https://example.invalid/?private=band"
        self._write_bands({
            projects: self._bundle_entry(bad=[secret_band], day="2026-12-14"),
            archive: self._bundle_entry(bad=[secret_band], day="2026-12-14"),
        })
        proc = self.cli()
        items = self.assert_contract(proc)
        self.assertEqual(items["band-check"]["status"], "log_error")
        self.assertEqual(items["band-check-archive"]["status"], "log_error")
        self.assertNotIn(b"private", proc.stdout)

    def test_item_truncation_marks_ellipsis_when_over_200(self):
        exact = check.item("t", "測試", "ok", "字" * 200)
        self.assertEqual(len(exact["detail"]), 200)
        self.assertNotIn("…另有未顯示", exact["detail"])
        over = check.item("t", "測試", "log_error", "字" * 201)
        self.assertEqual(len(over["detail"]), 200)
        self.assertTrue(over["detail"].endswith("…另有未顯示"))

    def test_multi_problem_prefix_and_single_problem_unchanged(self):
        # cd-puller: 1 problem unchanged; 2+ problems prefixed with "共 N 個問題：".
        gate_sha = "d" * 40
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "r"}}}},
        })
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": gate_sha, "status": "MANUAL_GATE"}]})
        cd_one = self.items()["cd-puller"]
        self.assertEqual(cd_one["status"], "log_error")
        self.assertEqual(cd_one["detail"], "最新 2026-12-14T11:45:00+08:00，換版卡在閘門或封鎖 jcv-ops")
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "r"}}}},
            "components": {"prod-watch": {"paused": True}},
        })
        cd_two = self.items()["cd-puller"]
        self.assertEqual(cd_two["status"], "log_error")
        self.assertTrue(cd_two["detail"].startswith("最新 2026-12-14T11:45:00+08:00，共 2 個問題："))
        # Fix 2: same manual gate in BOTH state and receipt counts as 1 problem (not 2).
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "r"}}}},
        })
        self.gate("same-gate", "2026-12-14T03:45:00Z", gate_sha)
        cd_dedup = self.items()["cd-puller"]
        self.assertEqual(cd_dedup["status"], "log_error")
        self.assertNotIn("共 2 個問題：", cd_dedup["detail"])
        # Same gate + paused component -> 2 problems (not 3).
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "r"}}}},
            "components": {"prod-watch": {"paused": True}},
        })
        cd_dedup_paused = self.items()["cd-puller"]
        self.assertEqual(cd_dedup_paused["status"], "log_error")
        self.assertTrue(cd_dedup_paused["detail"].startswith("最新 2026-12-14T11:45:00+08:00，共 2 個問題："))
        # Different sha in receipt vs state -> 2 problems.
        other_gate_sha = "e" * 40
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA, "manual_gate_shas": {gate_sha: {"reason": "r"}}}},
        })
        self.gate("same-gate", "2026-12-14T03:45:00Z", other_gate_sha)
        cd_diff_sha = self.items()["cd-puller"]
        self.assertEqual(cd_diff_sha["status"], "log_error")
        self.assertTrue(cd_diff_sha["detail"].startswith("最新 2026-12-14T11:45:00+08:00，共 2 個問題："))
        (self.paths["receipts"] / "same-gate.json").unlink()
        # Same BLOCKED_SHA in both state and receipt counts as 1 problem (not 2).
        blk_sha = "c" * 40
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA, "blocked_shas": {blk_sha: {"reason": "f"}}}},
        })
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": blk_sha, "status": "BLOCKED_SHA"}]})
        write(self.paths["receipts"] / "same-blk.json",
              {"repo": "org/jcv-ops", "at_utc": "2026-12-14T03:45:00Z", "sha": blk_sha, "outcome": "BLOCKED_SHA"})
        cd_blk_dedup = self.items()["cd-puller"]
        self.assertEqual(cd_blk_dedup["status"], "log_error")
        self.assertNotIn("共 2 個問題：", cd_blk_dedup["detail"])
        (self.paths["receipts"] / "same-blk.json").unlink()

        # cd-puller: stale + cd_err -> 2 problems.
        write(self.paths["cd_state"], {"repos": {"org/jcv-ops": {"last_completed_sha": SHA}}})
        self.cd_log({"at_utc": "2026-12-14T02:00:00Z", "ok": True, "repos": []})
        write(self.paths["cd_err"], "err")
        cd_stale_err = self.items()["cd-puller"]
        self.assertEqual(cd_stale_err["status"], "stale")
        self.assertTrue(cd_stale_err["detail"].startswith("最新 2026-12-14T10:00:00+08:00，共 2 個問題："))
        write(self.paths["cd_err"], "")

        # manual-installs: 1 problem unchanged; 2 problems prefixed.
        write(self.paths["installed-tool-cache"] / "tool-cache.zsh", "changed")
        mi_one = self.manual()
        self.assertEqual(mi_one["status"], "stale")
        self.assertTrue(mi_one["detail"].startswith("內容不同：tool-cache"))
        write(self.paths["installed-worker-tmpdir"] / "worker-tmpdir.zsh", "changed")
        mi_two = self.manual()
        self.assertEqual(mi_two["status"], "stale")
        self.assertTrue(mi_two["detail"].startswith("共 2 個問題："))

        # prod-schedule-paths: 1 violation unchanged; 2+ prefixed.
        la = self.paths["launch_agents"]
        (la / "bad1.plist").write_bytes(plistlib.dumps({
            "Label": "local.jcv.bad1",
            "ProgramArguments": ["/usr/bin/python3", "/Volumes/JCV-Projects/app/a.py"],
        }))
        sp_one = check.prod_schedule_paths_check(la)
        self.assertEqual(sp_one["status"], "log_error")
        self.assertTrue(sp_one["detail"].startswith("正式排程指向開發目錄：local.jcv.bad1"))
        (la / "broken.plist").write_bytes(b"<broken")
        sp_two = check.prod_schedule_paths_check(la)
        self.assertEqual(sp_two["status"], "log_error")
        self.assertTrue(sp_two["detail"].startswith("共 2 個問題："))

        # drive-backup: 2 failed packages -> "共 2 個問題：".
        rec = self.root / "mp-db.json"
        mp_la = self.root / "mp-la"
        mp_la.mkdir()
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": False,
            "packages": [{"name": "p1", "ok": False}, {"name": "p2", "ok": False}],
        })
        db_two = check.drive_backup_check(rec, mp_la, NOW)
        self.assertEqual(db_two["status"], "log_error")
        self.assertIn("共 2 個問題：", db_two["detail"])

        # Fix 1: drive-backup & drive-backup-pd failed package + skipped files -> both shown with "共 N 個問題：".
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": False,
            "packages": [
                {"name": "p1", "ok": False},
                {"name": "p2", "ok": True, "skipped_secrets": [{"path": "s"}], "skipped_large": [{"path": "l"}]},
            ],
        })
        db_fail_skip = check.drive_backup_check(rec, mp_la, NOW)
        self.assertEqual(db_fail_skip["status"], "log_error")
        self.assertIn("共 2 個問題：", db_fail_skip["detail"])
        self.assertIn("p1", db_fail_skip["detail"])
        self.assertIn("有 2 個檔沒收進去，檔名在收據", db_fail_skip["detail"])

        write(rec, {
            "finished_at": (NOW - timedelta(days=9)).isoformat(),
            "ok": False,
            "packages": [
                {"name": "p1", "ok": False},
                {"name": "p2", "ok": True, "skipped_large": [{"path": "l"}]},
            ],
        })
        db_fail_skip_stale = check.drive_backup_check(rec, mp_la, NOW)
        self.assertEqual(db_fail_skip_stale["status"], "log_error")
        self.assertIn("共 3 個問題：", db_fail_skip_stale["detail"])
        self.assertIn("p1", db_fail_skip_stale["detail"])
        self.assertIn("有 1 個檔沒收進去，檔名在收據", db_fail_skip_stale["detail"])
        self.assertIn("超過 8 天", db_fail_skip_stale["detail"])

        # drive-backup-pd: over_limit + skipped -> "共 2 個問題："; stale + over_limit + skipped -> "共 3 個問題：".
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": True,
            "backup_count": 61,
            "notify_over_backups": 60,
            "over_limit": True,
            "packages": [{"name": "p1", "ok": True, "skipped_secrets": [{"path": "a"}], "skipped_large": []}],
        })
        pd_two = check.drive_backup_check(rec, mp_la, NOW, key="drive-backup-pd", name="PD 每日雲端備份",
                                          plist_name=check.DRIVE_BACKUP_PD_PLIST,
                                          max_age=check.DRIVE_BACKUP_PD_MAX_AGE,
                                          running_max_age=check.DRIVE_BACKUP_PD_RUNNING_MAX_AGE,
                                          check_daily_extras=True)
        self.assertEqual(pd_two["status"], "log_error")
        self.assertTrue(pd_two["detail"].startswith(f"最新 {NOW.isoformat()}，共 2 個問題："))
        write(rec, {
            "finished_at": (NOW - timedelta(hours=27)).isoformat(),
            "ok": True,
            "backup_count": 61,
            "notify_over_backups": 60,
            "over_limit": True,
            "packages": [{"name": "p1", "ok": True, "skipped_secrets": [{"path": "a"}], "skipped_large": []}],
        })
        pd_three = check.drive_backup_check(rec, mp_la, NOW, key="drive-backup-pd", name="PD 每日雲端備份",
                                            plist_name=check.DRIVE_BACKUP_PD_PLIST,
                                            max_age=check.DRIVE_BACKUP_PD_MAX_AGE,
                                            running_max_age=check.DRIVE_BACKUP_PD_RUNNING_MAX_AGE,
                                            check_daily_extras=True)
        self.assertEqual(pd_three["status"], "stale")
        self.assertIn("共 3 個問題：", pd_three["detail"])

    def test_cd_component_blocked_shas_and_unblocked_receipt(self) -> None:
        blk_sha = "f" * 40
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA}},
            "components": {"prod-watch": {"repo": "org/jcv-ops", "current_sha": SHA, "blocked_shas": {blk_sha: {"reason": "boom"}}}},
        })
        self.cd_log({"at_utc": "2026-12-14T03:45:00Z", "ok": True,
                     "repos": [{"repo": "org/jcv-ops", "sha": blk_sha, "status": "BLOCKED_SHA"}]})
        item = self.items()["cd-puller"]
        self.assertEqual(item["status"], "log_error")
        self.assertIn("prod-watch", item["detail"])

        # UNBLOCKED receipt does not trigger receipt error.
        write(self.paths["cd_state"], {
            "repos": {"org/jcv-ops": {"last_completed_sha": SHA}},
            "components": {"prod-watch": {"repo": "org/jcv-ops", "current_sha": SHA}},
        })
        write(self.paths["receipts"] / "unblock.json",
              {"repo": "org/jcv-ops", "component": "prod-watch", "at_utc": "2026-12-14T03:50:00Z", "sha": blk_sha, "outcome": "UNBLOCKED"})
        self.assertEqual(self.items()["cd-puller"]["status"], "ok")

    def test_ops_backup_01_prune_errors_surface_even_when_ok_true(self):
        la = self.paths["launch_agents"]
        rec = self.paths["drive_backup"]
        write(la / check.DRIVE_BACKUP_PLIST, "stub")
        write(rec, {
            "finished_at": NOW.isoformat(),
            "ok": True,
            "prune_skipped": False,
            "prune_errors": ["failed to prune 2026-12-06-090000: EACCES"],
            "packages": [],
        })
        res = self.items()["drive-backup"]
        self.assertEqual(res["status"], "log_error")
        self.assertIn("刪舊備份失敗", res["detail"])
        self.assertIn("1 筆", res["detail"])

    def test_ops_watch_01_unmeasured_surfaces_in_prod_watch_cell(self):
        write(self.paths["watch"], {
            "at_utc": NOW.isoformat(),
            "unmeasured": ["launchd", "imap:latest.json"],
        })
        res = self.items()["prod-watch"]
        self.assertEqual(res["status"], "log_error")
        self.assertIn("本輪有項目量不到", res["detail"])
        self.assertIn("launchd", res["detail"])

    def test_suspect_2_transcript_empty_whitespace_nul_and_unreadable(self):
        p = self.paths
        ep_txt = p["transcripts"] / "ep99.txt"
        for label, payload in (
            ("empty_0b", b""),
            ("whitespace", b"   \n\t\r\n"),
            ("nul_bytes", b"\x00\x00\x00"),
        ):
            with self.subTest(case=label):
                ep_txt.write_bytes(payload)
                res = check.transcript_check(p["episodes"], p["transcripts"], NOW)
                self.assertEqual(res["status"], "empty")
                self.assertIn("空檔或內容空白", res["detail"])
        ep_txt.write_bytes("ok text".encode("utf-8"))
        with patch.object(Path, "open", side_effect=PermissionError(13, "denied")):
            res = check.transcript_check(p["episodes"], p["transcripts"], NOW)
        self.assertEqual(res["status"], "empty")
        self.assertIn("無法讀取", res["detail"])

    def test_suspect_3_band_check_manual_day_today_alerts_stale_after_noon(self):
        bundle1, bundle2 = check.BANDS_EXPECTED_BUNDLES
        self._write_bands({
            bundle1: dict(self._bundle_entry(day="2026-12-14"), manual_day="2026-12-14"),
            bundle2: dict(self._bundle_entry(day="2026-12-14"), manual_day="2026-12-13"),
        })
        before_noon = datetime.fromisoformat("2026-12-14T11:59:59+08:00")
        at_noon = datetime.fromisoformat("2026-12-14T12:00:00+08:00")
        items_before = self.items(before_noon)
        self.assertEqual(items_before["band-check"]["status"], "ok")
        self.assertEqual(items_before["band-check-archive"]["status"], "ok")

        items_after = self.items(at_noon)
        self.assertEqual(items_after["band-check"]["status"], "stale")
        self.assertIn("僅手動補查", items_after["band-check"]["detail"])
        self.assertEqual(items_after["band-check-archive"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
