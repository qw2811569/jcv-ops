#!/usr/bin/env python3
"""Offline unit tests for macmini/cd-puller/ (CD-0).

Uses only temporary directories, fake local bare git remotes, and local
127.0.0.1 ThreadingHTTPServer mocks for GitHub REST API and Telegram Bot API.
Never touches real GitHub, real Telegram, real credentials, or mac-mini.
"""
from __future__ import annotations

import base64
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cd_puller as cd  # noqa: E402
import demo_e2e  # noqa: E402
import validate_contract as vc  # noqa: E402

# Saturday 09:15 Asia/Taipei (01:15 UTC) — outside all default global blackout windows.
SAFE_NOW = datetime(2026, 12, 12, 1, 15, 0, tzinfo=timezone.utc)

SECRET_TOKEN = "999999999:AAFakeSecretTokenValueForUnitTestOnly"
SECRET_CHAT_ID = "-1001234567899"


class FakeApiState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.check_runs_by_sha: dict[str, list[dict]] = {}
        self.etag_by_sha: dict[str, str] = {}
        self.github_calls: int = 0
        self.github_304s: int = 0
        self.auth_headers: list[str | None] = []
        self.git_auth_headers: list[str | None] = []
        self.git_expected_auth: str | None = None
        self.git_head_sha: str = "1" * 40
        self.telegram_calls: list[dict] = []
        self.telegram_fail_next: bool = False


