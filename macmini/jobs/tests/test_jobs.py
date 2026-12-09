#!/usr/bin/env python3
"""Offline unit and integration tests for macmini/jobs/ using loopback HTTP mocks only."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.parse

JOBS_ROOT = Path(__file__).resolve().parents[1]
if str(JOBS_ROOT) not in sys.path:
    sys.path.insert(0, str(JOBS_ROOT))
sys.path.insert(0, str(JOBS_ROOT / "deploy-drift"))
sys.path.insert(0, str(JOBS_ROOT / "main-ci-red"))
sys.path.insert(0, str(JOBS_ROOT / "auto-transcript"))

from common.alert import UnsafeEndpointError, UnsafeEnvFileError, allowed_endpoint, load_env_file, load_json_or_default, send_alert
from common.github_api import GitHubClient
import deploy_drift
import main_ci_red
import drive_upload
import auto_transcript


class _LoopbackServer:
    """Thread-safe loopback HTTP mock server context manager."""

    def __init__(self, handler_cls):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _write_fake_oauth(path: Path, token_uri: str, *, secret: str = "fake-client-secret-value") -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    payload = {
        "client_id": "fake-client-id.apps.googleusercontent.com",
        "client_secret": secret,
        "refresh_token": "fake-refresh-token-value",
        "token_uri": token_uri,
        "scope": "https://www.googleapis.com/auth/drive",
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    os.chmod(path, 0o600)


class AlertAndGitHubTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="jcv-jobs-alert-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def test_allowed_endpoint_rejects_unapproved_hosts(self):
        self.assertEqual(allowed_endpoint("", "https://api.github.com"), "https://api.github.com")
        self.assertEqual(allowed_endpoint("http://127.0.0.1:8080/", "https://api.github.com"), "http://127.0.0.1:8080")
        with self.assertRaises(UnsafeEndpointError):
            allowed_endpoint("https://evil.example.invalid", "https://api.github.com")
        with self.assertRaises(UnsafeEndpointError):
            allowed_endpoint("http://user:pass@127.0.0.1:8080", "https://api.github.com")

    def test_load_env_file_enforces_0600_and_no_symlink(self):
        env_file = self.root / "alert.env"
        env_file.write_text("TELEGRAM_BOT_TOKEN=tok-123\nTELEGRAM_CHAT_ID=456\nIGNORED=abc\n", encoding="utf-8")
        os.chmod(env_file, 0o644)
        with self.assertRaises(UnsafeEnvFileError):
            load_env_file(env_file)

        os.chmod(env_file, 0o600)
        parsed = load_env_file(env_file)
        self.assertEqual(parsed, {"TELEGRAM_BOT_TOKEN": "tok-123", "TELEGRAM_CHAT_ID": "456"})

        sym = self.root / "sym.env"
        sym.symlink_to(env_file)
        with self.assertRaises(UnsafeEnvFileError):
            load_env_file(sym)

    def test_load_json_or_default_rejects_dangling_symlink(self):
        dangling = self.root / "dangling.json"
        dangling.symlink_to(self.root / "does-not-exist.json")
        with self.assertRaises(ValueError):
            load_json_or_default(dangling, {})

    def test_send_alert_writes_jsonl_and_pushes_to_loopback_telegram(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                received.append((self.path, json.loads(body.decode("utf-8"))))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true,"result":{"message_id":1}}')

        env_file = self.root / "alert.env"
        env_file.write_text("TELEGRAM_BOT_TOKEN=bot-secret-xyz\nTELEGRAM_CHAT_ID=999\n", encoding="utf-8")
        os.chmod(env_file, 0o600)

        with _LoopbackServer(Handler) as srv:
            state_dir = self.root / "state"
            event = send_alert(
                state_dir,
                "deploy-drift",
                "測試告警",
                "內容測試",
                env={"JCV_OPS_ALERT_ENV": str(env_file), "TELEGRAM_API_BASE": srv.base_url},
                now_utc=datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(event["telegram"], "sent")
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0][0], "/botbot-secret-xyz/sendMessage")
            self.assertEqual(received[0][1]["chat_id"], "999")
            self.assertIn("[deploy-drift] 測試告警", received[0][1]["text"])
            log_text = (state_dir / "alerts.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("bot-secret-xyz", log_text)


class DeployDriftAndCiTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="jcv-jobs-mon-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def test_deploy_drift_state_machine_and_recovery(self):
        sha_a = "a" * 40
        sha_b = "b" * 40
        sha_c = "c" * 40
        state_holder = {"dep": sha_a, "main": sha_a, "dep_status": 200}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path == "/healthz":
                    if state_holder["dep_status"] != 200:
                        self.send_response(state_holder["dep_status"])
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": True, "gitCommit": state_holder["dep"]}).encode("utf-8"))
                    return
                if self.path == "/repos/qw2811569/portfolio-dashboard/commits/main":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"sha": state_holder["main"]}).encode("utf-8"))
                    return
                if self.path.startswith(f"/repos/qw2811569/portfolio-dashboard/compare/{sha_a}..."):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"ahead_by": 3}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

        with _LoopbackServer(Handler) as srv:
            state_dir = self.root / "drift"
            env = {"JCV_OPS_DISABLE_TELEGRAM": "1", "JCV_OPS_ALERT_ENV": str(self.root / "none.env")}
            client = GitHubClient(api_base=srv.base_url, token="dummy", env=env)
            target = f"{srv.base_url}/healthz"

            # 1. Initial OK
            r1 = deploy_drift.check_once(
                repo="qw2811569/portfolio-dashboard", branch="main", target_url=target,
                manifest_file="", state_dir=state_dir, client=client, now_ts=1000, env=env,
            )
            self.assertEqual(r1["status"], "OK")

            # 2. Behind within grace -> no alert
            state_holder["main"] = sha_b
            r2 = deploy_drift.check_once(
                repo="qw2811569/portfolio-dashboard", branch="main", target_url=target,
                manifest_file="", state_dir=state_dir, client=client, grace_seconds=3600, now_ts=2000, env=env,
            )
            self.assertEqual(r2["status"], "BEHIND")
            self.assertFalse(r2["alerted"])

            # 3. Main advances to sha_c while dep stays at sha_a -> seen_at stays 2000, alerts past grace
            state_holder["main"] = sha_c
            r3 = deploy_drift.check_once(
                repo="qw2811569/portfolio-dashboard", branch="main", target_url=target,
                manifest_file="", state_dir=state_dir, client=client, grace_seconds=3600, repeat_seconds=21600, now_ts=6000, env=env,
            )
            self.assertTrue(r3["alerted"])
            self.assertEqual(r3["waited_seconds"], 4000)

            # 4. Main advances again while still behind -> alerted_at stays >0, recovery still fires when dep catches up
            state_holder["main"] = sha_b
            deploy_drift.check_once(
                repo="qw2811569/portfolio-dashboard", branch="main", target_url=target,
                manifest_file="", state_dir=state_dir, client=client, grace_seconds=3600, repeat_seconds=21600, now_ts=6500, env=env,
            )
            state_holder["dep"] = sha_b
            r4 = deploy_drift.check_once(
                repo="qw2811569/portfolio-dashboard", branch="main", target_url=target,
                manifest_file="", state_dir=state_dir, client=client, now_ts=7000, env=env,
            )
            self.assertEqual(r4["status"], "OK")

            # 5. Repeated CHECK_FAILED >= 4 triggers alert, then repeats after repeat_seconds, then recovers
            state_holder["dep_status"] = 502
            for idx, ts in enumerate((8000, 9000, 10000, 11000, 40000), 1):
                res = deploy_drift.check_once(
                    repo="qw2811569/portfolio-dashboard", branch="main", target_url=target,
                    manifest_file="", state_dir=state_dir, client=client,
                    down_threshold=4, repeat_seconds=21600, now_ts=ts, env=env,
                )
                self.assertEqual(res["status"], "CHECK_FAILED")
                self.assertEqual(res["down"], idx)
            state_holder["dep_status"] = 200
            r6 = deploy_drift.check_once(
                repo="qw2811569/portfolio-dashboard", branch="main", target_url=target,
                manifest_file="", state_dir=state_dir, client=client, down_threshold=4, now_ts=41000, env=env,
            )
            self.assertEqual(r6["status"], "OK")

            events = [json.loads(line) for line in (state_dir / "alerts.jsonl").read_text(encoding="utf-8").splitlines()]
            titles = [e["title"] for e in events]
            self.assertEqual(titles, [
                "持倉看板部署落後",
                "持倉看板部署已恢復",
                "持倉看板監看失敗",
                "持倉看板監看失敗",
                "持倉看板監看恢復",
            ])
            self.assertIn("落後 3 個 commit", events[0]["body"])
            self.assertIn("HTTP_502", events[2]["body"])

    def test_main_ci_red_alerts_dedupes_and_recovers(self):
        sha_red = "1" * 40
        sha_green = "2" * 40
        model = {
            "sha": sha_red,
            "push_runs": [{"event": "push", "status": "completed", "conclusion": "failure", "name": "Check", "html_url": "https://example.invalid/run/1"}],
            "sched_runs": [{"id": 777, "conclusion": "timed_out", "name": "Nightly", "html_url": "https://example.invalid/run/777", "head_sha": sha_red}],
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path == "/repos/qw2811569/jcv-ops":
                    body = {"default_branch": "main"}
                elif self.path == "/repos/qw2811569/jcv-ops/commits/main":
                    body = {"sha": model["sha"]}
                elif self.path.startswith("/repos/qw2811569/jcv-ops/actions/runs?head_sha="):
                    body = {"workflow_runs": model["push_runs"]}
                elif self.path.startswith("/repos/qw2811569/jcv-ops/actions/runs?event=schedule"):
                    body = {"workflow_runs": model["sched_runs"]}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode("utf-8"))

        with _LoopbackServer(Handler) as srv:
            state_dir = self.root / "ci"
            env = {"JCV_OPS_DISABLE_TELEGRAM": "1", "JCV_OPS_ALERT_ENV": str(self.root / "none.env")}
            client = GitHubClient(api_base=srv.base_url, token="dummy", env=env)

            # Tick 1: RED + NIGHT
            s1 = main_ci_red.check_repos_once(owner="qw2811569", repos=("jcv-ops",), state_dir=state_dir, client=client, now_ts=100, env=env)
            self.assertFalse(s1["had_api_error"])
            # Tick 2: same state -> deduped
            main_ci_red.check_repos_once(owner="qw2811569", repos=("jcv-ops",), state_dir=state_dir, client=client, now_ts=200, env=env)
            # Tick 3: GREEN recovery
            model["sha"] = sha_green
            model["push_runs"] = [{"event": "push", "status": "completed", "conclusion": "success", "name": "Check", "html_url": "https://example.invalid/run/2"}]
            main_ci_red.check_repos_once(owner="qw2811569", repos=("jcv-ops",), state_dir=state_dir, client=client, now_ts=300, env=env)

            events = [json.loads(line) for line in (state_dir / "alerts.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([e["title"] for e in events], [
                "main 紅燈：jcv-ops",
                "夜跑紅燈：jcv-ops",
                "main 恢復綠燈：jcv-ops",
            ])

    def test_main_ci_red_default_repos_uses_jcv_courses_v2(self):
        self.assertIn("jcv-courses-v2", main_ci_red.DEFAULT_REPOS)
        self.assertNotIn("jcv-courses", main_ci_red.DEFAULT_REPOS)
        self.assertEqual(
            main_ci_red.DEFAULT_REPOS,
            ("portfolio-dashboard", "jcv-podcast", "jcv-courses-v2", "jcv-self-media", "jcv-ops"),
        )

    def test_ops_monitor_runner_executes_both_even_when_first_fails(self):
        # Empty/unconfigured GitHub endpoint causes main-ci-red to fail; deploy-drift must still run.
        state_base = self.root / "ops-state"
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"targetSha": "a" * 40}), encoding="utf-8")
        marker = self.root / "gh-invoked"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(f"#!/bin/sh\necho called >> '{marker}'\nexit 1\n", encoding="utf-8")
        os.chmod(bin_dir / "gh", 0o755)
        for tool in ("python3", "bash", "mkdir", "dirname", "cat"):
            found = shutil.which(tool)
            if found:
                (bin_dir / tool).symlink_to(found)
        proc = subprocess.run(
            ["/bin/bash", str(JOBS_ROOT / "ops-monitor/run.sh")],
            env={
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOME": str(self.root),
                "JCV_PYTHON": sys.executable,
                "JCV_OPS_STATE_BASE": str(state_base),
                "JCV_OPS_ALERT_ENV": str(self.root / "missing.env"),
                "JCV_OPS_DISABLE_TELEGRAM": "1",
                "DEPLOY_DRIFT_MANIFEST_FILE": str(manifest),
                "MAIN_CI_REPOS": "jcv-ops",
            },
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(marker.is_file(), "mock bin_dir/gh was not invoked; PATH was overwritten")
        self.assertTrue((state_base / "main-ci-red" / "state.json").is_file())
        self.assertTrue((state_base / "deploy-drift" / "state.json").is_file())


class IsolatedDriveAndTranscriptTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="jcv-jobs-drive-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def test_drive_uploader_env_i_loopback_fail_closed(self):
        creds = self.root / "cfg" / "oauth.json"
        _write_fake_oauth(creds, "http://127.0.0.1:9/token")
        sample = self.root / "sample.txt"
        sample.write_text("hello", encoding="utf-8")

        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        python_path = Path(sys.executable)
        node_path = shutil.which("node")
        if node_path:
            (bin_dir / "node").symlink_to(node_path)
        (bin_dir / "python3").symlink_to(python_path)

        proc = subprocess.run(
            [
                str(python_path),
                "-B",
                str(JOBS_ROOT / "auto-transcript/drive_upload.py"),
                "--folder-id",
                "1yA7vujHM3gEFxxR0d3P0OROc8j9doVuJ",
                "--credentials",
                str(creds),
                f"{sample}:sample.txt",
            ],
            env={
                "HOME": str(self.root),
                "TMPDIR": str(self.root),
                "DRIVE_API_BASE": "http://127.0.0.1:9",
                "PATH": str(bin_dir),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stderr)
        self.assertEqual(payload["status"], "STOPPED")
        self.assertNotIn("fake-client-secret-value", proc.stderr)
        self.assertNotIn("fake-refresh-token-value", proc.stderr)

    def test_drive_uploader_ignore_existing_and_readback_verification(self):
        folder_id = "1yA7vujHM3gEFxxR0d3P0OROc8j9doVuJ"
        store = {
            "files": {
                "existingfile12345": {
                    "id": "existingfile12345",
                    "name": "already.txt",
                    "mimeType": "text/plain",
                    "parents": [folder_id],
                    "size": "3",
                    "trashed": False,
                    "bytes": b"old",
                }
            },
            "sessions": {},
            "next_id": 1,
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                parsed = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if parsed.path == "/token":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "access_token": "fake-access-token",
                        "expires_in": 3600,
                        "scope": "https://www.googleapis.com/auth/drive",
                    }).encode("utf-8"))
                    return
                if parsed.path == "/upload/drive/v3/files":
                    meta = json.loads(body.decode("utf-8"))
                    sid = f"sess-{store['next_id']}"
                    store["next_id"] += 1
                    store["sessions"][sid] = meta
                    host = self.headers["Host"]
                    self.send_response(200)
                    self.send_header("Location", f"http://{host}/upload/session/{sid}")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_PUT(self):
                if self.path.startswith("/upload/session/"):
                    sid = self.path.rsplit("/", 1)[-1]
                    meta = store["sessions"].pop(sid)
                    length = int(self.headers.get("Content-Length", "0"))
                    data = self.rfile.read(length)
                    fid = f"uploadedfile{len(store['files']) + 1000}"
                    row = {
                        "id": fid,
                        "name": meta["name"],
                        "mimeType": meta["mimeType"],
                        "parents": meta["parents"],
                        "size": str(len(data)),
                        "trashed": False,
                        "bytes": data,
                    }
                    store["files"][fid] = row
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({k: v for k, v in row.items() if k != "bytes"}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path == f"/drive/v3/files/{folder_id}":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "id": folder_id,
                        "name": "Inbox",
                        "mimeType": "application/vnd.google-apps.folder",
                        "parents": ["root"],
                        "size": "0",
                        "trashed": False,
                    }).encode("utf-8"))
                    return
                if parsed.path == "/drive/v3/files":
                    rows = [{k: v for k, v in r.items() if k != "bytes"} for r in store["files"].values()]
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"incompleteSearch": False, "files": rows}).encode("utf-8"))
                    return
                if parsed.path.startswith("/drive/v3/files/"):
                    fid = parsed.path.rsplit("/", 1)[-1]
                    row = store["files"].get(fid)
                    if not row:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.end_headers()
                    if qs.get("alt") == ["media"]:
                        self.wfile.write(row["bytes"])
                    else:
                        self.wfile.write(json.dumps({k: v for k, v in row.items() if k != "bytes"}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

        with _LoopbackServer(Handler) as srv:
            creds = self.root / "cfg" / "oauth.json"
            _write_fake_oauth(creds, f"{srv.base_url}/token")
            f_old = self.root / "already.txt"
            f_old.write_text("local-should-be-ignored", encoding="utf-8")
            f_new = self.root / "new.md"
            f_new.write_text("# EP79\n", encoding="utf-8")

            summary = drive_upload.upload_files_ignore_existing(
                folder_id,
                [(f_old, "already.txt"), (f_new, "new.md")],
                credentials_path=creds,
                api_base=srv.base_url,
            )
            self.assertEqual(summary["status"], "DONE")
            actions = {item["name"]: item["action"] for item in summary["files"]}
            self.assertEqual(actions, {"already.txt": "SKIPPED_EXISTING", "new.md": "UPLOADED"})
            self.assertEqual(store["files"]["existingfile12345"]["bytes"], b"old")

    def test_auto_transcript_recording_window_and_end_to_end(self):
        # Wednesday 14:00 Asia/Taipei == 06:00 UTC -> recording window skip
        wed_utc = datetime(2026, 12, 9, 6, 0, 0, tzinfo=timezone.utc)
        self.assertTrue(auto_transcript.in_recording_window(wed_utc))
        # Thursday 14:00 Asia/Taipei == 06:00 UTC -> allowed
        thu_utc = datetime(2026, 12, 10, 6, 0, 0, tzinfo=timezone.utc)
        self.assertFalse(auto_transcript.in_recording_window(thu_utc))

        folder_id = "1yA7vujHM3gEFxxR0d3P0OROc8j9doVuJ"
        mp3_bytes = b"ID3-fake-mp3-audio-payload"
        drive_files: dict[str, dict] = {}
        drive_sessions: dict[str, dict] = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                parsed = urllib.parse.urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if parsed.path == "/token":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "access_token": "fake-access-token",
                        "expires_in": 3600,
                        "scope": "https://www.googleapis.com/auth/drive",
                    }).encode("utf-8"))
                    return
                if parsed.path == "/upload/drive/v3/files":
                    sid = f"s{len(drive_sessions) + 1}"
                    drive_sessions[sid] = json.loads(body.decode("utf-8"))
                    self.send_response(200)
                    self.send_header("Location", f"http://{self.headers['Host']}/upload/session/{sid}")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_PUT(self):
                sid = self.path.rsplit("/", 1)[-1]
                meta = drive_sessions.pop(sid)
                data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                fid = f"fileid{len(drive_files) + 10000}"
                drive_files[fid] = {
                    "id": fid, "name": meta["name"], "mimeType": meta["mimeType"],
                    "parents": meta["parents"], "size": str(len(data)), "trashed": False, "bytes": data,
                }
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({k: v for k, v in drive_files[fid].items() if k != "bytes"}).encode("utf-8"))

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path == "/rss.xml":
                    host = self.headers["Host"]
                    xml_body = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" version="2.0">
  <channel>
    <item>
      <title>EP.79｜測試集數</title>
      <pubDate>Thu, 10 Dec 2026 05:00:00 GMT</pubDate>
      <itunes:episode>79</itunes:episode>
      <itunes:duration>00:25:00</itunes:duration>
      <enclosure url="http://{host}/audio/ep79.mp3" length="{len(mp3_bytes)}" type="audio/mpeg"/>
    </item>
  </channel>
</rss>"""
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(xml_body.encode("utf-8"))
                    return
                if parsed.path == "/audio/ep79.mp3":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(mp3_bytes)
                    return
                if parsed.path == f"/drive/v3/files/{folder_id}":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "id": folder_id, "name": "Inbox",
                        "mimeType": "application/vnd.google-apps.folder",
                        "parents": ["root"], "size": "0", "trashed": False,
                    }).encode("utf-8"))
                    return
                if parsed.path == "/drive/v3/files":
                    rows = [{k: v for k, v in r.items() if k != "bytes"} for r in drive_files.values()]
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"incompleteSearch": False, "files": rows}).encode("utf-8"))
                    return
                if parsed.path.startswith("/drive/v3/files/"):
                    fid = parsed.path.rsplit("/", 1)[-1]
                    row = drive_files[fid]
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(row["bytes"] if qs.get("alt") == ["media"] else json.dumps({k: v for k, v in row.items() if k != "bytes"}).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

        state_dir = self.root / "state"
        out_dir = state_dir / "out"
        audio_dir = state_dir / "published-audio"
        podcast_dir = self.root / "runtime-podcast"
        tools_dir = podcast_dir / "tools"
        tools_dir.mkdir(parents=True)

        # Fake build-transcript.mjs & select-prior-transcript.mjs executable under node
        (tools_dir / "build-transcript.mjs").write_text("""import fs from 'node:fs';
import path from 'node:path';
const ep = process.argv[2];
if (process.argv.includes('--check')) process.exit(0);
fs.writeFileSync(path.join(process.cwd(), ep, `${ep}-逐字稿.md`), `# ${ep.toUpperCase()} 逐字稿\\n[00:05] 歡迎收聽\\n`);
""", encoding="utf-8")
        (tools_dir / "select-prior-transcript.mjs").write_text("""import fs from 'node:fs';
import path from 'node:path';
const ep = process.argv[2];
fs.writeFileSync(path.join(process.cwd(), ep, 'transcript-authority.json'), JSON.stringify({episode: ep, path: `${ep}/${ep}-逐字稿.md`}) + '\\n');
fs.writeFileSync(path.join(process.cwd(), ep, 'transcript-selection-1.json'), JSON.stringify({generation: 1}) + '\\n');
""", encoding="utf-8")

        fake_asr = self.root / "fake_asr.py"
        fake_asr.write_text("""import json, sys
from pathlib import Path
Path(sys.argv[2]).write_text(json.dumps({
  "engine": "faster-whisper (test)",
  "model": "large-v3",
  "audio_seconds": 1500.0,
  "segments": [
    {"start": 1.0, "end": 4.0, "text": "贊助商廣告"},
    {"start": 15.0, "end": 20.0, "text": "歡迎收聽韭菜之聲"},
    {"start": 21.0, "end": 25.0, "text": "哈 哈 哈 哈 哈 哈 哈 哈 哈 哈 哈 哈"}
  ]
}), encoding="utf-8")
""", encoding="utf-8")

        creds = self.root / "cfg" / "oauth.json"
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "node is required for test")

        with _LoopbackServer(Handler) as srv:
            _write_fake_oauth(creds, f"{srv.base_url}/token")
            env = {"JCV_OPS_DISABLE_TELEGRAM": "1", "JCV_OPS_ALERT_ENV": str(self.root / "none.env")}

            # Fail-closed when state-last-ep is missing
            with self.assertRaises(RuntimeError) as ctx:
                auto_transcript.run_once(
                    feed_url=f"{srv.base_url}/rss.xml",
                    podcast_dir=podcast_dir, state_dir=state_dir, out_dir=out_dir, audio_dir=audio_dir,
                    drive_folder_id=folder_id, whisper_python="", node_bin=node_bin, opencc_bin=None,
                    asr_command=[sys.executable, str(fake_asr)], credentials_path=str(creds),
                    drive_api_base=srv.base_url, now_utc=thu_utc, allow_loopback_http=True, skip_opencc=True, env=env,
                )
            self.assertIn("STATE_LAST_EP_MISSING", str(ctx.exception))

            # Recording window skip
            (state_dir / "state-last-ep").write_text("78\n", encoding="utf-8")
            skip_res = auto_transcript.run_once(
                feed_url=f"{srv.base_url}/rss.xml",
                podcast_dir=podcast_dir, state_dir=state_dir, out_dir=out_dir, audio_dir=audio_dir,
                drive_folder_id=folder_id, whisper_python="", node_bin=node_bin, opencc_bin=None,
                asr_command=[sys.executable, str(fake_asr)], credentials_path=str(creds),
                drive_api_base=srv.base_url, now_utc=wed_utc, allow_loopback_http=True, skip_opencc=True, env=env,
            )
            self.assertEqual(skip_res["status"], "SKIP_RECORDING_WINDOW")

            # Normal run processes EP79
            run_res = auto_transcript.run_once(
                feed_url=f"{srv.base_url}/rss.xml",
                podcast_dir=podcast_dir, state_dir=state_dir, out_dir=out_dir, audio_dir=audio_dir,
                drive_folder_id=folder_id, whisper_python="", node_bin=node_bin, opencc_bin=None,
                asr_command=[sys.executable, str(fake_asr)], credentials_path=str(creds),
                drive_api_base=srv.base_url, now_utc=thu_utc, allow_loopback_http=True, skip_opencc=True, env=env,
            )
            self.assertEqual(run_res["status"], "PROCESSED")
            self.assertEqual((state_dir / "state-last-ep").read_text(encoding="utf-8").strip(), "79")
            draft_txt = (out_dir / "for-claude/EP79-逐字稿-ASR草稿.txt").read_text(encoding="utf-8")
            self.assertNotIn("贊助商廣告", draft_txt)
            self.assertIn("已切除片頭 Firstory 廣告 15 秒", draft_txt)
            self.assertIn("〔此處辨識不清〕", draft_txt)

            uploaded_names = sorted(r["name"] for r in drive_files.values())
            self.assertEqual(uploaded_names, [
                "EP79-transcript-authority.json",
                "EP79-transcript-selection-1.json",
                "EP79-逐字稿-ASR草稿.txt",
                "EP79-逐字稿-正式ASR初稿.md",
            ])

            # Second run is UP_TO_DATE
            res2 = auto_transcript.run_once(
                feed_url=f"{srv.base_url}/rss.xml",
                podcast_dir=podcast_dir, state_dir=state_dir, out_dir=out_dir, audio_dir=audio_dir,
                drive_folder_id=folder_id, whisper_python="", node_bin=node_bin, opencc_bin=None,
                asr_command=[sys.executable, str(fake_asr)], credentials_path=str(creds),
                drive_api_base=srv.base_url, now_utc=thu_utc, allow_loopback_http=True, skip_opencc=True, env=env,
            )
            self.assertEqual(res2["status"], "UP_TO_DATE")

    def test_convert_s2twp_trailing_empty_lines_and_cr(self):
        stub = self.root / "opencc"
        stub.write_text("#!/bin/sh\ncat\n", encoding="utf-8")
        os.chmod(stub, 0o755)
        result = auto_transcript.convert_s2twp(["第一行\r\n換行", "第二行", ""], str(stub))
        self.assertEqual(result, ["第一行 換行", "第二行", ""])

    def test_convert_s2twp_via_whisper_python_module_and_inprocess(self):
        # 1. Subprocess via whisper_python with fake opencc supporting s2twp.json
        pkg_dir = self.root / "py_opencc_json"
        pkg_dir.mkdir()
        (pkg_dir / "opencc.py").write_text(
            "class OpenCC:\n"
            "    def __init__(self, cfg):\n"
            "        assert cfg == 's2twp.json'\n"
            "    def convert(self, s):\n"
            "        return s.replace('软件', '軟體')\n",
            encoding="utf-8",
        )
        wrapper_py = self.root / "fake_whisper_python.sh"
        wrapper_py.write_text(
            f"#!/bin/sh\nPYTHONPATH='{pkg_dir}' exec '{sys.executable}' \"$@\"\n",
            encoding="utf-8",
        )
        os.chmod(wrapper_py, 0o755)
        res1 = auto_transcript.convert_s2twp(
            ["软件\r\n工程", "第二行", ""],
            None,
            whisper_python=str(wrapper_py),
        )
        self.assertEqual(res1, ["軟體 工程", "第二行", ""])

        # 2. Subprocess fallback from s2twp.json to s2twp
        pkg_dir2 = self.root / "py_opencc_nojson"
        pkg_dir2.mkdir()
        (pkg_dir2 / "opencc.py").write_text(
            "class OpenCC:\n"
            "    def __init__(self, cfg):\n"
            "        if cfg == 's2twp.json': raise FileNotFoundError(cfg)\n"
            "        assert cfg == 's2twp'\n"
            "    def convert(self, s):\n"
            "        return s.replace('信息', '資訊')\n",
            encoding="utf-8",
        )
        wrapper_py2 = self.root / "fake_whisper_python2.sh"
        wrapper_py2.write_text(
            f"#!/bin/sh\nPYTHONPATH='{pkg_dir2}' exec '{sys.executable}' \"$@\"\n",
            encoding="utf-8",
        )
        os.chmod(wrapper_py2, 0o755)
        res2 = auto_transcript.convert_s2twp(["信息"], None, whisper_python=str(wrapper_py2))
        self.assertEqual(res2, ["資訊"])

        # 3. In-process opencc module when whisper_python is empty
        fake_mod = types.ModuleType("opencc")

        class _FakeOpenCC:
            def __init__(self, cfg):
                self.cfg = cfg

            def convert(self, s):
                return s.replace("内存", "記憶體")

        fake_mod.OpenCC = _FakeOpenCC
        orig_mod = sys.modules.get("opencc")
        orig_find_spec = importlib.util.find_spec
        sys.modules["opencc"] = fake_mod
        importlib.util.find_spec = lambda name, *a, **kw: (object() if name == "opencc" else orig_find_spec(name, *a, **kw))
        try:
            res3 = auto_transcript.convert_s2twp(["内存"], None, whisper_python="")
            self.assertEqual(res3, ["記憶體"])
        finally:
            importlib.util.find_spec = orig_find_spec
            if orig_mod is None:
                sys.modules.pop("opencc", None)
            else:
                sys.modules["opencc"] = orig_mod

        # 4. Fails closed when neither whisper_python, opencc module, nor opencc_bin exists
        importlib.util.find_spec = lambda name, *a, **kw: (None if name == "opencc" else orig_find_spec(name, *a, **kw))
        try:
            with self.assertRaises(RuntimeError) as ctx:
                auto_transcript.convert_s2twp(["測試"], None, whisper_python="")
            self.assertEqual(str(ctx.exception), "OPENCC_UNAVAILABLE")
        finally:
            importlib.util.find_spec = orig_find_spec

    def test_partial_episode_state_refuses_orphan_transcript_md_and_throttles_alert(self):
        state_dir = self.root / "state"
        out_dir = state_dir / "out"
        audio_dir = state_dir / "published-audio"
        podcast_dir = self.root / "podcast"
        ep_dir = podcast_dir / "ep80"
        ep_dir.mkdir(parents=True)
        (ep_dir / "ep80-逐字稿.md").write_text("keep-me\n", encoding="utf-8")
        state_dir.mkdir(parents=True)
        (state_dir / "state-last-ep").write_text("79\n", encoding="utf-8")

        mp3_bytes = b"ID3-ep80"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                host = self.headers["Host"]
                if self.path == "/rss.xml":
                    xml_body = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" version="2.0"><channel><item>
