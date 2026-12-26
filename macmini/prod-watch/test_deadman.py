#!/usr/bin/env python3
"""Offline tests for the independent prod-watch deadman watchdog."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import deadman  # noqa: E402

NOW = datetime.fromisoformat("2026-12-24T12:00:00+00:00")
TOKEN = "123456:SYNTHETIC_SECRET_TOKEN_XYZ"
CHAT_ID = "-100999888777"


class _FakeTelegramServer:
    def __init__(self):
        self.messages = []
        self.paths = []
        self.status_code = 200
        self.response_body = {"ok": True}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                outer.paths.append(self.path)
                outer.messages.append(json.loads(raw.decode("utf-8")))
                payload = json.dumps(outer.response_body).encode("utf-8")
                self.send_response(outer.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format, *args):
                return

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _sysctl_old(key: str) -> str:
    old = int((NOW - timedelta(hours=5)).timestamp())
    if key == "kern.boottime":
        return f"{{ sec = {old}, usec = 0 }} Tue Dec 24 07:00:00 2026"
    if key == "kern.waketime":
        return "{ sec = 0, usec = 0 } Thu Jan  1 08:00:00 1970"
    return ""


class DeadmanTests(unittest.TestCase):
    def setUp(self):
        env_tmp = os.environ.get("TMPDIR")
        base = Path(env_tmp) if env_tmp else HERE.parents[1] / ".tmp"
        base.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.latest = self.root / "latest.json"
        self.state_dir = self.root / "deadman-state"
        self.env_file = self.root / "runtime.env"
        self.env_file.write_text(
            f'TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN="{TOKEN}"\nTELEGRAM_CHAT_ID={CHAT_ID}\n',
            encoding="utf-8",
        )
        self.tg = _FakeTelegramServer()
        self.addCleanup(self.tg.close)

    def run_once(self, now=NOW, sysctl_fn=_sysctl_old, check_only=False):
        return deadman.run_check(
            latest_path=self.latest,
            state_dir=self.state_dir,
            env_file=str(self.env_file),
            api_base=self.tg.base_url,
            timeout=5.0,
            check_only=check_only,
            now=now,
            sysctl_fn=sysctl_fn,
        )

    def write_latest(self, at_utc: datetime):
        self.latest.write_text(json.dumps({"at_utc": at_utc.isoformat()}), encoding="utf-8")

    def test_stale_46m_alerts_once_for_five_rounds_then_recovers_once(self):
        last_seen = NOW - timedelta(minutes=46)
        self.write_latest(last_seen)
        for i in range(5):
            res = self.run_once(now=NOW + timedelta(minutes=15 * i))
            self.assertFalse(res["healthy"])
            self.assertTrue(res["alerted"])
        self.assertEqual(len(self.tg.messages), 1)
        self.assertEqual(self.tg.paths[0], f"/bot{TOKEN}/sendMessage")
        text = self.tg.messages[0]["text"]
        self.assertIn("巡檢停了，最後一次是 2026-12-24 19:14:00", text)
        self.assertNotIn(TOKEN, json.dumps(res))
        self.assertNotIn(CHAT_ID, json.dumps(res))
        state_text = (self.state_dir / "state.json").read_text(encoding="utf-8")
        self.assertNotIn(TOKEN, state_text)
        self.assertNotIn(CHAT_ID, state_text)
        mode = stat.S_IMODE((self.state_dir / "state.json").stat().st_mode)
        self.assertEqual(mode, 0o600)

        recover_now = NOW + timedelta(minutes=75)
        self.write_latest(recover_now - timedelta(minutes=5))
        res = self.run_once(now=recover_now)
        self.assertTrue(res["healthy"])
        self.assertFalse(res["alerted"])
        self.assertEqual(len(self.tg.messages), 2)
        self.assertIn("巡檢恢復", self.tg.messages[1]["text"])
        state_text = (self.state_dir / "state.json").read_text(encoding="utf-8")
        self.assertNotIn(TOKEN, state_text)
        self.assertNotIn(CHAT_ID, state_text)

        res = self.run_once(now=recover_now + timedelta(minutes=15))
        self.assertTrue(res["healthy"])
        self.assertEqual(len(self.tg.messages), 2)

    def test_45m_boundary_is_healthy(self):
        self.write_latest(NOW - timedelta(minutes=45))
        res = self.run_once()
        self.assertTrue(res["healthy"])
        self.assertEqual(len(self.tg.messages), 0)

    def test_missing_file_alerts_once(self):
        res = self.run_once()
        self.assertFalse(res["healthy"])
        self.assertEqual(res["reason"], "missing")
        self.assertEqual(len(self.tg.messages), 1)
        self.assertIn("巡檢停了，最後一次是 不明", self.tg.messages[0]["text"])

    def test_corrupt_files_alert(self):
        for payload in (b"{broken", b"[]", b"{}", b'{"at_utc":"bad"}', b'{"at_utc":"2026-12-24T12:00:00"}'):
            with self.subTest(payload=payload):
                if self.state_dir.exists():
                    for p in self.state_dir.iterdir():
                        p.unlink()
                self.tg.messages.clear()
                self.latest.write_bytes(payload)
                res = self.run_once()
                self.assertFalse(res["healthy"])
                self.assertEqual(res["reason"], "corrupt")
                self.assertEqual(len(self.tg.messages), 1)
                self.assertIn("巡檢停了，最後一次是 不明", self.tg.messages[0]["text"])

    def test_future_at_utc_over_5m_is_corrupt_but_4m_is_ok(self):
        self.write_latest(NOW + timedelta(minutes=4))
        self.assertTrue(self.run_once()["healthy"])
        self.assertEqual(len(self.tg.messages), 0)

        self.write_latest(NOW + timedelta(minutes=6))
        res = self.run_once()
        self.assertFalse(res["healthy"])
        self.assertEqual(res["reason"], "future")
        self.assertEqual(len(self.tg.messages), 1)
        self.assertIn("時間在未來", self.tg.messages[0]["text"])

    def test_send_failure_retries_without_leaking_credentials(self):
        self.write_latest(NOW - timedelta(minutes=46))
        self.tg.status_code = 500
        self.tg.response_body = {"ok": False, "description": f"bad {TOKEN} {CHAT_ID}"}
        res1 = self.run_once()
        self.assertFalse(res1["alerted"])
        self.assertEqual(res1["telegram"], "HTTP_500_API_NOT_OK")
        serialized = json.dumps(res1) + (self.state_dir / "state.json").read_text(encoding="utf-8")
        self.assertNotIn(TOKEN, serialized)
        self.assertNotIn(CHAT_ID, serialized)

        self.tg.status_code = 200
        self.tg.response_body = {"ok": True}
        res2 = self.run_once(now=NOW + timedelta(minutes=15))
        self.assertTrue(res2["alerted"])
        self.assertEqual(res2["telegram"], "sent")
        self.assertEqual(len(self.tg.messages), 2)

    def test_boot_and_wake_grace_suppresses_for_20_minutes(self):
        self.write_latest(NOW - timedelta(minutes=46))

        def recent_boot(key: str) -> str:
            ts = int((NOW - timedelta(minutes=10)).timestamp())
            return f"{{ sec = {ts}, usec = 0 }}" if key == "kern.boottime" else "{ sec = 0, usec = 0 }"

        res = self.run_once(sysctl_fn=recent_boot)
        self.assertTrue(res["grace"])
        self.assertEqual(res["action"], "suppressed_grace")
        self.assertFalse(res["alerted"])
        self.assertEqual(len(self.tg.messages), 0)

        def recent_wake(key: str) -> str:
            if key == "kern.boottime":
                return f"{{ sec = {int((NOW - timedelta(hours=10)).timestamp())}, usec = 0 }}"
            return f"{{ sec = {int((NOW - timedelta(minutes=19)).timestamp())}, usec = 0 }}"

        res = self.run_once(sysctl_fn=recent_wake)
        self.assertTrue(res["grace"])
        self.assertEqual(res["grace_reason"], "wake")
        self.assertEqual(len(self.tg.messages), 0)

        def wake_20m_ago(key: str) -> str:
            if key == "kern.boottime":
                return f"{{ sec = {int((NOW - timedelta(hours=10)).timestamp())}, usec = 0 }}"
            return f"{{ sec = {int((NOW - timedelta(minutes=20)).timestamp())}, usec = 0 }}"

        res = self.run_once(sysctl_fn=wake_20m_ago)
        self.assertFalse(res["grace"])
        self.assertTrue(res["alerted"])
        self.assertEqual(len(self.tg.messages), 1)

    def test_check_only_has_no_side_effects(self):
        self.write_latest(NOW - timedelta(minutes=46))
        res = self.run_once(check_only=True)
        self.assertEqual(res["telegram"], "suppressed")
        self.assertFalse(self.state_dir.exists())
        self.assertEqual(len(self.tg.messages), 0)

    def test_surrogate_in_state_file_alerts_once_and_recovers_once(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "state.json").write_bytes(
            b'{"alerted": false, "last_reason": "\\ud800"}\n'
        )
        self.write_latest(NOW - timedelta(minutes=46))
        for i in range(5):
            res = self.run_once(now=NOW + timedelta(minutes=15 * i))
            self.assertFalse(res["healthy"])
            self.assertTrue(res["alerted"])
            self.assertNotIn("state_error", res)
        self.assertEqual(len(self.tg.messages), 1)
        state_text = (self.state_dir / "state.json").read_text(encoding="utf-8")
        self.assertNotIn(TOKEN, state_text)
        self.assertNotIn(CHAT_ID, state_text)

        recover_now = NOW + timedelta(minutes=75)
        self.write_latest(recover_now - timedelta(minutes=5))
        res = self.run_once(now=recover_now)
        self.assertTrue(res["healthy"])
        self.assertFalse(res["alerted"])
        self.assertEqual(res["action"], "recover")
        self.assertEqual(len(self.tg.messages), 2)
        self.assertIn("巡檢恢復", self.tg.messages[1]["text"])

    def test_readonly_state_dir_initial_stale_window_and_3h_cadence(self):
        if os.geteuid() == 0:
            self.skipTest("chmod 0555 does not deny root")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.chmod(0o555)
        self.addCleanup(self.state_dir.chmod, 0o755)

        expected = {
            44: (True, "none", 0),
            45: (True, "none", 0),
            46: (False, "alert_stateless", 1),
            59: (False, "alert_stateless", 1),
            65: (False, "alert_stateless", 1),
            66: (False, "suppressed_state_error", 0),
        }
        for age_minutes, (healthy, action, count) in expected.items():
            with self.subTest(age_minutes=age_minutes):
                self.tg.messages.clear()
                self.write_latest(NOW - timedelta(minutes=age_minutes))
                res = self.run_once(now=NOW)
                self.assertEqual(res["healthy"], healthy)
                self.assertEqual(res["action"], action)
                self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
                self.assertEqual(len(self.tg.messages), count)
                if count:
                    self.assertIn(
                        "（狀態檔寫不進去，可能是內碟滿了）",
                        self.tg.messages[0]["text"],
                    )

        # Custom max_age_minutes=30.0 -> initial window is (30, 50].
        for age_minutes, count in ((40, 1), (49, 1), (51, 0)):
            with self.subTest(custom_max_age=30.0, age_minutes=age_minutes):
                self.tg.messages.clear()
                self.write_latest(NOW - timedelta(minutes=age_minutes))
                res = deadman.run_check(
                    latest_path=self.latest,
                    state_dir=self.state_dir,
                    env_file=str(self.env_file),
                    api_base=self.tg.base_url,
                    timeout=5.0,
                    max_age_minutes=30.0,
                    now=NOW,
                    sysctl_fn=_sysctl_old,
                )
                self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
                self.assertEqual(len(self.tg.messages), count)

        # Cadence matrix: intervals 899/900/901/909s x 5 offsets (incl. exact 45m) up to 3 hours.
        for interval_sec in (899, 900, 901, 909):
            exact_45m = 2700 % interval_sec
            offsets = [
                exact_45m,
                (exact_45m + 1) % interval_sec,
                (exact_45m + 180) % interval_sec,
                (exact_45m + 450) % interval_sec,
                (exact_45m + 720) % interval_sec,
            ]
            for offset_sec in offsets:
                with self.subTest(interval_sec=interval_sec, offset_sec=offset_sec):
                    self.tg.messages.clear()
                    self.write_latest(NOW)
                    t = offset_sec
                    while t <= 3 * 3600:
                        res = self.run_once(now=NOW + timedelta(seconds=t))
                        self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
                        t += interval_sec
                    self.assertIn(len(self.tg.messages), (1, 2))
                    self.assertIn(
                        "（狀態檔寫不進去，可能是內碟滿了）",
                        self.tg.messages[0]["text"],
                    )

    def test_readonly_state_dir_non_stale_only_alerts_in_0900_window(self):
        if os.geteuid() == 0:
            self.skipTest("chmod 0555 does not deny root")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.chmod(0o555)
        self.addCleanup(self.state_dir.chmod, 0o755)

        # Missing latest.json outside 09:00 Taipei -> no alert.
        res = self.run_once(now=NOW)
        self.assertEqual(res["reason"], "missing")
        self.assertEqual(res["action"], "suppressed_state_error")
        self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
        self.assertEqual(len(self.tg.messages), 0)

        # Missing latest.json at 09:05 Taipei -> sends 1 alert.
        nine_05_tw = datetime.fromisoformat("2026-12-25T09:05:00+08:00").astimezone(timezone.utc)
        res = self.run_once(now=nine_05_tw)
        self.assertEqual(res["reason"], "missing")
        self.assertEqual(res["action"], "alert_stateless")
        self.assertEqual(res["telegram"], "sent")
        self.assertEqual(len(self.tg.messages), 1)
        self.assertIn("（狀態檔寫不進去，可能是內碟滿了）", self.tg.messages[0]["text"])

        # Corrupt and future latest.json outside 09:00 Taipei -> no alert.
        self.tg.messages.clear()
        self.latest.write_bytes(b"{broken")
        res = self.run_once(now=NOW)
        self.assertEqual(res["reason"], "corrupt")
        self.assertEqual(res["action"], "suppressed_state_error")
        self.assertEqual(len(self.tg.messages), 0)

        self.write_latest(NOW + timedelta(minutes=6))
        res = self.run_once(now=NOW)
        self.assertEqual(res["reason"], "future")
        self.assertEqual(res["action"], "suppressed_state_error")
        self.assertEqual(len(self.tg.messages), 0)

        # Corrupt and future latest.json at 09:05 Taipei -> sends 1 alert each.
        self.tg.messages.clear()
        self.latest.write_bytes(b"{broken")
        res = self.run_once(now=nine_05_tw)
        self.assertEqual(res["reason"], "corrupt")
        self.assertEqual(res["action"], "alert_stateless")
        self.assertEqual(res["telegram"], "sent")
        self.assertEqual(len(self.tg.messages), 1)
        self.assertIn("（狀態檔寫不進去，可能是內碟滿了）", self.tg.messages[0]["text"])

        self.tg.messages.clear()
        self.write_latest(nine_05_tw + timedelta(minutes=6))
        res = self.run_once(now=nine_05_tw)
        self.assertEqual(res["reason"], "future")
        self.assertEqual(res["action"], "alert_stateless")
        self.assertEqual(res["telegram"], "sent")
        self.assertEqual(len(self.tg.messages), 1)
        self.assertIn("（狀態檔寫不進去，可能是內碟滿了）", self.tg.messages[0]["text"])

    def test_readonly_state_dir_boot_grace_suppresses_stateless_alert(self):
        if os.geteuid() == 0:
            self.skipTest("chmod 0555 does not deny root")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.chmod(0o555)
        self.addCleanup(self.state_dir.chmod, 0o755)
        self.write_latest(NOW - timedelta(minutes=46))

        def recent_boot(key: str) -> str:
            ts = int((NOW - timedelta(minutes=10)).timestamp())
            return f"{{ sec = {ts}, usec = 0 }}" if key == "kern.boottime" else "{ sec = 0, usec = 0 }"

        res = self.run_once(now=NOW, sysctl_fn=recent_boot)
        self.assertTrue(res["grace"])
        self.assertEqual(res["action"], "suppressed_grace")
        self.assertEqual(len(self.tg.messages), 0)

    def test_readonly_state_dir_throttles_alert_and_suppresses_recovery(self):
        if os.geteuid() == 0:
            self.skipTest("chmod 0555 does not deny root")
        # Unhealthy outside 09:00-09:14 Taipei and outside initial stale window -> 0 alerts across 5 rounds.
        self.write_latest(NOW - timedelta(minutes=90))
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.chmod(0o555)
        self.addCleanup(self.state_dir.chmod, 0o755)
        for i in range(5):
            res = self.run_once(now=NOW + timedelta(minutes=15 * i))
            self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
        self.assertEqual(len(self.tg.messages), 0)

        # Unhealthy during 09:00-09:14 Taipei window -> at most 1 alert across 5 rounds.
        nine_am_tw = datetime.fromisoformat("2026-12-24T09:00:00+08:00").astimezone(timezone.utc)
        self.write_latest(nine_am_tw - timedelta(hours=2))
        for i in range(5):
            res = self.run_once(now=nine_am_tw + timedelta(minutes=15 * i))
            self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
        self.assertEqual(len(self.tg.messages), 1)
        self.assertIn("狀態檔寫不進去，可能是內碟滿了", self.tg.messages[0]["text"])

        # Existing alerted: true in read-only dir -> 0 recovery alerts across 5 rounds.
        self.tg.messages.clear()
        self.state_dir.chmod(0o755)
        (self.state_dir / "state.json").write_text(json.dumps({"alerted": True}), encoding="utf-8")
        self.state_dir.chmod(0o555)
        for i in range(5):
            run_now = NOW + timedelta(minutes=15 * i)
            self.write_latest(run_now - timedelta(minutes=5))
            res = self.run_once(now=run_now)
            self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
            self.assertEqual(res["action"], "suppressed_state_error")
        self.assertEqual(len(self.tg.messages), 0)

    def test_state_path_is_directory_throttles_without_spam(self):
        self.write_latest(NOW - timedelta(minutes=46))
        (self.state_dir / "state.json").mkdir(parents=True, exist_ok=True)
        for i in range(5):
            res = self.run_once(now=NOW + timedelta(minutes=15 * i))
            self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
        # Ages 46 and 61 hit the (45, 65] window; 76, 91, 106 are suppressed.
        self.assertEqual(len(self.tg.messages), 2)
        self.assertIn("狀態檔寫不進去，可能是內碟滿了", self.tg.messages[0]["text"])

        self.tg.messages.clear()
        nine_am_tw = datetime.fromisoformat("2026-12-24T09:00:00+08:00").astimezone(timezone.utc)
        self.write_latest(nine_am_tw - timedelta(hours=2))
        for i in range(5):
            res = self.run_once(now=nine_am_tw + timedelta(minutes=15 * i))
            self.assertEqual(res["state_error"], "STATE_WRITE_FAILED")
        self.assertEqual(len(self.tg.messages), 1)
        self.assertIn("狀態檔寫不進去，可能是內碟滿了", self.tg.messages[0]["text"])

    def test_extreme_timestamp_and_non_ascii_token_do_not_crash(self):
        self.latest.write_text(json.dumps({"at_utc": "9999-12-31T23:59:59Z"}), encoding="utf-8")
        res = self.run_once()
        self.assertFalse(res["healthy"])
        self.assertEqual(res["reason"], "corrupt")
        self.assertEqual(len(self.tg.messages), 1)

        self.tg.messages.clear()
        if self.state_dir.exists():
            for p in self.state_dir.iterdir():
                p.unlink()
        self.env_file.write_text(
            f'TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN="非ASCII"\nTELEGRAM_CHAT_ID={CHAT_ID}\n',
            encoding="utf-8",
        )
        self.write_latest(NOW - timedelta(minutes=46))
        res = self.run_once()
        self.assertFalse(res["alerted"])
        self.assertEqual(res["telegram"], "NETWORK_ERROR")
        self.assertNotIn("非ASCII", json.dumps(res, ensure_ascii=False))

    def test_deadman_is_isolated_from_prod_watch_and_external_disk(self):
        src = (HERE / "deadman.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertNotIn("prod_watch", imported)
        self.assertNotIn("produce_check", imported)
        external_prefix = "/Volumes/" + "JCV-Projects"
        self.assertNotIn(external_prefix, src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
