#!/usr/bin/env python3
"""Only synthetic runtime files, including both ends of the heartbeat contract."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ops_heartbeat as hb
import ops_prod_check as check
import ops_prod_versions as versions

SHA = "a" * 40
OTHER = "b" * 40
NAME = "deploy-drift"
GOOD = dict(status="ok", summary="正常", interval_seconds=900, consecutive_failures=0)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        base = HERE.parents[1] / ".tmp"
        base.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.directory = self.root / "macbook-monitors"
        directory = patch.object(hb, "DIRECTORY", self.directory)
        directory.start()
        self.addCleanup(directory.stop)
        self.path = self.directory / (NAME + ".json")

    def rows(self):
        doc = versions.report(self.root)
        self.assertEqual(doc["schema"], "jcv.prod-versions/v1")
        self.assertIsNotNone(datetime.fromisoformat(doc["at"]).tzinfo)
        return {row["repo"]: row for row in doc["repos"]}

    def test_sources(self):
        for path in ("portfolio-dashboard/current", "live-edit/course-adapters/courses/current"):
            link = self.root / path
            (link.parent / SHA).mkdir(parents=True)
            link.symlink_to(SHA)
        cd = self.root / "_cd/state.json"
        cd.parent.mkdir()
        cd.write_text(json.dumps({"repos": {"qw2811569/jcv-ops": {"last_completed_sha": OTHER},
                                           "other/jcv-ops": {"last_completed_sha": SHA}}}))
        git = self.root / "jcv-podcast/.git"
        git.mkdir(parents=True)
        (git / "HEAD").write_text(SHA + "\n")
        rows = self.rows()
        self.assertEqual(len(rows), 4)
        for repo, branch in (("portfolio-dashboard", "main"), ("jcv-ops", "main"),
                             ("jcv-courses", "deploy/map-login-on-32153c6a"), ("jcv-podcast", None)):
            row = rows[repo]
            self.assertEqual(row["github"], "qw2811569/" + repo)
            self.assertEqual(row["branch"], branch)
            self.assertIs(row["compare"], branch is not None)
            self.assertEqual(row["prod_sha"], OTHER if repo == "jcv-ops" else SHA)
        (git / "HEAD").write_text("ref: refs/heads/main\n")
        (git / "packed-refs").write_text(f"# comment\n{SHA} refs/heads/main2\n{OTHER} refs/heads/main\n")
        self.assertEqual(self.rows()["jcv-podcast"]["prod_sha"], OTHER)
        (git / "refs/heads").mkdir(parents=True)
        (git / "refs/heads/main").write_text(SHA.upper())
        self.assertEqual(self.rows()["jcv-podcast"]["prod_sha"], SHA)
        (git / "HEAD").write_text("ref: refs/../HEAD")
        self.assertIsNone(self.rows()["jcv-podcast"]["prod_sha"])
        self.assertEqual(self.rows()["jcv-ops"]["prod_sha"], OTHER)

    def test_missing_and_invalid_sources(self):
        for row in self.rows().values():
            self.assertIsNone(row["prod_sha"])
            self.assertTrue(row["error"])
        for repo, source, _ in versions.REPOS:
            path = self.root / source
            path.parent.mkdir(parents=True)
            if path.name == "current":
                (path.parent / "bad").mkdir()
                path.symlink_to("bad")
            else:
                path.write_text("bad")
            self.assertIsNone(self.rows()[repo]["prod_sha"])

    def test_isolated_entry_points(self):
        # Copy the release entry points, redirecting both fixed roots before execution.
        for name in ("ops_prod_versions.py", "ops_heartbeat.py", "monitor_summary.py"):
            source = (HERE / name).read_text(encoding="utf-8")
            source = source.replace(str(versions.RUNTIME), str(self.root))
            self.assertNotIn("/Volumes/JCV-Projects/runtime", source)
            (self.root / name).write_text(source, encoding="utf-8")
        cmd = [sys.executable, "-I", "-B"]
        report = subprocess.run([*cmd, "ops_prod_versions.py"], cwd=self.root, check=True,
                                timeout=10, capture_output=True)
        rows = json.loads(report.stdout)["repos"]
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["prod_sha"] is None and r["error"] for r in rows))
        directory = self.root / "jcv-ops/state/macbook-monitors"
        directory.parent.mkdir(parents=True)
        for name, raw in (("other", json.dumps(GOOD).encode()), (NAME, b"{}"), (NAME, b" " * 4097)):
            proc = subprocess.run([*cmd, "ops_heartbeat.py", "write", "--name", name],
                                  cwd=self.root, input=raw, capture_output=True, timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(directory.exists())
        subprocess.run([*cmd, "ops_heartbeat.py", "write", "--name", NAME], cwd=self.root,
                       input=json.dumps(GOOD).encode(), check=True, timeout=10)
        self.assertEqual(json.loads((directory / "deploy-drift.json").read_bytes())["status"], "ok")

    def test_reject_before_creating_directory(self):
        raw = json.dumps(GOOD).encode()
        for bad in ("../deploy-drift", "other", ""):
            with self.assertRaises(ValueError):
                hb.write(bad, raw)
        for invalid in (b"{}", b"[]", b"bad", b"\xff", raw.ljust(4097),
                        b'{"status":"fail",' + raw[1:]):
            with self.assertRaises(ValueError):
                hb.write(NAME, invalid)
        for change in (dict(status="error"), dict(summary=42), dict(received_at="fake"),
                       dict(interval_seconds=True), dict(interval_seconds=0),
                       dict(consecutive_failures=-1), dict(consecutive_failures=1.5)):
            with self.assertRaises(ValueError):
                hb.write(NAME, json.dumps({**GOOD, **change}).encode())
        self.assertFalse(self.directory.exists())

    def test_rk_versions_round_trip_and_monitor_readback(self):
        for current, error in ((SHA, None), (SHA.upper(), None), (None, "x" * 200)):
            versions = {"rk": dict(current=current, error=error)}
            hb.write(NAME, json.dumps(dict(GOOD, macbook_versions=versions)).encode())
            doc = json.loads(self.path.read_bytes())
            expected = current.lower() if current is not None else None
            self.assertEqual(doc["macbook_versions"], {"rk": dict(current=expected, error=error)})
            at = datetime.fromisoformat(doc["received_at"])
            self.assertEqual(check.monitor_check(NAME, NAME, self.path, at)["status"], "ok")
            self.assertEqual(check.monitor_check("main-ci-red", "CI", self.path, at)["status"], "empty")

    def test_invalid_versions_never_replace_previous_report(self):
        hb.write(NAME, json.dumps(GOOD).encode())
        previous = self.path.read_bytes()
        rk = dict(current=SHA, error=None)
        invalid = [
            None, [], {}, {"other": rk}, {"rk": rk, "extra": {}},
            {"rk": None}, {"rk": {"current": "1"}}, {"rk": dict(rk, extra=1)},
            {"rk": dict(rk, error=False)}, {"rk": dict(rk, error="x" * 201)},
        ]
        for value in (1, "x" * 301, "a\nb", "\r", "\x00", "\x7f", "\x85", "\u2028",
                      "x" * 210 + "/token=synthetic", "/Users/example/rk", "releases/" + SHA,
                      "/Users/someone/.local/share/rk/" + SHA, SHA[:-1], SHA + "0", SHA[:-1] + "g", SHA + "\n"):
            invalid.append({"rk": dict(rk, current=value)})
        for versions in invalid:
            with self.subTest(versions=versions), self.assertRaises(ValueError):
                hb.write(NAME, json.dumps(dict(GOOD, macbook_versions=versions)).encode())
            self.assertEqual(self.path.read_bytes(), previous)
        with self.assertRaises(ValueError):
            hb.write("main-ci-red", json.dumps(dict(GOOD, macbook_versions={"rk": rk})).encode())
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_atomic_write_modes_and_redaction(self):
        text = "result https://example.invalid/?private=x ghp_SYNTHETICFAKE Authorization: Bearer private"
        hb.write(NAME, json.dumps(dict(GOOD, summary=text)).encode().ljust(4096))
        before = self.path.read_bytes()
        doc = json.loads(before)
        self.assertNotIn("private", doc["summary"])
        self.assertNotIn("SYNTHETIC", doc["summary"])
        self.assertIn("result", doc["summary"])
        self.assertIsNotNone(datetime.fromisoformat(doc["received_at"]).tzinfo)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o644)
        with patch.object(os, "replace", side_effect=OSError("rename failed")):
            with self.assertRaises(OSError):
                hb.write(NAME, json.dumps(GOOD).encode())
        self.assertEqual(list(self.directory.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), before)
        with self.path.open("rb") as previous:
            hb.write(NAME, json.dumps(dict(GOOD, summary="字" * 250)).encode())
            self.assertEqual(previous.read(), before)
        self.assertEqual(json.loads(self.path.read_bytes())["summary"], "字" * 200)

    def test_redirected_directory_refused(self):
        self.directory.symlink_to(self.root)
        with self.assertRaises(OSError):
            hb.write(NAME, json.dumps(GOOD).encode())
        self.assertEqual(list(self.root.iterdir()), [self.directory])

    def test_report_priority_and_interval(self):
        now = datetime(2026, 12, 14, tzinfo=timezone.utc)
        for name, interval in (("deploy-drift", 1800), ("main-ci-red", 900)):
            path = self.directory / (name + ".json")
            self.assertEqual(check.monitor_check(name, name, path, now)["status"], "empty")
            limit = 2 * interval + 600
            for status, count, age, expected in (
                ("ok", 0, limit, "ok"), ("ok", 0, limit + 1, "stale"), ("fail", 1, 1, "ok"),
                ("fail", 2, 1, "log_error"), ("fail", 3, limit + 1, "stale"), ("drift", 0, 1, "stale"),
            ):
                summary = "jcv-ops 落後 85 分鐘"
                hb.write(name, json.dumps(dict(status=status, summary=summary, interval_seconds=interval,
                                               consecutive_failures=count)).encode())
                at = datetime.fromisoformat(json.loads(path.read_bytes())["received_at"])
                result = check.monitor_check(name, name, path, at + timedelta(seconds=age))
                self.assertEqual(result["status"], expected)
                self.assertIn(summary, result["detail"])
                self.assertIn(result["latest"], result["detail"])
            path.write_text(json.dumps(dict(GOOD, interval_seconds=False, received_at=now.isoformat())))
            self.assertEqual(check.monitor_check(name, name, path, now)["status"], "empty")


if __name__ == "__main__":
    unittest.main()
