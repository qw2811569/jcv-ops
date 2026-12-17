#!/usr/bin/env python3
"""Isolated tests for macmini/mount/mount-jcv-projects.sh.

Uses mock mount/hdiutil/osascript binaries, temporary directories, and a local
127.0.0.1 ThreadingHTTPServer for Telegram API simulation. Never touches real
volumes, launchd, or real credentials.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "mount-jcv-projects.sh"


def start_telegram_server(expected_token, state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            state["calls"].append({"path": self.path, "body": body})
            expected_path = f"/bot{expected_token}/sendMessage"
            if self.path != expected_path:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b'{"ok":false}')
                return
            status = state.get("status", 200)
            payload = json.dumps({"ok": state.get("ok", True)}).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


class MountScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jcv-mount-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.state_dir = self.root / "state"
        self.home_dir = self.root / "home"
        self.home_dir.mkdir()
        self.env_file = self.root / "portfolio-runtime.env"
        self.mounts_file = self.root / "mounts.txt"
        self.mounts_file.write_text("", encoding="utf-8")
        self.hdiutil_log = self.root / "hdiutil.log"
        self.osascript_log = self.root / "osascript.log"
        self.projects_bundle = self.root / "T7 Shield" / "JCV-Projects.sparsebundle"
        self.archive_bundle = self.root / "T7 Shield" / "JCV-Archive.sparsebundle"
        self.projects_mount = "/Volumes/JCV-Projects"
        self.archive_mount = "/Volumes/JCV-Archive"
        self.recovery_mount = "/Volumes/jcv-imap-recovery"
        self.fake_token = "123456:FAKE_MOUNT_TOKEN"
        self.fake_chat = "987654321"
        self.env_file.write_text(
            f"TELEGRAM_ALERT_ENABLED=true\n"
            f"TELEGRAM_BOT_TOKEN={self.fake_token}\n"
            f"TELEGRAM_CHAT_ID={self.fake_chat}\n",
            encoding="utf-8",
        )
        self.env_file.chmod(0o600)

        self.mount_bin = self.bin_dir / "mock-mount"
        self.mount_bin.write_text(
            "#!/bin/sh\n"
            'cat "$MOCK_MOUNTS_FILE"\n',
            encoding="utf-8",
        )
        self.mount_bin.chmod(0o755)

        self.hdiutil_bin = self.bin_dir / "mock-hdiutil"
        self.hdiutil_bin.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            'printf "%s\\n" "$*" >> "$MOCK_HDIUTIL_LOG"\n'
            'bundle="${3:-}"\n'
            'if [ "${MOCK_FAIL_PROJECTS:-0}" = "1" ] && [ "$bundle" = "$JCV_PROJECTS_BUNDLE" ]; then\n'
            "  exit 1\n"
            "fi\n"
            'if [ "${MOCK_FAIL_ARCHIVE:-0}" = "1" ] && [ "$bundle" = "$JCV_ARCHIVE_BUNDLE" ]; then\n'
            "  exit 1\n"
            "fi\n"
            'if [ "$bundle" = "$JCV_PROJECTS_BUNDLE" ]; then\n'
            '  printf "/dev/disk99s1 on %s (apfs, local)\\n" "$JCV_PROJECTS_MOUNT" >> "$MOCK_MOUNTS_FILE"\n'
            'elif [ "$bundle" = "$JCV_ARCHIVE_BUNDLE" ]; then\n'
            '  printf "/dev/disk98s1 on %s (apfs, local)\\n" "$JCV_ARCHIVE_MOUNT" >> "$MOCK_MOUNTS_FILE"\n'
            "fi\n",
            encoding="utf-8",
        )
        self.hdiutil_bin.chmod(0o755)

        self.osascript_bin = self.bin_dir / "mock-osascript"
        self.osascript_bin.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "$*" >> "$MOCK_OSASCRIPT_LOG"\n',
            encoding="utf-8",
        )
        self.osascript_bin.chmod(0o755)

    def make_env(self, api_base="http://127.0.0.1:9", now_epoch=1765200000, max_attempts=2, extra=None):
        env = {
            "HOME": str(self.home_dir),
            "TMPDIR": str(self.root),
            "PATH": "/usr/bin:/bin",
            "JCV_PROJECTS_BUNDLE": str(self.projects_bundle),
            "JCV_ARCHIVE_BUNDLE": str(self.archive_bundle),
            "JCV_PROJECTS_MOUNT": self.projects_mount,
            "JCV_ARCHIVE_MOUNT": self.archive_mount,
            "JCV_IMAP_RECOVERY_MOUNT": self.recovery_mount,
            "JCV_MOUNT_MAX_ATTEMPTS": str(max_attempts),
            "JCV_MOUNT_SLEEP_SECONDS": "0",
            "JCV_MOUNT_BIN": str(self.mount_bin),
            "JCV_HDIUTIL_BIN": str(self.hdiutil_bin),
            "JCV_OSASCRIPT_BIN": str(self.osascript_bin),
            "JCV_PYTHON_BIN": sys.executable,
            "JCV_MOUNT_ENV_FILE": str(self.env_file),
            "JCV_MOUNT_STATE_DIR": str(self.state_dir),
            "JCV_MOUNT_THROTTLE_SECONDS": "21600",
            "TELEGRAM_API_BASE": api_base,
            "JCV_MOUNT_NOW_EPOCH": str(now_epoch),
            "JCV_MOUNT_BOOT_SESSION": "test-boot",
            "MOCK_MOUNTS_FILE": str(self.mounts_file),
            "MOCK_HDIUTIL_LOG": str(self.hdiutil_log),
            "MOCK_OSASCRIPT_LOG": str(self.osascript_log),
        }
        if extra:
            env.update(extra)
        return env

    def run_mount(self, *args, env):
        return subprocess.run(
            ["/bin/bash", str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )

    def test_already_mounted_succeeds_and_records_recovery_volume(self):
        tg_state = {"calls": []}
        srv, _ = start_telegram_server(self.fake_token, tg_state)
        try:
            self.mounts_file.write_text(
                f"/dev/disk5s1 on {self.projects_mount} (apfs, local)\n"
                f"/dev/disk6s1 on {self.recovery_mount} (apfs, local)\n",
                encoding="utf-8",
            )
            self.archive_bundle.mkdir(parents=True)
            res = self.run_mount(env=self.make_env(api_base=f"http://127.0.0.1:{srv.server_port}"))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("already mounted", res.stdout)
            self.assertIn("jcv-imap-recovery: mounted", res.stdout)
            self.assertEqual(len(tg_state["calls"]), 0)
            self.assertFalse(self.osascript_log.exists())
            hdi_lines = self.hdiutil_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(hdi_lines), 1)
            self.assertIn("JCV-Archive.sparsebundle", hdi_lines[0])

            state_file = self.state_dir / "mount-state.json"
            self.assertEqual(stat.S_IMODE(state_file.stat().st_mode), 0o600)
            state_doc = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state_doc["last_outcome"], "ok")
            self.assertTrue(state_doc["volumes"]["jcv_projects"]["mounted"])
            self.assertTrue(state_doc["volumes"]["jcv_archive"]["mounted"])
            self.assertTrue(state_doc["volumes"]["jcv_imap_recovery"]["mounted"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cold_attach_alerts_once_until_recovery_volume_is_mounted(self):
        tg_state = {"calls": []}
        srv, _ = start_telegram_server(self.fake_token, tg_state)
        try:
            self.projects_bundle.mkdir(parents=True)
            self.archive_bundle.mkdir(parents=True)
            api_base = f"http://127.0.0.1:{srv.server_port}"
            res = self.run_mount(env=self.make_env(api_base=api_base))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("mounted (/Volumes/JCV-Projects)", res.stdout)
            self.assertIn("archive mounted (/Volumes/JCV-Archive)", res.stdout)
            self.assertIn("jcv-imap-recovery: unmounted", res.stdout)
            self.assertEqual(len(tg_state["calls"]), 1)
            self.assertIn("[告警]", tg_state["calls"][0]["body"]["text"])
            self.assertIn("本人用密碼掛上", tg_state["calls"][0]["body"]["text"])

            state_doc = json.loads((self.state_dir / "mount-state.json").read_text(encoding="utf-8"))
            self.assertTrue(state_doc["volumes"]["jcv_projects"]["mounted"])
            self.assertTrue(state_doc["volumes"]["jcv_archive"]["mounted"])
            self.assertFalse(state_doc["volumes"]["jcv_imap_recovery"]["mounted"])
            self.assertIn("imap_recovery_unmounted", state_doc["active_issues"])
            self.assertEqual(state_doc["telegram_status"], "sent")

            # Still missing after the SSD alert throttle expires.
            self.run_mount(env=self.make_env(api_base=api_base, now_epoch=1765286400))
            self.assertEqual(len(tg_state["calls"]), 1)
            with self.mounts_file.open("a") as stream:
                stream.write(f"/dev/disk6s1 on {self.recovery_mount} (apfs, local)\n")
            for epoch in (1765286500, 1765286600):
                self.assertEqual(self.run_mount(env=self.make_env(api_base, epoch)).returncode, 0)
            self.assertEqual(len(tg_state["calls"]), 2)
            self.assertIn("[恢復]", tg_state["calls"][1]["body"]["text"])
            self.assertIn(self.recovery_mount, tg_state["calls"][1]["body"]["text"])
            self.assertEqual(json.loads((self.state_dir / "mount-state.json").read_text())["active_issues"], {})
        finally:
            srv.shutdown()
            srv.server_close()

    def test_recovery_volume_desktop_alert_resets_after_remount(self):
        self.env_file.write_text("TELEGRAM_ALERT_ENABLED=false\n")
        projects = f"/dev/disk5s1 on {self.projects_mount} (apfs, local)\n"
        recovery = f"/dev/disk6s1 on {self.recovery_mount} (apfs, local)\n"
        for step, (mounted, count) in enumerate(((False, 1), (False, 1), (True, 2), (True, 2), (False, 3))):
            self.mounts_file.write_text(projects + (recovery if mounted else ""))
            res = self.run_mount(env=self.make_env(now_epoch=1765200000 + step * 86400))
            self.assertEqual(res.returncode, 0, res.stderr)
            state = json.loads((self.state_dir / "mount-state.json").read_text())
            self.assertEqual("imap_recovery_unmounted" in state["active_issues"], not mounted)
            self.assertEqual(len(self.osascript_log.read_text().splitlines()), count)
        self.assertFalse(self.hdiutil_log.exists())

    def test_new_boot_alerts_even_if_manual_remount_was_not_observed(self):
        self.env_file.write_text("TELEGRAM_ALERT_ENABLED=false\n")
        self.mounts_file.write_text(f"/dev/disk5s1 on {self.projects_mount} (apfs, local)\n")
        for step, (boot, count) in enumerate((("a", 1), ("", 1), ("a", 1), ("b", 2), ("b", 2))):
            env = self.make_env(now_epoch=1765200000 + step * 60, extra={"JCV_MOUNT_BOOT_SESSION": boot})
            self.assertEqual(self.run_mount(env=env).returncode, 0)
            self.assertEqual(len(self.osascript_log.read_text().splitlines()), count)
            state = json.loads((self.state_dir / "mount-state.json").read_text())
            issue = state["active_issues"]["imap_recovery_unmounted"]
            self.assertEqual(issue["boot_session"], boot or "a")
            self.assertEqual(issue["notified_count"], 1)

    def test_recovery_volume_retries_telegram_without_repeating_desktop(self):
        projects = f"/dev/disk5s1 on {self.projects_mount} (apfs, local)\n"
        recovery = f"/dev/disk6s1 on {self.recovery_mount} (apfs, local)\n"
        self.mounts_file.write_text(projects)
        key = "imap_recovery_unmounted"

        def run(epoch, status="INVALID_API_BASE"):
            res = self.run_mount(env=self.make_env(api_base="invalid", now_epoch=epoch))
            self.assertEqual(res.returncode, 0, res.stderr)
            state = json.loads((self.state_dir / "mount-state.json").read_text())
            self.assertEqual(state["telegram_status"], status)
            return state

        for epoch in (1765200000, 1765200060):
            self.assertIsNone(run(epoch)["active_issues"][key]["last_notified_epoch"])
        self.assertEqual(len(self.osascript_log.read_text().splitlines()), 1)
        self.mounts_file.write_text(projects + recovery)
        self.assertNotIn(key, run(1765200120, "none")["pending_recoveries"])
        self.assertEqual(len(self.osascript_log.read_text().splitlines()), 2)

        # Only a delivered alert should queue a Telegram recovery.
        self.mounts_file.write_text(projects)
        self.env_file.write_text("TELEGRAM_ALERT_ENABLED=false\n")
        run(1765200180, "disabled")
        self.env_file.write_text("TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN=fake\nTELEGRAM_CHAT_ID=fake\n")
        self.mounts_file.write_text(projects + recovery)
        for epoch in (1765200240, 1765200300):
            state = run(epoch)
            self.assertNotIn(key, state["active_issues"])
            self.assertEqual(state["pending_recoveries"][key]["recovered_epoch"], 1765200240)
        self.assertEqual(len(self.osascript_log.read_text().splitlines()), 4)
        self.mounts_file.write_text(projects)
        self.assertNotIn(key, run(1765200360)["pending_recoveries"])

    def test_archive_attach_failure_is_non_fatal(self):
        self.projects_bundle.mkdir(parents=True)
        self.archive_bundle.mkdir(parents=True)
        res = self.run_mount(env=self.make_env(extra={"MOCK_FAIL_ARCHIVE": "1"}))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("archive attach failed (non-fatal)", res.stdout)
        state_doc = json.loads((self.state_dir / "mount-state.json").read_text(encoding="utf-8"))
        self.assertTrue(state_doc["volumes"]["jcv_projects"]["mounted"])
        self.assertFalse(state_doc["volumes"]["jcv_archive"]["mounted"])

    def test_attach_failure_retries_and_alerts_telegram(self):
        tg_state = {"calls": []}
        srv, _ = start_telegram_server(self.fake_token, tg_state)
        try:
            self.projects_bundle.mkdir(parents=True)
            res = self.run_mount(
                env=self.make_env(
                    api_base=f"http://127.0.0.1:{srv.server_port}",
                    max_attempts=3,
                    extra={"MOCK_FAIL_PROJECTS": "1"},
                )
            )
            self.assertEqual(res.returncode, 1)
            self.assertIn("FAILED (attach_failed)", res.stdout)
            self.assertEqual(len(self.hdiutil_log.read_text(encoding="utf-8").splitlines()), 3)
            self.assertEqual(len(tg_state["calls"]), 1)
            self.assertIn("attach_failed", tg_state["calls"][0]["body"]["text"])
            self.assertTrue(self.osascript_log.exists())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_timeout_sends_telegram_and_dedupes_then_recovers(self):
        tg_state = {"calls": []}
        srv, _ = start_telegram_server(self.fake_token, tg_state)
        try:
            base_epoch = 1765200000
            api_base = f"http://127.0.0.1:{srv.server_port}"

            # T=0: bundle missing -> primary Telegram + secondary osascript
            r1 = self.run_mount(env=self.make_env(api_base=api_base, now_epoch=base_epoch))
            self.assertEqual(r1.returncode, 1)
            self.assertIn("FAILED (bundle_not_found)", r1.stdout)
            self.assertIn("jcv-imap-recovery: unmounted", r1.stdout)
            self.assertEqual(len(tg_state["calls"]), 1)
            self.assertIn("[告警]", tg_state["calls"][0]["body"]["text"])
            self.assertIn("bundle_not_found", tg_state["calls"][0]["body"]["text"])
            self.assertIn("telegram=sent", r1.stdout)
            self.assertEqual(len(self.osascript_log.read_text(encoding="utf-8").splitlines()), 1)

            # Secret non-leakage check
            state_raw = (self.state_dir / "mount-state.json").read_text(encoding="utf-8")
            combined = r1.stdout + r1.stderr + state_raw
            self.assertNotIn(self.fake_token, combined)
            self.assertNotIn(self.fake_chat, combined)

            # T=+1h (within 6h throttle): deduped (0 new Telegram, 0 new osascript)
            r2 = self.run_mount(env=self.make_env(api_base=api_base, now_epoch=base_epoch + 3600))
            self.assertEqual(r2.returncode, 1)
            self.assertIn("suppressed", r2.stdout)
            self.assertEqual(len(tg_state["calls"]), 1)
            self.assertEqual(len(self.osascript_log.read_text(encoding="utf-8").splitlines()), 1)

            # Clock stepped backward before NTP sync: must not silently suppress alert
            r_back = self.run_mount(env=self.make_env(api_base=api_base, now_epoch=base_epoch - 60))
            self.assertEqual(r_back.returncode, 1)
            self.assertEqual(len(tg_state["calls"]), 2)

            # T=+7h (past 6h throttle): alerts again
            r3 = self.run_mount(env=self.make_env(api_base=api_base, now_epoch=base_epoch + 25200))
            self.assertEqual(r3.returncode, 1)
            self.assertEqual(len(tg_state["calls"]), 3)
            self.assertEqual(len(self.osascript_log.read_text(encoding="utf-8").splitlines()), 3)

            # T=+7h10m: SSD appears -> recovery alert once, then quiet on next run
            self.projects_bundle.mkdir(parents=True)
            r4 = self.run_mount(env=self.make_env(api_base=api_base, now_epoch=base_epoch + 25800))
            self.assertEqual(r4.returncode, 0, r4.stderr)
            self.assertEqual(len(tg_state["calls"]), 4)
            self.assertIn("[恢復]", tg_state["calls"][3]["body"]["text"])
            self.assertIn("telegram=sent", r4.stdout)
            state = json.loads((self.state_dir / "mount-state.json").read_text())
            self.assertEqual(set(state["active_issues"]), {"imap_recovery_unmounted"})

            r5 = self.run_mount(env=self.make_env(api_base=api_base, now_epoch=base_epoch + 26400))
            self.assertEqual(r5.returncode, 0, r5.stderr)
            self.assertEqual(len(tg_state["calls"]), 4)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_failed_telegram_delivery_does_not_suppress_retry(self):
        # Closed loopback port 127.0.0.1:9 -> network failure
        r1 = self.run_mount(env=self.make_env(api_base="http://127.0.0.1:9", now_epoch=1765200000))
        self.assertEqual(r1.returncode, 1)
        self.assertTrue(self.osascript_log.exists())
        state_doc = json.loads((self.state_dir / "mount-state.json").read_text(encoding="utf-8"))
        self.assertIsNone(state_doc["active_issues"]["mount:jcv-projects:failed"]["last_notified_epoch"])

        # Now Telegram recovers -> retry immediately even within 6h
        tg_state = {"calls": []}
        srv, _ = start_telegram_server(self.fake_token, tg_state)
        try:
            r2 = self.run_mount(
                env=self.make_env(api_base=f"http://127.0.0.1:{srv.server_port}", now_epoch=1765200060)
            )
            self.assertEqual(r2.returncode, 1)
            self.assertEqual(len(tg_state["calls"]), 1)
            state_doc2 = json.loads((self.state_dir / "mount-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_doc2["active_issues"]["mount:jcv-projects:failed"]["last_notified_epoch"], 1765200060)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_telegram_disabled_uses_osascript_and_dedupes(self):
        self.env_file.write_text(
            f"TELEGRAM_ALERT_ENABLED=false\n"
            f"TELEGRAM_BOT_TOKEN={self.fake_token}\n"
            f"TELEGRAM_CHAT_ID={self.fake_chat}\n",
            encoding="utf-8",
        )
        tg_state = {"calls": []}
        srv, _ = start_telegram_server(self.fake_token, tg_state)
        try:
            api_base = f"http://127.0.0.1:{srv.server_port}"
            r1 = self.run_mount(env=self.make_env(api_base=api_base, now_epoch=1765200000))
            self.assertEqual(r1.returncode, 1)
            self.assertEqual(len(tg_state["calls"]), 0)
            self.assertEqual(len(self.osascript_log.read_text(encoding="utf-8").splitlines()), 1)

            r2 = self.run_mount(env=self.make_env(api_base=api_base, now_epoch=1765200300))
            self.assertEqual(r2.returncode, 1)
            self.assertEqual(len(self.osascript_log.read_text(encoding="utf-8").splitlines()), 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_dry_run_is_read_only_and_leaks_no_secrets(self):
        # Missing mount and bundle -> exit 1, still outputs JSON readiness
        r_missing = self.run_mount("--dry-run", env=self.make_env())
        self.assertEqual(r_missing.returncode, 1)
        doc_missing = json.loads(r_missing.stdout)
        self.assertEqual(doc_missing["schema"], "jcv.mount-dry-run/v1")
        self.assertFalse(doc_missing["volumes"]["jcv_projects"]["mounted"])
        self.assertFalse(doc_missing["volumes"]["jcv_projects"]["bundle_exists"])
        self.assertFalse(doc_missing["volumes"]["jcv_imap_recovery"]["mounted"])
        self.assertTrue(doc_missing["telegram"]["credentials_present"])
        self.assertTrue(doc_missing["telegram"]["enabled"])
        self.assertNotIn(self.fake_token, r_missing.stdout + r_missing.stderr)
        self.assertNotIn(self.fake_chat, r_missing.stdout + r_missing.stderr)
        self.assertFalse(self.hdiutil_log.exists())
        self.assertFalse(self.osascript_log.exists())
        self.assertFalse(self.state_dir.exists())

        # Mounted -> exit 0, zero side effects
        self.mounts_file.write_text(f"/dev/disk5s1 on {self.projects_mount} (apfs, local)\n", encoding="utf-8")
        r_ok = self.run_mount("--dry-run", env=self.make_env())
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        doc_ok = json.loads(r_ok.stdout)
        self.assertTrue(doc_ok["volumes"]["jcv_projects"]["mounted"])
        self.assertFalse(self.hdiutil_log.exists())
        self.assertFalse(self.state_dir.exists())

    def test_readonly_state_dir_still_sends_alert(self):
        tg_state = {"calls": []}
        srv, _ = start_telegram_server(self.fake_token, tg_state)
        try:
            self.state_dir.mkdir(mode=0o500)
            try:
                res = self.run_mount(env=self.make_env(api_base=f"http://127.0.0.1:{srv.server_port}"))
            finally:
                self.state_dir.chmod(0o700)
            self.assertEqual(res.returncode, 1)
            self.assertEqual(len(tg_state["calls"]), 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_shell_syntax(self):
        bash_res = subprocess.run(["/bin/bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(bash_res.returncode, 0, bash_res.stderr)
        zsh_bin = shutil.which("zsh")
        if zsh_bin:
            zsh_res = subprocess.run([zsh_bin, "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
            self.assertEqual(zsh_res.returncode, 0, zsh_res.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