def start_fake_server(state: FakeApiState) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/private.git/info/refs":
                auth_hdr = self.headers.get("Authorization")
                with state.lock:
                    state.git_auth_headers.append(auth_hdr)
                    expected = state.git_expected_auth
                    head_sha = state.git_head_sha
                if expected and auth_hdr != expected:
                    msg = f"unauthorized token={expected}".encode("utf-8")
                    self.send_response(401)
                    self.send_header("Content-Length", str(len(msg)))
                    self.end_headers()
                    self.wfile.write(msg)
                    return
                pkt1 = b"# service=git-upload-pack\n"
                line1 = f"{len(pkt1) + 4:04x}".encode("ascii") + pkt1 + b"0000"
                ref_payload = f"{head_sha} refs/heads/main\x00multi_ack_detailed side-band-64k agent=git/2.39.0\n".encode("utf-8")
                line2 = f"{len(ref_payload) + 4:04x}".encode("ascii") + ref_payload + b"0000"
                body = line1 + line2
                self.send_response(200)
                self.send_header("Content-Type", "application/x-git-upload-pack-advertisement")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            parts = path.strip("/").split("/")
            if len(parts) == 6 and parts[0] == "repos" and parts[3] == "commits" and parts[5] == "check-runs":
                sha = parts[4]
                if_none = self.headers.get("If-None-Match")
                auth_hdr = self.headers.get("Authorization")
                with state.lock:
                    state.github_calls += 1
                    state.auth_headers.append(auth_hdr)
                    etag = state.etag_by_sha.get(sha, f'"{sha[:12]}-v1"')
                    if if_none and if_none == etag:
                        state.github_304s += 1
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.end_headers()
                        return
                    runs = list(state.check_runs_by_sha.get(sha, []))
                body = json.dumps({"total_count": len(runs), "check_runs": runs}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
            with state.lock:
                fail = state.telegram_fail_next
                state.telegram_fail_next = False
                state.telegram_calls.append({"path": self.path, "payload": payload})
            if fail:
                body = json.dumps({"ok": False, "description": "simulated error"}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = json.dumps({"ok": True, "result": {"message_id": len(state.telegram_calls)}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


class CdHarness:
    def __init__(self, root: Path, api_state: FakeApiState, port: int, *, branch: str = "main") -> None:
        self.root = root
        self.api_state = api_state
        self.base_url = f"http://127.0.0.1:{port}"
        self.branch = branch
        self.remote = root / "remote.git"
        self.work = root / "work"
        self.cd_root = root / "_cd"
        self.ssd_root = root / "runtime"
        self.runtime_root = self.ssd_root / "svc"
        self.ssd_root.mkdir(parents=True, exist_ok=True)
        self.env_file = root / "runtime.env"
        self.env_file.write_text(
            "TELEGRAM_ALERT_ENABLED=true\n"
            f"TELEGRAM_BOT_TOKEN={SECRET_TOKEN}\n"
            f"TELEGRAM_CHAT_ID={SECRET_CHAT_ID}\n",
            encoding="utf-8",
        )
        os.chmod(str(self.env_file), 0o600)

        subprocess.run(["git", "init", "--bare", str(self.remote)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.remote), "symbolic-ref", "HEAD", f"refs/heads/{branch}"], check=True, capture_output=True)
        subprocess.run(["git", "clone", str(self.remote), str(self.work)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.work), "checkout", "-B", branch], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.work), "config", "user.email", "test@jcv.invalid"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.work), "config", "user.name", "CD Test"], check=True, capture_output=True)

        self.ops_script = root / "ops_helper.py"
        self.ops_script.write_text(
            "import json, shutil, sys\n"
            "from pathlib import Path\n"
            "cmd = sys.argv[1]\n"
            "if cmd == 'prepare':\n"
            "    src, rel = Path(sys.argv[2]), Path(sys.argv[3])\n"
            "    shutil.copytree(src / 'app', rel / 'app', dirs_exist_ok=True)\n"
            "    if (src / 'other').exists():\n"
            "        shutil.copytree(src / 'other', rel / 'other', dirs_exist_ok=True)\n"
            "elif cmd == 'check':\n"
            "    cur = Path(sys.argv[2])\n"
            "    mode = sys.argv[3]\n"
            "    marker = cur / 'app' / f'{mode}.txt'\n"
            "    val = marker.read_text().strip() if marker.exists() else 'ok'\n"
            "    sys.exit(0 if val == 'ok' else 1)\n"
            "elif cmd == 'require_src':\n"
            "    src = Path(sys.argv[2])\n"
            "    sys.exit(0 if (src / 'app' / 'ver.txt').is_file() else 2)\n",
            encoding="utf-8",
        )

        self.registry = {
            "schema": "jcv.cd-registry/v1",
            "cd_root": str(self.cd_root),
            "ssd_mount_path": str(self.ssd_root),
            "require_ssd_mounted": False,
            "min_free_gib": 0.001,
            "github_api_base": self.base_url,
            "allow_local_remotes": True,
            "telegram": {"env_file": str(self.env_file), "api_base": self.base_url, "timeout_seconds": 5},
            "repos": [
                {
                    "repo": "qw2811569/demo",
                    "release_branch": branch,
                    "git_url": str(self.remote),
                    "allowed_runtime_roots": [str(self.runtime_root)],
                    "allowed_lock_roots": [str(self.ssd_root), str(self.root)],
                    "enabled": True,
                }
            ],
        }

    def default_contract(self, *, extra_components=None, manual_gate_paths=None, blackout_windows=None) -> dict:
        cd_puller_py = str(HERE / "cd_puller.py")
        comp = {
            "id": "svc-main",
            "runtime_root": str(self.runtime_root),
            "path_filters": ["app/**"],
            "budget_sec": 120,
            "preflight": [[sys.executable, str(self.ops_script), "check", "{source_dir}", "preflight_noop"]],
            "prepare_release": [[sys.executable, str(self.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
            "activate": [
                [sys.executable, str(self.ops_script), "check", "{release_dir}", "activate_mode"],
                [sys.executable, cd_puller_py, "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"],
            ],
            "healthcheck": [[sys.executable, str(self.ops_script), "check", "{current_link}", "health_mode"]],
            "rollback": [
                [sys.executable, str(self.ops_script), "check", "{prev_release_dir}", "rollback_mode"],
                [sys.executable, cd_puller_py, "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"],
            ],
            "natural_acceptance": ["確認兩輪自然排程正常"],
        }
        comps = [comp]
        if extra_components:
            comps.extend(extra_components)
        doc = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": self.branch,
            "required_checks": ["ci/test"],
            "components": comps,
        }
        if manual_gate_paths is not None:
            doc["manual_gate_paths"] = manual_gate_paths
        if blackout_windows is not None:
            doc["blackout_windows"] = blackout_windows
        return doc

    def commit_and_push(
        self,
        files: dict[str, str],
        *,
        message: str = "update",
        contract: dict | None = None,
        mark_green: bool = True,
    ) -> str:
        if contract is not None:
            files = dict(files)
            files["deploy/cd.json"] = json.dumps(contract, indent=2)
        for rel, content in files.items():
            full = self.work / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding="utf-8")
        subprocess.run(["git", "-C", str(self.work), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.work), "commit", "-m", message], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.work), "push", "origin", self.branch], check=True, capture_output=True)
        sha = subprocess.run(
            ["git", "-C", str(self.work), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        if mark_green:
            self.set_ci(sha, "completed", "success")
        return sha

    def set_ci(self, sha: str, status: str, conclusion: str | None, *, name: str = "ci/test", etag: str | None = None) -> None:
        with self.api_state.lock:
            self.api_state.check_runs_by_sha[sha] = [
                {"id": 100, "name": name, "status": status, "conclusion": conclusion}
            ]
            if etag:
                self.api_state.etag_by_sha[sha] = etag


class CdPullerUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cd-puller-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.api = FakeApiState()
        self.srv, self.port = start_fake_server(self.api)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.h = CdHarness(self.root, self.api, self.port)

    def test_zero_api_calls_when_no_new_commit(self) -> None:
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        res1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(res1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(self.api.github_calls, 1)

        # Second run with no new commit -> 0 GitHub API calls
        res2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(res2["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(res2["api_calls"], 0)
        self.assertEqual(self.api.github_calls, 1)
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

    def test_ci_pending_etag_304_and_ci_failed_rejected(self) -> None:
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            mark_green=False,
        )
        self.h.set_ci(sha1, "in_progress", None, etag='"etag-1"')
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "WAIT_CI")
        self.assertFalse((self.h.runtime_root / "current").exists())

        # Same ETag -> 304 Not Modified still waits without failing
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=1))
        self.assertEqual(r2["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.github_304s, 1)

        # CI fails -> CI_FAILED and blocked on subsequent ticks with 0 API calls
        self.h.set_ci(sha1, "completed", "failure", etag='"etag-2"')
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=2))
        self.assertEqual(r3["repos"][0]["status"], "CI_FAILED")
        calls_before = self.api.github_calls

        r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(r4["repos"][0]["status"], "BLOCKED_SHA")
        self.assertEqual(self.api.github_calls, calls_before)

    def test_blackout_windows_and_budget_boundary(self) -> None:
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        # 1) Weekday 15:30 Taipei (Mon 2026-12-07 07:30 UTC) -> inside weekday 15:00-23:00
        mon_1530 = datetime(2026, 12, 7, 7, 30, 0, tzinfo=timezone.utc)
        r_wd = cd.run_once(self.h.registry, now_utc=mon_1530)
        self.assertEqual(r_wd["repos"][0]["status"], "WAIT_WINDOW")

        # 2) Daily 00:05 Taipei (Sat 2026-12-12 00:05 TPE = 2026-12-11 16:05 UTC)
        sat_0005 = datetime(2026, 12, 11, 16, 5, 0, tzinfo=timezone.utc)
        r_mid = cd.run_once(self.h.registry, now_utc=sat_0005)
        self.assertEqual(r_mid["repos"][0]["status"], "WAIT_WINDOW")

        # 3) Hourly :05 and :35 Taipei
        sat_0905 = datetime(2026, 12, 12, 1, 5, 0, tzinfo=timezone.utc)
        sat_0935 = datetime(2026, 12, 12, 1, 35, 0, tzinfo=timezone.utc)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=sat_0905)["repos"][0]["status"], "WAIT_WINDOW")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=sat_0935)["repos"][0]["status"], "WAIT_WINDOW")

        # 4) Wed 13:30 Taipei (Wed 2026-12-09 05:30 UTC) -> Podcast release window
        wed_1330 = datetime(2026, 12, 9, 5, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=wed_1330)["repos"][0]["status"], "WAIT_WINDOW")

        # 5) Budget boundary: Sat 09:00:30 Taipei (90s before :02-:08 hourly window) with budget=120 -> WAIT_WINDOW
        sat_0900_30 = datetime(2026, 12, 12, 1, 0, 30, tzinfo=timezone.utc)
        r_boundary = cd.run_once(self.h.registry, now_utc=sat_0900_30, budget_sec=120)
        self.assertEqual(r_boundary["repos"][0]["status"], "WAIT_WINDOW")
        self.assertIn("即將進入禁止窗", r_boundary["repos"][0]["detail"])

        # 6) External lock file busy -> WAIT_WINDOW
        lock_file = self.root / "runtime" / "global.lock"
        lock_file.write_text("", encoding="utf-8")
        c_with_lock = self.h.default_contract()
        c_with_lock["components"][0]["lock_files"] = [str(lock_file)]
        self.h.commit_and_push({"app/ver.txt": "2"}, contract=c_with_lock)
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Clear manual gate from modifying contract in test by setting approved hash directly
            state = cd.load_state(self.h.cd_root / "state.json")
            state["repos"]["qw2811569/demo"].pop("manual_gate_shas", None)
            cd.atomic_write_json(self.h.cd_root / "state.json", state)
            r_lock = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
            self.assertEqual(r_lock["repos"][0]["status"], "WAIT_WINDOW")
            self.assertIn("外部鎖定忙碌中", r_lock["repos"][0]["detail"])
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _run_slow_export(self, budget: int = 120) -> dict:
        self.h.commit_and_push({"app/ver.txt": str(budget)}, contract=self.h.default_contract())
        export = cd.export_clean_source
        with patch.object(cd, "time") as clock:
            clock.monotonic.return_value = 0.0

            def slow_export(*args):
                export(*args)
                clock.monotonic.return_value += 157.7

            with patch.object(cd, "export_clean_source", slow_export):
                return cd.run_once(self.h.registry, now_utc=SAFE_NOW, budget_sec=budget)["repos"][0]

    def test_slow_export_preserves_preflight_budget(self) -> None:
        for budget in (120, 30):
            with self.subTest(budget=budget), patch.object(cd, "run_step_commands", wraps=cd.run_step_commands) as run:
                result = self._run_slow_export(budget)
                self.assertEqual(run.call_args_list[0].kwargs["phase"], "preflight")
                self.assertEqual(run.call_args_list[0].kwargs["timeout_sec"], min(60, budget))
                self.assertEqual(result["status"], "DEPLOYED")

    def test_export_timeout_stops_process_group(self) -> None:
        sha = self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        # Only replace git during export. Record the worker and its hanging git child.
        git = self.root / "git"
        pids = self.root / "git.pids"
        git.write_text('#!/bin/sh\necho "$PPID $$" > "$0.pids"\nexec sleep 10\n', encoding="utf-8")
        git.chmod(0o755)
        export = cd.export_clean_source

        def hanging_export(*args):
            with patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"]}):
                export(*args)

        with patch.object(cd, "EXPORT_TIMEOUT_SEC", 2), patch.object(cd, "export_clean_source", hanging_export):
            result = cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]
        self.assertEqual(result["status"], "PREPARE_FAILED")
        self.assertIn("timed out", result["detail"])
        self.assertEqual(result["consecutive_failures"], 1)
        receipt = json.loads(Path(result["receipt_path"]).read_text(encoding="utf-8"))
        self.assertIs(receipt["deploy_budget_started_after_export"], False)
        self.assertEqual(receipt["steps"][0]["phase"], "export_clean_source")
        self.assertFalse((self.h.runtime_root / "releases" / sha).exists())
        self.assertFalse(list((self.h.cd_root / "staging").iterdir()))
        for pid in map(int, pids.read_text(encoding="utf-8").split()):
            for _ in range(100):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.01)
            else:
                self.fail(f"export process {pid} survived timeout")

    def test_post_export_blackout_waits_without_failure(self) -> None:
        sha = self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        # 09:29 -> 09:31 Taipei, leaving only 60s before the :32 blackout.
        export = cd.export_clean_source
        with patch.object(cd, "utc_now", return_value=SAFE_NOW + timedelta(minutes=14)) as now:
            def slow_export(*args):
                export(*args)
                now.return_value += timedelta(minutes=2)

            with patch.object(cd, "export_clean_source", slow_export), patch.object(cd, "run_step_commands") as run:
                result = cd.run_once(self.h.registry)["repos"][0]
        self.assertEqual(result["status"], "WAIT_WINDOW")
        self.assertIn("budget 120s", result["detail"])
        run.assert_not_called()
        state = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(state["components"]["svc-main"]["consecutive_failures"], 0)
        self.assertNotIn(sha, state["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertFalse(list((self.h.cd_root / "staging").iterdir()))

    def test_receipt_records_export_duration_and_budget_start(self) -> None:
        result = self._run_slow_export()
        receipt = json.loads(Path(result["receipt_path"]).read_text(encoding="utf-8"))
        self.assertIs(receipt["deploy_budget_started_after_export"], True)
        self.assertEqual(receipt["steps"][0], {"phase": "export_clean_source", "index": 0, "duration_sec": 157.7})

    def _run_over_budget(self, now: datetime) -> dict:
        # Advance only the puller's clock while still doing the real export and verification.
        export = cd.export_clean_source
        verify = cd.verify_sha256sums
        with patch.object(cd, "time") as clock:
            clock.monotonic.return_value = 0.0

            def slow_export(*args):
                export(*args)
                clock.monotonic.return_value += 100.0

            def slow_verify(*args):
                result = verify(*args)
                clock.monotonic.return_value += 121.5
                return result

            with patch.object(cd, "export_clean_source", slow_export), patch.object(cd, "verify_sha256sums", slow_verify):
                return cd.run_once(self.h.registry, now_utc=now)["repos"][0]

    def test_pre_activation_budget_exhaustion_retries_same_sha(self) -> None:
        prev = self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        sha = self.h.commit_and_push({"app/ver.txt": "2"})
        failed = self._run_over_budget(SAFE_NOW + timedelta(hours=1))
        self.assertEqual(failed["status"], "BUDGET_EXCEEDED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, prev)
        state = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(state["components"]["svc-main"]["consecutive_failures"], 1)
        retry = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=2))["repos"][0]
        self.assertEqual(retry["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha)
        self.assertNotIn(sha, state["repos"]["qw2811569/demo"]["blocked_shas"])

    def test_pre_activation_budget_exhaustion_pauses_until_unpause(self) -> None:
        sha = self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        self.assertEqual(self._run_over_budget(SAFE_NOW)["status"], "BUDGET_EXCEEDED")
        paused = self._run_over_budget(SAFE_NOW + timedelta(hours=1))
        self.assertEqual(paused["status"], "PAUSED")
        self.assertEqual(paused["consecutive_failures"], 2)
        state = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn(sha, state["repos"]["qw2811569/demo"]["blocked_shas"])
        skipped = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=2))
        self.assertEqual(skipped["repos"][0]["status"], "PAUSED_CIRCUIT_OPEN")
        cd.unpause_component(self.h.registry, "svc-main", now_utc=SAFE_NOW + timedelta(hours=2, minutes=1))
        retry = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=3))
        self.assertEqual(retry["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha)

    def test_pre_activation_budget_receipt_times_export_and_verification(self) -> None:
        self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        failed = self._run_over_budget(SAFE_NOW)
        receipt = json.loads(Path(failed["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(receipt["outcome"], "BUDGET_EXCEEDED")
        durations = {step["phase"]: step["duration_sec"] for step in receipt["steps"]}
        self.assertEqual(durations.get("export_clean_source"), 100.0)
        self.assertEqual(durations.get("ensure_release_manifest_and_sums"), 121.5)
        self.assertIs(receipt["deploy_budget_started_after_export"], True)

    def test_preflight_failure_still_blocks_sha(self) -> None:
        sha = self.h.commit_and_push({"app/preflight_noop.txt": "fail"}, contract=self.h.default_contract())
        failed = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(failed["repos"][0]["status"], "PREFLIGHT_FAILED")
        state = cd.load_state(self.h.cd_root / "state.json")
        self.assertIn(sha, state["repos"]["qw2811569/demo"]["blocked_shas"])
        retry = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(retry["repos"][0]["status"], "BLOCKED_SHA")

    def test_activate_and_healthcheck_failure_auto_rollback_and_circuit_breaker(self) -> None:
        # Deploy v1 baseline
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok", "app/rollback_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

        # v2 fails activate -> auto-rollback to sha1, consecutive_failures = 1
        self.h.commit_and_push({"app/ver.txt": "2", "app/activate_mode.txt": "fail"})
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r2["repos"][0]["status"], "ROLLED_BACK")
        self.assertEqual(r2["repos"][0]["consecutive_failures"], 1)
        self.assertFalse(r2["repos"][0]["paused"])
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

        # v3 passes activate, fails healthcheck -> auto-rollback to sha1, consecutive_failures = 2 -> PAUSED
        self.h.commit_and_push({"app/ver.txt": "3", "app/activate_mode.txt": "ok", "app/health_mode.txt": "fail"})
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=2))
        self.assertEqual(r3["repos"][0]["status"], "ROLLED_BACK_AND_PAUSED")
        self.assertEqual(r3["repos"][0]["consecutive_failures"], 2)
        self.assertTrue(r3["repos"][0]["paused"])
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)
        self.assertIn("[CD 熔斷]", self.api.telegram_calls[-1]["payload"]["text"])

        # v4 good commit blocked while circuit breaker is open
        sha4 = self.h.commit_and_push({"app/ver.txt": "4", "app/activate_mode.txt": "ok", "app/health_mode.txt": "ok"})
        r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=3))
        self.assertEqual(r4["repos"][0]["status"], "PAUSED_CIRCUIT_OPEN")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

        # Manual unpause -> next run deploys v4
        unpause_res = cd.unpause_component(self.h.registry, "svc-main", now_utc=SAFE_NOW + timedelta(hours=3, minutes=1))
        self.assertTrue(unpause_res["was_paused"])
        self.assertFalse(unpause_res["paused"])
        r5 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=3, minutes=2))
        self.assertEqual(r5["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha4)

    def test_rollback_failure_pauses_immediately(self) -> None:
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok", "app/rollback_mode.txt": "fail"},
            contract=self.h.default_contract(),
        )
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")

        # v2 fails healthcheck and rollback onto v1 fails -> immediate ROLLBACK_FAILED + paused=True
        self.h.commit_and_push({"app/ver.txt": "2", "app/health_mode.txt": "fail"})
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r2["repos"][0]["status"], "ROLLBACK_FAILED")
        self.assertTrue(r2["repos"][0]["paused"])
        self.assertEqual(r2["repos"][0]["consecutive_failures"], 1)
        self.assertIn("[CD 熔斷]", self.api.telegram_calls[-1]["payload"]["text"])

    def test_path_out_of_bounds_and_symlink_escape_rejected(self) -> None:
        bad_contract = self.h.default_contract()
        bad_contract["components"][0]["runtime_root"] = str(self.root / "outside")
        self.h.commit_and_push({"app/ver.txt": "1"}, contract=bad_contract)
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "PATH_OUT_OF_BOUNDS")

        # Symlink escape: allowed prefix contains a symlink pointing outside
        evil_target = self.root / "evil_outside"
        evil_target.mkdir()
        symlink_root = self.root / "runtime" / "escape_link"
        os.symlink(str(evil_target), str(symlink_root))
        self.h.registry["repos"][0]["allowed_runtime_roots"] = [str(self.h.ssd_root)]
        escape_contract = self.h.default_contract()
        escape_contract["components"][0]["runtime_root"] = str(symlink_root / "svc")
        errors = vc.validate_contract(escape_contract, registry=self.h.registry, check_filesystem=True)
        self.assertTrue(any("outside allowed_runtime_roots" in e for e in errors), errors)

        # Traversal '..' in runtime_root or path_filters
        trav_contract = self.h.default_contract()
        trav_contract["components"][0]["runtime_root"] = str(self.h.runtime_root / ".." / "outside")
        trav_contract["components"][0]["path_filters"] = ["../secret/**"]
        trav_errors = vc.validate_contract(trav_contract, registry=self.h.registry)
        self.assertGreaterEqual(len(trav_errors), 2)

    def test_manual_gates_contract_change_cd_puller_requires_human_and_non_ff(self) -> None:
        c1 = self.h.default_contract(manual_gate_paths=["mount/**"])
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c1,
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        # Modifying deploy/cd.json triggers MANUAL_GATE + Telegram notification
        c2 = self.h.default_contract(manual_gate_paths=["mount/**"])
        c2["components"][0]["budget_sec"] = 99
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, contract=c2)
        tg_before = len(self.api.telegram_calls)
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(r2["repos"][0]["status"], "MANUAL_GATE")
        self.assertEqual(len(self.api.telegram_calls), tg_before + 1)
        self.assertIn("[CD 人工閘門]", self.api.telegram_calls[-1]["payload"]["text"])
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

        # Next tick stays silent and makes 0 API calls
        calls_before = self.api.github_calls
        r2b = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))
        self.assertEqual(r2b["repos"][0]["status"], "MANUAL_GATE")
        self.assertEqual(self.api.github_calls, calls_before)
        self.assertEqual(len(self.api.telegram_calls), tg_before + 1)

        # Human approves new contract hash -> sha2 deploys
        new_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_hash, now_utc=SAFE_NOW + timedelta(minutes=31))
        r2c = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=32))
        self.assertEqual(r2c["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha2)

        # Touching macmini/cd-puller/** triggers built-in manual gate
        self.h.commit_and_push({"macmini/cd-puller/cd_puller.py": "# edit\n", "app/ver.txt": "3"})
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=45))
        self.assertEqual(r3["repos"][0]["status"], "MANUAL_GATE")
        self.assertIn("macmini/cd-puller", r3["repos"][0]["detail"])

    def test_requires_human_component_manual_gate(self) -> None:
        c_human = self.h.default_contract()
        c_human["components"][0]["requires_human"] = True
        self.assertEqual(vc.validate_contract(c_human), [])
        self.h.commit_and_push({"app/ver.txt": "1"}, contract=c_human)
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "MANUAL_GATE")
        self.assertIn("requires_human=true", r1["repos"][0]["detail"])
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("[CD 人工閘門]", self.api.telegram_calls[-1]["payload"]["text"])
        self.assertFalse((self.h.runtime_root / "current").exists())

        # Repeat tick on same requires_human SHA does not spam Telegram
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r2["repos"][0]["status"], "MANUAL_GATE")
        self.assertEqual(len(self.api.telegram_calls), 1)

    def test_fixed_argv_rejects_shell_chains_and_sh_c(self) -> None:
        bad_cmds = [
            "echo hi",
            ["sh", "-c", "echo hi"],
            ["/bin/sh", "-c", "echo hi"],
            ["bash", "-lc", "echo hi"],
            ["zsh", "-ec", "echo hi"],
            ["env", "sh", "-c", "echo hi"],
            ["env", "-S", "sh -c echo"],
            ["env", "-u", "FOO", "sh", "-c", "id"],
            ["env", "-u", "FOO", "sudo", "launchctl", "list"],
            ["env", "-P", "/bin", "bash", "-lc", "id"],
            ["env", "env", "sh", "-c", "echo hi"],
            ["/usr/bin/env", "FOO=1", "/usr/bin/env", "bash", "-lc", "id"],
            ["env", "env", "sudo", "launchctl", "list"],
            ["sudo", "launchctl", "list"],
            ["/bin/echo", "a && b"],
            ["/bin/echo", "a; b"],
            ["/bin/echo", "a | b"],
            ["/bin/echo", "$(whoami)"],
            ["/bin/echo", "`id`"],
            ["/bin/echo", "${HOME}"],
            ["/bin/echo", "out > /tmp/x"],
            ["/bin/echo", "{unknown_placeholder}"],
            ["/bin/echo", "../escape"],
        ]
        for bad in bad_cmds:
            with self.subTest(bad=bad):
                errs = vc.validate_argv_command(bad, label="test")
                self.assertTrue(errs, f"expected rejection for {bad!r}")

        # Valid fixed argv passes
        ok_errs = vc.validate_argv_command(
            ["/usr/bin/python3", "-I", "{source_dir}/build.py", "--sha", "{sha}"],
            label="valid",
        )
        self.assertEqual(ok_errs, [])

    def test_dry_run_makes_zero_mutations_and_zero_telegram_calls(self) -> None:
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        r = cd.run_once(self.h.registry, now_utc=SAFE_NOW, dry_run=True)
        self.assertEqual(r["repos"][0]["status"], "WOULD_DEPLOY")
        self.assertFalse(self.h.cd_root.exists())
        self.assertFalse((self.h.cd_root / "state.json").exists())
        self.assertFalse((self.h.runtime_root / "releases").exists())
        self.assertFalse((self.h.runtime_root / "current").exists())
        self.assertEqual(self.api.telegram_calls, [])

    def test_single_component_per_tick_and_cd_lock_busy(self) -> None:
        second_root = self.h.ssd_root / "svc-second"
        self.h.registry["repos"][0]["allowed_runtime_roots"].append(str(second_root))
        comp_b = {
            "id": "svc-second",
            "runtime_root": str(second_root),
            "path_filters": ["other/**"],
            "budget_sec": 120,
            "preflight": [],
            "prepare_release": [[sys.executable, str(self.h.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
            "activate": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
            "healthcheck": [[sys.executable, str(self.h.ops_script), "check", "{current_link}", "health_mode"]],
            "rollback": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
        }
        c = self.h.default_contract(extra_components=[comp_b])
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok", "other/x.txt": "1"},
            contract=c,
        )
        # Tick 1 deploys only svc-main (and skips svc-second because single component per tick)
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["component"], "svc-main")
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")

        # Tick 2 deploys svc-second without extra API calls (ci_green_sha cached)
        calls_before = self.api.github_calls
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r2["repos"][0]["component"], "svc-second")
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(self.api.github_calls, calls_before)
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)
        self.assertEqual((second_root / "current").resolve().name, sha1)

        # Global cd.lock held by another process -> LOCK_BUSY
        lock = cd.GlobalCdLock(self.h.cd_root / "cd.lock")
        self.assertTrue(lock.acquire())
        try:
            r_busy = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))
            self.assertEqual(r_busy["status"], "LOCK_BUSY")
        finally:
            lock.release()

    def test_immutable_release_sha256_and_pruning(self) -> None:
        shas = []
        for idx in range(1, 5):
            sha = self.h.commit_and_push(
                {"app/ver.txt": str(idx), "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
                contract=self.h.default_contract() if idx == 1 else None,
            )
            shas.append(sha)
            res = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=idx))
            self.assertEqual(res["repos"][0]["status"], "DEPLOYED")
            # Ensure distinct mtimes for deterministic pruning order
            rel_dir = self.h.runtime_root / "releases" / sha
            ts = 1700000000 + idx * 10
            os.utime(str(rel_dir), (ts, ts))

        remaining = {p.name for p in (self.h.runtime_root / "releases").iterdir() if p.is_dir()}
        self.assertEqual(len(remaining), 3)
        self.assertIn(shas[-1], remaining)
        self.assertIn(shas[-2], remaining)

        # Tamper detection via verify_sha256sums (modified file + unexpected unlisted file)
        latest_rel = self.h.runtime_root / "releases" / shas[-1]
        (latest_rel / "extra_unlisted.txt").write_text("sneaky", encoding="utf-8")
        ok_extra, msg_extra = cd.verify_sha256sums(latest_rel)
        self.assertFalse(ok_extra)
        self.assertIn("unexpected release file", msg_extra)
        (latest_rel / "extra_unlisted.txt").unlink()

        (latest_rel / "app" / "ver.txt").write_text("tampered", encoding="utf-8")
        ok, msg = cd.verify_sha256sums(latest_rel)
        self.assertFalse(ok)
        self.assertIn("checksum mismatch", msg)

    def test_telegram_secret_never_leaks_and_env_parsing(self) -> None:
        self.api.telegram_fail_next = True
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            res = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(res["repos"][0]["telegram"]["status"], "HTTP_500_API_NOT_OK")

        # Ensure fake token/chat_id never appear anywhere in stdout, stderr, state, or receipts
        blobs = [
            out_buf.getvalue(),
            err_buf.getvalue(),
            (self.h.cd_root / "state.json").read_text(encoding="utf-8"),
        ]
        for rec_file in (self.h.cd_root / "receipts").glob("*.json"):
            blobs.append(rec_file.read_text(encoding="utf-8"))
        for blob in blobs:
            self.assertNotIn(SECRET_TOKEN, blob)
            self.assertNotIn(SECRET_CHAT_ID, blob)

    def test_cli_validator_schema_example_plist_and_isolated_dash_I(self) -> None:
        # Schema JSON and registry.example.json parse cleanly
        schema_doc = json.loads((HERE / "cd-contract.v1.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema_doc["properties"]["schema"]["const"], "jcv.cd-contract/v1")
        reg_doc = json.loads((HERE / "registry.example.json").read_text(encoding="utf-8"))
        self.assertEqual(vc.validate_registry(reg_doc), [])

        # Approved Plan B plist is valid XML plist with expected schedule and env
        plist_bytes = (HERE / "local.jcv.cd-puller.plist").read_bytes()
        plist_obj = plistlib.loads(plist_bytes)
        self.assertEqual(plist_obj["Label"], "local.jcv.cd-puller")
        self.assertEqual(plist_obj["StartInterval"], 900)
        self.assertIs(plist_obj["RunAtLoad"], False)
        self.assertEqual(plist_obj["Nice"], 5)
        self.assertIs(plist_obj["LowPriorityIO"], True)
        self.assertNotIn("KeepAlive", plist_obj)
        prog_args = plist_obj["ProgramArguments"]
        self.assertEqual(prog_args[0], "/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14")
        self.assertEqual(prog_args[-2:], ["--budget-sec", "480"])
        self.assertNotIn("--dry-run", prog_args)
        env_vars = plist_obj["EnvironmentVariables"]
        self.assertEqual(env_vars["npm_config_cache"], "/Volumes/JCV-Projects/runtime/_cd/npm-cache")
        self.assertTrue(
            env_vars["PATH"].startswith("/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1/bin:")
        )

        # Standalone validate_contract.py CLI in -I isolated mode
        valid_contract = self.root / "valid_cd.json"
        valid_contract.write_text(json.dumps(self.h.default_contract()), encoding="utf-8")
        proc_ok = subprocess.run(
            [sys.executable, "-I", str(HERE / "validate_contract.py"), str(valid_contract), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        self.assertTrue(json.loads(proc_ok.stdout)["ok"])

        bad_contract = self.root / "bad_cd.json"
        bad = self.h.default_contract()
        bad["components"][0]["activate"] = [["sh", "-c", "echo pwn"]]
        bad_contract.write_text(json.dumps(bad), encoding="utf-8")
        proc_bad = subprocess.run(
            [sys.executable, "-I", str(HERE / "validate_contract.py"), str(bad_contract), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_bad.returncode, 1)
        self.assertFalse(json.loads(proc_bad.stdout)["ok"])

        # cd_puller.py --dry-run works under `python -I`
        reg_path = self.root / "registry.json"
        reg_path.write_text(json.dumps(self.h.registry), encoding="utf-8")
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        proc_cd = subprocess.run(
            [
                sys.executable,
                "-I",
                str(HERE / "cd_puller.py"),
                "run",
                "--registry",
                str(reg_path),
                "--dry-run",
                "--now",
                SAFE_NOW.isoformat(),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_cd.returncode, 0, proc_cd.stderr)
        self.assertEqual(json.loads(proc_cd.stdout)["repos"][0]["status"], "WOULD_DEPLOY")

    def test_pilot_wrapper_error_isolation(self) -> None:
        wrapper = HERE / "pilot-wrapper.sh"
        pw_ok = self.root / "pw_ok.py"
        pw_ok.write_text("import sys; sys.exit(0)\n", encoding="utf-8")
        pw_fail = self.root / "pw_fail.py"
        pw_fail.write_text("import sys; sys.exit(42)\n", encoding="utf-8")
        cd_fail = self.root / "cd_fail.py"
        cd_fail.write_text("import sys; sys.exit(9)\n", encoding="utf-8")
        reg_dummy = self.root / "reg_dummy.json"
        reg_dummy.write_text("{}", encoding="utf-8")
        cfg_dummy = self.root / "cfg_dummy.json"
        cfg_dummy.write_text("{}", encoding="utf-8")
        log_file = self.root / "logs" / "cd.log"

        env_base = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHON_BIN": sys.executable,
            "PROD_WATCH_CONFIG": str(cfg_dummy),
            "CD_PULLER_SCRIPT": str(cd_fail),
            "CD_REGISTRY": str(reg_dummy),
            "CD_DRY_RUN": "1",
            "CD_LOG_FILE": str(log_file),
        }

        # cd_puller failing does not alter prod_watch exit 0
        res1 = subprocess.run(
            ["/bin/bash", str(wrapper)],
            env={**env_base, "PROD_WATCH_SCRIPT": str(pw_ok)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res1.returncode, 0)
        self.assertIn("isolated from prod_watch", res1.stderr)

        # prod_watch non-zero exit code is preserved
        res2 = subprocess.run(
            ["/bin/bash", str(wrapper)],
            env={**env_base, "PROD_WATCH_SCRIPT": str(pw_fail)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res2.returncode, 42)

    def test_demo_e2e_completes_full_sequence(self) -> None:
        out = demo_e2e.run_demo()
        statuses = [item["result"] if "result" in item else item for item in out["timeline"]]
        self.assertEqual(statuses[0], "DEPLOYED")
        self.assertEqual(statuses[1], "NO_CHANGE")
        self.assertEqual(out["timeline"][1]["api_calls"], 0)
        self.assertEqual(statuses[2], "ROLLED_BACK")
        self.assertEqual(statuses[3], "ROLLED_BACK_AND_PAUSED")
        self.assertEqual(statuses[4], "PAUSED_CIRCUIT_OPEN")
        self.assertFalse(out["timeline"][5]["paused"])

    def test_private_repo_github_token_header_and_no_leak(self) -> None:
        gh_secret = "ghp_FakeSecretTokenForUnitTestOnly12345"
        gh_env = self.root / "github.env"
        gh_env.write_text(f"GITHUB_TOKEN={gh_secret}\n", encoding="utf-8")
        os.chmod(str(gh_env), 0o600)
        self.h.registry["github_env_file"] = str(gh_env)

        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            res = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(res["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(self.api.auth_headers[-1], f"Bearer {gh_secret}")

        blobs = [out_buf.getvalue(), err_buf.getvalue(), (self.h.cd_root / "state.json").read_text(encoding="utf-8")]
        for rec_file in (self.h.cd_root / "receipts").glob("*.json"):
            blobs.append(rec_file.read_text(encoding="utf-8"))
        for blob in blobs:
            self.assertNotIn(gh_secret, blob)

    def test_dotfiles_preserved_in_export_and_glob_matching(self) -> None:
        self.assertTrue(cd.match_path_pattern(".github/workflows/ci.yml", ".github/**"))
        self.assertFalse(cd.match_path_pattern("github/workflows/ci.yml", ".github/**"))
        self.assertTrue(cd.match_path_pattern("./.npmrc", ".npmrc"))
        self.assertFalse(cd.match_path_pattern("npmrc", ".npmrc"))

        sha = self.h.commit_and_push(
            {".npmrc": "registry=https://registry.npmjs.org/\n", ".github/workflows/ci.yml": "name: ci\n", "app/ver.txt": "1"},
            contract=self.h.default_contract(),
        )
        mirror = self.h.cd_root / "mirrors" / "test.git"
        cd.ensure_bare_mirror_and_fetch(mirror, str(self.h.remote), "main", sha)
        exported = self.root / "exported_dotfiles"
        cd.export_clean_source(mirror, sha, exported)
        self.assertTrue((exported / ".npmrc").is_file())
        self.assertTrue((exported / ".github" / "workflows" / "ci.yml").is_file())
        self.assertFalse((exported / "npmrc").exists())

    def test_head_of_line_starvation_avoided_for_multi_component_repo(self) -> None:
        second_root = self.h.ssd_root / "svc-second"
        self.h.registry["repos"][0]["allowed_runtime_roots"].append(str(second_root))
        comp_b = {
            "id": "svc-second",
            "runtime_root": str(second_root),
            "path_filters": ["other/**"],
            "budget_sec": 120,
            "preflight": [],
            "prepare_release": [[sys.executable, str(self.h.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
            "activate": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
            "healthcheck": [[sys.executable, str(self.h.ops_script), "check", "{current_link}", "health_mode"]],
            "rollback": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
        }
        c = self.h.default_contract(extra_components=[comp_b])
        c["components"][0]["requires_human"] = True
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "other/x.txt": "1"},
            contract=c,
        )
        res = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(res["repos"][0]["component"], "svc-second")
        self.assertEqual(res["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(res["repos"][0]["skipped_components"][0]["status"], "MANUAL_GATE")
        self.assertEqual((second_root / "current").resolve().name, sha1)

    def test_transient_fetch_error_does_not_block_sha_and_queued_rerun_beats_old_failure(self) -> None:
        # Queued re-run with higher id beats older completed failure
        status, detail = cd.evaluate_required_checks(
            ["ci/test"],
            [
                {"id": 100, "name": "ci/test", "status": "completed", "conclusion": "failure", "completed_at": "2026-12-12T01:00:00Z"},
                {"id": 200, "name": "ci/test", "status": "queued", "conclusion": None, "completed_at": None, "started_at": None},
            ],
        )
        self.assertEqual(status, "PENDING")
        self.assertEqual(detail["pending"], ["ci/test"])

        # Transient git fetch error must NOT permanently block SHA
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        orig_url = self.h.registry["repos"][0]["git_url"]
        # Inject a temporary bogus mirror lock/symlink or patch ensure_bare_mirror_and_fetch
        orig_fetch = cd.ensure_bare_mirror_and_fetch
        def _flaky_fetch(*args, **kwargs):
            raise cd.CdError("GIT_FETCH_FAILED", "transient network error")
        cd.ensure_bare_mirror_and_fetch = _flaky_fetch
        try:
            r_fail = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
            self.assertEqual(r_fail["repos"][0]["status"], "GIT_FETCH_FAILED")
        finally:
            cd.ensure_bare_mirror_and_fetch = orig_fetch
            self.h.registry["repos"][0]["git_url"] = orig_url

        r_ok = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

    def test_contract_repo_binding_component_collision_preexisting_sums_and_help(self) -> None:
        # Mismatched contract["repo"] rejected
        bad_repo_contract = self.h.default_contract()
        bad_repo_contract["repo"] = "qw2811569/other-repo"
        errs = vc.validate_contract(bad_repo_contract, registry=self.h.registry, expected_repo="qw2811569/demo")
        self.assertTrue(any("does not match expected" in e for e in errs), errs)

        # Cross-repo component ID collision rejected without touching existing component state
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        st = cd.load_state(self.h.cd_root / "state.json")
        st["components"]["svc-main"]["repo"] = "qw2811569/other-repo"
        cd.atomic_write_json(self.h.cd_root / "state.json", st)
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"})
        r_col = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r_col["repos"][0]["status"], "COMPONENT_ID_COLLISION")
        self.assertNotEqual(cd.load_state(self.h.cd_root / "state.json")["components"]["svc-main"]["current_sha"], sha2)

        # Pre-existing SHA256SUMS without manifest seals manifest into SHA256SUMS and verifies cleanly
        rel_dir = self.root / "presealed_release"
        rel_dir.mkdir()
        (rel_dir / "payload.txt").write_text("hello\n", encoding="utf-8")
        digest = cd._file_sha256(rel_dir / "payload.txt")
        (rel_dir / "SHA256SUMS").write_text(f"{digest}  payload.txt\n", encoding="utf-8")
        cd.ensure_release_manifest_and_sums(rel_dir, {"schema": "jcv.release-manifest/v1", "sha": "a" * 40})
        ok, msg = cd.verify_sha256sums(rel_dir)
        self.assertTrue(ok, msg)

        # cd_puller.py --help exits 0 cleanly
        proc_help = subprocess.run(
            [sys.executable, "-I", str(HERE / "cd_puller.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_help.returncode, 0, proc_help.stderr)
        self.assertIn("unpause", proc_help.stdout)

    def test_round2_git_auth_approve_gate_pinned_contract_preflight_budget_and_edge_cases(self) -> None:
        # 1) Finding #1: Authenticated HTTP git ls-remote sends basic x-access-token and redacts secrets on error
        tok = "ghp_GitTransportSecret98765"
        b64 = base64.b64encode(f"x-access-token:{tok}".encode("utf-8")).decode("ascii")
        expected_hdr = f"basic {b64}"
        self.api.git_expected_auth = expected_hdr
        self.api.git_head_sha = "a" * 40
        git_http_url = f"http://127.0.0.1:{self.port}/private.git"
        got_sha = cd.git_ls_remote(git_http_url, "main", token=tok)
        self.assertEqual(got_sha, "a" * 40)
        self.assertEqual(self.api.git_auth_headers[-1], expected_hdr)

        # Wrong token -> 401; neither raw token nor b64 appears in CdError detail
        with self.assertRaises(cd.CdError) as ctx:
            cd.git_ls_remote(git_http_url, "main", token="wrong_tok")
        self.assertNotIn("wrong_tok", ctx.exception.detail)
        self.assertNotIn(b64, ctx.exception.detail)

        # 2) Findings #2 & #13: mount/** manual_gate_paths, non-FF push, and approve-gate recovery
        c_gate = self.h.default_contract(manual_gate_paths=["mount/**"])
        c_gate["components"][0]["preflight"] = [[sys.executable, str(self.h.ops_script), "require_src", "{source_dir}"]]
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c_gate,
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        # Hit manual_gate_paths (mount/**)
        sha_mount = self.h.commit_and_push({"mount/mount-jcv-projects.sh": "#!/bin/sh\n", "app/ver.txt": "2"})
        r_mount = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r_mount["repos"][0]["status"], "MANUAL_GATE")
        self.assertIn("mount/mount-jcv-projects.sh", r_mount["repos"][0]["detail"])

        # Subsequent normal commit still blocked until operator runs approve-gate
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"})
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=2))["repos"][0]["status"], "MANUAL_GATE")
        cd.approve_gate(self.h.registry, "qw2811569/demo", sha_mount, now_utc=SAFE_NOW + timedelta(hours=2, minutes=1))
        r_resumed = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=2, minutes=2))
        self.assertEqual(r_resumed["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha3)

        # Force-pushed non-FF commit triggers MANUAL_GATE and clears via approve-gate
        subprocess.run(["git", "-C", str(self.h.work), "reset", "--hard", sha1], check=True, capture_output=True)
        (self.h.work / "app" / "ver.txt").write_text("rebased", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.h.work), "add", "app/ver.txt"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.h.work), "commit", "-m", "force-push"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.h.work), "push", "--force", "origin", "main"], check=True, capture_output=True)
        sha_nff = subprocess.run(["git", "-C", str(self.h.work), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        self.h.set_ci(sha_nff, "completed", "success")
        r_nff = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=3))
        self.assertEqual(r_nff["repos"][0]["status"], "MANUAL_GATE")
        self.assertIn("非快轉歷史", r_nff["repos"][0]["detail"])

        # 3) Finding #3: Pinned approved_contract_sha256 in registry auto-clears CONTRACT_CHANGED
        cd.approve_gate(self.h.registry, "qw2811569/demo", sha_nff, now_utc=SAFE_NOW + timedelta(hours=3, minutes=1))
        old_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        self.h.registry["repos"][0]["approved_contract_sha256"] = old_hash
        c_mod = self.h.default_contract(manual_gate_paths=["mount/**"])
        c_mod["components"][0]["budget_sec"] = 77
        sha_mod = self.h.commit_and_push({"app/ver.txt": "4"}, contract=c_mod)
        r_mod = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=4))
        self.assertEqual(r_mod["repos"][0]["status"], "MANUAL_GATE")
        new_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        self.h.registry["repos"][0]["approved_contract_sha256"] = new_hash
        r_unblocked = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=5))
        self.assertEqual(r_unblocked["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha_mod)

        # 4) Finding #5: budget_sec = 30 starting 45s before blackout deploys cleanly
        c_fast = self.h.default_contract()
        c_fast["components"][0]["budget_sec"] = 30
        self.h.registry["repos"][0].pop("approved_contract_sha256", None)
        sha_fast = self.h.commit_and_push({"app/ver.txt": "5"}, contract=c_fast)
        new_fast_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_fast_hash, now_utc=SAFE_NOW + timedelta(hours=5, minutes=1))
        # Sat 09:01:15 TPE (45s before :02-:08 hourly blackout) with budget_sec=30 -> allowed
        sat_0901_15 = datetime(2026, 12, 12, 1, 1, 15, tzinfo=timezone.utc)
        r_fast = cd.run_once(self.h.registry, now_utc=sat_0901_15, budget_sec=30)
        self.assertEqual(r_fast["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha_fast)

        # 5) Finding #6: State save failure returns ok=False + STATE_SAVE_FAILED
        orig_atomic = cd.atomic_write_json
        def _fail_state(path, data, mode=0o600):
            if Path(path).name == "state.json":
                raise OSError("disk full simulated")
            return orig_atomic(path, data, mode=mode)
        cd.atomic_write_json = _fail_state
        try:
            self.h.commit_and_push({"app/ver.txt": "6"})
            with redirect_stderr(io.StringIO()):
                r_state_fail = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=6))
            self.assertFalse(r_state_fail["ok"])
            self.assertEqual(r_state_fail["status"], "STATE_SAVE_FAILED")
        finally:
            cd.atomic_write_json = orig_atomic

        # 6) Finding #9, #10, #11, #12
        # Symlinked parent directory inside release_dir rejected by verify_sha256sums
        outside_dir = self.root / "outside_target"
        outside_dir.mkdir()
        (outside_dir / "secret.txt").write_text("x", encoding="utf-8")
        bad_rel = self.root / "bad_rel_symlink"
        bad_rel.mkdir()
        os.symlink(str(outside_dir), str(bad_rel / "linkdir"))
        digest = cd._file_sha256(outside_dir / "secret.txt")
        (bad_rel / "SHA256SUMS").write_text(f"{digest}  linkdir/secret.txt\n", encoding="utf-8")
        ok_sym, msg_sym = cd.verify_sha256sums(bad_rel)
        self.assertFalse(ok_sym)
        self.assertIn("escapes release dir", msg_sym)

        # prune_old_releases handles OSError gracefully
        rel_parent = self.root / "prune_test_releases"
        rel_parent.mkdir()
        for idx, ch in enumerate(("1", "2", "3", "4")):
            d = rel_parent / (ch * 40)
            d.mkdir()
            os.utime(str(d), (1700000000 + idx * 10, 1700000000 + idx * 10))
        orig_rmtree = cd.shutil.rmtree
        cd.shutil.rmtree = lambda *a, **kw: (_ for _ in ()).throw(PermissionError("denied"))
        try:
            removed, prune_errs = cd.prune_old_releases(rel_parent, 3, set())
            self.assertEqual(removed, [])
            self.assertEqual(len(prune_errs), 1)
        finally:
            cd.shutil.rmtree = orig_rmtree

        # approve_contract rejects unknown repo
        with self.assertRaises(cd.CdError) as ctx_repo:
            cd.approve_contract(self.h.registry, "qw2811569/nonexistent", "a" * 64)
        self.assertEqual(ctx_repo.exception.code, "REPO_NOT_FOUND")

        # validate_registry rejects string "false" booleans
        bad_reg = json.loads(json.dumps(self.h.registry))
        bad_reg["allow_local_remotes"] = "false"
        bad_reg["require_ssd_mounted"] = "true"
        bad_reg["repos"][0]["enabled"] = "false"
        reg_errs = vc.validate_registry(bad_reg)
        self.assertTrue(any("allow_local_remotes must be a boolean" in e for e in reg_errs), reg_errs)
        self.assertTrue(any("require_ssd_mounted must be a boolean" in e for e in reg_errs), reg_errs)
        self.assertTrue(any("enabled: must be a boolean" in e for e in reg_errs), reg_errs)

    def test_requires_human_does_not_realert_on_unrelated_commits(self) -> None:
        second_root = self.h.ssd_root / "svc-second-human"
        self.h.registry["repos"][0]["allowed_runtime_roots"].append(str(second_root))
        comp_b = {
            "id": "svc-second",
            "runtime_root": str(second_root),
            "path_filters": ["other/**"],
            "budget_sec": 120,
            "preflight": [],
            "prepare_release": [[sys.executable, str(self.h.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
            "activate": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
            "healthcheck": [[sys.executable, str(self.h.ops_script), "check", "{current_link}", "health_mode"]],
            "rollback": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
        }
        c = self.h.default_contract(extra_components=[comp_b])
        c["components"][0]["requires_human"] = True
        self.h.commit_and_push({"app/ver.txt": "1", "other/x.txt": "1"}, contract=c)
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r1["repos"][0]["skipped_components"][0]["status"], "MANUAL_GATE")
        gate_alerts_after_r1 = sum(1 for c_call in self.api.telegram_calls if "[CD 人工閘門]" in c_call["payload"]["text"])
        self.assertEqual(gate_alerts_after_r1, 1)

        # Unrelated commit touching only other/** must NOT re-alert svc-main's MANUAL_GATE
        self.h.commit_and_push({"other/x.txt": "2"})
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        self.assertNotIn("skipped_components", r2["repos"][0])
        gate_alerts_after_r2 = sum(1 for c_call in self.api.telegram_calls if "[CD 人工閘門]" in c_call["payload"]["text"])
        self.assertEqual(gate_alerts_after_r2, 1)

    def test_pre_activate_blackout_margin_uses_min_phase_timeout_floor(self) -> None:
        c = self.h.default_contract()
        c["components"][0]["preflight"] = []
        c["components"][0]["budget_sec"] = 4
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
        )
        orig_utc_now = cd.utc_now
        orig_verify = cd.verify_sha256sums
        # Sat 09:01:50 TPE (10s before :02 hourly blackout > budget_sec=4)
        fake_now = datetime(2026, 12, 12, 1, 1, 50, tzinfo=timezone.utc)

        def _verify_and_advance(rel_dir):
            nonlocal fake_now
            # Advance to Sat 09:01:56 TPE (4s before :02 blackout, while int(rem_before_act) <= 3 < 5)
            fake_now = datetime(2026, 12, 12, 1, 1, 56, tzinfo=timezone.utc)
            return orig_verify(rel_dir)

        cd.utc_now = lambda: fake_now
        cd.verify_sha256sums = _verify_and_advance
        try:
            res = cd.run_once(self.h.registry, budget_sec=4)
        finally:
            cd.utc_now = orig_utc_now
            cd.verify_sha256sums = orig_verify

        self.assertEqual(res["repos"][0]["status"], "WAIT_WINDOW")
        self.assertIn("budget 5s", res["repos"][0]["detail"])
        self.assertFalse((self.h.runtime_root / "releases" / sha1).exists())
        self.assertFalse((self.h.runtime_root / "current").exists())

    def test_registry_contract_pin_then_unpin_syncs_state_for_deployed_and_no_matching(self) -> None:
        c1 = self.h.default_contract()
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c1,
        )
        hash_c1 = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(
            cd.load_state(self.h.cd_root / "state.json")["repos"]["qw2811569/demo"]["approved_contract_sha256"],
            hash_c1,
        )

        # Update pin in registry -> DEPLOYED must sync state.json approved_contract_sha256
        c2 = self.h.default_contract()
        c2["components"][0]["budget_sec"] = 90
        self.h.commit_and_push({"app/ver.txt": "2"}, contract=c2)
        hash_c2 = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        self.h.registry["repos"][0]["approved_contract_sha256"] = hash_c2
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(
            cd.load_state(self.h.cd_root / "state.json")["repos"]["qw2811569/demo"]["approved_contract_sha256"],
            hash_c2,
        )

        # Remove pin -> subsequent commit with c2 still deploys instead of reverting to hash_c1
        self.h.registry["repos"][0].pop("approved_contract_sha256", None)
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"})
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=2))
        self.assertEqual(r3["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha3)

        # Update pin + NO_MATCHING_COMPONENTS commit -> must also sync state.json approved_contract_sha256
        c3 = self.h.default_contract()
        c3["components"][0]["budget_sec"] = 85
        self.h.commit_and_push({"docs/note.txt": "1"}, contract=c3)
        hash_c3 = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        self.h.registry["repos"][0]["approved_contract_sha256"] = hash_c3
        r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=3))
        self.assertEqual(r4["repos"][0]["status"], "NO_MATCHING_COMPONENTS")
        self.assertEqual(
            cd.load_state(self.h.cd_root / "state.json")["repos"]["qw2811569/demo"]["approved_contract_sha256"],
            hash_c3,
        )

        # Remove pin again -> subsequent commit with c3 deploys cleanly
        self.h.registry["repos"][0].pop("approved_contract_sha256", None)
        sha5 = self.h.commit_and_push({"app/ver.txt": "4"})
        r5 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=4))
        self.assertEqual(r5["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha5)

    def test_state_save_failed_does_not_retry_in_finally(self) -> None:
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        before_state = cd.load_state(self.h.cd_root / "state.json")

        self.h.commit_and_push({"app/ver.txt": "2"})
        orig_atomic = cd.atomic_write_json
        attempts = 0

        def _fail_once(path, data, mode=0o600):
            nonlocal attempts
            if Path(path).name == "state.json":
                attempts += 1
                if attempts == 1:
                    raise OSError("simulated transient write failure")
            return orig_atomic(path, data, mode=mode)

        cd.atomic_write_json = _fail_once
        try:
            with redirect_stderr(io.StringIO()):
                res = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        finally:
            cd.atomic_write_json = orig_atomic

        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "STATE_SAVE_FAILED")
        self.assertEqual(attempts, 1)
        self.assertEqual(cd.load_state(self.h.cd_root / "state.json"), before_state)

    def test_ci_green_sha_revalidates_when_ci_cache_overwritten_by_reverted_commit(self) -> None:
        self.h.commit_and_push(
            {"app/ver.txt": "0", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        # sha1 gets CI green during blackout window -> sets ci_green_sha = sha1 and waits
        sha1 = self.h.commit_and_push({"app/ver.txt": "1"})
        mon_1530 = datetime(2026, 12, 14, 7, 30, 0, tzinfo=timezone.utc)
        r_wait = cd.run_once(self.h.registry, now_utc=mon_1530)
        self.assertEqual(r_wait["repos"][0]["status"], "WAIT_WINDOW")

        # sha2 fails CI -> overwrites ci_cache with sha2's failed check_runs while ci_green_sha remains sha1
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, mark_green=False)
        self.h.set_ci(sha2, "completed", "failure")
        r_fail = cd.run_once(self.h.registry, now_utc=mon_1530 + timedelta(minutes=15))
        self.assertEqual(r_fail["repos"][0]["status"], "CI_FAILED")

        # Branch reset back to sha1 -> must re-validate sha1 instead of trusting stale sha2 ci_cache
        subprocess.run(["git", "-C", str(self.h.work), "reset", "--hard", sha1], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.h.work), "push", "--force", "origin", "main"], check=True, capture_output=True)

        r_dep = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(days=7))
        self.assertEqual(r_dep["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)


if __name__ == "__main__":
    unittest.main()