<title>EP.80｜部分狀態測試</title><itunes:episode>80</itunes:episode>
<enclosure url="http://{host}/ep80.mp3" length="{len(mp3_bytes)}" type="audio/mpeg"/>
</item></channel></rss>"""
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(xml_body.encode("utf-8"))
                    return
                if self.path == "/ep80.mp3":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(mp3_bytes)
                    return
                self.send_response(404)
                self.end_headers()

        fake_asr = self.root / "fake_asr.py"
        fake_asr.write_text("""import json, sys
from pathlib import Path
Path(sys.argv[2]).write_text(json.dumps({"segments": [{"start": 0.0, "end": 1.0, "text": "測試"}]}), encoding="utf-8")
""", encoding="utf-8")
        env = {"JCV_OPS_DISABLE_TELEGRAM": "1", "JCV_OPS_ALERT_ENV": str(self.root / "none.env")}
        with _LoopbackServer(Handler) as srv:
            for offset in (0, 600):
                with self.assertRaises(RuntimeError) as ctx:
                    auto_transcript.run_once(
                        feed_url=f"{srv.base_url}/rss.xml",
                        podcast_dir=podcast_dir, state_dir=state_dir, out_dir=out_dir, audio_dir=audio_dir,
                        drive_folder_id="1yA7vujHM3gEFxxR0d3P0OROc8j9doVuJ", whisper_python="",
                        node_bin=shutil.which("node") or "", opencc_bin=None,
                        asr_command=[sys.executable, str(fake_asr)], credentials_path=str(self.root / "oauth.json"),
                        drive_api_base=srv.base_url,
                        now_utc=datetime(2026, 12, 10, 6, offset // 60, 0, tzinfo=timezone.utc),
                        allow_loopback_http=True, skip_opencc=True, env=env,
                    )
                self.assertIn("PARTIAL_EPISODE_STATE:ep80", str(ctx.exception))
        self.assertEqual((ep_dir / "ep80-逐字稿.md").read_text(encoding="utf-8"), "keep-me\n")
        alerts = [json.loads(l) for l in (state_dir / "alerts.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(alerts), 1)

    def test_drive_client_get_fails_fast_on_token_rejection(self):
        calls = {"token": 0}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                calls["token"] += 1
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error":"invalid_grant"}')

        with _LoopbackServer(Handler) as srv:
            creds = self.root / "cfg" / "oauth.json"
            _write_fake_oauth(creds, f"{srv.base_url}/token")
            with self.assertRaises(drive_upload.DriveStop) as ctx:
                drive_upload.upload_files_ignore_existing(
                    "1yA7vujHM3gEFxxR0d3P0OROc8j9doVuJ",
                    [],
                    credentials_path=creds,
                    api_base=srv.base_url,
                )
            self.assertEqual(ctx.exception.code, "TOKEN_REFRESH_REJECTED")
            self.assertEqual(calls["token"], 1)


class TemplatesAndHygieneTests(unittest.TestCase):
    def test_plist_templates_are_valid_xml_plists(self):
        templates = (
            JOBS_ROOT / "ops-monitor/local.jcv.ops-monitor.plist.template",
            JOBS_ROOT / "auto-transcript/local.jcv.auto-transcript.plist.template",
        )
        for tpl in templates:
            with self.subTest(template=tpl.name):
                parsed = plistlib.loads(tpl.read_bytes())
                self.assertIn("Label", parsed)
                self.assertIn("ProgramArguments", parsed)
                if sys.platform == "darwin" and shutil.which("plutil"):
                    subprocess.run(["plutil", "-lint", str(tpl)], check=True, capture_output=True)
                if tpl.name == "local.jcv.auto-transcript.plist.template":
                    self.assertEqual(
                        parsed["EnvironmentVariables"]["JCV_WHISPER_PYTHON"],
                        "/Users/chenkuichen/.whisper-venv/bin/python",
                    )

    def test_no_legacy_macbook_or_dev_paths_in_runtime_code(self):
        forbidden = ("~/jcv-jobs", "~/app/", "34-80-207-76", "jcv-code-dev", "VoiceStudio", "osascript", "hc send")
        for path in sorted(JOBS_ROOT.rglob("*")):
            if not path.is_file() or path.suffix not in (".py", ".sh", ".template", ".example"):
                continue
            if "tests" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            for needle in forbidden:
                self.assertNotIn(needle, text, f"{path} still references legacy {needle!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
