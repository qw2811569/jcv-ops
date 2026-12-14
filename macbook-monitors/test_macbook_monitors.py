#!/usr/bin/env python3
"""CLI tests with a private HOME and a PATH containing only our two fakes."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import heartbeat_wrap
import deploy_drift

SHA = "a" * 40
BRANCH = "deploy/map-login-on-32153c6a"
REMOTE = "/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current"
SSH = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "mac-mini", "/usr/bin/python3", "-I", "-B"]
FAKE = """
import json, os, sys
from pathlib import Path
root = Path.home()
args = sys.argv[1:]
with (root / "calls").open("a") as stream:
    print(json.dumps([Path(sys.argv[0]).name, *args]), file=stream)
if Path(sys.argv[0]).name == "gh":
    action = "gh"
elif args[-1].endswith("ops_prod_versions.py"):
    action = "ssh"
    if "-n" not in args and sys.stdin.buffer.read():
        sys.exit(8)  # SSH consumed the caller's remaining commands.
else:
    action = "send"
    (root / "heartbeat").write_bytes(sys.stdin.buffer.read())
if os.getenv("FAIL") == action:
    print("synthetic private diagnostic", file=sys.stderr)
    sys.exit(7)
if action != "send":
    print((root / action).read_text())
"""


class MacBookTests(unittest.TestCase):
    def setUp(self):
        base = HERE.parent / ".tmp"
        base.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        for name in ("ssh", "gh"):
            path = bin_dir / name
            path.write_text("#!" + sys.executable + "\n" + FAKE)
            path.chmod(0o700)
        self.env = {"HOME": str(self.home), "PATH": str(bin_dir)}
        self.jobs = self.home / "jcv-jobs"
        self.repos = [dict(repo=repo, prod_sha=SHA, github="qw2811569/" + repo, branch=branch,
                           source="fixture", compare=bool(branch)) for repo, branch in (
                               ("portfolio-dashboard", "main"), ("jcv-courses", BRANCH),
                               ("jcv-ops", "main"), ("jcv-podcast", None))]
        self.versions()
        self.head(SHA, 7200)

    def versions(self):
        doc = dict(schema="jcv.prod-versions/v1", at="2026-12-14T12:00:00+08:00", repos=self.repos)
        (self.home / "ssh").write_text(json.dumps(doc))

    def head(self, sha, age):
        at = datetime.now(timezone.utc) - timedelta(seconds=age)
        commit = dict(committer=dict(date=at.isoformat().replace("+00:00", "Z")),
                      author=dict(date="2000-01-01T00:00:00Z"))
        (self.home / "gh").write_text(json.dumps(dict(sha=sha, commit=commit)))

    def cli(self, *args, fail="", rc=0, script="deploy_drift.py"):
        path = self.home / "heartbeat"
        path.unlink(missing_ok=True)
        proc = subprocess.run([sys.executable, "-I", "-B", str(HERE / script), *args],
                              env=dict(self.env, FAIL=fail), cwd=self.home,
                              input=b"next command\n", capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, rc, proc.stderr)
        self.beat = json.loads(path.read_bytes())
        self.assertNotIn("synthetic private diagnostic", self.beat["summary"])
        return proc

    def test_launch_agent_homebrew_fallback(self):
        with patch.object(deploy_drift.shutil, "which", side_effect=[None, "/opt/homebrew/bin/gh"]) as which:
            self.assertEqual(deploy_drift.gh_command(), "/opt/homebrew/bin/gh")
            which.assert_called_with("gh", path="/opt/homebrew/bin:/usr/local/bin")

    def test_install_ssh_leaves_next_command_on_stdin(self):
        card = (HERE / "INSTALL.md").read_text()
        probe, = [line for line in card.splitlines() if line.startswith("ssh ")]
        subprocess.run(["/bin/sh", "-ec", '"$@"\nread -r next\n[ "$next" = "next command" ]',
                        "install", *shlex.split(probe)],
                       env=self.env, cwd=self.home, input=b"next command\n",
                       capture_output=True, check=True, timeout=10)

    def test_equal_and_transport(self):
        self.cli()
        self.assertEqual(self.beat["status"], "ok")
        rk = self.beat["macbook_versions"]["rk"]
        self.assertIsNone(rk["current"])
        self.assertIn("ENOENT", rk["error"])
        self.assertEqual(self.beat["interval_seconds"], 1800)
        calls = [json.loads(line) for line in (self.home / "calls").read_text().splitlines()]
        self.assertEqual(calls, [
            ["ssh", *SSH, REMOTE + "/ops_prod_versions.py"],
            ["gh", "api", "repos/qw2811569/portfolio-dashboard/commits/main"],
            ["gh", "api", "repos/qw2811569/jcv-courses/commits/deploy%2Fmap-login-on-32153c6a"],
            ["gh", "api", "repos/qw2811569/jcv-ops/commits/main"],
            ["ssh", *SSH, REMOTE + "/ops_heartbeat.py", "write", "--name", "deploy-drift"],
        ])

    def test_rk_reports_only_sha_even_on_monitor_failure(self):
        link = self.home / ".local/share/rk/current"
        link.parent.mkdir(parents=True)
        version = "958ca5f" + "0" * 33
        for target in ("/Users/someone/.local/share/rk/" + version, "../releases/" + version.upper(), version):
            with self.subTest(target=target):
                link.unlink(missing_ok=True)
                link.symlink_to(target)
                self.cli(fail="ssh", rc=1)
                self.assertEqual(self.beat["status"], "fail")
                self.assertEqual(self.beat["macbook_versions"], {"rk": {"current": version, "error": None}})
                self.assertNotIn(target, (self.jobs / "logs/deploy-drift.log").read_text())

    def test_unreportable_rk_does_not_drop_heartbeat(self):
        link = self.home / "custom"
        for target in ("/Users/example/rk", "x" * 301, "one\ntwo", SHA[:-1] + "g",
                       SHA[:-1], SHA + "0", SHA + "\n", "one\ntwo/" + SHA):
            with self.subTest(target=target):
                link.unlink(missing_ok=True)
                link.symlink_to(target)
                self.cli("--rk-current", str(link))
                self.assertEqual(self.beat["status"], "ok")
                rk = self.beat["macbook_versions"]["rk"]
                self.assertEqual(rk, {"current": None, "error": "not a sha"})
        with patch.object(deploy_drift.os, "readlink", return_value="bad\udcff"):
            self.assertIsNone(deploy_drift.rk_version(link)["current"])

    def test_rk_override_and_regular_file_do_not_change_drift(self):
        link = self.home / "custom"
        link.write_text("not a version")
        self.head("b" * 40, 7200)
        self.cli("--rk-current", str(link))
        self.assertEqual(self.beat["status"], "drift")
        self.assertEqual(self.beat["consecutive_failures"], 0)
        rk = self.beat["macbook_versions"]["rk"]
        self.assertIsNone(rk["current"])
        self.assertIn("symlink", rk["error"])

    def test_grace_and_drift_use_committer(self):
        self.head("b" * 40, 1800)
        self.cli()
        self.assertEqual(self.beat["status"], "ok")
        self.cli("--grace-seconds", "600", "--interval", "750")
        self.assertEqual(self.beat["interval_seconds"], 750)
        self.assertEqual(self.beat["status"], "drift")
        for row in self.repos[:3]:
            self.assertIn(row["repo"] + " 落後 30 分鐘", self.beat["summary"])
        self.assertNotIn("jcv-podcast", self.beat["summary"])
        self.head("b" * 40, 3900)
        self.cli()
        self.assertEqual(self.beat["status"], "drift")

    def test_failed_runs_and_recovery(self):
        for count, fail in enumerate(("ssh", "gh", ""), start=1):
            if not fail:
                (self.home / "gh").write_text("{")
            self.cli(fail=fail, rc=1)
            self.assertEqual(self.beat["status"], "fail")
            self.assertEqual(self.beat["consecutive_failures"], count)
            if fail:
                self.assertIn("rc=7", self.beat["summary"])
        self.head(SHA, 0)
        self.cli()
        self.assertEqual(self.beat["consecutive_failures"], 0)
        state = json.loads((self.jobs / "monitor/deploy-drift.state").read_bytes())
        self.assertEqual(state["consecutive_failures"], 0)
        self.repos[0].update(prod_sha=None, error="missing")
        self.versions()
        self.cli(rc=1)
        self.assertIn("portfolio-dashboard", self.beat["summary"])
        for raw in ("[]", "broken", '{"schema":"jcv.prod-versions/v1","repos":[]}'):
            (self.home / "ssh").write_text(raw)
            self.cli(rc=1)
            self.assertEqual(self.beat["status"], "fail")

    def test_transport_failure_only_local(self):
        self.cli()
        proc = self.cli(fail="send", rc=1)
        self.assertEqual((proc.stdout, proc.stderr), (b"", b""))
        lines = (self.jobs / "logs/deploy-drift.log").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[-1])["errors"], ["heartbeat"])
        self.assertNotIn("private diagnostic", lines[-1])

    def test_wrap_preserves_bytes_rc_and_resets_state(self):
        for rc, count, fail in ((4, 1, ""), (5, 2, "send"), (0, 0, ""), (0, 0, "send")):
            code = (r'import sys; sys.stdout.buffer.write(b"\xff\nresult\n\n"); '
                    r'sys.stderr.write("bad\nlast token=synthetic\n \n"); sys.exit(' + str(rc) + ')')
            proc = self.cli("--name", "main-ci-red", "--interval", "900", "--", sys.executable,
                            "-c", code, script="heartbeat_wrap.py", rc=rc, fail=fail)
            self.assertEqual(proc.stdout, b"\xff\nresult\n\n")
            self.assertEqual(proc.stderr, b"bad\nlast token=synthetic\n \n" +
                             (b"monitor: heartbeat failed\n" if fail else b""))
            self.assertEqual(self.beat["status"], "fail" if rc else "ok")
            self.assertNotIn("macbook_versions", self.beat)
            self.assertEqual(self.beat["summary"], "last [REDACTED]" if rc else "result")
            self.assertEqual(self.beat["consecutive_failures"], count)
            state = json.loads((self.jobs / "monitor/main-ci-red.hb-state").read_bytes())
            self.assertEqual(state["consecutive_failures"], count)

    def test_wrapper_timeout(self):
        rc, _, _ = heartbeat_wrap.run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.1)
        self.assertEqual(rc, 124)


if __name__ == "__main__":
    unittest.main()
