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
import re
import shutil
import signal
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
        self.pulls_by_sha: dict[str, object] = {}
        self.git_commits_by_sha: dict[str, object] = {}
        self.check_runs_error_by_sha: dict[str, object] = {}
        self.github_calls: int = 0
        self.github_304s: int = 0
        self.pulls_calls: int = 0
        self.git_commit_calls: int = 0
        self.check_runs_calls_by_sha: dict[str, int] = {}
        self.auth_headers: list[str | None] = []
        self.git_auth_headers: list[str | None] = []
        self.git_expected_auth: str | None = None
        self.git_head_sha: str = "1" * 40
        self.telegram_calls: list[dict] = []
        self.telegram_fail_next: bool = False


def _serve_fake_error(handler: BaseHTTPRequestHandler, err_spec: object) -> bool:
    if isinstance(err_spec, tuple) and len(err_spec) == 3 and err_spec[0] == "http":
        _, code, raw_body = err_spec
        if isinstance(raw_body, (dict, list)):
            body = json.dumps(raw_body).encode("utf-8")
            ctype = "application/json"
        elif isinstance(raw_body, bytes):
            body = raw_body
            ctype = "text/plain"
        else:
            body = str(raw_body).encode("utf-8")
            ctype = "application/json"
        handler.send_response(int(code))
        handler.send_header("Content-Type", ctype)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True
    if err_spec == "bad_json":
        body = b"{not-valid-json"
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True
    if err_spec == "timeout":
        time.sleep(0.5)
        try:
            body = json.dumps({"timeout": True}).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
        except OSError:
            pass
        return True
    return False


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
                    state.check_runs_calls_by_sha[sha] = state.check_runs_calls_by_sha.get(sha, 0) + 1
                    state.auth_headers.append(auth_hdr)
                    err_spec = state.check_runs_error_by_sha.get(sha)
                    etag = state.etag_by_sha.get(sha, f'"{sha[:12]}-v1"')
                    runs = list(state.check_runs_by_sha.get(sha, []))
                if err_spec is not None and _serve_fake_error(self, err_spec):
                    return
                if if_none and if_none == etag:
                    with state.lock:
                        state.github_304s += 1
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                body = json.dumps({"total_count": len(runs), "check_runs": runs}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if len(parts) == 6 and parts[0] == "repos" and parts[3] == "commits" and parts[5] == "pulls":
                sha = parts[4]
                auth_hdr = self.headers.get("Authorization")
                with state.lock:
                    state.github_calls += 1
                    state.pulls_calls += 1
                    state.auth_headers.append(auth_hdr)
                    val = state.pulls_by_sha.get(sha, [])
                if _serve_fake_error(self, val):
                    return
                body = json.dumps(val).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if len(parts) == 6 and parts[0] == "repos" and parts[3] == "git" and parts[4] == "commits":
                sha = parts[5]
                auth_hdr = self.headers.get("Authorization")
                with state.lock:
                    state.github_calls += 1
                    state.git_commit_calls += 1
                    state.auth_headers.append(auth_hdr)
                    if sha not in state.git_commits_by_sha:
                        found = False
                        val = None
                    else:
                        found = True
                        val = state.git_commits_by_sha[sha]
                if not found:
                    self.send_response(404)
                    self.end_headers()
                    return
                if _serve_fake_error(self, val):
                    return
                body = json.dumps(val).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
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

    def git_tree_sha(self, sha: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.work), "rev-parse", "--verify", f"{sha}^{{tree}}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def set_pr(
        self,
        merge_sha: str,
        *,
        pr_number: int,
        head_sha: str,
        tree_sha: str,
        base_ref: str | None = None,
        merged_at: str | None = "2026-12-12T01:10:00Z",
        merge_commit_sha: str | None = None,
    ) -> None:
        pr_doc = {
            "number": pr_number,
            "merged_at": merged_at,
            "merge_commit_sha": merge_sha if merge_commit_sha is None else merge_commit_sha,
            "head": {"sha": head_sha},
            "base": {"ref": self.branch if base_ref is None else base_ref},
        }
        with self.api_state.lock:
            self.api_state.pulls_by_sha[merge_sha] = [pr_doc]
            self.api_state.git_commits_by_sha[head_sha] = {
                "sha": head_sha,
                "tree": {"sha": tree_sha},
            }


def _notification_tick(registry: dict, point: str, ci: str, now=SAFE_NOW) -> dict:
    """Offline transport. Kill only this child, with a durable fake inbox."""
    inbox = Path(registry["cd_root"]) / "inbox"
    write = cd.atomic_write_json
    sent = False

    def interrupt(at):
        if point == at:
            os.kill(os.getpid(), signal.SIGKILL)

    def deliver(cfg, text):
        nonlocal sent
        interrupt("before")
        if point == "reject":
            return False, "rejected"
        with inbox.open("a", encoding="utf-8") as f:
            print(json.dumps(text), file=f)
        sent = True
        interrupt("after")
        return True, "ok"

    def save(path, data, mode=0o600):
        write(path, data, mode=mode)
        if sent and path.name == "state.json":
            interrupt("saved")

    checks = [{"id": 1, "name": "ci/test", "status": "completed", "conclusion": ci}]
    response = {"api_calls": 1, "etag": None, "check_runs": checks}
    with patch.object(cd, "read_github_token", return_value=""), patch.object(
        cd, "fetch_check_runs", return_value=response
    ), patch.object(cd, "dispatch_telegram", deliver), patch.object(cd, "atomic_write_json", save):
        return cd.run_once(registry, now_utc=now)


class NotificationRecoveryTests(unittest.TestCase):
    def setup_repo(self):
        tmp = tempfile.TemporaryDirectory(prefix="cd-notify-")
        self.addCleanup(tmp.cleanup)
        self.h = CdHarness(Path(tmp.name), FakeApiState(), 1)
        self.h.registry["repos"][0]["display_name"] = "測試"
        self.sha = self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        self.state = self.h.cd_root / "state.json"

    def inbox(self):
        path = self.h.cd_root / "inbox"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def kill_tick(self, point, ci):
        proc = subprocess.run([
            sys.executable, "-c",
            "import json, sys, test_cd_puller as t; t._notification_tick(json.load(sys.stdin), *sys.argv[1:])",
            point, ci,
        ], input=json.dumps(self.h.registry), cwd=HERE, text=True, timeout=45)
        self.assertEqual(proc.returncode, -signal.SIGKILL)

    def test_sigkill_first_delivery_and_restart(self):
        for ci in ("success", "failure"):
            for point in ("before", "after", "saved"):
                with self.subTest(ci=ci, point=point):
                    self.setup_repo()
                    self.kill_tick(point, ci)
                    initial = self.inbox()
                    self.assertEqual(len(initial), int(point != "before"))
                    pending = cd.load_state(self.state).get("pending_notifications", [])
                    retry = ci == "failure" and point != "saved"
                    self.assertTrue(_notification_tick(self.h.registry, "", ci)["ok"])
                    self.assertEqual(len(self.inbox()), len(initial) + int(retry))
                    self.assertEqual(len(pending), int(retry))
                    if retry:
                        self.assertTrue(pending[0]["unconfirmed"])
                        self.assertEqual(pending[0]["kind"], "CI_FAILED")
                    if self.inbox():
                        first = self.inbox()[0].removeprefix("（上一則可能已送到）\n") if not initial else initial[0]
                        headline = "測試 裝好了" if ci == "success" else "測試 主線檢查沒過，這版沒裝"
                        self.assertEqual(first.splitlines()[0], headline)
                        self.assertIn(self.sha[:12], first)
                    expected = initial + (["（上一則可能已送到）\n" + pending[0]["text"]] if retry else [])
                    self.assertEqual(self.inbox(), expected)
                    self.assertFalse(cd.load_state(self.state).get("pending_notifications"))

    def test_repeat_interrupt_does_not_suppress_or_stack_warning(self):
        self.setup_repo()
        self.kill_tick("after", "failure")
        self.kill_tick("after", "failure")
        _notification_tick(self.h.registry, "", "failure")
        messages = self.inbox()
        warning = "（上一則可能已送到）\n" + messages[0]
        self.assertEqual(messages, [messages[0], warning, warning])

    def test_known_failure_retries_without_warning(self):
        for ci in ("success", "failure"):
            with self.subTest(ci=ci):
                self.setup_repo()
                _notification_tick(self.h.registry, "reject", ci)
                item, = cd.load_state(self.state)["pending_notifications"]
                self.assertFalse(item.get("unconfirmed"))
                _notification_tick(self.h.registry, "", ci)
                self.assertEqual(self.inbox(), [item["text"]])
                self.assertFalse(cd.load_state(self.state)["pending_notifications"])

    def test_legacy_pending_and_unknown_kind(self):
        self.setup_repo()
        self.h.registry["repos"][0]["enabled"] = False
        state = cd.default_state()
        state["pending_notifications"] = [{"kind": "RECONCILED", "text": "補記"}, {"text": "舊警報"}]
        cd.atomic_write_json(self.state, state)
        self.kill_tick("after", "success")
        self.kill_tick("after", "success")
        _notification_tick(self.h.registry, "", "success")
        self.assertEqual(self.inbox(), ["補記", "舊警報", "（上一則可能已送到）\n舊警報"])

    def test_preflight_save_failure_holds_all_pending_until_recovery(self):
        self.setup_repo()
        self.h.registry["repos"][0]["enabled"] = False
        state = cd.default_state()
        state["pending_notifications"] = [
            {"kind": "DEPLOYED", "text": "裝好"},
            {"kind": "WAIT_HUMAN", "text": "等人", "unconfirmed": True},
            {"kind": "LEFTOVER_STAGING_DIR", "text": "暫存"},
        ]
        cd.atomic_write_json(self.state, state)
        original = self.state.read_bytes()
        hour = SAFE_NOW.replace(hour=2, minute=0)
        with patch.object(cd, "atomic_write_json", side_effect=OSError("disk full")), redirect_stderr(io.StringIO()):
            for minute in range(0, 61, 5):
                result = _notification_tick(self.h.registry, "", "success", hour + timedelta(minutes=minute))
                self.assertEqual(result["status"], "STATE_SAVE_FAILED")
                self.assertEqual(self.state.read_bytes(), original)
                self.assertEqual(len(self.inbox()), 1 if minute < 60 else 2)
        self.assertTrue(all("記錄存不進去" in msg for msg in self.inbox()))
        for minute in (65, 70):
            result = _notification_tick(self.h.registry, "", "success", hour + timedelta(minutes=minute))
            self.assertTrue(result["ok"])
            self.assertEqual(self.inbox()[2:], ["裝好", "（上一則可能已送到）\n等人", "暫存"])
            self.assertEqual(cd.load_state(self.state)["pending_notifications"], [])

    def test_pending_save_failure_stops_flush_after_preflight(self):
        self.setup_repo()
        self.h.registry["repos"][0]["enabled"] = False
        state = cd.default_state()
        state["pending_notifications"] = [{"text": "警報一"}, {"text": "警報二"}]
        cd.atomic_write_json(self.state, state)
        write = cd.atomic_write_json

        def fail_attempt(path, data, mode=0o600):
            if path == self.state and any(p.get("unconfirmed") for p in data["pending_notifications"]):
                raise OSError("disk full")
            write(path, data, mode=mode)

        with patch.object(cd, "atomic_write_json", fail_attempt), redirect_stderr(io.StringIO()):
            for _ in range(3):
                result = _notification_tick(self.h.registry, "", "success")
                self.assertEqual(result["status"], "STATE_SAVE_FAILED")
                self.assertEqual(cd.load_state(self.state), state)
        self.assertEqual(len(self.inbox()), 1)
        self.assertIn("記錄存不進去", self.inbox()[0])
        _notification_tick(self.h.registry, "", "success")
        self.assertEqual(self.inbox()[1:], ["警報一", "警報二"])

    def test_new_alert_bypasses_storage_throttle_when_both_writes_fail(self):
        self.setup_repo()
        write = cd.atomic_write_json

        def fail_after_preflight(path, data, mode=0o600):
            if path.name == "state-save-alert.json" or (path == self.state and data.get("pending_notifications")):
                raise OSError("disk full")
            write(path, data, mode=mode)

        with patch.object(cd, "atomic_write_json", fail_after_preflight), redirect_stderr(io.StringIO()):
            result = _notification_tick(self.h.registry, "", "failure", SAFE_NOW.replace(minute=5))
        self.assertEqual(result["status"], "STATE_SAVE_FAILED")
        self.assertEqual(len(self.inbox()), 1)
        self.assertIn("主線檢查沒過", self.inbox()[0])

    def test_save_failure_on_new_alert_still_sends(self):
        self.setup_repo()
        write = cd.atomic_write_json

        def fail_pending(path, data, mode=0o600):
            if path == self.state and data.get("pending_notifications"):
                raise OSError("disk full")
            write(path, data, mode=mode)

        with patch.object(cd, "atomic_write_json", fail_pending), redirect_stderr(io.StringIO()):
            result = _notification_tick(self.h.registry, "", "failure")
        self.assertEqual(result["status"], "STATE_SAVE_FAILED")
        self.assertEqual(len(self.inbox()), 2)
        self.assertIn("記錄存不進去", self.inbox()[0])
        self.assertIn("主線檢查沒過", self.inbox()[1])

    def test_deploy_and_reconcile_alert_when_state_and_marker_fail_after_preflight(self):
        self.setup_repo()
        write = cd.atomic_write_json

        def fail_after_switch(path, data, mode=0o600):
            if path.name == "state-save-alert.json" or (path == self.state and data["components"]):
                raise OSError("disk full")
            write(path, data, mode=mode)

        with patch.object(cd, "atomic_write_json", fail_after_switch), redirect_stderr(io.StringIO()):
            for minute in (15, 17):  # First deploys, then reconciles the live release.
                result = _notification_tick(self.h.registry, "", "success", SAFE_NOW.replace(hour=2, minute=minute))
                self.assertEqual(result["status"], "STATE_SAVE_FAILED")
                self.assertEqual((self.h.runtime_root / "current").resolve().name, self.sha)
        self.assertEqual(len(self.inbox()), 2)
        for message in self.inbox():
            self.assertIn(f"已經裝好 {self.sha[:12]}，記錄沒存到", message)

    def test_full_queue_evicts_oldest_success_before_alerts(self):
        self.setup_repo()
        state = cd.default_state()
        alert = {"kind": "CI_FAILED", "text": "主線紅燈"}
        state["pending_notifications"] = [alert]
        for i in range(19):
            cd._enqueue_pending_notification(state, repo="demo", sha=str(i), kind="RECONCILED",
                                             text=str(i), now_utc=SAFE_NOW)
        cd.atomic_write_json(self.state, state)
        _notification_tick(self.h.registry, "reject", "success")
        state = cd.load_state(self.state)
        pending = state["pending_notifications"]
        self.assertEqual(pending[0], alert)
        self.assertEqual([p["text"] for p in pending[1:-1]], [str(i) for i in range(1, 19)])
        self.assertEqual(pending[-1]["kind"], "DEPLOYED")
        for i in range(20):
            cd._enqueue_pending_notification(state, repo="demo", sha=str(i), kind="WAIT_HUMAN",
                                             text=str(i), now_utc=SAFE_NOW)
            if i < 19:
                self.assertEqual(state["pending_notifications"][0], alert)
        self.assertEqual([p["text"] for p in state["pending_notifications"]], [str(i) for i in range(20)])

    def test_storage_alert_retries_when_storage_recovers(self):
        self.setup_repo()
        self.h.registry["repos"][0]["enabled"] = False
        marker = self.h.cd_root / "receipts" / "state-save-alert.json"
        cd.atomic_write_json(marker, {"pending_text": "存檔失敗", "unconfirmed": True})
        _notification_tick(self.h.registry, "", "success")
        _notification_tick(self.h.registry, "", "success")
        self.assertEqual(self.inbox(), ["（上一則可能已送到）\n存檔失敗"])
        self.assertFalse(marker.exists())

    def test_failed_healthcheck_or_state_write_keeps_marker(self):
        self.setup_repo()
        live = self.h.runtime_root / "releases" / self.sha
        (live / "app").mkdir(parents=True)
        mode = live / "app" / "health_mode.txt"
        mode.write_text("fail")
        cd.atomic_symlink(live, self.h.runtime_root / "current")
        marker = cd.write_maintenance_marker(self.h.cd_root, "svc-main", self.sha, SAFE_NOW)
        result = _notification_tick(self.h.registry, "", "success")
        self.assertEqual(result["repos"][0]["status"], "STATE_MISMATCH")
        self.assertTrue(marker.is_file())
        mode.write_text("ok")
        write = cd.atomic_write_json

        def fail_reconcile(path, data, mode=0o600):
            if path == self.state and data["components"]["svc-main"].get("current_sha") == self.sha:
                raise OSError("disk full")
            write(path, data, mode=mode)

        with patch.object(cd, "atomic_write_json", fail_reconcile), redirect_stderr(io.StringIO()):
            result = _notification_tick(self.h.registry, "", "success")
        self.assertEqual(result["status"], "STATE_SAVE_FAILED")
        self.assertTrue(marker.is_file())
        self.kill_tick("after", "success")
        self.assertFalse(marker.exists())
        _notification_tick(self.h.registry, "", "success")
        self.assertEqual(sum("已補上記錄" in m for m in self.inbox()), 1)

    def test_reconcile_only_removes_matching_marker(self):
        for owner, version in (("svc-main", "same"), ("svc-main", "other"), ("other", "same")):
            with self.subTest(owner=owner, version=version):
                self.setup_repo()
                live = self.h.runtime_root / "releases" / self.sha
                live.mkdir(parents=True)
                cd.atomic_symlink(live, self.h.runtime_root / "current")
                marker = cd.write_maintenance_marker(self.h.cd_root, "svc-main", self.sha, SAFE_NOW)
                other = cd.write_maintenance_marker(self.h.cd_root, "other", self.sha, SAFE_NOW)
                doc = cd.load_json_object(marker)
                doc.update(component=owner, sha=self.sha if version == "same" else "b" * 40)
                cd.atomic_write_json(marker, doc)
                result = _notification_tick(self.h.registry, "", "success")
                self.assertEqual(result["repos"][0]["status"], "RECONCILED")
                self.assertTrue(other.exists())
                self.assertEqual(marker.exists(), owner != "svc-main" or version != "same")


class ApproveGateTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="cd-gate-")
        self.addCleanup(tmp.cleanup)
        self.h = CdHarness(Path(tmp.name), FakeApiState(), 1)
        self.registry = self.h.registry
        self.repo = self.registry["repos"][0]["repo"]
        self.mirror = self.h.cd_root / "mirrors" / "qw2811569__demo.git"
        self.state = self.h.cd_root / "state.json"
        self.base = self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        self.assertEqual(_notification_tick(self.registry, "", "success")["repos"][0]["status"], "DEPLOYED")

    def test_gate_approve_before_next_tick_deploys_without_manual_alert(self) -> None:
        sha = self.h.commit_and_push({"app/ver.txt": "2", "macmini/cd-puller/note.txt": "gated"})
        with patch.object(cd, "_enqueue_pending_notification", wraps=cd._enqueue_pending_notification) as notify:
            result = cd.approve_gate(self.registry, self.repo, sha, now_utc=SAFE_NOW + timedelta(minutes=1))
            self.assertEqual(result["approved_gate_sha"], sha)
            report = _notification_tick(self.registry, "", "success", SAFE_NOW + timedelta(minutes=2))
        self.assertEqual(report["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha)
        self.assertNotIn("MANUAL_GATE", [call.kwargs["kind"] for call in notify.call_args_list])

    def test_gate_cached_sha_needs_no_fetch_or_token(self) -> None:
        with patch.object(cd, "ensure_bare_mirror_and_fetch") as fetch, patch.object(cd, "read_github_token") as token:
            result = cd.approve_gate(self.registry, self.repo, self.base, now_utc=SAFE_NOW)
        self.assertEqual(result["approved_gate_sha"], self.base)
        fetch.assert_not_called()
        token.assert_not_called()

    def test_gate_fetch_failure_keeps_state_and_credentials_private(self) -> None:
        before = self.state.read_bytes()
        token = "synthetic-gate-token"
        encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        failure = cd.CdError("GIT_FETCH_FAILED", f"fetch failed {token} {encoded}")
        with patch.object(cd, "read_github_token", return_value=token), patch.object(
            cd, "ensure_bare_mirror_and_fetch", side_effect=failure
        ) as fetch, patch.object(cd, "dispatch_telegram") as send, self.assertRaises(cd.CdError) as ctx:
            cd.approve_gate(self.registry, self.repo, "a" * 40, now_utc=SAFE_NOW)
        fetch.assert_called_once_with(self.mirror, str(self.h.remote), "main", "a" * 40, token=token)
        self.assertEqual(ctx.exception.code, "GIT_FETCH_FAILED")
        self.assertNotIn(token, str(ctx.exception))
        self.assertNotIn(encoded, str(ctx.exception))
        self.assertEqual(self.state.read_bytes(), before)
        send.assert_not_called()

    def test_gate_missing_branch_fetches_then_rejects_other_branch_sha(self) -> None:
        # The mirror has main's tip, but the newly registered branch is still at its parent.
        subprocess.run(["git", "-C", str(self.h.work), "push", "origin", "HEAD:refs/heads/feed"],
                       check=True, capture_output=True)
        sha = self.h.commit_and_push({"app/ver.txt": "main only"})
        cd.ensure_bare_mirror_and_fetch(self.mirror, str(self.h.remote), "main", sha)
        self.registry["repos"][0]["release_branch"] = "feed"
        before = self.state.read_bytes()
        with patch.object(cd, "ensure_bare_mirror_and_fetch", wraps=cd.ensure_bare_mirror_and_fetch) as fetch:
            with self.assertRaises(cd.CdError) as ctx:
                cd.approve_gate(self.registry, self.repo, sha, now_utc=SAFE_NOW)
        fetch.assert_called_once()
        self.assertEqual(ctx.exception.code, "GATE_SHA_NOT_ON_BRANCH")
        self.assertEqual(self.state.read_bytes(), before)

    def test_gate_lock_busy_does_not_fetch(self) -> None:
        lock = cd.GlobalCdLock(self.h.cd_root / "cd.lock")
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        with patch.object(cd, "ensure_bare_mirror_and_fetch") as fetch, self.assertRaises(cd.CdError) as ctx:
            cd.approve_gate(self.registry, self.repo, "a" * 40, now_utc=SAFE_NOW)
        self.assertEqual(ctx.exception.code, "LOCK_BUSY")
        fetch.assert_not_called()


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

        # Same ETag -> 304 Not Modified still waits without failing (next poll after 5m throttle)
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r2["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.github_304s, 1)

        # CI fails -> CI_FAILED, NOT added to blocked_shas, notifies once across multiple red ticks
        self.h.set_ci(sha1, "completed", "failure", etag='"etag-2"')
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r3["repos"][0]["status"], "CI_FAILED")
        st_after_fail = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn(sha1, st_after_fail["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("主線檢查沒過，這版沒裝", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])

        r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(r4["repos"][0]["status"], "CI_FAILED")
        r5 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r5["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(len(self.api.telegram_calls), 1)

        # Same SHA re-run turns green -> deploys normally
        self.h.set_ci(sha1, "completed", "success", etag='"etag-3"')
        r6 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.assertEqual(r6["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

    def test_blackout_windows_and_budget_boundary(self) -> None:
        bw_contract = self.h.default_contract(
            blackout_windows=[
                {
                    "kind": "weekly",
                    "weekdays": ["mon", "tue", "wed", "thu", "fri"],
                    "start": "15:00",
                    "end": "23:00",
                    "reason": "weekday window",
                },
                {
                    "kind": "weekly",
                    "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                    "start": "00:00",
                    "end": "00:15",
                    "reason": "midnight window",
                },
                {
                    "kind": "hourly",
                    "start_minute": 2,
                    "end_minute": 8,
                    "reason": "hourly 02-08",
                },
                {
                    "kind": "hourly",
                    "start_minute": 32,
                    "end_minute": 38,
                    "reason": "hourly 32-38",
                },
                {
                    "kind": "weekly",
                    "weekdays": ["wed", "fri"],
                    "start": "13:00",
                    "end": "22:00",
                    "reason": "wed/fri window",
                },
            ]
        )
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=bw_contract,
        )
        # 1) Weekday 15:30 Taipei (Mon 2026-12-07 07:30 UTC) -> inside contract weekday 15:00-23:00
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

        # 4) Wed 13:30 Taipei (Wed 2026-12-09 05:30 UTC) -> contract wed/fri window
        wed_1330 = datetime(2026, 12, 9, 5, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=wed_1330)["repos"][0]["status"], "WAIT_WINDOW")

        # 5) Budget boundary: Sat 09:00:30 Taipei (90s before :02-:08 hourly window) with budget=120 -> WAIT_WINDOW
        sat_0900_30 = datetime(2026, 12, 12, 1, 0, 30, tzinfo=timezone.utc)
        r_boundary = cd.run_once(self.h.registry, now_utc=sat_0900_30, budget_sec=120)
        self.assertEqual(r_boundary["repos"][0]["status"], "WAIT_WINDOW")
        self.assertIn("即將進入禁止窗", r_boundary["repos"][0]["detail"])

        # 6) Window passes -> next tick deploys automatically with no human intervention
        r_after = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r_after["repos"][0]["status"], "DEPLOYED")

        # 7) External lock file busy -> WAIT_BUSY
        lock_file = self.root / "runtime" / "global.lock"
        lock_file.write_text("", encoding="utf-8")
        c_with_lock = self.h.default_contract()
        c_with_lock["components"][0]["lock_files"] = [str(lock_file)]
        self.h.commit_and_push({"app/ver.txt": "2"}, contract=c_with_lock)
        new_lock_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_lock_hash, now_utc=SAFE_NOW)
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r_lock = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
            self.assertEqual(r_lock["repos"][0]["status"], "WAIT_BUSY")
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
            r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]
            r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]
            r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]
            r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]
        for rr in (r1, r2, r3, r4):
            self.assertEqual(rr["status"], "WAIT_BUSY")
            self.assertIn("timed out", rr["detail"])
        st_mid = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_mid["components"]["svc-main"]["consecutive_failures"], 0)
        self.assertNotIn(sha, st_mid["repos"]["qw2811569/demo"].get("blocked_shas", {}))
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
        # 5th round recovers and deploys cleanly
        r5 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))["repos"][0]
        self.assertEqual(r5["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha)

    def test_post_export_blackout_waits_without_failure(self) -> None:
        bw_contract = self.h.default_contract(
            blackout_windows=[{"kind": "hourly", "start_minute": 32, "end_minute": 38, "reason": "hourly 32-38"}]
        )
        sha = self.h.commit_and_push({"app/ver.txt": "1"}, contract=bw_contract)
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
        b1 = self._run_over_budget(SAFE_NOW + timedelta(hours=1))
        b2 = self._run_over_budget(SAFE_NOW + timedelta(hours=1, minutes=5))
        self.assertEqual(b1["status"], "WAIT_BUSY")
        self.assertEqual(b2["status"], "WAIT_BUSY")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, prev)
        state = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(state["components"]["svc-main"]["consecutive_failures"], 0)
        self.assertNotIn(sha, state["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertNotIn(sha, state["components"]["svc-main"].get("blocked_shas", {}))
        retry = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=2))["repos"][0]
        self.assertEqual(retry["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha)

    def test_pre_activation_budget_exhaustion_pauses_until_unpause(self) -> None:
        sha1 = self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        self.assertEqual(self._run_over_budget(SAFE_NOW)["status"], "WAIT_BUSY")
        self.assertEqual(self._run_over_budget(SAFE_NOW + timedelta(minutes=5))["status"], "WAIT_BUSY")
        fail1 = self._run_over_budget(SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(fail1["status"], "BUDGET_EXCEEDED")
        self.assertEqual(fail1["consecutive_failures"], 1)
        state1 = cd.load_state(self.h.cd_root / "state.json")
        self.assertIn(sha1, state1["components"]["svc-main"]["blocked_shas"])
        self.assertNotIn(sha1, state1["repos"]["qw2811569/demo"]["blocked_shas"])

        sha2 = self.h.commit_and_push({"app/ver.txt": "2"})
        self.assertEqual(self._run_over_budget(SAFE_NOW + timedelta(hours=1))["status"], "WAIT_BUSY")
        self.assertEqual(self._run_over_budget(SAFE_NOW + timedelta(hours=1, minutes=5))["status"], "WAIT_BUSY")
        paused = self._run_over_budget(SAFE_NOW + timedelta(hours=1, minutes=10))
        self.assertEqual(paused["status"], "PAUSED")
        self.assertEqual(paused["consecutive_failures"], 2)
        state2 = cd.load_state(self.h.cd_root / "state.json")
        self.assertIn(sha2, state2["components"]["svc-main"]["blocked_shas"])
        self.assertNotIn(sha2, state2["repos"]["qw2811569/demo"]["blocked_shas"])

        sha3 = self.h.commit_and_push({"app/ver.txt": "3"})
        skipped = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=2))
        self.assertEqual(skipped["repos"][0]["status"], "PAUSED_CIRCUIT_OPEN")
        cd.unpause_component(self.h.registry, "svc-main", now_utc=SAFE_NOW + timedelta(hours=2, minutes=1))
        retry = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=3))
        self.assertEqual(retry["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha3)

    def test_pre_activation_budget_receipt_times_export_and_verification(self) -> None:
        self.h.commit_and_push({"app/ver.txt": "1"}, contract=self.h.default_contract())
        self.assertEqual(self._run_over_budget(SAFE_NOW)["status"], "WAIT_BUSY")
        self.assertEqual(self._run_over_budget(SAFE_NOW + timedelta(minutes=5))["status"], "WAIT_BUSY")
        failed = self._run_over_budget(SAFE_NOW + timedelta(minutes=10))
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
        self.assertIn(sha, state["components"]["svc-main"]["blocked_shas"])
        self.assertNotIn(sha, state["repos"]["qw2811569/demo"]["blocked_shas"])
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
        self.assertIn("連兩次沒裝成，已自動退回前一版並先停，等人看", self.api.telegram_calls[-1]["payload"]["text"])
        self.assertIn("cd_puller.py unpause --component svc-main", self.api.telegram_calls[-1]["payload"]["text"])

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
        self.assertIn("沒裝成，也沒退回前一版，已先停，請立刻看", self.api.telegram_calls[-1]["payload"]["text"])
        self.assertIn("cd_puller.py unpause --component svc-main", self.api.telegram_calls[-1]["payload"]["text"])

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
        self.assertIn("這版需要人看，先沒裝", self.api.telegram_calls[-1]["payload"]["text"])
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
        self.assertIn("這版需要人看，先沒裝", self.api.telegram_calls[-1]["payload"]["text"])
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

        # Tick 2 re-validates check-runs via ETag/304 (does NOT skip uncompleted SHA) and deploys svc-second
        prev_304s = self.api.github_304s
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r2["repos"][0]["component"], "svc-second")
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(self.api.github_304s, prev_304s + 1)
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
        by_key = {vc.registry_entry_key(item): item for item in reg_doc["repos"]}
        self.assertEqual(by_key["qw2811569/jcv-ops"]["display_name"], "維運")
        self.assertEqual(by_key["qw2811569/portfolio-dashboard"]["display_name"], "看板")
        self.assertEqual(by_key["qw2811569/jcv-podcast"]["display_name"], "Podcast")
        self.assertEqual(by_key["qw2811569/jcv-podcast"]["release_branch"], "release/p3-drive-flow-v3")
        self.assertEqual(by_key["podcast-drive-feed"]["repo"], "qw2811569/jcv-podcast")
        self.assertEqual(by_key["podcast-drive-feed"]["display_name"], "Podcast 放料")
        self.assertEqual(by_key["podcast-drive-feed"]["release_branch"], "base/jp73-drive-feed")
        self.assertEqual(by_key["podcast-drive-feed"]["git_url"], "https://github.com/qw2811569/jcv-podcast.git")
        self.assertEqual(
            by_key["podcast-drive-feed"]["allowed_runtime_roots"],
            ["/Volumes/JCV-Projects/runtime/jcv-podcast/.host-runtime/share/jcv-podcast/drive-feed"],
        )
        self.assertEqual(by_key["podcast-drive-feed"]["allowed_lock_roots"], ["/Volumes/JCV-Projects/runtime"])
        self.assertIs(by_key["podcast-drive-feed"]["enabled"], False)
        self.assertEqual(by_key["qw2811569/jcv-self-media"]["display_name"], "自媒體")
        self.assertEqual(by_key["qw2811569/jcv-courses-v2"]["display_name"], "課程")
        for item in reg_doc["repos"]:
            self.assertIs(item["enabled"], False)

        # Approved Plan B plist is valid XML plist with expected schedule and env
        plist_bytes = (HERE / "local.jcv.cd-puller.plist").read_bytes()
        plist_obj = plistlib.loads(plist_bytes)
        self.assertEqual(plist_obj["Label"], "local.jcv.cd-puller")
        self.assertEqual(plist_obj["StartInterval"], 120)
        self.assertIs(plist_obj["RunAtLoad"], False)
        self.assertEqual(plist_obj["Nice"], 5)
        self.assertIs(plist_obj["LowPriorityIO"], True)
        self.assertNotIn("KeepAlive", plist_obj)
        prog_args = plist_obj["ProgramArguments"]
        self.assertEqual(prog_args[0], "/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14")
        self.assertEqual(prog_args[-2:], ["--budget-sec", "1200"])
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
        self.assertEqual(statuses[6], "WAIT_BUSY")
        self.assertEqual(statuses[7], "WAIT_BUSY")
        self.assertEqual(statuses[8], "DEPLOYED")
        self.assertEqual(statuses[9], "CI_FAILED")
        self.assertEqual(statuses[10], "CI_FAILED")
        self.assertEqual(statuses[11], "DEPLOYED")
        ci_fail_titles = [t for t in out["telegram_titles"] if "主線檢查沒過，這版沒裝" in t]
        self.assertEqual(len(ci_fail_titles), 1)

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
        c_fast = self.h.default_contract(
            blackout_windows=[{"kind": "hourly", "start_minute": 2, "end_minute": 8, "reason": "hourly 02-08"}]
        )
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
        gate_alerts_after_r1 = sum(1 for c_call in self.api.telegram_calls if "這版需要人看，先沒裝" in c_call["payload"]["text"])
        self.assertEqual(gate_alerts_after_r1, 1)

        # Unrelated commit touching only other/** must NOT re-alert svc-main's MANUAL_GATE
        self.h.commit_and_push({"other/x.txt": "2"})
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(hours=1))
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        self.assertNotIn("skipped_components", r2["repos"][0])
        gate_alerts_after_r2 = sum(1 for c_call in self.api.telegram_calls if "這版需要人看，先沒裝" in c_call["payload"]["text"])
        self.assertEqual(gate_alerts_after_r2, 1)

    def test_pre_activate_blackout_margin_uses_min_phase_timeout_floor(self) -> None:
        c = self.h.default_contract(
            blackout_windows=[{"kind": "hourly", "start_minute": 2, "end_minute": 8, "reason": "hourly 02-08"}]
        )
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
        bw_contract = self.h.default_contract(
            blackout_windows=[
                {
                    "kind": "weekly",
                    "weekdays": ["mon", "tue", "wed", "thu", "fri"],
                    "start": "15:00",
                    "end": "23:00",
                    "reason": "weekday window",
                }
            ]
        )
        self.h.commit_and_push(
            {"app/ver.txt": "0", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=bw_contract,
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

    def test_no_blackout_windows_allows_weekday_wed_and_hourly_05(self) -> None:
        self.assertIsInstance(cd.DEFAULT_GLOBAL_BLACKOUT_WINDOWS, tuple)
        self.assertGreater(len(cd.DEFAULT_GLOBAL_BLACKOUT_WINDOWS), 0)
        for item in cd.DEFAULT_GLOBAL_BLACKOUT_WINDOWS:
            self.assertIsInstance(item, dict)
            self.assertEqual(vc.validate_blackout_window(item, label="default_global"), [])

        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        # Weekday 15:30 Taipei (Mon 2026-12-07 07:30 UTC) -> allowed
        mon_1530 = datetime(2026, 12, 7, 7, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=mon_1530)["repos"][0]["status"], "DEPLOYED")

        # Wed 14:00 Taipei (Wed 2026-12-09 06:00 UTC) -> allowed
        self.h.commit_and_push({"app/ver.txt": "2"})
        wed_1400 = datetime(2026, 12, 9, 6, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=wed_1400)["repos"][0]["status"], "DEPLOYED")

        # Hourly :05 Taipei (Sat 2026-12-12 09:05 TPE = 01:05 UTC) -> allowed
        self.h.commit_and_push({"app/ver.txt": "3"})
        sat_0905 = datetime(2026, 12, 12, 1, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=sat_0905)["repos"][0]["status"], "DEPLOYED")

        # Daily 22:20, 23:59, 00:19 Taipei -> WAIT_WINDOW; 00:20 Taipei -> DEPLOYED
        sha_night = self.h.commit_and_push({"app/ver.txt": "night"})
        t_2220 = datetime(2026, 12, 12, 14, 20, 0, tzinfo=timezone.utc)  # 22:20 TPE
        t_2359 = datetime(2026, 12, 12, 15, 59, 0, tzinfo=timezone.utc)  # 23:59 TPE
        t_0019 = datetime(2026, 12, 12, 16, 19, 0, tzinfo=timezone.utc)  # 00:19 TPE next day
        t_0020 = datetime(2026, 12, 12, 16, 20, 0, tzinfo=timezone.utc)  # 00:20 TPE next day
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t_2220)["repos"][0]["status"], "WAIT_WINDOW")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t_2359)["repos"][0]["status"], "WAIT_WINDOW")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t_0019)["repos"][0]["status"], "WAIT_WINDOW")
        r_0020 = cd.run_once(self.h.registry, now_utc=t_0020)
        self.assertEqual(r_0020["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha_night)

        # Contract WITH blackout window blocks, then auto-deploys once window passes
        c_bw = self.h.default_contract(
            blackout_windows=[
                {"kind": "weekly", "weekdays": ["wed"], "start": "13:00", "end": "15:00", "reason": "wed blackout"}
            ]
        )
        sha4 = self.h.commit_and_push({"app/ver.txt": "4"}, contract=c_bw)
        new_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_hash, now_utc=wed_1400)
        r_blocked = cd.run_once(self.h.registry, now_utc=datetime(2026, 12, 16, 6, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(r_blocked["repos"][0]["status"], "WAIT_WINDOW")
        r_ok = cd.run_once(self.h.registry, now_utc=datetime(2026, 12, 16, 7, 1, 0, tzinfo=timezone.utc))
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha4)

    def test_exit_76_wait_human_notifies_once_then_deploys_and_activate_76_fails(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        pre_counter = self.root / "human_pre_count.txt"
        prep_counter = self.root / "human_prep_count.txt"
        act_mode = self.root / "human_act_mode.txt"
        act_mode.write_text("ok", encoding="utf-8")
        helper = self.root / "human_helper.py"
        fake_gh = "ghp_FakeHumanSecretToken88888888888888"
        helper.write_text(
            "import os, shutil, sys\n"
            "from pathlib import Path\n"
            "action = sys.argv[1]\n"
            "if action == 'preflight':\n"
            "    counter = Path(sys.argv[2])\n"
            "    n = int(counter.read_text()) if counter.exists() else 0\n"
            "    counter.write_text(str(n + 1))\n"
            "    if n < 2:\n"
            f"        print('前置需要人工確認 token={fake_gh}', file=sys.stderr)\n"
            "        sys.exit(76)\n"
            "    sys.exit(0)\n"
            "elif action == 'prepare':\n"
            "    counter, src, rel = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])\n"
            "    shutil.copytree(src / 'app', rel / 'app', dirs_exist_ok=True)\n"
            "    n = int(counter.read_text()) if counter.exists() else 0\n"
            "    counter.write_text(str(n + 1))\n"
            "    if n < 3:\n"
            "        (rel / 'half.txt').write_text('partial')\n"
            f"        print('建置需要人看 token={SECRET_TOKEN}', file=sys.stderr)\n"
            "        sys.exit(76)\n"
            "    sys.exit(0)\n"
            "elif action == 'activate':\n"
            "    mode = Path(sys.argv[2]).read_text().strip()\n"
            "    target, link = Path(sys.argv[3]), Path(sys.argv[4])\n"
            "    if mode == 'exit_76':\n"
            "        print('activate returned 76', file=sys.stderr)\n"
            "        sys.exit(76)\n"
            "    tmp = link.with_name('.tmp_link')\n"
            "    if tmp.is_symlink() or tmp.exists(): tmp.unlink()\n"
            "    os.symlink(str(target), str(tmp))\n"
            "    os.replace(str(tmp), str(link))\n",
            encoding="utf-8",
        )
        c = self.h.default_contract()
        c["components"][0]["preflight"] = [[sys.executable, str(helper), "preflight", str(pre_counter)]]
        c["components"][0]["prepare_release"] = [
            [sys.executable, str(helper), "prepare", str(prep_counter), "{source_dir}", "{release_dir}"]
        ]
        c["components"][0]["activate"] = [
            [sys.executable, str(helper), "activate", str(act_mode), "{release_dir}", "{current_link}"]
        ]

        # 1) preflight returns 76 twice -> WAIT_HUMAN, notifies ONCE, then prepare_release returns 76 three times -> same SHA still only notified ONCE
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/rollback_mode.txt": "ok"},
            contract=c,
            message="feat: wait human",
        )
        for idx in range(2):
            r = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=idx * 5))
            self.assertEqual(r["repos"][0]["status"], "WAIT_HUMAN")
            self.assertIn("前置需要人工確認", r["repos"][0]["detail"])
            self.assertNotIn(fake_gh, r["repos"][0]["detail"])
            self.assertIn("[REDACTED]", r["repos"][0]["detail"])
            st = cd.load_state(self.h.cd_root / "state.json")
            self.assertEqual(st["components"]["svc-main"]["consecutive_failures"], 0)
            self.assertNotIn(sha1, st["repos"]["qw2811569/demo"].get("blocked_shas", {}))
            self.assertEqual(len(self.api.telegram_calls), 1)
        msg_h = self.api.telegram_calls[0]["payload"]["text"]
        self.assertEqual(msg_h.splitlines()[0], "看板 這版要人看過才裝")
        self.assertNotIn(fake_gh, msg_h)
        self.assertIn("[REDACTED]", msg_h)
        self.assertIn("前置需要人工確認", msg_h)
        self.assertIn(sha1[:12], msg_h.splitlines()[-1])

        # prepare_release returns 76 three times -> cleans release_dir, no duplicate notification, 0 failures
        for idx in range(2, 5):
            r = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=idx * 5))
            self.assertEqual(r["repos"][0]["status"], "WAIT_HUMAN")
            self.assertIn("建置需要人看", r["repos"][0]["detail"])
            self.assertNotIn(SECRET_TOKEN, r["repos"][0]["detail"])
            self.assertFalse((self.h.runtime_root / "releases" / sha1).exists())
            st = cd.load_state(self.h.cd_root / "state.json")
            self.assertEqual(st["components"]["svc-main"]["consecutive_failures"], 0)
            self.assertEqual(len(self.api.telegram_calls), 1)

        # Next round returns 0 -> deploys automatically with no manual unpause
        r_ok = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

        # 2) Separate test for prepare_release 76 fresh SHA notifies once immediately
        self.api.telegram_calls.clear()
        prep_counter.write_text("0", encoding="utf-8")
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: prep human")
        for idx in range(3):
            r = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30 + idx * 5))
            self.assertEqual(r["repos"][0]["status"], "WAIT_HUMAN")
            self.assertFalse((self.h.runtime_root / "releases" / sha2).exists())
            self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertEqual(self.api.telegram_calls[0]["payload"]["text"].splitlines()[0], "看板 這版要人看過才裝")
        self.assertIn("建置需要人看", self.api.telegram_calls[0]["payload"]["text"])
        r_ok2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=45))
        self.assertEqual(r_ok2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha2)

        # 3) activate returning 76 is STILL treated as failure (rollback path)
        act_mode.write_text("exit_76", encoding="utf-8")
        self.h.commit_and_push({"app/ver.txt": "3"}, message="feat: act 76")
        r_act76 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=50))
        self.assertEqual(r_act76["repos"][0]["status"], "ROLLED_BACK")
        self.assertEqual(r_act76["repos"][0]["consecutive_failures"], 1)
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha2)

    def test_receipt_releases_before_prune_and_dry_run_would_prune(self) -> None:
        c = self.h.default_contract()
        c["components"][0]["keep_releases"] = 3
        shas = []
        for idx in range(1, 5):
            sha = self.h.commit_and_push(
                {"app/ver.txt": str(idx), "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
                contract=c if idx == 1 else None,
            )
            shas.append(sha)
            res = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=idx * 5))
            self.assertEqual(res["repos"][0]["status"], "DEPLOYED")
            rel_dir = self.h.runtime_root / "releases" / sha
            ts = 1700000000 + idx * 10
            os.utime(str(rel_dir), (ts, ts))
            rec = json.loads(Path(res["repos"][0]["receipt_path"]).read_text(encoding="utf-8"))
            self.assertIn("releases_before_prune", rec)
            if idx == 4:
                self.assertEqual(set(rec["releases_before_prune"]), set(shas))
                self.assertEqual(rec["pruned_releases"], [shas[0]])

        # Normal order (shas[1] oldest): would_prune == [shas[1]] and real matches dry-run
        sha5 = self.h.commit_and_push({"app/ver.txt": "5"})
        dry = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30), dry_run=True)
        dry_repo = dry["repos"][0]
        self.assertEqual(dry_repo["status"], "WOULD_DEPLOY")
        self.assertIn("would_prune", dry_repo)
        self.assertEqual(dry_repo["would_prune"], [shas[1]])
        self.assertNotIn(shas[3], dry_repo["would_prune"])
        self.assertNotIn(sha5, dry_repo["would_prune"])

        # Even if prev_sha (shas[3]) is artificially oldest, neither prev_sha nor incoming sha appears in would_prune
        os.utime(str(self.h.runtime_root / "releases" / shas[3]), (1600000000, 1600000000))
        dry_old_prev = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=32), dry_run=True)["repos"][0]
        self.assertNotIn(shas[3], dry_old_prev["would_prune"])
        self.assertNotIn(sha5, dry_old_prev["would_prune"])

        # Actual deploy matches dry-run would_prune exactly
        real = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=35))
        self.assertEqual(real["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(real["repos"][0]["pruned_releases"], dry_old_prev["would_prune"])
        rec5 = json.loads(Path(real["repos"][0]["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(set(rec5["releases_before_prune"]), {shas[1], shas[2], shas[3], sha5})

    def test_exit_75_preflight_and_prepare_release_wait_busy_then_deploy(self) -> None:
        counter_pre = self.root / "busy_pre_count.txt"
        counter_prep = self.root / "busy_prep_count.txt"
        busy_helper = self.root / "busy_helper.py"
        fake_gh = "ghp_FakeBusyTestSecretToken999999999999"
        busy_helper.write_text(
            "import shutil, sys\n"
            "from pathlib import Path\n"
            "action, counter_path = sys.argv[1], Path(sys.argv[2])\n"
            "n = int(counter_path.read_text()) if counter_path.exists() else 0\n"
            "counter_path.write_text(str(n + 1))\n"
            "if action == 'preflight':\n"
            "    if n < 2:\n"
            "        print('first line')\n"
            f"        print('排程忙碌中 token={fake_gh}', file=sys.stderr)\n"
            "        sys.exit(75)\n"
            "    sys.exit(0)\n"
            "elif action == 'prepare':\n"
            "    src, rel = Path(sys.argv[3]), Path(sys.argv[4])\n"
            "    shutil.copytree(src / 'app', rel / 'app', dirs_exist_ok=True)\n"
            "    if n < 2:\n"
            "        (rel / 'partial.txt').write_text('half-built')\n"
            f"        print('寫檔忙碌中 token={SECRET_TOKEN}')\n"
            "        sys.exit(75)\n"
            "    sys.exit(0)\n",
            encoding="utf-8",
        )
        c = self.h.default_contract()
        c["components"][0]["preflight"] = [[sys.executable, str(busy_helper), "preflight", str(counter_pre)]]
        c["components"][0]["prepare_release"] = [
            [sys.executable, str(busy_helper), "prepare", str(counter_prep), "{source_dir}", "{release_dir}"]
        ]
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
        )

        # Preflight returns 75 twice
        for idx in range(2):
            r = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=idx * 5))
            self.assertEqual(r["repos"][0]["status"], "WAIT_BUSY")
            self.assertIn("排程忙碌中", r["repos"][0]["detail"])
            self.assertNotIn(fake_gh, r["repos"][0]["detail"])
            self.assertIn("[REDACTED]", r["repos"][0]["detail"])
            st = cd.load_state(self.h.cd_root / "state.json")
            self.assertEqual(st["components"]["svc-main"]["consecutive_failures"], 0)
            self.assertNotIn(sha1, st["repos"]["qw2811569/demo"].get("blocked_shas", {}))
            self.assertEqual(self.api.telegram_calls, [])

        # Next two rounds pass preflight, prepare_release creates release_dir then returns 75 -> cleaned up!
        for idx in range(2, 4):
            r = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=idx * 5))
            self.assertEqual(r["repos"][0]["status"], "WAIT_BUSY")
            self.assertIn("寫檔忙碌中", r["repos"][0]["detail"])
            self.assertNotIn(SECRET_TOKEN, r["repos"][0]["detail"])
            self.assertIn("[REDACTED]", r["repos"][0]["detail"])
            self.assertFalse((self.h.runtime_root / "releases" / sha1).exists())
            st = cd.load_state(self.h.cd_root / "state.json")
            self.assertEqual(st["components"]["svc-main"]["consecutive_failures"], 0)
            self.assertEqual(self.api.telegram_calls, [])

        # Fifth round succeeds with NO RELEASE_EXISTS_REFUSED
        r_ok = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("裝好了", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])

    def test_exit_75_activate_healthy_prev_vs_unhealthy_prev_vs_no_prev_and_half_switched(self) -> None:
        act_helper = self.root / "act_busy.py"
        act_helper.write_text(
            "import os, sys\n"
            "from pathlib import Path\n"
            "mode = Path(sys.argv[1]).read_text().strip()\n"
            "target, link = Path(sys.argv[2]), Path(sys.argv[3])\n"
            "if mode == 'busy':\n"
            "    print('切換前排程正在跑', file=sys.stderr)\n"
            "    sys.exit(75)\n"
            "elif mode == 'half_switch_busy':\n"
            "    tmp = link.with_name('.tmp_link')\n"
            "    if tmp.is_symlink() or tmp.exists(): tmp.unlink()\n"
            "    os.symlink(str(target), str(tmp))\n"
            "    os.replace(str(tmp), str(link))\n"
            "    print('已切換後才回 75', file=sys.stderr)\n"
            "    sys.exit(75)\n"
            "elif mode == 'exit_74':\n"
            "    print('一般錯誤', file=sys.stderr)\n"
            "    sys.exit(74)\n"
            "tmp = link.with_name('.tmp_link')\n"
            "if tmp.is_symlink() or tmp.exists(): tmp.unlink()\n"
            "os.symlink(str(target), str(tmp))\n"
            "os.replace(str(tmp), str(link))\n",
            encoding="utf-8",
        )
        mode_file = self.root / "act_mode.txt"
        mode_file.write_text("ok", encoding="utf-8")

        c = self.h.default_contract()
        c["components"][0]["activate"] = [
            [sys.executable, str(act_helper), str(mode_file), "{release_dir}", "{current_link}"]
        ]

        # 1) No previous release + activate returns 75 -> normal failure (ROLLBACK_FAILED + paused)
        mode_file.write_text("busy", encoding="utf-8")
        sha_no_prev = self.h.commit_and_push({"app/ver.txt": "0"}, contract=c)
        r_no_prev = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r_no_prev["repos"][0]["status"], "ROLLBACK_FAILED")
        self.assertTrue(r_no_prev["repos"][0]["paused"])

        # Reset state for clean baseline v1
        shutil.rmtree(str(self.h.cd_root), ignore_errors=True)
        shutil.rmtree(str(self.h.runtime_root), ignore_errors=True)
        self.api.telegram_calls.clear()

        mode_file.write_text("ok", encoding="utf-8")
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/rollback_mode.txt": "ok"},
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

        # 2) Has healthy prev + activate returns 75 before switching -> WAIT_BUSY, release cleaned, next round deploys
        mode_file.write_text("busy", encoding="utf-8")
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"})
        r_busy = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r_busy["repos"][0]["status"], "WAIT_BUSY")
        self.assertIn("切換前排程正在跑", r_busy["repos"][0]["detail"])
        self.assertFalse((self.h.runtime_root / "releases" / sha2).exists())
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)
        st = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st["components"]["svc-main"]["consecutive_failures"], 0)
        mode_file.write_text("ok", encoding="utf-8")
        r_dep2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.assertEqual(r_dep2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha2)

        # 3) Has UNHEALTHY prev + activate returns 75 -> rollback path runs; if rollback heals prev -> ROLLED_BACK
        rb_heal = self.root / "rb_heal.py"
        rb_heal.write_text(
            "import os, sys\n"
            "from pathlib import Path\n"
            "prev_dir, link = Path(sys.argv[1]), Path(sys.argv[2])\n"
            "(prev_dir / 'app' / 'health_mode.txt').write_text('ok', encoding='utf-8')\n"
            "tmp = link.with_name('.tmp_link')\n"
            "if tmp.is_symlink() or tmp.exists(): tmp.unlink()\n"
            "os.symlink(str(prev_dir), str(tmp))\n"
            "os.replace(str(tmp), str(link))\n",
            encoding="utf-8",
        )
        c_heal = self.h.default_contract()
        c_heal["components"][0]["activate"] = [
            [sys.executable, str(act_helper), str(mode_file), "{release_dir}", "{current_link}"]
        ]
        c_heal["components"][0]["rollback"] = [
            [sys.executable, str(rb_heal), "{prev_release_dir}", "{current_link}"]
        ]
        (self.h.runtime_root / "releases" / sha2 / "app" / "health_mode.txt").write_text("fail", encoding="utf-8")
        mode_file.write_text("busy", encoding="utf-8")
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, contract=c_heal)
        new_heal_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_heal_hash, now_utc=SAFE_NOW + timedelta(minutes=29))
        r_unhealthy = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))
        self.assertEqual(r_unhealthy["repos"][0]["status"], "ROLLED_BACK")
        self.assertEqual(r_unhealthy["repos"][0]["consecutive_failures"], 1)
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha2)

        # Reset failure count & prev health for next case
        (self.h.runtime_root / "releases" / sha2 / "app" / "health_mode.txt").write_text("ok", encoding="utf-8")
        st = cd.load_state(self.h.cd_root / "state.json")
        st["components"]["svc-main"]["consecutive_failures"] = 0
        cd.atomic_write_json(self.h.cd_root / "state.json", st)

        # 3b) Has UNHEALTHY prev that stays unhealthy after rollback -> ROLLBACK_FAILED + paused
        c_unhealed = self.h.default_contract()
        c_unhealed["components"][0]["activate"] = [
            [sys.executable, str(act_helper), str(mode_file), "{release_dir}", "{current_link}"]
        ]
        (self.h.runtime_root / "releases" / sha2 / "app" / "health_mode.txt").write_text("fail", encoding="utf-8")
        mode_file.write_text("busy", encoding="utf-8")
        self.h.commit_and_push({"app/ver.txt": "3b"}, contract=c_unhealed)
        new_unhealed_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_unhealed_hash, now_utc=SAFE_NOW + timedelta(minutes=32))
        r_unhealed = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=33))
        self.assertEqual(r_unhealed["repos"][0]["status"], "ROLLBACK_FAILED")
        self.assertTrue(r_unhealed["repos"][0]["paused"])
        (self.h.runtime_root / "releases" / sha2 / "app" / "health_mode.txt").write_text("ok", encoding="utf-8")
        cd.unpause_component(self.h.registry, "svc-main", now_utc=SAFE_NOW + timedelta(minutes=34))

        # 4) activate switched current to new release THEN returned 75 -> MUST rollback, NOT treat as busy
        mode_file.write_text("half_switch_busy", encoding="utf-8")
        sha4 = self.h.commit_and_push({"app/ver.txt": "4", "app/health_mode.txt": "ok"})
        r_half = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=35))
        self.assertEqual(r_half["repos"][0]["status"], "ROLLED_BACK")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha2)

        # 5) Other non-zero exit code (74) still counts as failure
        mode_file.write_text("exit_74", encoding="utf-8")
        self.h.commit_and_push({"app/ver.txt": "5"})
        r_74 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=40))
        self.assertEqual(r_74["repos"][0]["status"], "ROLLED_BACK_AND_PAUSED")
        self.assertTrue(r_74["repos"][0]["paused"])
        self.assertNotEqual(sha_no_prev, sha4)
        self.assertNotEqual(sha3, sha4)

    def test_long_wait_60m_notifies_once_excluding_blackout_and_resets_on_new_sha(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract(
            blackout_windows=[
                {
                    "kind": "weekly",
                    "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                    "start": "15:00",
                    "end": "17:00",
                    "reason": "afternoon blackout",
                }
            ]
        )
        # WAIT_CI: start 14:30 TPE (06:30 UTC), blackout 15:00-17:00 TPE
        sha1 = self.h.commit_and_push({"app/ver.txt": "1"}, contract=c, mark_green=False, message="feat: wait ci")
        self.h.set_ci(sha1, "in_progress", None)
        t0 = datetime(2026, 12, 12, 6, 30, 0, tzinfo=timezone.utc)  # 14:30 TPE
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0)["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.telegram_calls, [])

        # 15:30 TPE -> 30 non-blackout minutes
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=60))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.telegram_calls, [])

        # 16:30 TPE -> still 30 non-blackout minutes
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=120))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.telegram_calls, [])

        # 17:20 TPE -> 50 non-blackout minutes (still < 60)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=170))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.telegram_calls, [])

        # 17:30 TPE -> 60 non-blackout minutes -> notifies ONCE
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=180))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(len(self.api.telegram_calls), 1)
        msg = self.api.telegram_calls[0]["payload"]["text"]
        self.assertIn("看板 這版等超過 60 分鐘還沒裝", msg.splitlines()[0])
        self.assertIn("ci/test", msg)
        self.assertIn(sha1[:12], msg.splitlines()[-1])

        # 17:40 TPE -> no duplicate notification
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=190))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(len(self.api.telegram_calls), 1)

        # New SHA resets timer
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, mark_green=False, message="feat: new sha")
        self.h.set_ci(sha2, "in_progress", None)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=195))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=230))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=255))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(len(self.api.telegram_calls), 2)

        # WAIT_BUSY: 60 non-blackout minutes across blackout notifies once
        self.api.telegram_calls.clear()
        always_busy = self.root / "always_busy.py"
        always_busy.write_text("import sys; print('job running', file=sys.stderr); sys.exit(75)\n", encoding="utf-8")
        c_busy = self.h.default_contract(
            blackout_windows=[
                {
                    "kind": "weekly",
                    "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                    "start": "15:00",
                    "end": "17:00",
                    "reason": "afternoon blackout",
                }
            ]
        )
        c_busy["components"][0]["preflight"] = [[sys.executable, str(always_busy)]]
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, contract=c_busy, message="feat: busy wait")
        new_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_hash, now_utc=t0)
        t_busy = datetime(2026, 12, 13, 6, 30, 0, tzinfo=timezone.utc)  # next day 14:30 TPE
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t_busy)["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t_busy + timedelta(minutes=60))["repos"][0]["status"], "WAIT_WINDOW")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t_busy + timedelta(minutes=170))["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(self.api.telegram_calls, [])
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t_busy + timedelta(minutes=180))["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(len(self.api.telegram_calls), 1)
        busy_msg = self.api.telegram_calls[0]["payload"]["text"]
        self.assertIn("看板 這版等超過 60 分鐘還沒裝", busy_msg.splitlines()[0])
        self.assertIn("job running", busy_msg)
        self.assertIn(sha3[:12], busy_msg.splitlines()[-1])
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t_busy + timedelta(minutes=190))["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(len(self.api.telegram_calls), 1)

    def test_plain_language_notifications_commit_titles_redaction_and_fallback(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="initial deploy",
        )
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        msg1 = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertEqual(msg1.splitlines()[0], "看板 裝好了")
        self.assertIn("這次改了什麼：", msg1)
        self.assertIn("initial deploy", msg1)
        self.assertNotIn("確認兩輪自然排程正常", msg1)
        self.assertIn(sha1[:12], msg1.splitlines()[-1])
        rec1 = json.loads(Path(r1["repos"][0]["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(rec1["natural_acceptance"], ["確認兩輪自然排程正常"])

        # Push 7 commits between sha1 and sha2; newest 5 include fake secret, control char, and >80 char title
        long_title = "長標題" + ("甲" * 90)
        titles = [
            "commit-1 overflow",
            "commit-2 overflow",
            "commit-3 normal",
            "commit-4 normal",
            long_title,
            "commit-6\x07\x1b[31mctrl",
            f"commit-7 token={SECRET_TOKEN}",
        ]
        sha2 = sha1
        for idx, title in enumerate(titles, 1):
            sha2 = self.h.commit_and_push(
                {"app/ver.txt": f"2.{idx}", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
                message=title,
                mark_green=(idx == len(titles)),
            )
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        msg2 = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertEqual(msg2.splitlines()[0], "看板 裝好了")
        self.assertNotIn(SECRET_TOKEN, msg2)
        self.assertIn("[REDACTED]", msg2)
        self.assertNotIn("\x07", msg2)
        self.assertNotIn("\x1b", msg2)
        self.assertIn("還有 2 筆", msg2)
        self.assertIn(sha2[:12], msg2.splitlines()[-1])
        self.assertIn(sha1[:12], msg2.splitlines()[-1])
        bullet_lines = [ln for ln in msg2.splitlines() if ln.startswith("- ")]
        self.assertEqual(len(bullet_lines), 5)
        for bl in bullet_lines:
            self.assertLessEqual(len(bl) - 2, 80)

        # Fallback when commit titles cannot be read: still DEPLOYED!
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="should not break")
        with patch.object(cd, "git_commit_subjects", return_value=None):
            r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r3["repos"][0]["status"], "DEPLOYED")
        msg3 = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("這次改了什麼：讀不到", msg3)

        # Rolled back message
        sha4 = self.h.commit_and_push({"app/ver.txt": "4", "app/health_mode.txt": "fail"}, message="bad hc v4")
        r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))
        self.assertEqual(r4["repos"][0]["status"], "ROLLED_BACK")
        msg4 = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertEqual(msg4.splitlines()[0], "看板 沒裝成，已自動退回前一版，現在照舊能用")
        self.assertIn("原因：", msg4)
        self.assertIn("bad hc v4", msg4)
        self.assertIn(sha4[:12], msg4.splitlines()[-1])
        self.assertIn(sha3[:12], msg4.splitlines()[-1])

        # Second failure pauses
        sha5 = self.h.commit_and_push({"app/ver.txt": "5", "app/health_mode.txt": "fail"}, message="bad hc v5")
        r5 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=40))
        self.assertEqual(r5["repos"][0]["status"], "ROLLED_BACK_AND_PAUSED")
        msg5 = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertEqual(msg5.splitlines()[0], "看板 連兩次沒裝成，已自動退回前一版並先停，等人看")
        self.assertIn("解除停用指令：cd_puller.py unpause --component svc-main", msg5)

        # Missing display_name falls back to repo name
        text_no_name = cd.format_cd_telegram(
            outcome="CI_FAILED",
            repo="qw2811569/demo",
            component="svc-main",
            sha=sha5,
            prev_sha=sha3,
            detail="ci/test failed",
            receipt_path=None,
            commit_subjects=["fix something"],
        )
        self.assertEqual(text_no_name.splitlines()[0], "qw2811569/demo 主線檢查沒過，這版沒裝")

    def test_adopt_all_rejections_idempotent_and_apply_then_no_change(self) -> None:
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
        )
        sha2 = "b" * 40
        rel_dir = self.h.runtime_root / "releases" / sha1
        rel_dir.mkdir(parents=True, exist_ok=True)
        (rel_dir / "marker.txt").write_text("live\n", encoding="utf-8")
        cur_link = self.h.runtime_root / "current"
        os.symlink(str(rel_dir), str(cur_link))

        # Disable repo in registry for adopt
        reg = json.loads(json.dumps(self.h.registry))
        reg["repos"][0]["enabled"] = False
        self.h.cd_root.mkdir(parents=True, exist_ok=True)
        state_path = self.h.cd_root / "state.json"
        initial_state = {
            "schema": "jcv.cd-state/v1",
            "updated_at_utc": "2026-12-01T00:00:00+00:00",
            "repos": {},
            "components": {},
        }
        cd.atomic_write_json(state_path, initial_state, mode=0o600)
        orig_bytes = state_path.read_bytes()

        def _assert_rejected(call_reg, repo, comp, sha, expected_code, **kw):
            with self.assertRaises(cd.CdError) as ctx:
                cd.adopt_component(call_reg, repo=repo, component_id=comp, sha=sha, apply=True, **kw)
            self.assertEqual(ctx.exception.code, expected_code, ctx.exception.detail)
            self.assertEqual(state_path.read_bytes(), orig_bytes)

        # 1) repo not in registry
        _assert_rejected(reg, "qw2811569/missing", "svc-main", sha1, "REPO_NOT_FOUND")

        # 2) repo enabled is True (and omitted defaults to True)
        reg_enabled = json.loads(json.dumps(reg))
        reg_enabled["repos"][0]["enabled"] = True
        _assert_rejected(reg_enabled, "qw2811569/demo", "svc-main", sha1, "REPO_ENABLED")
        reg_omitted = json.loads(json.dumps(reg))
        reg_omitted["repos"][0].pop("enabled", None)
        _assert_rejected(reg_omitted, "qw2811569/demo", "svc-main", sha1, "REPO_ENABLED")

        # 3) cd.lock held by another process
        lock = cd.GlobalCdLock(self.h.cd_root / "cd.lock")
        self.assertTrue(lock.acquire())
        try:
            _assert_rejected(reg, "qw2811569/demo", "svc-main", sha1, "LOCK_BUSY")
        finally:
            lock.release()

        # 4) current missing
        cur_link.unlink()
        _assert_rejected(reg, "qw2811569/demo", "svc-main", sha1, "CURRENT_NOT_FOUND")

        # 5) current is a regular directory, not a symlink
        cur_link.mkdir()
        _assert_rejected(reg, "qw2811569/demo", "svc-main", sha1, "CURRENT_NOT_SYMLINK")
        cur_link.rmdir()

        # 6) current points outside allowed_runtime_roots
        outside_rel = self.root / "outside" / "releases" / sha1
        outside_rel.mkdir(parents=True)
        os.symlink(str(outside_rel), str(cur_link))
        _assert_rejected(reg, "qw2811569/demo", "svc-main", sha1, "PATH_OUT_OF_BOUNDS")
        cur_link.unlink()

        # 7) current does not point to .../releases/<sha>
        wrong_dir = self.h.runtime_root / "other" / sha1
        wrong_dir.mkdir(parents=True)
        os.symlink(str(wrong_dir), str(cur_link))
        _assert_rejected(reg, "qw2811569/demo", "svc-main", sha1, "INVALID_RELEASE_TARGET")
        cur_link.unlink()
        os.symlink(str(rel_dir), str(cur_link))
        _assert_rejected(reg, "qw2811569/demo", "svc-main", sha2, "INVALID_RELEASE_TARGET")

        # 8) releases/<S> does not exist (dangling symlink)
        cur_link.unlink()
        missing_rel = self.h.runtime_root / "releases" / sha2
        os.symlink(str(missing_rel), str(cur_link))
        _assert_rejected(reg, "qw2811569/demo", "svc-main", sha2, "RELEASE_DIR_INVALID")

        # 9) releases/<S> is itself a symlink
        cur_link.unlink()
        real_store = self.h.runtime_root / "real_store"
        real_store.mkdir()
        os.symlink(str(real_store), str(missing_rel))
        os.symlink(str(missing_rel), str(cur_link))
        _assert_rejected(reg, "qw2811569/demo", "svc-main", sha2, "UNSAFE_SYMLINK")
        cur_link.unlink()
        missing_rel.unlink()
        os.symlink(str(rel_dir), str(cur_link))

        # 10) component already registered with different SHA
        diff_state = json.loads(json.dumps(initial_state))
        diff_state["components"]["svc-main"] = {"repo": "qw2811569/demo", "current_sha": sha2}
        cd.atomic_write_json(state_path, diff_state, mode=0o600)
        diff_bytes = state_path.read_bytes()
        with self.assertRaises(cd.CdError) as ctx_diff:
            cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=sha1, apply=True)
        self.assertEqual(ctx_diff.exception.code, "COMPONENT_ALREADY_REGISTERED")
        self.assertEqual(state_path.read_bytes(), diff_bytes)

        # 11) component id owned by another repo
        col_state = json.loads(json.dumps(initial_state))
        col_state["components"]["svc-main"] = {"repo": "qw2811569/other", "current_sha": sha1}
        cd.atomic_write_json(state_path, col_state, mode=0o600)
        col_bytes = state_path.read_bytes()
        with self.assertRaises(cd.CdError) as ctx_col:
            cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=sha1, apply=True)
        self.assertEqual(ctx_col.exception.code, "COMPONENT_ID_COLLISION")
        self.assertEqual(state_path.read_bytes(), col_bytes)

        # Restore clean initial state
        cd.atomic_write_json(state_path, initial_state, mode=0o600)
        orig_bytes = state_path.read_bytes()

        # Preview (no --apply): prints plan, changes nothing, creates no backup
        preview = cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=sha1, apply=False)
        self.assertEqual(preview["status"], "WOULD_ADOPT")
        self.assertFalse(preview["applied"])
        self.assertEqual(state_path.read_bytes(), orig_bytes)
        self.assertEqual(list(self.h.cd_root.glob("state.json.pre-adopt.*")), [])

        # Apply without --only-component: creates 0600 backup, sets components[C].current_sha only
        res_apply = cd.adopt_component(
            reg,
            repo="qw2811569/demo",
            component_id="svc-main",
            sha=sha1,
            apply=True,
            only_component=False,
            now_utc=SAFE_NOW,
        )
        self.assertEqual(res_apply["status"], "ADOPTED")
        backups = list(self.h.cd_root.glob("state.json.pre-adopt.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), orig_bytes)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        st_after = cd.load_state(state_path)
        self.assertEqual(st_after["components"]["svc-main"]["current_sha"], sha1)
        self.assertIsNone(st_after["repos"].get("qw2811569/demo", {}).get("last_completed_sha"))

        # Idempotent re-adopt of same SHA -> ALREADY_ADOPTED, bytes unchanged
        after_bytes = state_path.read_bytes()
        res_dup = cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=sha1, apply=True)
        self.assertEqual(res_dup["status"], "ALREADY_ADOPTED")
        self.assertIn("已經登記", res_dup["message"])
        self.assertEqual(state_path.read_bytes(), after_bytes)

        # Reset and apply WITH --only-component via CLI, then enable repo and run_once -> NO_CHANGE (0 API calls)
        cd.atomic_write_json(state_path, initial_state, mode=0o600)
        reg_path = self.root / "adopt_reg.json"
        reg_path.write_text(json.dumps(reg), encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(HERE / "cd_puller.py"),
                "adopt",
                "--registry",
                str(reg_path),
                "--repo",
                "qw2811569/demo",
                "--component",
                "svc-main",
                "--sha",
                sha1,
                "--only-component",
                "--apply",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        st_only = cd.load_state(state_path)
        self.assertEqual(st_only["components"]["svc-main"]["current_sha"], sha1)
        self.assertEqual(st_only["repos"]["qw2811569/demo"]["last_completed_sha"], sha1)

        reg["repos"][0]["enabled"] = True
        calls_before = self.api.github_calls
        r_nc = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r_nc["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(r_nc["api_calls"], 0)
        self.assertEqual(self.api.github_calls, calls_before)

    def test_state_json_backward_and_forward_compatibility(self) -> None:
        # Simulate state.json produced by the previous engine version (referencing a real previous commit)
        old_sha = self.h.commit_and_push(
            {"app/ver.txt": "0", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            mark_green=True,
        )
        old_rel = self.h.runtime_root / "releases" / old_sha
        (old_rel / "app").mkdir(parents=True, exist_ok=True)
        (old_rel / "app" / "health_mode.txt").write_text("ok\n", encoding="utf-8")
        os.symlink(str(old_rel), str(self.h.runtime_root / "current"))

        self.h.cd_root.mkdir(parents=True, exist_ok=True)
        state_path = self.h.cd_root / "state.json"
        other_blocked = "9" * 40
        old_state = {
            "schema": "jcv.cd-state/v1",
            "updated_at_utc": "2026-12-10T01:00:00+00:00",
            "repos": {
                "qw2811569/demo": {
                    "last_completed_sha": None,
                    "ci_green_sha": None,
                    "approved_contract_sha256": None,
                    "ci_cache": {},
                    "blocked_shas": {
                        other_blocked: {"reason": "preflight[0] exited with 1", "at_utc": "2026-12-10T00:50:00+00:00"}
                    },
                    "manual_gate_shas": {},
                }
            },
            "components": {
                "svc-main": {
                    "repo": "qw2811569/demo",
                    "current_sha": old_sha,
                    "prev_sha": None,
                    "consecutive_failures": 0,
                    "paused": False,
                    "pause_reason": None,
                    "paused_at_utc": None,
                    "last_receipt": None,
                }
            },
        }
        cd.atomic_write_json(state_path, old_state, mode=0o600)

        # Run new engine through WAIT_CI -> CI_FAILED -> DEPLOYED
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            mark_green=False,
        )
        # Seed old CI-failed block for sha1 too, verify cleared on load while other_blocked stays
        seeded = json.loads(state_path.read_text(encoding="utf-8"))
        seeded["repos"]["qw2811569/demo"]["blocked_shas"][sha1] = {
            "reason": "CI 未通過: [{'name': 'ci/test', 'conclusion': 'failure'}]",
            "at_utc": "2026-12-10T01:00:00+00:00",
        }
        cd.atomic_write_json(state_path, seeded, mode=0o600)

        self.h.set_ci(sha1, "in_progress", None, etag='"compat-1"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "WAIT_CI")
        self.h.set_ci(sha1, "completed", "failure", etag='"compat-2"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "CI_FAILED")
        self.h.set_ci(sha1, "completed", "success", etag='"compat-3"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "DEPLOYED")

        # Validate new state.json using the old engine's expected keys and types
        new_state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(new_state["schema"], "jcv.cd-state/v1")
        self.assertIsInstance(new_state["updated_at_utc"], str)
        for k in ("last_completed_sha", "ci_green_sha", "approved_contract_sha256", "ci_cache", "blocked_shas", "manual_gate_shas"):
            self.assertIn(k, new_state["repos"]["qw2811569/demo"])
        self.assertIsInstance(new_state["repos"]["qw2811569/demo"]["blocked_shas"], dict)
        self.assertIn(other_blocked, new_state["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertNotIn(sha1, new_state["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertIsInstance(new_state["repos"]["qw2811569/demo"]["manual_gate_shas"], dict)
        comp = new_state["components"]["svc-main"]
        for k in ("repo", "current_sha", "prev_sha", "consecutive_failures", "paused", "pause_reason", "paused_at_utc", "last_receipt"):
            self.assertIn(k, comp)
        self.assertEqual(comp["current_sha"], sha1)
        self.assertEqual(comp["prev_sha"], old_sha)
        self.assertIs(comp["paused"], False)
        self.assertIsInstance(comp["consecutive_failures"], int)

    def test_r1_activate_75_requires_live_symlink_to_prev_else_rollback(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        act_script = self.root / "act_r1_75.py"
        act_script.write_text(
            "import os, sys\n"
            "from pathlib import Path\n"
            "mode = Path(sys.argv[1]).read_text().strip()\n"
            "target, link = Path(sys.argv[2]), Path(sys.argv[3])\n"
            "if mode == 'ok':\n"
            "    tmp = link.with_name('.tmp_link')\n"
            "    if tmp.is_symlink() or tmp.exists(): tmp.unlink()\n"
            "    os.symlink(str(target), str(tmp))\n"
            "    os.replace(str(tmp), str(link))\n"
            "    sys.exit(0)\n"
            "elif mode == 'remove_current':\n"
            "    if link.is_symlink() or link.exists(): link.unlink()\n"
            "    print('removed current then busy', file=sys.stderr)\n"
            "    sys.exit(75)\n"
            "elif mode == 'dangling_current':\n"
            "    if link.is_symlink() or link.exists(): link.unlink()\n"
            "    os.symlink(str(link.parent / 'releases' / ('0' * 40)), str(link))\n"
            "    print('dangling current then busy', file=sys.stderr)\n"
            "    sys.exit(75)\n"
            "elif mode == 'wrong_current':\n"
            "    wrong = link.parent / 'releases' / ('c' * 40)\n"
            "    wrong.mkdir(parents=True, exist_ok=True)\n"
            "    if link.is_symlink() or link.exists(): link.unlink()\n"
            "    os.symlink(str(wrong), str(link))\n"
            "    print('wrong current then busy', file=sys.stderr)\n"
            "    sys.exit(75)\n",
            encoding="utf-8",
        )
        mode_file = self.root / "act_r1_mode.txt"
        mode_file.write_text("ok", encoding="utf-8")
        c = self.h.default_contract()
        c["components"][0]["activate"] = [
            [sys.executable, str(act_script), str(mode_file), "{release_dir}", "{current_link}"]
        ]
        # Healthcheck that returns 0 even if current is missing (worst-case script from R1 finding #1)
        hc_blind = self.root / "hc_blind.py"
        hc_blind.write_text("import sys; sys.exit(0)\n", encoding="utf-8")
        c["components"][0]["healthcheck"] = [[sys.executable, str(hc_blind)]]

        sha1 = self.h.commit_and_push({"app/ver.txt": "1", "app/rollback_mode.txt": "ok"}, contract=c)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        cur_link = self.h.runtime_root / "current"
        self.assertTrue(cur_link.is_symlink())
        self.assertEqual(cur_link.resolve().name, sha1)

        for idx, case in enumerate(("remove_current", "dangling_current", "wrong_current"), 1):
            with self.subTest(case=case):
                mode_file.write_text(case, encoding="utf-8")
                self.h.commit_and_push({"app/ver.txt": f"bad-{idx}"})
                res = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=idx * 10))
                self.assertEqual(res["repos"][0]["status"], "ROLLED_BACK")
                self.assertTrue(cur_link.is_symlink())
                self.assertEqual(os.path.realpath(cur_link), os.path.realpath(self.h.runtime_root / "releases" / sha1))
                # Reset failure count so subsequent subtest tests ROLLED_BACK (not PAUSED)
                st = cd.load_state(self.h.cd_root / "state.json")
                st["components"]["svc-main"]["consecutive_failures"] = 0
                cd.atomic_write_json(self.h.cd_root / "state.json", st)
                marker = self.h.cd_root / "maintenance" / "svc-main.json"
                self.assertFalse(marker.exists())

    def test_r1_ci_green_turned_red_before_deploy_is_blocked(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract(
            blackout_windows=[
                {"kind": "weekly", "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "start": "15:00", "end": "17:00", "reason": "bw"}
            ]
        )
        sha1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=c, mark_green=False)
        self.h.set_ci(sha1, "completed", "success", etag='"g1"')
        # During blackout: records ci_green_sha and waits
        t_bw = datetime(2026, 12, 12, 7, 30, 0, tzinfo=timezone.utc)  # 15:30 TPE
        r_wait = cd.run_once(self.h.registry, now_utc=t_bw)
        self.assertEqual(r_wait["repos"][0]["status"], "WAIT_WINDOW")
        st = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st["repos"]["qw2811569/demo"]["ci_green_sha"], sha1)

        # CI re-run turns RED while waiting
        self.h.set_ci(sha1, "completed", "failure", etag='"r2"')
        t_after = datetime(2026, 12, 12, 9, 10, 0, tzinfo=timezone.utc)  # 17:10 TPE
        r_red = cd.run_once(self.h.registry, now_utc=t_after)
        self.assertEqual(r_red["repos"][0]["status"], "CI_FAILED")
        self.assertFalse((self.h.runtime_root / "current").exists())
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("主線檢查沒過", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])

    def test_r1_old_state_ci_blocked_cleared_other_blocked_kept(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "Podcast"
        sha_ci = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract(), mark_green=True)
        sha_other = "e" * 40
        self.h.cd_root.mkdir(parents=True, exist_ok=True)
        state_path = self.h.cd_root / "state.json"
        legacy = {
            "schema": "jcv.cd-state/v1",
            "updated_at_utc": "2026-12-01T00:00:00+00:00",
            "repos": {
                "qw2811569/demo": {
                    "last_completed_sha": None,
                    "ci_green_sha": None,
                    "approved_contract_sha256": None,
                    "ci_cache": {},
                    "blocked_shas": {
                        sha_ci: {"reason": "CI 未通過: [{'name': 'ci/test', 'conclusion': 'failure'}]", "at_utc": "2026-12-01T00:00:00+00:00"},
                        sha_other: {"reason": "preflight[0] exited with 1", "at_utc": "2026-12-01T00:00:00+00:00"},
                    },
                    "manual_gate_shas": {},
                }
            },
            "components": {},
        }
        cd.atomic_write_json(state_path, legacy, mode=0o600)
        res = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(res["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha_ci)
        st = cd.load_state(state_path)
        self.assertNotIn(sha_ci, st["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertIn(sha_other, st["repos"]["qw2811569/demo"]["blocked_shas"])

    def test_r1_leftover_release_cleanup_failure_and_refused_notify_once(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        sha1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        prev_dir = self.h.runtime_root / "releases" / sha1
        self.assertTrue(prev_dir.is_dir())

        # Case A: prepare_release builds partial dir then exits 75, and rmtree fails!
        prep_busy = self.root / "prep_busy_leftover.py"
        prep_busy.write_text(
            "import shutil, sys\n"
            "from pathlib import Path\n"
            "src, rel = Path(sys.argv[1]), Path(sys.argv[2])\n"
            "shutil.copytree(src / 'app', rel / 'app', dirs_exist_ok=True)\n"
            "print('still busy', file=sys.stderr)\n"
            "sys.exit(75)\n",
            encoding="utf-8",
        )
        c = self.h.default_contract()
        c["components"][0]["prepare_release"] = [[sys.executable, str(prep_busy), "{source_dir}", "{release_dir}"]]
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, contract=c)
        new_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_hash, now_utc=SAFE_NOW + timedelta(minutes=1))
        self.api.telegram_calls.clear()

        orig_rmtree = cd.shutil.rmtree
        def _deny_new_release(path, *args, **kwargs):
            if Path(path).resolve() == (self.h.runtime_root / "releases" / sha2).resolve():
                raise PermissionError("simulated cleanup denial")
            return orig_rmtree(path, *args, **kwargs)

        orig_rename = cd.os.rename
        def _deny_new_release_rename(src, dst, *args, **kwargs):
            if Path(src).resolve() == (self.h.runtime_root / "releases" / sha2).resolve():
                raise PermissionError("simulated rename denial")
            return orig_rename(src, dst, *args, **kwargs)

        with patch.object(cd.shutil, "rmtree", _deny_new_release), patch.object(cd.os, "rename", _deny_new_release_rename):
            r_fail = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
            self.assertEqual(r_fail["repos"][0]["status"], "RELEASE_CLEANUP_FAILED")
            self.assertTrue((self.h.runtime_root / "releases" / sha2).is_dir())
            self.assertTrue(prev_dir.is_dir())
            self.assertEqual(len(self.api.telegram_calls), 1)
            self.assertIn("有殘留的版本資料夾，要人看", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])

            # Next round while cleanup still fails -> RELEASE_EXISTS_REFUSED, no duplicate notification, prev untouched
            r_ref = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
            self.assertEqual(r_ref["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
            self.assertEqual(len(self.api.telegram_calls), 1)
            self.assertTrue(prev_dir.is_dir())

        # Once cleanup works again, prep_tx cleans sha2 half-release and retries cleanly (WAIT_BUSY)
        r_retry = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=12))
        self.assertEqual(r_retry["repos"][0]["status"], "WAIT_BUSY")
        self.assertFalse((self.h.runtime_root / "releases" / sha2).exists())

        # Case B: pre-existing leftover dir on fresh sha3 notifies once immediately
        self.api.telegram_calls.clear()
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"})
        (self.h.runtime_root / "releases" / sha3).mkdir(parents=True, exist_ok=True)
        r3a = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(r3a["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("有殘留的版本資料夾，要人看", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        r3b = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r3b["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertEqual(len(self.api.telegram_calls), 1)

        # Direct helper guarantee: _cleanup_release_dir refuses to delete live current or prev_release_dir
        ok_live, _ = cd._cleanup_release_dir(prev_dir, self.h.runtime_root / "current", prev_dir)
        self.assertFalse(ok_live)
        self.assertTrue(prev_dir.is_dir())

    def test_r1_notify_once_retries_after_telegram_failure_and_skips_when_disabled(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        # 1) WAIT_HUMAN (76): first Telegram fails -> retries next round -> succeeds -> no 3rd send
        wait_76 = self.root / "always_76.py"
        wait_76.write_text("import sys; print('need approval', file=sys.stderr); sys.exit(76)\n", encoding="utf-8")
        c76 = self.h.default_contract()
        c76["components"][0]["preflight"] = [[sys.executable, str(wait_76)]]
        self.h.commit_and_push({"app/ver.txt": "1"}, contract=c76)
        self.api.telegram_fail_next = True
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "WAIT_HUMAN")
        st1 = cd.load_state(self.h.cd_root / "state.json")
        waiting, = st1["pending_notifications"]
        self.assertEqual(waiting["kind"], "WAIT_HUMAN")
        self.assertEqual(st1["components"]["svc-main"]["wait_human_notified_sha"], waiting["sha"])
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "WAIT_HUMAN")
        self.assertEqual(len(self.api.telegram_calls), 2)  # 1 failed + 1 succeeded
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "WAIT_HUMAN")
        self.assertEqual(len(self.api.telegram_calls), 2)  # no 3rd attempt

        # 2) CI_FAILED: first Telegram fails -> retries next round -> succeeds -> no 3rd send
        self.api.telegram_calls.clear()
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, mark_green=False)
        self.h.set_ci(sha2, "completed", "failure", etag='"f1"')
        self.api.telegram_fail_next = True
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(len(self.api.telegram_calls), 2)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(len(self.api.telegram_calls), 2)

        # 3) TELEGRAM_ALERT_ENABLED=false counts as delivered (does NOT retry when later enabled)
        self.api.telegram_calls.clear()
        self.h.env_file.write_text(
            "TELEGRAM_ALERT_ENABLED=false\n"
            f"TELEGRAM_BOT_TOKEN={SECRET_TOKEN}\n"
            f"TELEGRAM_CHAT_ID={SECRET_CHAT_ID}\n",
            encoding="utf-8",
        )
        os.chmod(str(self.h.env_file), 0o600)
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, mark_green=False)
        self.h.set_ci(sha3, "completed", "failure", etag='"f2"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(self.api.telegram_calls, [])
        self.assertEqual(cd.load_state(self.h.cd_root / "state.json")["repos"]["qw2811569/demo"].get("ci_failed_notified_sha"), sha3)
        # Re-enable Telegram -> should NOT retroactively send sha3
        self.h.env_file.write_text(
            "TELEGRAM_ALERT_ENABLED=true\n"
            f"TELEGRAM_BOT_TOKEN={SECRET_TOKEN}\n"
            f"TELEGRAM_CHAT_ID={SECRET_CHAT_ID}\n",
            encoding="utf-8",
        )
        os.chmod(str(self.h.env_file), 0o600)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=35))["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(self.api.telegram_calls, [])

    def test_r1_state_save_before_notify_and_reconcile_or_mismatch(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        sha1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        cur_link = self.h.runtime_root / "current"
        self.assertEqual(cur_link.resolve().name, sha1)

        # Case A: deploy v2 succeeds on disk, but state.json save fails -> alert says 記錄存不進去, ok=False; next round reconciles!
        self.api.telegram_calls.clear()
        sha2 = self.h.commit_and_push({"app/ver.txt": "2", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"})
        orig_atomic = cd.atomic_write_json
        save_calls = {"n": 0}
        def _fail_state_save(path, data, mode=0o600):
            if Path(path).name == "state.json":
                save_calls["n"] += 1
                if save_calls["n"] >= 2:
                    raise OSError("disk full")
            return orig_atomic(path, data, mode=mode)
        with patch.object(cd, "atomic_write_json", _fail_state_save), redirect_stderr(io.StringIO()):
            r_save_fail = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertFalse(r_save_fail["ok"])
        self.assertEqual(r_save_fail["status"], "STATE_SAVE_FAILED")
        self.assertEqual(cur_link.resolve().name, sha2)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("裝好了，但記錄存不進去，要人看", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        self.assertEqual(cd.load_state(self.h.cd_root / "state.json")["components"]["svc-main"]["current_sha"], sha1)

        # Next round: storage recovered -> reconciles without redeploying, notifies once, then NO_CHANGE
        self.api.telegram_calls.clear()
        r_rec = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertTrue(r_rec["ok"])
        self.assertEqual(r_rec["repos"][0]["status"], "RECONCILED")
        self.assertEqual(cur_link.resolve().name, sha2)
        st_rec = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_rec["components"]["svc-main"]["current_sha"], sha2)
        self.assertEqual(st_rec["components"]["svc-main"]["prev_sha"], sha1)
        self.assertEqual(st_rec["repos"]["qw2811569/demo"]["last_completed_sha"], sha2)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("已補上記錄", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))["repos"][0]["status"], "NO_CHANGE")

        # Case B: current points to unexpected third dir -> STATE_MISMATCH, does NOT deploy, notifies once, resumes after human fix
        self.api.telegram_calls.clear()
        other_dir = self.h.runtime_root / "releases" / ("d" * 40)
        other_dir.mkdir(parents=True, exist_ok=True)
        cd.atomic_symlink(other_dir, cur_link)
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"})
        r_mm1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.assertEqual(r_mm1["repos"][0]["status"], "STATE_MISMATCH")
        self.assertEqual(cur_link.resolve(), other_dir.resolve())
        self.assertFalse((self.h.runtime_root / "releases" / sha3).exists())
        st_mm = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_mm["components"]["svc-main"]["consecutive_failures"], 0)
        self.assertNotIn(sha3, st_mm["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("正式機現在的版本跟記錄不一樣，先停，等人看", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))["repos"][0]["status"], "STATE_MISMATCH")
        self.assertEqual(len(self.api.telegram_calls), 1)
        # Human fixes current back to sha2 -> next round deploys sha3 cleanly
        cd.atomic_symlink(self.h.runtime_root / "releases" / sha2, cur_link)
        r_after = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=35))
        self.assertEqual(r_after["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, sha3)

        # Case C: on rollback failure, state.json is saved BEFORE dispatch_telegram is called
        events: list[str] = []
        orig_dispatch = cd.dispatch_telegram
        def _trace_save(path, data, mode=0o600):
            if Path(path).name == "state.json":
                events.append("save")
            return orig_atomic(path, data, mode=mode)
        def _trace_tg(cfg, text):
            events.append("tg")
            return orig_dispatch(cfg, text)
        self.h.commit_and_push({"app/ver.txt": "4", "app/health_mode.txt": "fail"})
        with patch.object(cd, "atomic_write_json", _trace_save), patch.object(cd, "dispatch_telegram", _trace_tg):
            r_rb = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=40))
        self.assertEqual(r_rb["repos"][0]["status"], "ROLLED_BACK")
        self.assertIn("save", events)
        self.assertIn("tg", events)
        self.assertLess(events.index("save"), events.index("tg"))

    def test_r1_combined_wait_ci_plus_busy_60m_and_component_blackout(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        second_root = self.h.ssd_root / "svc-second"
        self.h.registry["repos"][0]["allowed_runtime_roots"].append(str(second_root))
        busy_a = self.root / "busy_a.py"
        busy_a.write_text("import sys; print('comp-a busy', file=sys.stderr); sys.exit(75)\n", encoding="utf-8")
        comp_a = {
            "id": "svc-main",
            "runtime_root": str(self.h.runtime_root),
            "path_filters": ["app/**"],
            "budget_sec": 120,
            "blackout_windows": [
                {"kind": "weekly", "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "start": "15:00", "end": "17:00", "reason": "comp-a bw"}
            ],
            "preflight": [[sys.executable, str(busy_a)]],
            "prepare_release": [[sys.executable, str(self.h.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
            "activate": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
            "healthcheck": [[sys.executable, str(self.h.ops_script), "check", "{current_link}", "health_mode"]],
            "rollback": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
        }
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
        contract = self.h.default_contract()
        contract["components"] = [comp_a, comp_b]
        # Seed baseline so comp_b is already deployed and sha1 touches ONLY app/** (comp_a)
        base_sha = self.h.commit_and_push({"app/ver.txt": "0", "other/x.txt": "0"}, contract=contract)
        (self.h.runtime_root / "releases" / base_sha / "app").mkdir(parents=True, exist_ok=True)
        os.symlink(str(self.h.runtime_root / "releases" / base_sha), str(self.h.runtime_root / "current"))
        (second_root / "releases" / base_sha / "other").mkdir(parents=True, exist_ok=True)
        os.symlink(str(second_root / "releases" / base_sha), str(second_root / "current"))
        self.h.cd_root.mkdir(parents=True, exist_ok=True)
        cd.atomic_write_json(
            self.h.cd_root / "state.json",
            {
                "schema": "jcv.cd-state/v1",
                "updated_at_utc": "2026-12-12T05:00:00+00:00",
                "repos": {"qw2811569/demo": {"last_completed_sha": base_sha, "blocked_shas": {}, "manual_gate_shas": {}}},
                "components": {
                    "svc-main": {"repo": "qw2811569/demo", "current_sha": base_sha, "prev_sha": None, "consecutive_failures": 0, "paused": False, "pause_reason": None, "paused_at_utc": None, "last_receipt": None},
                    "svc-second": {"repo": "qw2811569/demo", "current_sha": base_sha, "prev_sha": None, "consecutive_failures": 0, "paused": False, "pause_reason": None, "paused_at_utc": None, "last_receipt": None},
                },
            },
            mode=0o600,
        )
        # Commit touches ONLY app/** (comp_a); comp_a has 15:00-17:00 blackout
        sha1 = self.h.commit_and_push({"app/ver.txt": "1"}, mark_green=False)
        self.h.set_ci(sha1, "in_progress", None, etag='"c1"')
        t0 = datetime(2026, 12, 12, 6, 5, 0, tzinfo=timezone.utc)  # 14:05 TPE
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0)["repos"][0]["status"], "WAIT_CI")
        # 15:30 TPE -> 55 non-blackout minutes (14:05-15:00)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=85))["repos"][0]["status"], "WAIT_CI")
        # 17:00 TPE -> still 55 non-blackout minutes (15:00-17:00 excluded by comp_a blackout)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=175))["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.telegram_calls, [])
        # 17:05 TPE -> CI turns green, comp_a returns 75 (55 + 5 = 60 minutes total -> notify ONCE!)
        self.h.set_ci(sha1, "completed", "success", etag='"c2"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=180))["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("這版等超過 60 分鐘還沒裝", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        self.assertIn("comp-a busy", self.api.telegram_calls[0]["payload"]["text"])
        # 17:10 TPE -> still busy, no duplicate notice
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=185))["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(len(self.api.telegram_calls), 1)

    def test_r1_redaction_ci_cache_argv_urls_cjk_and_bad_encoding(self) -> None:
        # 1) Unlisted Telegram /bot<token>/ URL and CJK-adjacent GitHub tokens are redacted
        sample = (
            "url=https://api.telegram.org/bot123456789:ZZFakeUrlTokenValue12345678/sendMessage "
            "憑證ghp_FakeCjkAdjacentToken1234567890測試 "
            "金鑰github_pat_11FakeCjkTokenValue1234567890完"
        )
        red = cd.redact_secrets(sample, ())
        self.assertNotIn("123456789:ZZFakeUrlTokenValue12345678", red)
        self.assertNotIn("ghp_FakeCjkAdjacentToken1234567890", red)
        self.assertNotIn("github_pat_11FakeCjkTokenValue1234567890", red)
        self.assertIn("/bot[REDACTED]/sendMessage", red)

        # 2) ci_cache keeps only the 6 minimal keys; receipt argv is redacted
        gh_secret = "ghp_ArgvSecretTokenValue123456789012"
        sha1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract(), mark_green=False)
        with self.api.lock:
            self.api.check_runs_by_sha[sha1] = [
                {
                    "id": 42,
                    "name": "ci/test",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": "2026-12-12T01:00:00Z",
                    "completed_at": "2026-12-12T01:01:00Z",
                    "output": {"title": "leak", "text": f"secret={gh_secret}"},
                }
            ]
        c = self.h.default_contract()
        c["components"][0]["preflight"] = [[sys.executable, "-c", f"print('ok')  # {gh_secret}"]]
        sha1 = self.h.commit_and_push({"app/ver.txt": "1b"}, contract=c, mark_green=False)
        with self.api.lock:
            self.api.check_runs_by_sha[sha1] = [
                {
                    "id": 43,
                    "name": "ci/test",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": "2026-12-12T01:00:00Z",
                    "completed_at": "2026-12-12T01:01:00Z",
                    "output": {"title": "leak", "text": f"secret={gh_secret}"},
                }
            ]
        res = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(res["repos"][0]["status"], "DEPLOYED")
        st = cd.load_state(self.h.cd_root / "state.json")
        cached = st["repos"]["qw2811569/demo"]["ci_cache"]["check_runs"][0]
        self.assertEqual(set(cached.keys()), {"id", "name", "status", "conclusion", "started_at", "completed_at"})
        rec_text = Path(res["repos"][0]["receipt_path"]).read_text(encoding="utf-8")
        self.assertNotIn(gh_secret, rec_text)

        # 3) Bad UTF-8 bytes in git log output do not raise; bad bytes in activate output still trigger rollback
        fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"ok \xff\xfe title\n", stderr=b"")
        with patch.object(cd, "_run_git", return_value=fake_proc):
            subjs = cd.git_commit_subjects(self.h.cd_root, sha1, sha1, [])
        self.assertIsInstance(subjs, list)
        self.assertIn("\ufffd", subjs[0])

        bad_act = self.root / "bad_bytes_act.py"
        bad_act.write_text("import sys; sys.stderr.buffer.write(b'boom \\xff\\xfe\\x80\\n'); sys.exit(1)\n", encoding="utf-8")
        c_bad = self.h.default_contract()
        c_bad["components"][0]["activate"] = [[sys.executable, str(bad_act)]]
        self.h.commit_and_push({"app/ver.txt": "2"}, contract=c_bad)
        new_bad_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_bad_hash, now_utc=SAFE_NOW + timedelta(minutes=1))
        r_bad = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r_bad["repos"][0]["status"], "ROLLED_BACK")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

    def test_r1_pre_activate_timeouts_wait_busy_twice_then_fail_on_third(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        orig_run = cd.run_step_commands

        # Case A: preflight times out twice -> WAIT_BUSY (0 failures, not blocked), 3rd round deploys
        sha1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        calls_a = {"n": 0}
        def _preflight_timeout_twice(cmds, bindings, **kw):
            if kw.get("phase") == "preflight":
                calls_a["n"] += 1
                if calls_a["n"] <= 2:
                    return False, [{"phase": "preflight", "index": 0, "argv": [], "returncode": None, "duration_sec": 60.0, "error": "TIMEOUT"}], "preflight[0] timed out"
            return orig_run(cmds, bindings, **kw)
        with patch.object(cd, "run_step_commands", _preflight_timeout_twice):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "WAIT_BUSY")
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "WAIT_BUSY")
            st_mid = cd.load_state(self.h.cd_root / "state.json")
            self.assertEqual(st_mid["components"]["svc-main"]["consecutive_failures"], 0)
            self.assertNotIn(sha1, st_mid["repos"]["qw2811569/demo"].get("blocked_shas", {}))
            self.assertEqual(self.api.telegram_calls, [])
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

        # Case B: prepare_release builds partial release_dir then times out 3 times -> WAIT_BUSY x2 (cleaned), then PREPARE_FAILED + blocked
        self.api.telegram_calls.clear()
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"})
        def _prepare_timeout_always(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                rel = Path(bindings["release_dir"])
                rel.mkdir(parents=True, exist_ok=True)
                (rel / "partial.txt").write_text("half", encoding="utf-8")
                return False, [{"phase": "prepare_release", "index": 0, "argv": [], "returncode": None, "duration_sec": 120.0, "error": "TIMEOUT"}], "prepare_release[0] timed out"
            return orig_run(cmds, bindings, **kw)
        with patch.object(cd, "run_step_commands", _prepare_timeout_always):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]["status"], "WAIT_BUSY")
            self.assertFalse((self.h.runtime_root / "releases" / sha2).exists())
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))["repos"][0]["status"], "WAIT_BUSY")
            self.assertFalse((self.h.runtime_root / "releases" / sha2).exists())
            self.assertEqual(self.api.telegram_calls, [])
            r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))["repos"][0]
        self.assertEqual(r3["status"], "PREPARE_FAILED")
        self.assertEqual(r3["consecutive_failures"], 1)
        self.assertFalse((self.h.runtime_root / "releases" / sha2).exists())
        st_b = cd.load_state(self.h.cd_root / "state.json")
        self.assertIn(sha2, st_b["components"]["svc-main"]["blocked_shas"])
        self.assertNotIn(sha2, st_b["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertEqual(len(self.api.telegram_calls), 1)

        # Reset failure count for Case C: activate timeout immediately rolls back (NOT WAIT_BUSY)
        st_b["components"]["svc-main"]["consecutive_failures"] = 0
        cd.atomic_write_json(self.h.cd_root / "state.json", st_b, mode=0o600)
        self.h.commit_and_push({"app/ver.txt": "3"})
        def _activate_timeout(cmds, bindings, **kw):
            if kw.get("phase") == "activate":
                return False, [{"phase": "activate", "index": 0, "argv": [], "returncode": None, "duration_sec": 60.0, "error": "TIMEOUT"}], "activate[0] timed out"
            return orig_run(cmds, bindings, **kw)
        with patch.object(cd, "run_step_commands", _activate_timeout):
            r_act = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))["repos"][0]
        self.assertEqual(r_act["status"], "ROLLED_BACK")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

    def test_r1_adopt_replace_from_matching_wrong_and_missing(self) -> None:
        old_sha = "a" * 40
        older_sha = "b" * 40
        wrong_sha = "c" * 40
        new_sha = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        new_rel = self.h.runtime_root / "releases" / new_sha
        new_rel.mkdir(parents=True, exist_ok=True)
        cur_link = self.h.runtime_root / "current"
        os.symlink(str(new_rel), str(cur_link))

        reg = json.loads(json.dumps(self.h.registry))
        reg["repos"][0]["enabled"] = False
        self.h.cd_root.mkdir(parents=True, exist_ok=True)
        state_path = self.h.cd_root / "state.json"
        initial = {
            "schema": "jcv.cd-state/v1",
            "updated_at_utc": "2026-12-11T00:00:00+00:00",
            "repos": {"qw2811569/demo": {"last_completed_sha": old_sha}},
            "components": {
                "svc-main": {
                    "repo": "qw2811569/demo",
                    "current_sha": old_sha,
                    "prev_sha": older_sha,
                    "consecutive_failures": 1,
                    "paused": True,
                    "pause_reason": "OLD",
                    "paused_at_utc": "2026-12-11T00:00:00+00:00",
                    "last_receipt": None,
                }
            },
        }
        cd.atomic_write_json(state_path, initial, mode=0o600)
        orig_bytes = state_path.read_bytes()

        # 1) Missing --replace-from -> rejected, error names old_sha, state unchanged
        with self.assertRaises(cd.CdError) as ctx_miss:
            cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=new_sha, apply=True)
        self.assertEqual(ctx_miss.exception.code, "COMPONENT_ALREADY_REGISTERED")
        self.assertIn(old_sha, ctx_miss.exception.detail)
        self.assertEqual(state_path.read_bytes(), orig_bytes)

        # 2) Wrong --replace-from -> rejected, error names old_sha, state unchanged
        with self.assertRaises(cd.CdError) as ctx_wrong:
            cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=new_sha, replace_from=wrong_sha, apply=True)
        self.assertEqual(ctx_wrong.exception.code, "REPLACE_FROM_MISMATCH")
        self.assertIn(old_sha, ctx_wrong.exception.detail)
        self.assertEqual(state_path.read_bytes(), orig_bytes)

        # 3) Matching --replace-from without --apply -> preview only, no backup, state unchanged
        prev_res = cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=new_sha, replace_from=old_sha, apply=False)
        self.assertEqual(prev_res["status"], "WOULD_ADOPT")
        self.assertEqual(state_path.read_bytes(), orig_bytes)
        self.assertEqual(list(self.h.cd_root.glob("state.json.pre-adopt.*")), [])

        # 4) Matching --replace-from with --apply (no --only-component) -> clears prev_sha & failures, leaves last_completed_sha
        ok_res = cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=new_sha, replace_from=old_sha, apply=True, only_component=False, now_utc=SAFE_NOW)
        self.assertEqual(ok_res["status"], "ADOPTED")
        backups = list(self.h.cd_root.glob("state.json.pre-adopt.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        st1 = cd.load_state(state_path)
        self.assertEqual(st1["components"]["svc-main"]["current_sha"], new_sha)
        self.assertIsNone(st1["components"]["svc-main"]["prev_sha"])
        self.assertEqual(st1["components"]["svc-main"]["consecutive_failures"], 0)
        self.assertIs(st1["components"]["svc-main"]["paused"], False)
        self.assertEqual(st1["repos"]["qw2811569/demo"]["last_completed_sha"], old_sha)

        # 5) Via CLI with --replace-from + --only-component + --apply -> sets last_completed_sha -> NO_CHANGE
        cd.atomic_write_json(state_path, initial, mode=0o600)
        reg_path = self.root / "adopt_rep_reg.json"
        reg_path.write_text(json.dumps(reg), encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(HERE / "cd_puller.py"),
                "adopt",
                "--registry",
                str(reg_path),
                "--repo",
                "qw2811569/demo",
                "--component",
                "svc-main",
                "--sha",
                new_sha,
                "--replace-from",
                old_sha,
                "--only-component",
                "--apply",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        st2 = cd.load_state(state_path)
        self.assertEqual(st2["components"]["svc-main"]["current_sha"], new_sha)
        self.assertIsNone(st2["components"]["svc-main"]["prev_sha"])
        self.assertEqual(st2["repos"]["qw2811569/demo"]["last_completed_sha"], new_sha)
        reg["repos"][0]["enabled"] = True
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "NO_CHANGE")

    def test_r2_pending_notifications_retry_after_block_and_receipt_write_error(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        cur_link = self.h.runtime_root / "current"
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        # 3rd pre-activate timeout blocks v2 while Telegram fails -> queued in pending_notifications
        orig_run = cd.run_step_commands
        fake_gh = "ghp_PendingRedactionSecretToken1234567890"
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message=f"feat: v2 token={fake_gh}")

        def _prepare_timeout_always(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                rel = Path(bindings["release_dir"])
                rel.mkdir(parents=True, exist_ok=True)
                (rel / "partial.txt").write_text("half", encoding="utf-8")
                return (
                    False,
                    [{"phase": "prepare_release", "index": 0, "argv": [], "returncode": None, "duration_sec": 120.0, "error": "TIMEOUT"}],
                    f"prepare_release[0] timed out token={fake_gh}",
                )
            return orig_run(cmds, bindings, **kw)

        with patch.object(cd, "run_step_commands", _prepare_timeout_always):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "WAIT_BUSY")
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "WAIT_BUSY")
            self.api.telegram_fail_next = True
            r_blk = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]

        self.assertEqual(r_blk["status"], "PREPARE_FAILED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertFalse((self.h.runtime_root / "releases" / v2).exists())
        self.assertEqual(len(self.api.telegram_calls), 1)
        st_blk = cd.load_state(self.h.cd_root / "state.json")
        self.assertIn(v2, st_blk["components"]["svc-main"]["blocked_shas"])
        self.assertNotIn(v2, st_blk["repos"]["qw2811569/demo"]["blocked_shas"])
        pending = st_blk.get("pending_notifications")
        self.assertIsInstance(pending, list)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["repo"], "qw2811569/demo")
        self.assertEqual(pending[0]["sha"], v2)
        self.assertEqual(pending[0]["kind"], "PREPARE_FAILED")
        self.assertNotIn(fake_gh, pending[0]["text"])
        self.assertIn("[REDACTED]", pending[0]["text"])

        # Next round returns BLOCKED_SHA AND flushes pending notification once
        r_retry = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r_retry["repos"][0]["status"], "BLOCKED_SHA")
        self.assertEqual(len(self.api.telegram_calls), 2)
        self.assertNotIn(fake_gh, self.api.telegram_calls[1]["payload"]["text"])
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertFalse((self.h.runtime_root / "releases" / v2).exists())
        st_flushed = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_flushed.get("pending_notifications", []), [])

        # 3rd round does NOT re-send
        r_again = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.assertEqual(r_again["repos"][0]["status"], "BLOCKED_SHA")
        self.assertEqual(len(self.api.telegram_calls), 2)

        # Receipt write OSError must NOT drop deploy notification
        self.api.telegram_calls.clear()
        v3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3 receipt err")
        with patch.object(cd, "write_receipt", side_effect=OSError("receipts read-only")):
            r_v3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))
        self.assertTrue(r_v3["ok"])
        self.assertEqual(r_v3["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v3)
        self.assertTrue((self.h.runtime_root / "releases" / v3).is_dir())
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("看板 裝好了", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        st_v3 = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_v3["components"]["svc-main"]["current_sha"], v3)
        self.assertEqual(st_v3.get("pending_notifications", []), [])

        # Dedup by (repo, sha, kind) + max 20 cap + old-engine schema fields intact
        sample_state = cd.default_state()
        for i in range(25):
            sha_i = f"{i:040x}"
            cd._enqueue_pending_notification(
                sample_state,
                repo="qw2811569/demo",
                sha=sha_i,
                kind="DEPLOYED",
                text=f"msg-{i} {fake_gh}",
                now_utc=SAFE_NOW + timedelta(seconds=i),
                secrets_to_redact=[fake_gh],
            )
        # Re-enqueue existing key updates without duplicating
        cd._enqueue_pending_notification(
            sample_state,
            repo="qw2811569/demo",
            sha=f"{24:040x}",
            kind="DEPLOYED",
            text="msg-24-updated",
            now_utc=SAFE_NOW + timedelta(seconds=99),
        )
        p_list = sample_state["pending_notifications"]
        self.assertEqual(len(p_list), 20)
        self.assertEqual(p_list[0]["sha"], f"{5:040x}")
        self.assertEqual(p_list[-1]["sha"], f"{24:040x}")
        self.assertEqual(p_list[-1]["text"], "msg-24-updated")
        self.assertNotIn(fake_gh, p_list[0]["text"])
        self.assertEqual(st_v3["schema"], "jcv.cd-state/v1")
        self.assertIn("repos", st_v3)
        self.assertIn("components", st_v3)

    def test_r3_state_save_fail_halts_run_preflight_and_mid_run_preserves_pending(self) -> None:
        # Prepare second repo (Podcast)
        h2 = CdHarness(self.root / "repo2", self.api, self.port)
        h2.repo_name = "qw2811569/demo2"
        h2.registry["repos"][0]["repo"] = "qw2811569/demo2"
        h2.registry["repos"][0]["display_name"] = "Podcast"
        h2.registry["repos"][0]["git_url"] = str(h2.remote)
        c2 = h2.default_contract()
        c2["repo"] = "qw2811569/demo2"
        c2["components"][0]["id"] = "svc-two"

        reg = json.loads(json.dumps(self.h.registry))
        reg["repos"][0]["display_name"] = "看板"
        reg["repos"].append(h2.registry["repos"][0])

        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: r1 v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        cur1 = self.h.runtime_root / "current"
        cur2 = h2.runtime_root / "current"
        self.assertEqual(cur1.resolve().name, v1)
        self.api.telegram_calls.clear()

        # Seed a pending notification and commit v2 on repo1 + v1 on repo2
        state_path = self.h.cd_root / "state.json"
        st_seed = cd.load_state(state_path)
        cd._enqueue_pending_notification(
            st_seed,
            repo="qw2811569/demo",
            sha=v1,
            kind="SEEDED_PENDING",
            text="看板 補送測試通知",
            now_utc=SAFE_NOW,
        )
        cd.atomic_write_json(state_path, st_seed, mode=0o600)
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: r1 v2")
        r2_v1 = h2.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c2,
            message="feat: r2 v1",
        )

        # Case A1: Start-of-tick state.json save failure across 3 rounds -> no deploys, no pending sends, 1 alert (marker dedup)
        orig_atomic = cd.atomic_write_json

        def _fail_state_only(path, data, mode=0o600):
            if Path(path).name == "state.json":
                raise OSError("state.json read-only")
            return orig_atomic(path, data, mode=mode)

        t_a = datetime(2026, 12, 12, 1, 10, 0, tzinfo=timezone.utc)
        with patch.object(cd, "atomic_write_json", _fail_state_only), redirect_stderr(io.StringIO()):
            for idx in range(3):
                r_pre = cd.run_once(reg, now_utc=t_a + timedelta(minutes=idx * 5))
                self.assertFalse(r_pre["ok"])
                self.assertEqual(r_pre["status"], "STATE_SAVE_FAILED")
                self.assertEqual(r_pre["repos"], [])
                self.assertEqual(r_pre["api_calls"], 0)
        self.assertEqual(cur1.resolve().name, v1)
        self.assertFalse((self.h.runtime_root / "releases" / v2).exists())
        self.assertFalse(cur2.exists())
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("記錄存不進去，本輪暫停換版", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        self.assertEqual(len(cd.load_state(state_path)["pending_notifications"]), 1)
        self.assertTrue((self.h.cd_root / "receipts" / "state-save-alert.json").is_file())

        # Case A2: Hourly fallback when ONLY state.json and state-save-alert.json fail (other writes allowed)
        self.api.telegram_calls.clear()
        cd._clear_state_save_alert_marker(self.h.cd_root)

        def _fail_state_and_marker(path, data, mode=0o600):
            name = Path(path).name
            if name == "state.json" or name == "state-save-alert.json":
                raise OSError("read-only state and marker")
            return orig_atomic(path, data, mode=mode)

        t_hr = datetime(2026, 12, 12, 2, 0, 0, tzinfo=timezone.utc)
        with patch.object(cd, "atomic_write_json", _fail_state_and_marker), redirect_stderr(io.StringIO()):
            for tick in range(13):  # 02:00..02:55 + 03:00
                r_hr = cd.run_once(reg, now_utc=t_hr + timedelta(minutes=tick * 5))
                self.assertFalse(r_hr["ok"])
                self.assertEqual(r_hr["status"], "STATE_SAVE_FAILED")
        self.assertEqual(len(self.api.telegram_calls), 2)  # 02:00 and 03:00 only
        self.assertEqual(cur1.resolve().name, v1)

        # Recover -> flushes seeded pending notification ONCE and deploys v2 on repo1
        self.api.telegram_calls.clear()
        r_rec = cd.run_once(reg, now_utc=t_hr + timedelta(minutes=65))
        self.assertTrue(r_rec["ok"])
        self.assertEqual(cur1.resolve().name, v2)
        self.assertTrue((self.h.runtime_root / "releases" / v2).is_dir())
        seeded_sent = [c for c in self.api.telegram_calls if "看板 補送測試通知" in c["payload"]["text"]]
        self.assertEqual(len(seeded_sent), 1)
        self.assertEqual(cd.load_state(state_path)["pending_notifications"], [])
        self.assertFalse((self.h.cd_root / "receipts" / "state-save-alert.json").exists())

        # Case B: Mid-run rollback + save failure -> Podcast does NOT run that round; next round refuses leftover v3_fail, notifies once, Podcast deploys, and new healthy v4_ok deploys
        st_b = cd.load_state(state_path)
        st_b["components"]["svc-main"]["consecutive_failures"] = 1
        cd.atomic_write_json(state_path, st_b, mode=0o600)
        self.api.telegram_calls.clear()
        v3_fail = self.h.commit_and_push({"app/ver.txt": "3", "app/health_mode.txt": "fail"}, message="feat: r1 v3 fail")

        state_writes = {"n": 0}

        def _fail_after_preflight(path, data, mode=0o600):
            if Path(path).name == "state.json":
                state_writes["n"] += 1
                if state_writes["n"] >= 2:
                    raise OSError("mid-run state write failed")
            return orig_atomic(path, data, mode=mode)

        self.api.telegram_fail_next = True
        with patch.object(cd, "atomic_write_json", _fail_after_preflight), redirect_stderr(io.StringIO()):
            r_mid = cd.run_once(reg, now_utc=t_hr + timedelta(minutes=70))
        self.assertFalse(r_mid["ok"])
        self.assertEqual(r_mid["status"], "STATE_SAVE_FAILED")
        self.assertEqual(len(r_mid["repos"]), 1)
        self.assertFalse(cur2.exists())
        self.assertEqual(cur1.resolve().name, v2)
        self.assertTrue((self.h.runtime_root / "releases" / v3_fail).is_dir())
        st_after_mid = cd.load_state(state_path)
        self.assertIs(st_after_mid["components"]["svc-main"]["paused"], False)
        self.assertEqual(st_after_mid["components"]["svc-main"]["consecutive_failures"], 1)

        # Next round recovers: 看板 refuses leftover v3_fail (not reinstalled, current still v2, leftover notice once); Podcast deploys cleanly
        self.api.telegram_calls.clear()
        r_next = cd.run_once(reg, now_utc=t_hr + timedelta(minutes=75))
        self.assertTrue(r_next["ok"])
        self.assertEqual(r_next["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertEqual(r_next["repos"][1]["status"], "DEPLOYED")
        self.assertEqual(cur1.resolve().name, v2)
        self.assertTrue((self.h.runtime_root / "releases" / v3_fail).is_dir())
        self.assertEqual(cur2.resolve().name, r2_v1)
        leftover_msgs = [c for c in self.api.telegram_calls if "有殘留的版本資料夾" in c["payload"]["text"]]
        self.assertEqual(len(leftover_msgs), 1)
        self.assertFalse((self.h.cd_root / "receipts" / "state-save-alert.json").exists())

        # Repeat tick: no duplicate leftover notice
        r_rep = cd.run_once(reg, now_utc=t_hr + timedelta(minutes=80))
        self.assertEqual(r_rep["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        leftover_msgs_2 = [c for c in self.api.telegram_calls if "有殘留的版本資料夾" in c["payload"]["text"]]
        self.assertEqual(len(leftover_msgs_2), 1)

        # Pushing a new healthy commit v4_ok on 看板 deploys cleanly
        v4_ok = self.h.commit_and_push({"app/ver.txt": "4", "app/health_mode.txt": "ok"}, message="feat: r1 v4 ok")
        r_v4 = cd.run_once(reg, now_utc=t_hr + timedelta(minutes=85))
        self.assertTrue(r_v4["ok"])
        self.assertEqual(r_v4["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur1.resolve().name, v4_ok)
        self.assertTrue((self.h.runtime_root / "releases" / v4_ok).is_dir())

    def test_r3_local_git_timeout_wait_busy_and_invalid_contract_blocks_with_pending_notice(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        cur_link = self.h.runtime_root / "current"
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        # 1) git_show_file timeout -> WAIT_BUSY (not blocked!), counts toward 60m alert, deploys after recovery
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
        with patch.object(cd, "git_show_file", side_effect=cd.CdError("CONTRACT_MISSING", "git command timed out after 15s")):
            r_t0 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
            r_t60 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=65))
        self.assertEqual(r_t0["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(r_t60["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("等超過 60 分鐘", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        st_busy = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn(v2, st_busy["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertFalse((self.h.runtime_root / "releases" / v2).exists())

        # Recovers and deploys v2
        self.api.telegram_calls.clear()
        r_ok = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=70))
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v2)

        # 2) git_changed_files timeout -> WAIT_BUSY (not blocked!), deploys after recovery
        v3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3")
        with patch.object(cd, "git_changed_files", side_effect=cd.CdError("GIT_DIFF_FAILED", "git command timed out after 30s")):
            r_diff = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=75))
        self.assertEqual(r_diff["repos"][0]["status"], "WAIT_BUSY")
        self.assertNotIn(v3, cd.load_state(self.h.cd_root / "state.json")["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=80))["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v3)

        # 3) Invalid deploy/cd.json with Telegram failure -> blocked AND queued in pending_notifications; next round flushes once
        self.api.telegram_calls.clear()
        v4 = self.h.commit_and_push({"deploy/cd.json": "{not-valid-json"}, message="feat: bad contract")
        self.api.telegram_fail_next = True
        r_bad = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=85))
        self.assertEqual(r_bad["repos"][0]["status"], "CONTRACT_INVALID")
        self.assertEqual(cur_link.resolve().name, v3)
        self.assertFalse((self.h.runtime_root / "releases" / v4).exists())
        st_bad = cd.load_state(self.h.cd_root / "state.json")
        self.assertIn(v4, st_bad["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertEqual(len(st_bad["pending_notifications"]), 1)
        self.assertEqual(st_bad["pending_notifications"][0]["kind"], "CONTRACT_INVALID")
        self.assertEqual(len(self.api.telegram_calls), 1)

        r_flush = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=90))
        self.assertEqual(r_flush["repos"][0]["status"], "BLOCKED_SHA")
        self.assertEqual(len(self.api.telegram_calls), 2)
        self.assertIn("deploy/cd.json 有問題", self.api.telegram_calls[1]["payload"]["text"].splitlines()[0])
        self.assertEqual(cd.load_state(self.h.cd_root / "state.json")["pending_notifications"], [])

        # 3rd round sends nothing
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=95))["repos"][0]["status"], "BLOCKED_SHA")
        self.assertEqual(len(self.api.telegram_calls), 2)

    def test_r3_pre_activate_oserror_treated_as_prepare_failed(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        cur_link = self.h.runtime_root / "current"
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2 manifest oserr")
        orig_atomic = cd.atomic_write_json

        def _fail_manifest_only(path, data, mode=0o600):
            if Path(path).name == ".jcv-release-manifest.json":
                raise OSError("No space left on device")
            return orig_atomic(path, data, mode=mode)

        with patch.object(cd, "atomic_write_json", _fail_manifest_only):
            r_err = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertTrue(r_err["ok"])
        self.assertEqual(r_err["repos"][0]["status"], "PREPARE_FAILED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertFalse((self.h.runtime_root / "releases" / v2).exists())
        st_err = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_err["components"]["svc-main"]["consecutive_failures"], 1)
        self.assertIn(v2, st_err["components"]["svc-main"]["blocked_shas"])
        self.assertNotIn(v2, st_err["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("No space left on device", self.api.telegram_calls[0]["payload"]["text"])

    def test_r3_post_deploy_staging_leftover_uses_pending_and_failure_reasons_redacted(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        cur_link = self.h.runtime_root / "current"
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        # Part A: Post-deploy staging cleanup failure with Telegram timeout -> pending flushed on NO_CHANGE next round
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2 staging pending")

        def _fail_stg_cleanup(staging_path: Path):
            return False, f"無法刪除暫存資料夾 (PermissionError)：{staging_path}"

        # v2 deploys (1st telegram call = DEPLOYED succeeds), then finally triggers LEFTOVER_STAGING_DIR (fails!)
        orig_dispatch = cd.dispatch_telegram
        def _fail_staging_tg(cfg, text):
            if "有殘留的暫存資料夾" in text:
                self.api.telegram_calls.append({"payload": {"text": text}, "failed": True})
                return False, "TIMEOUT"
            return orig_dispatch(cfg, text)

        with patch.object(cd, "_cleanup_staging_dir", _fail_stg_cleanup), patch.object(cd, "dispatch_telegram", _fail_staging_tg):
            r_v2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r_v2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v2)
        self.assertTrue((self.h.runtime_root / "releases" / v2).is_dir())
        st_v2 = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(len(st_v2["pending_notifications"]), 1)
        self.assertEqual(st_v2["pending_notifications"][0]["kind"], "LEFTOVER_STAGING_DIR")

        # Next round returns NO_CHANGE and flushes LEFTOVER_STAGING_DIR once
        self.api.telegram_calls.clear()
        r_nc = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r_nc["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("有殘留的暫存資料夾", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        self.assertEqual(cd.load_state(self.h.cd_root / "state.json")["pending_notifications"], [])

        # 3rd round sends nothing
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(len(self.api.telegram_calls), 1)

        # Part B: Failure reasons in blocked_shas, last_failure_reason, receipt, and Telegram are ALL redacted
        self.api.telegram_calls.clear()
        fake_gh = "ghp_FailureReasonRedactionSecret98765432"
        v3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3 secret fail")
        orig_run = cd.run_step_commands

        def _prep_secret_fail(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                return False, [{"phase": "prepare_release", "index": 0, "argv": [], "returncode": 2, "duration_sec": 0.5}], f"boom token={fake_gh}"
            return orig_run(cmds, bindings, **kw)

        with patch.object(cd, "run_step_commands", _prep_secret_fail):
            r_sec = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r_sec["repos"][0]["status"], "PREPARE_FAILED")
        self.assertEqual(cur_link.resolve().name, v2)
        self.assertFalse((self.h.runtime_root / "releases" / v3).exists())
        raw_state = (self.h.cd_root / "state.json").read_text(encoding="utf-8")
        raw_receipt = Path(r_sec["repos"][0]["receipt_path"]).read_text(encoding="utf-8")
        self.assertNotIn(fake_gh, raw_state)
        self.assertNotIn(fake_gh, raw_receipt)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertNotIn(fake_gh, self.api.telegram_calls[0]["payload"]["text"])
        st_sec = cd.load_state(self.h.cd_root / "state.json")
        self.assertIn("[REDACTED]", st_sec["components"]["svc-main"]["blocked_shas"][v3]["reason"])
        self.assertNotIn(v3, st_sec["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertIn("[REDACTED]", st_sec["components"]["svc-main"]["last_failure_reason"])

    def test_r2_github_unreachable_60m_notifies_once_across_all_three_stages(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        cur_link = self.h.runtime_root / "current"
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        # Stage 1: git_ls_remote fails across daily 22:20-00:20 Taipei blackout (excluded!)
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
        t_2125_tpe = datetime(2026, 12, 12, 13, 25, 0, tzinfo=timezone.utc)  # 21:25 TPE
        with patch.object(cd, "git_ls_remote", side_effect=cd.CdError("GIT_LS_REMOTE_FAILED", "ls-remote conn reset")):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t_2125_tpe)["repos"][0]["status"], "GIT_LS_REMOTE_FAILED")
            # 22:20 TPE = 55 non-blackout min
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t_2125_tpe + timedelta(minutes=55))["repos"][0]["status"], "GIT_LS_REMOTE_FAILED")
            # 00:20 TPE next day = still 55 non-blackout min (22:20-00:20 excluded)
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t_2125_tpe + timedelta(minutes=175))["repos"][0]["status"], "GIT_LS_REMOTE_FAILED")
            self.assertEqual(len(self.api.telegram_calls), 0)
            # 00:25 TPE = 60 non-blackout min -> notify ONCE
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t_2125_tpe + timedelta(minutes=180))["repos"][0]["status"], "GIT_LS_REMOTE_FAILED")
            self.assertEqual(len(self.api.telegram_calls), 1)
            msg1 = self.api.telegram_calls[0]["payload"]["text"]
            self.assertEqual(msg1.splitlines()[0], "看板 連不到 GitHub，有新版也裝不了")
            self.assertIn("ls-remote conn reset", msg1)
            # Next tick does not duplicate
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t_2125_tpe + timedelta(minutes=185))["repos"][0]["status"], "GIT_LS_REMOTE_FAILED")
            self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertFalse((self.h.runtime_root / "releases" / v2).exists())

        # Recover -> deploys v2 and resets tracker
        r_v2 = cd.run_once(self.h.registry, now_utc=t_2125_tpe + timedelta(minutes=190))
        self.assertEqual(r_v2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v2)
        st2 = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn("github_wait_tracker", st2["repos"]["qw2811569/demo"])

        # Stage 2: fetch_check_runs returns HTTP 403 -> notifies once at 60m, NEVER deploys without green CI
        self.api.telegram_calls.clear()
        v3 = self.h.commit_and_push({"app/ver.txt": "3"}, mark_green=False, message="feat: v3")
        t2 = t_2125_tpe + timedelta(minutes=240)
        with patch.object(cd, "fetch_check_runs", side_effect=cd.CdError("GITHUB_API_HTTP_ERROR", "GitHub API HTTP 403")):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t2)["repos"][0]["status"], "GITHUB_API_HTTP_ERROR")
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t2 + timedelta(minutes=59))["repos"][0]["status"], "GITHUB_API_HTTP_ERROR")
            self.assertEqual(len(self.api.telegram_calls), 0)
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t2 + timedelta(minutes=60))["repos"][0]["status"], "GITHUB_API_HTTP_ERROR")
            self.assertEqual(len(self.api.telegram_calls), 1)
            self.assertIn("連不到 GitHub，有新版也裝不了", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
            self.assertIn("HTTP 403", self.api.telegram_calls[0]["payload"]["text"])
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t2 + timedelta(minutes=65))["repos"][0]["status"], "GITHUB_API_HTTP_ERROR")
            self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertEqual(cur_link.resolve().name, v2)
        self.assertFalse((self.h.runtime_root / "releases" / v3).exists())

        # Recover with green CI -> deploys v3 and clears tracker
        self.h.set_ci(v3, "completed", "success", etag='"v3ok"')
        r_v3 = cd.run_once(self.h.registry, now_utc=t2 + timedelta(minutes=70))
        self.assertEqual(r_v3["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v3)
        self.assertNotIn("github_wait_tracker", cd.load_state(self.h.cd_root / "state.json")["repos"]["qw2811569/demo"])

        # Stage 3: ensure_bare_mirror_and_fetch fails -> notifies once at 60m, recovers cleanly
        self.api.telegram_calls.clear()
        v4 = self.h.commit_and_push({"app/ver.txt": "4"}, message="feat: v4")
        t3 = t2 + timedelta(minutes=120)
        with patch.object(cd, "ensure_bare_mirror_and_fetch", side_effect=cd.CdError("GIT_FETCH_FAILED", "fetch timeout")):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t3)["repos"][0]["status"], "GIT_FETCH_FAILED")
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t3 + timedelta(minutes=59))["repos"][0]["status"], "GIT_FETCH_FAILED")
            self.assertEqual(len(self.api.telegram_calls), 0)
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t3 + timedelta(minutes=60))["repos"][0]["status"], "GIT_FETCH_FAILED")
            self.assertEqual(len(self.api.telegram_calls), 1)
            self.assertIn("fetch timeout", self.api.telegram_calls[0]["payload"]["text"])
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t3 + timedelta(minutes=65))["repos"][0]["status"], "GIT_FETCH_FAILED")
            self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertEqual(cur_link.resolve().name, v3)
        self.assertFalse((self.h.runtime_root / "releases" / v4).exists())

        r_v4 = cd.run_once(self.h.registry, now_utc=t3 + timedelta(minutes=70))
        self.assertEqual(r_v4["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v4)
        self.assertNotIn("github_wait_tracker", cd.load_state(self.h.cd_root / "state.json")["repos"]["qw2811569/demo"])

    def test_r2_cleanup_failure_reported_in_failure_notice_and_staging_leftover_blocks_new_staging(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        cur_link = self.h.runtime_root / "current"
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v1)
        orig_run = cd.run_step_commands

        def _reset_comp_state() -> None:
            st = cd.load_state(self.h.cd_root / "state.json")
            st["components"]["svc-main"]["consecutive_failures"] = 0
            st["components"]["svc-main"]["paused"] = False
            st["components"]["svc-main"]["pause_reason"] = None
            st["components"]["svc-main"]["paused_at_utc"] = None
            cd.atomic_write_json(self.h.cd_root / "state.json", st, mode=0o600)

        def _fail_cleanup(rel_dir, *_args, **_kw):
            return False, f"無法刪除版本資料夾 (PermissionError)：{rel_dir}"

        # Part A1: 3rd pre-activate timeout with cleanup failure
        self.api.telegram_calls.clear()
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2 timeout")

        def _prep_timeout(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                Path(bindings["release_dir"]).mkdir(parents=True, exist_ok=True)
                return False, [{"phase": "prepare_release", "index": 0, "argv": [], "returncode": None, "duration_sec": 120.0, "error": "TIMEOUT"}], "prepare_release[0] timed out"
            return orig_run(cmds, bindings, **kw)

        with patch.object(cd, "run_step_commands", _prep_timeout):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "WAIT_BUSY")
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "WAIT_BUSY")
            with patch.object(cd, "_cleanup_release_dir", _fail_cleanup):
                r_t3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]
        self.assertEqual(r_t3["status"], "PREPARE_FAILED")
        self.assertTrue((self.h.runtime_root / "releases" / v2).is_dir())
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn(str(self.h.runtime_root / "releases" / v2), self.api.telegram_calls[0]["payload"]["text"])
        self.assertIn(v2, cd.load_state(self.h.cd_root / "state.json")["components"]["svc-main"]["blocked_shas"])
        shutil.rmtree(str(self.h.runtime_root / "releases" / v2), ignore_errors=True)
        _reset_comp_state()

        # Part A2: general prepare_release failure with cleanup failure
        self.api.telegram_calls.clear()
        v3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3 prep fail")

        def _prep_fail(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                Path(bindings["release_dir"]).mkdir(parents=True, exist_ok=True)
                return False, [{"phase": "prepare_release", "index": 0, "argv": [], "returncode": 2, "duration_sec": 1.0}], "prepare_release[0] exited with 2"
            return orig_run(cmds, bindings, **kw)

        with patch.object(cd, "run_step_commands", _prep_fail), patch.object(cd, "_cleanup_release_dir", _fail_cleanup):
            r_p = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))["repos"][0]
        self.assertEqual(r_p["status"], "PREPARE_FAILED")
        self.assertTrue((self.h.runtime_root / "releases" / v3).is_dir())
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn(str(self.h.runtime_root / "releases" / v3), self.api.telegram_calls[0]["payload"]["text"])
        self.assertIn(v3, cd.load_state(self.h.cd_root / "state.json")["components"]["svc-main"]["blocked_shas"])
        shutil.rmtree(str(self.h.runtime_root / "releases" / v3), ignore_errors=True)
        _reset_comp_state()

        # Part A3: VERIFY_FAILED with cleanup failure
        self.api.telegram_calls.clear()
        v4 = self.h.commit_and_push({"app/ver.txt": "4"}, message="feat: v4 verify fail")
        with patch.object(cd, "verify_sha256sums", return_value=(False, "checksum mismatch")), patch.object(cd, "_cleanup_release_dir", _fail_cleanup):
            r_v = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))["repos"][0]
        self.assertEqual(r_v["status"], "VERIFY_FAILED")
        self.assertTrue((self.h.runtime_root / "releases" / v4).is_dir())
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn(str(self.h.runtime_root / "releases" / v4), self.api.telegram_calls[0]["payload"]["text"])
        self.assertIn(v4, cd.load_state(self.h.cd_root / "state.json")["components"]["svc-main"]["blocked_shas"])
        shutil.rmtree(str(self.h.runtime_root / "releases" / v4), ignore_errors=True)
        _reset_comp_state()

        # Part B: staging cleanup failure notifies once and prevents new staging dirs for same SHA
        self.api.telegram_calls.clear()
        act_mode = self.root / "stg_act_mode.txt"
        act_mode.write_text("busy", encoding="utf-8")
        stg_act = self.root / "stg_act.py"
        stg_act.write_text(
            "import os, sys\n"
            "from pathlib import Path\n"
            "mode = Path(sys.argv[1]).read_text().strip()\n"
            "target, link = Path(sys.argv[2]), Path(sys.argv[3])\n"
            "if mode == 'busy':\n"
            "    print('busy now', file=sys.stderr)\n"
            "    sys.exit(75)\n"
            "tmp = link.with_name('.tmp_link')\n"
            "if tmp.is_symlink() or tmp.exists(): tmp.unlink()\n"
            "os.symlink(str(target), str(tmp))\n"
            "os.replace(str(tmp), str(link))\n",
            encoding="utf-8",
        )
        c_stg = self.h.default_contract()
        c_stg["components"][0]["activate"] = [[sys.executable, str(stg_act), str(act_mode), "{release_dir}", "{current_link}"]]
        v_stg = self.h.commit_and_push({"app/ver.txt": "5"}, contract=c_stg, message="feat: v5 staging")
        new_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", new_hash, now_utc=SAFE_NOW + timedelta(minutes=29))

        def _fail_staging_cleanup(staging_path: Path):
            return False, f"無法刪除暫存資料夾 (PermissionError)：{staging_path}"

        with patch.object(cd, "_cleanup_staging_dir", _fail_staging_cleanup):
            r_s1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))["repos"][0]
        self.assertEqual(r_s1["status"], "WAIT_BUSY")
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertFalse((self.h.runtime_root / "releases" / v_stg).exists())
        stg_dir = self.h.cd_root / "staging"
        stg_entries_1 = list(stg_dir.iterdir())
        self.assertEqual(len(stg_entries_1), 1)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertEqual(self.api.telegram_calls[0]["payload"]["text"].splitlines()[0], "看板 有殘留的暫存資料夾，要人看")
        st_s1 = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_s1["components"]["svc-main"]["leftover_staging"]["sha"], v_stg)
        self.assertEqual(st_s1["components"]["svc-main"]["leftover_staging"]["path"], str(stg_entries_1[0]))

        # Round 2 sees leftover staging -> refuses to create a second staging dir, no duplicate notice
        r_s2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=35))["repos"][0]
        self.assertEqual(r_s2["status"], "STAGING_CLEANUP_FAILED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertEqual(list(stg_dir.iterdir()), stg_entries_1)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertEqual(cd.load_state(self.h.cd_root / "state.json")["components"]["svc-main"]["consecutive_failures"], 0)

        # Human removes leftover staging dir and system becomes free -> Round 3 deploys cleanly
        shutil.rmtree(str(stg_entries_1[0]))
        act_mode.write_text("ok", encoding="utf-8")
        r_s3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=40))["repos"][0]
        self.assertEqual(r_s3["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v_stg)
        self.assertTrue((self.h.runtime_root / "releases" / v_stg).is_dir())
        self.assertEqual(list(stg_dir.iterdir()), [])
        self.assertNotIn("leftover_staging", cd.load_state(self.h.cd_root / "state.json")["components"]["svc-main"])

    def test_r2_load_state_trims_legacy_ci_cache_for_disabled_and_no_change_repos(self) -> None:
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        cur_link = self.h.runtime_root / "current"
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        legacy_secret = "ghp_LegacyCacheSecretValue1234567890"
        fat_run = {
            "id": 99,
            "name": "ci/test",
            "status": "completed",
            "conclusion": "success",
            "started_at": "2026-12-12T01:00:00Z",
            "completed_at": "2026-12-12T01:01:00Z",
            "html_url": "https://example.invalid/run/99",
            "output": {"title": "debug", "text": f"token={legacy_secret}"},
        }
        state_path = self.h.cd_root / "state.json"
        st = cd.load_state(state_path)
        st["repos"]["qw2811569/demo"]["ci_cache"] = {"sha": v1, "etag": '"fat1"', "check_runs": [dict(fat_run)]}
        st["repos"]["qw2811569/disabled-repo"] = {
            "last_completed_sha": v1,
            "ci_cache": {"sha": v1, "etag": '"fat2"', "check_runs": [dict(fat_run)]},
        }
        cd.atomic_write_json(state_path, st, mode=0o600)

        reg = json.loads(json.dumps(self.h.registry))
        reg["repos"].append(
            {
                "repo": "qw2811569/disabled-repo",
                "display_name": "停用庫",
                "git_url": str(self.h.remote),
                "release_branch": "main",
                "enabled": False,
                "allowed_runtime_roots": [str(self.h.runtime_root)],
                "allowed_lock_roots": [str(self.h.ssd_root / "locks")],
            }
        )

        # load_state trims BOTH repos immediately
        loaded = cd.load_state(state_path)
        expected_keys = {"id", "name", "status", "conclusion", "started_at", "completed_at"}
        for rname in ("qw2811569/demo", "qw2811569/disabled-repo"):
            cached = loaded["repos"][rname]["ci_cache"]["check_runs"][0]
            self.assertEqual(set(cached.keys()), expected_keys)
            self.assertNotIn("output", cached)
            self.assertNotIn("html_url", cached)

        # run_once persists the trimmed cache even on NO_CHANGE and disabled repos
        res = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(res["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(self.api.telegram_calls, [])
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertTrue((self.h.runtime_root / "releases" / v1).is_dir())
        raw_after = state_path.read_text(encoding="utf-8")
        self.assertNotIn(legacy_secret, raw_after)
        self.assertNotIn('"output"', raw_after)
        self.assertNotIn('"html_url"', raw_after)

    def test_r4_preflight_ok_then_save_fail_3_rounds_and_pending_pop_before_send(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        cur_link = self.h.runtime_root / "current"
        state_path = self.h.cd_root / "state.json"
        marker_path = self.h.cd_root / "receipts" / "state-save-alert.json"
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        # Subcase A: seeded pending notification + "1st state.json save OK, 2nd+ fail" across 3 rounds
        st = cd.load_state(state_path)
        cd._enqueue_pending_notification(
            st,
            repo="qw2811569/demo",
            sha=v1,
            kind="SEEDED",
            text="看板 待送去重測試",
            now_utc=SAFE_NOW,
        )
        cd.atomic_write_json(state_path, st, mode=0o600)
        orig_atomic = cd.atomic_write_json
        calls_in_round = {"n": 0}

        def _fail_second_save(path, data, mode=0o600):
            if Path(path).name == "state.json":
                calls_in_round["n"] += 1
                if calls_in_round["n"] >= 2:
                    raise OSError("disk read-only after preflight")
            return orig_atomic(path, data, mode=mode)

        with patch.object(cd, "atomic_write_json", _fail_second_save), redirect_stderr(io.StringIO()):
            for idx in range(3):
                calls_in_round["n"] = 0
                rr = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5 + idx * 5))
                self.assertFalse(rr["ok"])
                self.assertEqual(rr["status"], "STATE_SAVE_FAILED")
                self.assertTrue(marker_path.is_file())
        self.assertEqual(cur_link.resolve().name, v1)
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("記錄存不進去，本輪暫停換版", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])
        self.assertEqual(len(cd.load_state(state_path)["pending_notifications"]), 1)

        # Round 4 recovers: flushes pending ONCE and clears state-save-alert.json; Round 5 sends 0
        self.api.telegram_calls.clear()
        r_ok4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.assertTrue(r_ok4["ok"])
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("看板 待送去重測試", self.api.telegram_calls[0]["payload"]["text"])
        self.assertEqual(cd.load_state(state_path)["pending_notifications"], [])
        self.assertFalse(marker_path.exists())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(len(self.api.telegram_calls), 1)

        # Subcase B: v2 deploys, then post-deploy save fails for 3 rounds -> 1 alert stating 已經裝好 <v2[:12]>，記錄沒存到
        self.api.telegram_calls.clear()
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
        with patch.object(cd, "atomic_write_json", _fail_second_save), redirect_stderr(io.StringIO()):
            for idx in range(3):
                calls_in_round["n"] = 0
                rr = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=35 + idx * 5))
                self.assertFalse(rr["ok"])
                self.assertEqual(rr["status"], "STATE_SAVE_FAILED")
                self.assertTrue(marker_path.is_file())
        self.assertEqual(cur_link.resolve().name, v2)
        self.assertTrue((self.h.runtime_root / "releases" / v2).is_dir())
        self.assertEqual(len(self.api.telegram_calls), 1)
        alert_txt = self.api.telegram_calls[0]["payload"]["text"]
        self.assertIn(f"看板 已經裝好 {v2[:12]}，記錄沒存到", alert_txt)
        self.assertEqual(cd.load_state(state_path)["components"]["svc-main"]["current_sha"], v1)

        # Recovery reconciles v2 and clears state-save-alert.json
        r_rec = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=55))
        self.assertTrue(r_rec["ok"])
        self.assertEqual(r_rec["repos"][0]["status"], "RECONCILED")
        self.assertEqual(cd.load_state(state_path)["components"]["svc-main"]["current_sha"], v2)
        self.assertFalse(marker_path.exists())

    def test_r4_git_archive_timeout_4_rounds_then_deploy_and_walk_oserror(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        cur_link = self.h.runtime_root / "current"
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        # Part A: 4 consecutive git archive timeouts spanning 60m -> all WAIT_BUSY, 1 long-wait alert, 5th deploys
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
        with patch.object(cd, "export_clean_source", side_effect=cd.CdError("GIT_ARCHIVE_FAILED", "source export timed out after 600s")):
            for mins in (5, 25, 45, 65):
                rr = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=mins))
                self.assertEqual(rr["repos"][0]["status"], "WAIT_BUSY")
                self.assertEqual(cur_link.resolve().name, v1)
                self.assertFalse((self.h.runtime_root / "releases" / v2).exists())
        st_busy = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_busy["components"]["svc-main"]["consecutive_failures"], 0)
        self.assertNotIn(v2, st_busy["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("等超過 60 分鐘", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])

        r5 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=70))
        self.assertEqual(r5["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v2)
        self.assertTrue((self.h.runtime_root / "releases" / v2).is_dir())

        # Part B: os.walk onerror raises PermissionError -> PREPARE_FAILED, release cleaned up, notified once
        self.api.telegram_calls.clear()
        v3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3 walk err")

        def _walk_with_err(top, followlinks=False, onerror=None):
            if onerror is not None:
                onerror(PermissionError("unreadable dir"))
            return iter(())

        with patch.object(cd.os, "walk", _walk_with_err):
            r_walk = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=75))
        self.assertTrue(r_walk["ok"])
        self.assertEqual(r_walk["repos"][0]["status"], "PREPARE_FAILED")
        self.assertEqual(cur_link.resolve().name, v2)
        self.assertFalse((self.h.runtime_root / "releases" / v3).exists())
        st_w = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_w["components"]["svc-main"]["consecutive_failures"], 1)
        self.assertIn(v3, st_w["components"]["svc-main"]["blocked_shas"])
        self.assertNotIn(v3, st_w["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertEqual(len(self.api.telegram_calls), 1)

    def test_r4_external_lock_files_wait_busy_60m_then_deploy(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        cur_link = self.h.runtime_root / "current"
        lock_file = self.root / "runtime" / "external.lock"
        lock_file.write_text("", encoding="utf-8")
        c = self.h.default_contract()
        c["components"][0]["lock_files"] = [str(lock_file)]
        v1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="feat: v1",
        )
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v1)
        self.api.telegram_calls.clear()

        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2 locked")
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for mins in (5, 35, 64, 65, 70):
                rr = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=mins))
                self.assertEqual(rr["repos"][0]["status"], "WAIT_BUSY")
                self.assertIn("外部鎖定忙碌中", rr["repos"][0]["detail"])
                self.assertEqual(cur_link.resolve().name, v1)
                self.assertFalse((self.h.runtime_root / "releases" / v2).exists())
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        st_l = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_l["components"]["svc-main"]["consecutive_failures"], 0)
        self.assertNotIn(v2, st_l["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("等超過 60 分鐘", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])

        r_ok = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=75))
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cur_link.resolve().name, v2)
        self.assertTrue((self.h.runtime_root / "releases" / v2).is_dir())

    def _make_dual_branch_setup(self, *, both_with_id: bool = False):
        """Set up a single bare remote with two branches sharing one mirror."""
        branch_a = "main"
        branch_b = "base/feed"
        rt_a = self.h.ssd_root / "svc-a"
        rt_b = self.h.ssd_root / "svc-b"
        work_b = self.root / "work-b"
        subprocess.run(["git", "-C", str(self.h.work), "checkout", "-B", branch_a], check=True, capture_output=True)
        entry_a = {
            "repo": "qw2811569/demo",
            "display_name": "主線",
            "release_branch": branch_a,
            "git_url": str(self.h.remote),
            "allowed_runtime_roots": [str(rt_a)],
            "allowed_lock_roots": [str(self.h.ssd_root), str(self.root)],
            "enabled": True,
        }
        if both_with_id:
            entry_a["id"] = "demo-main"
        entry_b = {
            "id": "demo-feed",
            "repo": "qw2811569/demo",
            "display_name": "放料",
            "release_branch": branch_b,
            "git_url": str(self.h.remote),
            "allowed_runtime_roots": [str(rt_b)],
            "allowed_lock_roots": [str(self.h.ssd_root), str(self.root)],
            "enabled": True,
        }
        reg = json.loads(json.dumps(self.h.registry))
        reg["repos"] = [entry_a, entry_b]

        def _contract_for(branch: str, comp_id: str, rt: Path) -> dict:
            c = self.h.default_contract()
            c["release_branch"] = branch
            c["components"][0]["id"] = comp_id
            c["components"][0]["runtime_root"] = str(rt)
            return c

        def _commit_branch(work_dir: Path, branch: str, files: dict[str, str], *, message: str = "update", contract: dict | None = None, mark_green: bool = True) -> str:
            if not work_dir.exists():
                subprocess.run(["git", "clone", str(self.h.remote), str(work_dir)], check=True, capture_output=True)
                subprocess.run(["git", "-C", str(work_dir), "config", "user.email", "test@jcv.invalid"], check=True, capture_output=True)
                subprocess.run(["git", "-C", str(work_dir), "config", "user.name", "CD Test"], check=True, capture_output=True)
                subprocess.run(["git", "-C", str(work_dir), "checkout", "--orphan", branch], check=True, capture_output=True)
                subprocess.run(["git", "-C", str(work_dir), "rm", "-rf", "."], check=False, capture_output=True)
            else:
                has_branch = subprocess.run(
                    ["git", "-C", str(work_dir), "rev-parse", "--verify", f"refs/heads/{branch}"],
                    capture_output=True,
                ).returncode == 0
                subprocess.run(
                    ["git", "-C", str(work_dir), "checkout", branch] if has_branch else ["git", "-C", str(work_dir), "checkout", "-B", branch],
                    check=True,
                    capture_output=True,
                )
            if contract is not None:
                files = dict(files)
                files["deploy/cd.json"] = json.dumps(contract, indent=2)
            for rel, content in files.items():
                full = work_dir / rel
                full.parent.mkdir(parents=True, exist_ok=True)
                full.write_text(content, encoding="utf-8")
            subprocess.run(["git", "-C", str(work_dir), "add", "."], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(work_dir), "commit", "-m", message], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(work_dir), "push", "origin", branch], check=True, capture_output=True)
            sha = subprocess.run(
                ["git", "-C", str(work_dir), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if mark_green:
                self.h.set_ci(sha, "completed", "success")
            return sha

        return reg, rt_a, rt_b, work_b, branch_a, branch_b, _contract_for, _commit_branch

    def test_jo74_registry_validation_and_contract_branch_matching(self) -> None:
        base_entry = {
            "repo": "qw2811569/demo",
            "display_name": "主線",
            "release_branch": "main",
            "git_url": str(self.h.remote),
            "allowed_runtime_roots": [str(self.h.ssd_root / "svc-a")],
            "allowed_lock_roots": [str(self.h.ssd_root)],
            "enabled": False,
        }

        def _make_reg(entries: list[dict]) -> dict:
            r = json.loads(json.dumps(self.h.registry))
            r["repos"] = entries
            return r

        # Valid: one unkeyed + one keyed on different branches
        entry_b = dict(
            base_entry,
            id="podcast-drive-feed",
            display_name="放料",
            release_branch="base/feed",
            allowed_runtime_roots=[str(self.h.ssd_root / "svc-b")],
        )
        self.assertEqual(vc.validate_registry(_make_reg([base_entry, entry_b])), [])

        # Valid id edge cases
        for good_id in ("a", "0-abc-9", "a" * 64):
            with self.subTest(good_id=good_id):
                self.assertEqual(vc.validate_registry(_make_reg([dict(entry_b, id=good_id)])), [])

        # Reject duplicate registry keys (same id)
        dup_id = _make_reg([dict(base_entry, id="same-id"), dict(entry_b, id="same-id")])
        self.assertTrue(any("duplicate" in e for e in vc.validate_registry(dup_id)))

        # Reject duplicate (repo, release_branch) even with different ids
        dup_pair = _make_reg([dict(base_entry, id="id-a"), dict(base_entry, id="id-b")])
        self.assertTrue(any("repo+release_branch" in e for e in vc.validate_registry(dup_pair)))

        # Reject two entries for same repo both omitting id
        two_no_id = _make_reg([base_entry, dict(base_entry, release_branch="base/feed")])
        self.assertTrue(vc.validate_registry(two_no_id))

        # Reject invalid id formats (including explicit JSON null)
        for bad_id in (None, "", "-bad", "Upper", "bad_underscore", "owner/name", "a" * 65, 123, True, "bad.dot", "a b"):
            with self.subTest(bad_id=bad_id):
                errs = vc.validate_registry(_make_reg([dict(entry_b, id=bad_id)]))
                self.assertTrue(errs, f"expected rejection for id={bad_id!r}")

        # validate_contract matches the entry for the contract's release_branch
        multi_reg = _make_reg([base_entry, entry_b])
        c_a = self.h.default_contract()
        c_a["release_branch"] = "main"
        c_a["components"][0]["runtime_root"] = str(self.h.ssd_root / "svc-a")
        self.assertEqual(vc.validate_contract(c_a, registry=multi_reg), [])

        c_b = self.h.default_contract()
        c_b["release_branch"] = "base/feed"
        c_b["components"][0]["runtime_root"] = str(self.h.ssd_root / "svc-b")
        self.assertEqual(vc.validate_contract(c_b, registry=multi_reg), [])

        c_b_wrong_root = self.h.default_contract()
        c_b_wrong_root["release_branch"] = "base/feed"
        c_b_wrong_root["components"][0]["runtime_root"] = str(self.h.ssd_root / "svc-a")
        wrong_errs = vc.validate_contract(c_b_wrong_root, registry=multi_reg)
        self.assertTrue(any("outside allowed_runtime_roots" in e for e in wrong_errs), wrong_errs)

    def test_jo74_same_repo_two_branches_isolated_state_mirror_and_collision(self) -> None:
        reg, rt_a, rt_b, work_b, branch_a, branch_b, contract_for, commit_branch = self._make_dual_branch_setup()
        sha_a1 = commit_branch(
            self.h.work,
            branch_a,
            {"app/branch.txt": "main-v1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            message="main v1",
            contract=contract_for(branch_a, "svc-a", rt_a),
        )
        sha_b1 = commit_branch(
            work_b,
            branch_b,
            {"app/branch.txt": "feed-v1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            message="feed v1",
            contract=contract_for(branch_b, "svc-b", rt_b),
        )

        # Tick 1 deploys A, defers B; Tick 2 deploys B while A is NO_CHANGE
        r1 = cd.run_once(reg, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["repo"], "qw2811569/demo")
        self.assertNotIn("id", r1["repos"][0])
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r1["repos"][1]["repo"], "qw2811569/demo")
        self.assertEqual(r1["repos"][1]["id"], "demo-feed")
        self.assertEqual(r1["repos"][1]["status"], "DEFERRED_SINGLE_COMPONENT_LIMIT")

        r2 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r2["repos"][0]["status"], "NO_CHANGE")
        self.assertNotIn("id", r2["repos"][0])
        self.assertEqual(r2["repos"][1]["status"], "DEPLOYED")
        self.assertEqual(r2["repos"][1]["id"], "demo-feed")

        # Shared single bare mirror with both branch refs
        mirrors_dir = self.h.cd_root / "mirrors"
        self.assertEqual([p.name for p in mirrors_dir.iterdir()], ["qw2811569__demo.git"])
        refs_out = subprocess.run(
            ["git", "-C", str(mirrors_dir / "qw2811569__demo.git"), "for-each-ref", "--format=%(refname)", "refs/remotes/cd"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
        self.assertIn(f"refs/remotes/cd/{branch_a}", refs_out)
        self.assertIn(f"refs/remotes/cd/{branch_b}", refs_out)

        # Both branches deployed their own files
        self.assertEqual((rt_a / "current" / "app" / "branch.txt").read_text(encoding="utf-8"), "main-v1")
        self.assertEqual((rt_b / "current" / "app" / "branch.txt").read_text(encoding="utf-8"), "feed-v1")

        # Receipts: A omits registry_id, B records registry_id == "demo-feed"
        rec_a = json.loads(Path(r1["repos"][0]["receipt_path"]).read_text(encoding="utf-8"))
        rec_b = json.loads(Path(r2["repos"][1]["receipt_path"]).read_text(encoding="utf-8"))
        self.assertNotIn("registry_id", rec_a)
        self.assertEqual(rec_b["registry_id"], "demo-feed")
        self.assertEqual(rec_b["repo"], "qw2811569/demo")

        # State isolation
        st1 = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st1["repos"]["qw2811569/demo"]["last_completed_sha"], sha_a1)
        self.assertEqual(st1["repos"]["demo-feed"]["last_completed_sha"], sha_b1)
        self.assertEqual(st1["components"]["svc-a"]["repo"], "qw2811569/demo")
        self.assertEqual(st1["components"]["svc-b"]["repo"], "demo-feed")

        # Branch A fails twice (blocked + paused); Branch B still deploys normally
        sha_a_fail1 = commit_branch(self.h.work, branch_a, {"app/preflight_noop.txt": "fail", "app/branch.txt": "main-bad1"}, message="main bad1")
        sha_b2 = commit_branch(work_b, branch_b, {"app/branch.txt": "feed-v2"}, message="feed v2")
        self.h.set_ci(sha_b2, "completed", "success", etag='"feed-v2-etag"')

        r3 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r3["repos"][0]["status"], "PREFLIGHT_FAILED")
        self.assertEqual(r3["repos"][1]["status"], "DEPLOYED")
        self.assertEqual((rt_b / "current" / "app" / "branch.txt").read_text(encoding="utf-8"), "feed-v2")

        sha_a_fail2 = commit_branch(self.h.work, branch_a, {"app/preflight_noop.txt": "fail", "app/branch.txt": "main-bad2"}, message="main bad2")
        sha_b3 = commit_branch(work_b, branch_b, {"app/branch.txt": "feed-v3"}, message="feed v3")
        r4 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(r4["repos"][0]["status"], "PAUSED")
        self.assertEqual(r4["repos"][1]["status"], "DEPLOYED")
        self.assertEqual((rt_b / "current" / "app" / "branch.txt").read_text(encoding="utf-8"), "feed-v3")

        st2 = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st2["repos"]["qw2811569/demo"]["last_completed_sha"], sha_a1)
        self.assertIn(sha_a_fail1, st2["components"]["svc-a"]["blocked_shas"])
        self.assertIn(sha_a_fail2, st2["components"]["svc-a"]["blocked_shas"])
        self.assertEqual(st2["repos"]["qw2811569/demo"]["blocked_shas"], {})
        self.assertTrue(st2["components"]["svc-a"]["paused"])
        self.assertEqual(st2["repos"]["demo-feed"]["last_completed_sha"], sha_b3)
        self.assertEqual(st2["repos"]["demo-feed"]["blocked_shas"], {})
        self.assertEqual(st2["repos"]["demo-feed"]["ci_cache"]["sha"], sha_b3)
        self.assertNotEqual(
            st2["repos"]["qw2811569/demo"]["ci_cache"]["sha"],
            st2["repos"]["demo-feed"]["ci_cache"]["sha"],
        )

        # Component ownership collision: Branch B trying to claim svc-a is refused
        collide_contract = contract_for(branch_b, "svc-a", rt_b)
        commit_branch(work_b, branch_b, {"app/branch.txt": "feed-collide"}, message="feed collide", contract=collide_contract)
        collide_hash = cd.hashlib.sha256((work_b / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(reg, "demo-feed", collide_hash, now_utc=SAFE_NOW + timedelta(minutes=16))
        r5 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=17))
        self.assertEqual(r5["repos"][1]["status"], "COMPONENT_ID_COLLISION")
        st3 = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st3["components"]["svc-a"]["repo"], "qw2811569/demo")

        # adopt_component also refuses claiming Branch A's component under demo-feed
        reg_disabled = json.loads(json.dumps(reg))
        for item in reg_disabled["repos"]:
            item["enabled"] = False
        with self.assertRaises(cd.CdError) as ctx:
            cd.adopt_component(reg_disabled, repo="demo-feed", component_id="svc-a", sha=sha_b3, apply=True, runtime_root=str(rt_b))
        self.assertEqual(ctx.exception.code, "COMPONENT_ID_COLLISION")

    def test_jo74_dual_branch_pending_notifications_do_not_cancel_each_other(self) -> None:
        reg, _rt_a, _rt_b, _work_b, branch_a, branch_b, _contract_for, commit_branch = self._make_dual_branch_setup()
        # Both branches point to the exact same commit SHA with an invalid deploy/cd.json
        shared_sha = commit_branch(
            self.h.work,
            branch_a,
            {"deploy/cd.json": "{broken"},
            message="broken contract",
        )
        subprocess.run(["git", "-C", str(self.h.work), "push", "origin", f"{shared_sha}:refs/heads/{branch_b}"], check=True, capture_output=True)

        # Fail Telegram delivery on tick 1 -> both branches enqueue pending notifications
        with patch.object(cd, "dispatch_telegram", return_value=(False, "HTTP_500")):
            r1 = cd.run_once(reg, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "CONTRACT_INVALID")
        self.assertEqual(r1["repos"][1]["status"], "CONTRACT_INVALID")

        st1 = cd.load_state(self.h.cd_root / "state.json")
        pending = st1.get("pending_notifications", [])
        self.assertEqual(len(pending), 2, pending)
        self.assertEqual({item["repo"] for item in pending}, {"qw2811569/demo", "demo-feed"})
        self.assertEqual({item["sha"] for item in pending}, {shared_sha})
        self.assertEqual({item["kind"] for item in pending}, {"CONTRACT_INVALID"})

        # Removing one branch's pending notification must leave the other intact
        st_copy = json.loads(json.dumps(st1))
        self.assertTrue(cd._remove_pending_notification(st_copy, repo="qw2811569/demo", sha=shared_sha, kind="CONTRACT_INVALID"))
        self.assertEqual(len(st_copy["pending_notifications"]), 1)
        self.assertEqual(st_copy["pending_notifications"][0]["repo"], "demo-feed")

        # Tick 2 with Telegram working delivers both notifications and clears pending list
        self.api.telegram_calls.clear()
        r2 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertTrue(r2["ok"])
        sent_titles = [call["payload"]["text"].splitlines()[0] for call in self.api.telegram_calls]
        self.assertEqual(len(sent_titles), 2, sent_titles)
        self.assertTrue(any(t.startswith("主線 ") for t in sent_titles), sent_titles)
        self.assertTrue(any(t.startswith("放料 ") for t in sent_titles), sent_titles)
        st2 = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st2.get("pending_notifications", []), [])

    def test_jo74_cli_repo_arg_approve_contract_approve_gate_and_adopt(self) -> None:
        reg, rt_a, rt_b, _work_b, _branch_a, _branch_b, _contract_for, _commit_branch = self._make_dual_branch_setup()
        reg_disabled = json.loads(json.dumps(reg))
        for item in reg_disabled["repos"]:
            item["enabled"] = False
        sha_a = _commit_branch(self.h.work, _branch_a, {"app/branch.txt": "main"}, message="main gate")
        sha_b = _commit_branch(_work_b, _branch_b, {"app/branch.txt": "feed"}, message="feed gate")
        mirror_dir = self.h.cd_root / "mirrors" / "qw2811569__demo.git"
        cd.ensure_bare_mirror_and_fetch(mirror_dir, str(self.h.remote), _branch_a, sha_a)
        cd.ensure_bare_mirror_and_fetch(mirror_dir, str(self.h.remote), _branch_b, sha_b)
        hash_a = "1" * 64
        hash_b = "2" * 64
        for rt, sha in ((rt_a, sha_a), (rt_b, sha_b)):
            rel = rt / "releases" / sha
            rel.mkdir(parents=True, exist_ok=True)
            os.symlink(str(rel), str(rt / "current"))

        # approve_contract targets only the requested key
        res_ca = cd.approve_contract(reg_disabled, "qw2811569/demo", hash_a, now_utc=SAFE_NOW)
        self.assertEqual(res_ca["repo"], "qw2811569/demo")
        self.assertNotIn("id", res_ca)
        res_cb = cd.approve_contract(reg_disabled, "demo-feed", hash_b, now_utc=SAFE_NOW)
        self.assertEqual(res_cb["repo"], "qw2811569/demo")
        self.assertEqual(res_cb["id"], "demo-feed")
        st_c = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_c["repos"]["qw2811569/demo"]["approved_contract_sha256"], hash_a)
        self.assertEqual(st_c["repos"]["demo-feed"]["approved_contract_sha256"], hash_b)

        # approve_gate targets only the requested key
        res_ga = cd.approve_gate(reg_disabled, "qw2811569/demo", sha_a, now_utc=SAFE_NOW)
        self.assertNotIn("id", res_ga)
        res_gb = cd.approve_gate(reg_disabled, "demo-feed", sha_b, now_utc=SAFE_NOW)
        self.assertEqual(res_gb["id"], "demo-feed")
        st_g = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_g["repos"]["qw2811569/demo"]["approved_gate_sha"], sha_a)
        self.assertEqual(st_g["repos"]["demo-feed"]["approved_gate_sha"], sha_b)

        # adopt_component targets only the requested key
        res_aa = cd.adopt_component(reg_disabled, repo="qw2811569/demo", component_id="svc-a", sha=sha_a, only_component=True, apply=True, runtime_root=str(rt_a), now_utc=SAFE_NOW)
        self.assertNotIn("id", res_aa)
        res_ab = cd.adopt_component(reg_disabled, repo="demo-feed", component_id="svc-b", sha=sha_b, only_component=True, apply=True, runtime_root=str(rt_b), now_utc=SAFE_NOW)
        self.assertEqual(res_ab["id"], "demo-feed")
        st_a = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_a["repos"]["qw2811569/demo"]["last_completed_sha"], sha_a)
        self.assertEqual(st_a["repos"]["demo-feed"]["last_completed_sha"], sha_b)
        self.assertEqual(st_a["components"]["svc-a"]["repo"], "qw2811569/demo")
        self.assertEqual(st_a["components"]["svc-b"]["repo"], "demo-feed")

        # When EVERY entry for repo has an id, passing bare repo name is rejected with available ids and leaves state.json untouched
        reg_all_id = json.loads(json.dumps(reg_disabled))
        reg_all_id["repos"][0]["id"] = "demo-main"
        state_path = self.h.cd_root / "state.json"
        orig_bytes = state_path.read_bytes()
        for fn in (
            lambda: cd.approve_contract(reg_all_id, "qw2811569/demo", "3" * 64, now_utc=SAFE_NOW),
            lambda: cd.approve_gate(reg_all_id, "qw2811569/demo", "c" * 40, now_utc=SAFE_NOW),
            lambda: cd.adopt_component(reg_all_id, repo="qw2811569/demo", component_id="svc-c", sha=sha_a, only_component=True, apply=True, runtime_root=str(rt_a), now_utc=SAFE_NOW),
        ):
            with self.assertRaises(cd.CdError) as ctx:
                fn()
            self.assertIn("demo-main", ctx.exception.detail)
            self.assertIn("demo-feed", ctx.exception.detail)
            self.assertEqual(state_path.read_bytes(), orig_bytes)

    def test_jo74_no_id_backward_compatibility(self) -> None:
        # Full snapshot comparison for no-id registry entries across deploy, NO_CHANGE,
        # silent preflight failure, and output-bearing failure while Telegram is down.
        # Excluded fields (explicitly listed):
        # - duration_sec (timing)
        # - free_gib (disk space)
        # - receipt filename timestamp & random suffix
        # - staging dir random hex suffix
        # - pending_notifications[].text ONLY when the failing step emitted output (new JO-74 suffix)
        import re as _re

        receipt_re = _re.compile(r"\d{8}T\d{6}Z-([^/]+)-[0-9a-f]{12}-[0-9a-f]{6}\.json$")
        staging_re = _re.compile(r"(/staging/[^/]+-[0-9a-f]{12})-[0-9a-f]{8}(/|$)")
        root_str = str(self.root)
        cd_puller_py = str(HERE / "cd_puller.py")

        def _norm(obj):
            if isinstance(obj, str):
                out = obj.replace(root_str, "<TMP>")
                out = receipt_re.sub(lambda m: f"<STAMP>-{m.group(1)}-<SHA12>-<RAND>.json", out)
                out = staging_re.sub(r"\1-<RAND>\2", out)
                return out
            if isinstance(obj, list):
                return [_norm(x) for x in obj]
            if isinstance(obj, dict):
                res = {}
                for k, v in obj.items():
                    if k == "duration_sec":
                        res[k] = "<DUR>"
                    elif k == "free_gib":
                        res[k] = "<FREE_GIB>"
                    else:
                        res[k] = _norm(v)
                return res
            return obj

        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/preflight_noop.txt": "ok", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="v1 ok",
        )
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        sha2 = self.h.commit_and_push({"app/preflight_noop.txt": "fail"}, message="v2 silent fail")
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))

        contract_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        py_exec = sys.executable
        ops_str = "<TMP>/ops_helper.py"
        expected_runs = [
            {
                "schema": "jcv.cd-run/v1",
                "at_utc": "2026-12-12T01:15:00+00:00",
                "dry_run": False,
                "ok": True,
                "free_gib": "<FREE_GIB>",
                "api_calls": 1,
                "repos": [
                    {
                        "repo": "qw2811569/demo",
                        "component": "svc-main",
                        "sha": sha1,
                        "prev_sha": None,
                        "status": "DEPLOYED",
                        "pruned_releases": [],
                        "receipt_path": "<TMP>/_cd/receipts/<STAMP>-svc-main-<SHA12>-<RAND>.json",
                        "telegram": {"ok": True, "status": "sent"},
                        "mutated": True,
                        "ci_source": "main",
                    }
                ],
            },
            {
                "schema": "jcv.cd-run/v1",
                "at_utc": "2026-12-12T01:20:00+00:00",
                "dry_run": False,
                "ok": True,
                "free_gib": "<FREE_GIB>",
                "api_calls": 0,
                "repos": [{"repo": "qw2811569/demo", "sha": sha1, "status": "NO_CHANGE"}],
            },
            {
                "schema": "jcv.cd-run/v1",
                "at_utc": "2026-12-12T01:25:00+00:00",
                "dry_run": False,
                "ok": True,
                "free_gib": "<FREE_GIB>",
                "api_calls": 1,
                "repos": [
                    {
                        "repo": "qw2811569/demo",
                        "component": "svc-main",
                        "sha": sha2,
                        "prev_sha": sha1,
                        "status": "PREFLIGHT_FAILED",
                        "detail": "preflight[0] exited with 1",
                        "paused": False,
                        "consecutive_failures": 1,
                        "receipt_path": "<TMP>/_cd/receipts/<STAMP>-svc-main-<SHA12>-<RAND>.json",
                        "telegram": {"ok": True, "status": "sent"},
                        "mutated": True,
                        "ci_source": "main",
                    }
                ],
            },
        ]
        self.assertEqual(_norm([r1, r2, r3]), expected_runs)

        receipts = [_norm(json.loads(p.read_text(encoding="utf-8"))) for p in sorted((self.h.cd_root / "receipts").glob("*.json"))]
        expected_receipts = [
            {
                "schema": "jcv.cd-receipt/v1",
                "at_utc": "2026-12-12T01:15:00+00:00",
                "repo": "qw2811569/demo",
                "release_branch": "main",
                "component": "svc-main",
                "sha": sha1,
                "prev_sha": None,
                "outcome": "DEPLOYED",
                "releases_before_prune": [sha1],
                "pruned_releases": [],
                "natural_acceptance": ["確認兩輪自然排程正常"],
                "deploy_budget_started_after_export": True,
                "ci_source": "main",
                "steps": [
                    {"phase": "export_clean_source", "index": 0, "duration_sec": "<DUR>"},
                    {
                        "phase": "preflight",
                        "index": 0,
                        "argv": [py_exec, ops_str, "check", f"<TMP>/_cd/staging/svc-main-{sha1[:12]}-<RAND>/source", "preflight_noop"],
                        "returncode": 0,
                        "duration_sec": "<DUR>",
                        "stdout_tail": "",
                        "stderr_tail": "",
                    },
                    {
                        "phase": "prepare_release",
                        "index": 0,
                        "argv": [py_exec, ops_str, "prepare", f"<TMP>/_cd/staging/svc-main-{sha1[:12]}-<RAND>/source", f"<TMP>/runtime/svc/releases/{sha1}"],
                        "returncode": 0,
                        "duration_sec": "<DUR>",
                        "stdout_tail": "",
                        "stderr_tail": "",
                    },
                    {"phase": "ensure_release_manifest_and_sums", "index": 0, "duration_sec": "<DUR>"},
                    {
                        "phase": "activate",
                        "index": 0,
                        "argv": [py_exec, ops_str, "check", f"<TMP>/runtime/svc/releases/{sha1}", "activate_mode"],
                        "returncode": 0,
                        "duration_sec": "<DUR>",
                        "stdout_tail": "",
                        "stderr_tail": "",
                    },
                    {
                        "phase": "activate",
                        "index": 1,
                        "argv": [py_exec, cd_puller_py, "atomic-link", "--target", f"<TMP>/runtime/svc/releases/{sha1}", "--link", "<TMP>/runtime/svc/current"],
                        "returncode": 0,
                        "duration_sec": "<DUR>",
                        "stdout_tail": f'{{"ok": true, "link": "<TMP>/runtime/svc/current", "target": "<TMP>/runtime/svc/releases/{sha1}"}}\n',
                        "stderr_tail": "",
                    },
                    {
                        "phase": "healthcheck",
                        "index": 0,
                        "argv": [py_exec, ops_str, "check", "<TMP>/runtime/svc/current", "health_mode"],
                        "returncode": 0,
                        "duration_sec": "<DUR>",
                        "stdout_tail": "",
                        "stderr_tail": "",
                    },
                ],
            },
            {
                "schema": "jcv.cd-receipt/v1",
                "at_utc": "2026-12-12T01:25:00+00:00",
                "repo": "qw2811569/demo",
                "release_branch": "main",
                "component": "svc-main",
                "sha": sha2,
                "prev_sha": sha1,
                "outcome": "PREFLIGHT_FAILED",
                "detail": "preflight[0] exited with 1",
                "consecutive_failures": 1,
                "paused": False,
                "deploy_budget_started_after_export": True,
                "ci_source": "main",
                "steps": [
                    {"phase": "export_clean_source", "index": 0, "duration_sec": "<DUR>"},
                    {
                        "phase": "preflight",
                        "index": 0,
                        "argv": [py_exec, ops_str, "check", f"<TMP>/_cd/staging/svc-main-{sha2[:12]}-<RAND>/source", "preflight_noop"],
                        "returncode": 1,
                        "duration_sec": "<DUR>",
                        "stdout_tail": "",
                        "stderr_tail": "",
                    },
                ],
            },
        ]
        self.assertEqual(receipts, expected_receipts)

        expected_state = {
            "schema": "jcv.cd-state/v1",
            "updated_at_utc": "2026-12-12T01:25:00+00:00",
            "repos": {
                "qw2811569/demo": {
                    "last_completed_sha": sha1,
                    "ci_green_sha": sha2,
                    "approved_contract_sha256": contract_hash,
                    "ci_cache": {
                        "sha": sha2,
                        "etag": f'"{sha2[:12]}-v1"',
                        "check_runs": [
                            {
                                "id": 100,
                                "name": "ci/test",
                                "status": "completed",
                                "conclusion": "success",
                                "started_at": None,
                                "completed_at": None,
                            }
                        ],
                    },
                    "blocked_shas": {},
                    "manual_gate_shas": {},
                    "ci_poll": {
                        "sha": sha2,
                        "last_attempt_utc": "2026-12-12T01:25:00+00:00",
                        "last_ok": True,
                    },
                }
            },
            "components": {
                "svc-main": {
                    "repo": "qw2811569/demo",
                    "current_sha": sha1,
                    "prev_sha": None,
                    "deployed_shas": [sha1],
                    "blocked_shas": {sha2: {"reason": "preflight[0] exited with 1", "at_utc": "2026-12-12T01:25:00+00:00"}},
                    "consecutive_failures": 1,
                    "paused": False,
                    "pause_reason": None,
                    "paused_at_utc": None,
                    "last_receipt": "<TMP>/_cd/receipts/<STAMP>-svc-main-<SHA12>-<RAND>.json",
                    "last_failed_sha": sha2,
                    "last_failure_reason": "preflight[0] exited with 1",
                }
            },
            "pending_notifications": [],
        }
        self.assertEqual(_norm(json.loads((self.h.cd_root / "state.json").read_text(encoding="utf-8"))), expected_state)
        self.assertEqual(
            [c["payload"]["text"] for c in self.api.telegram_calls],
            [
                f"qw2811569/demo 裝好了\n這次改了什麼：\n- v1 ok\n版號：{sha1[:12]}（前一版：無）",
                f"qw2811569/demo 沒裝成（還沒切換，現在照舊能用）\n這次改了什麼：\n- v2 silent fail\n原因：preflight[0] exited with 1\n版號：{sha2[:12]}（前一版：{sha1[:12]}）",
            ],
        )

        # Output-bearing failure with Telegram down: pending_notifications[0]["text"] is the ONLY
        # field that differs from legacy (it carries the new last-output-line suffix).
        loud_helper = self.root / "loud_fail.py"
        loud_helper.write_text("import sys; print('boom-detail', file=sys.stderr); sys.exit(1)\n", encoding="utf-8")
        c_loud = self.h.default_contract()
        c_loud["components"][0]["preflight"] = [[py_exec, str(loud_helper)]]
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="v3 loud fail", contract=c_loud)
        loud_hash = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        cd.approve_contract(self.h.registry, "qw2811569/demo", loud_hash, now_utc=SAFE_NOW + timedelta(minutes=14))
        with patch.object(cd, "dispatch_telegram", return_value=(False, "HTTP_500")):
            r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        st4 = json.loads((self.h.cd_root / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(r4["repos"][0]["status"], "PAUSED")
        self.assertEqual(r4["repos"][0]["detail"], "preflight[0] exited with 1")
        self.assertNotIn("id", r4["repos"][0])
        self.assertEqual(len(st4["pending_notifications"]), 1)
        self.assertEqual(st4["pending_notifications"][0]["repo"], "qw2811569/demo")
        self.assertEqual(st4["pending_notifications"][0]["sha"], sha3)
        self.assertEqual(st4["pending_notifications"][0]["kind"], "PAUSED")
        self.assertIn("原因：preflight[0] exited with 1：boom-detail\n", st4["pending_notifications"][0]["text"])
        rec4 = json.loads(Path(r4["repos"][0]["receipt_path"]).read_text(encoding="utf-8"))
        self.assertNotIn("registry_id", rec4)
        self.assertEqual(rec4["detail"], "preflight[0] exited with 1")

    def test_jo74_failure_notifications_include_last_output_line_redacted_and_preserve_save_warning(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        fake_ghp = "ghp_FakeSecretTokenValue12345678901234"
        helper = self.root / "verbose_ops.py"
        helper.write_text(
            "import shutil, sys\n"
            "from pathlib import Path\n"
            "phase = sys.argv[1]\n"
            "src_or_cur = Path(sys.argv[2])\n"
            "mode_file = src_or_cur / 'app' / f'{phase}_case.txt'\n"
            "mode = mode_file.read_text(encoding='utf-8').strip() if mode_file.exists() else 'ok'\n"
            "if phase == 'prepare':\n"
            "    rel = Path(sys.argv[3])\n"
            "    shutil.copytree(src_or_cur / 'app', rel / 'app', dirs_exist_ok=True)\n"
            "if mode == 'ok':\n"
            "    if phase == 'rollback':\n"
            "        print('rollback-ok', file=sys.stderr)\n"
            "    sys.exit(0)\n"
            "if mode == 'stderr_multi':\n"
            "    print('first line\\n\\x1b[31mreal final error\\x07', file=sys.stderr)\n"
            "elif mode == 'stdout_only':\n"
            "    print('stdout line 1\\nstdout final line', file=sys.stdout)\n"
            "elif mode == 'secret':\n"
            f"    print('auth={SECRET_TOKEN} pat={fake_ghp} chat={SECRET_CHAT_ID}', file=sys.stderr)\n"
            "elif mode == 'long':\n"
            "    print('L' * 260, file=sys.stderr)\n"
            "elif mode == 'silent':\n"
            "    pass\n"
            "elif mode == 'hc_real':\n"
            "    print('hc-real-error', file=sys.stderr)\n"
            "elif mode == 'rb_fail':\n"
            "    print('rb-boom-error', file=sys.stderr)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        cd_puller_py = str(HERE / "cd_puller.py")

        def _make_contract() -> dict:
            c = self.h.default_contract()
            comp = c["components"][0]
            comp["preflight"] = [[sys.executable, str(helper), "preflight", "{source_dir}"]]
            comp["prepare_release"] = [[sys.executable, str(helper), "prepare", "{source_dir}", "{release_dir}"]]
            comp["activate"] = [[sys.executable, cd_puller_py, "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]]
            comp["healthcheck"] = [[sys.executable, str(helper), "healthcheck", "{current_link}"]]
            comp["rollback"] = [
                [sys.executable, str(helper), "rollback", "{prev_release_dir}"],
                [sys.executable, cd_puller_py, "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"],
            ]
            return c

        def _reset_comp() -> None:
            st = cd.load_state(self.h.cd_root / "state.json")
            c_st = st["components"]["svc-main"]
            c_st["consecutive_failures"] = 0
            c_st["paused"] = False
            c_st["pause_reason"] = None
            c_st["paused_at_utc"] = None
            cd.atomic_write_json(self.h.cd_root / "state.json", st, mode=0o600)

        # Baseline v1 deploy -> success notice unchanged
        v1_sha = self.h.commit_and_push({"app/ver.txt": "1"}, contract=_make_contract(), message="v1")
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        msg_ok = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertEqual(msg_ok.splitlines()[0], "看板 裝好了")
        self.assertNotIn("原因：", msg_ok)

        # 1) PREFLIGHT_FAILED multi-line stderr with ANSI/control chars
        self.h.commit_and_push({"app/ver.txt": "2", "app/preflight_case.txt": "stderr_multi"}, message="pf ansi")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "PREFLIGHT_FAILED")
        msg_pf = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("preflight[0] exited with 1：real final error", msg_pf)
        self.assertNotIn("first line", msg_pf)
        self.assertNotIn("\x1b", msg_pf)
        self.assertNotIn("\x07", msg_pf)
        _reset_comp()

        # 2) PREPARE_FAILED stdout only
        self.h.commit_and_push({"app/ver.txt": "3", "app/preflight_case.txt": "ok", "app/prepare_case.txt": "stdout_only"}, message="prep stdout")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "PREPARE_FAILED")
        msg_prep = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("prepare_release[0] exited with 1：stdout final line", msg_prep)
        self.assertNotIn("stdout line 1", msg_prep)
        _reset_comp()

        # 3) Secret redaction
        self.h.commit_and_push({"app/ver.txt": "4", "app/prepare_case.txt": "ok", "app/preflight_case.txt": "secret"}, message="pf secret")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]["status"], "PREFLIGHT_FAILED")
        msg_sec = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertNotIn(SECRET_TOKEN, msg_sec)
        self.assertNotIn(fake_ghp, msg_sec)
        self.assertNotIn(SECRET_CHAT_ID, msg_sec)
        self.assertIn("[REDACTED]", msg_sec)
        _reset_comp()

        # 4) Long output truncated to 200 chars ending with ellipsis
        self.h.commit_and_push({"app/ver.txt": "5", "app/preflight_case.txt": "long"}, message="pf long")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))["repos"][0]["status"], "PREFLIGHT_FAILED")
        msg_long = self.api.telegram_calls[-1]["payload"]["text"]
        reason_line = next(ln for ln in msg_long.splitlines() if ln.startswith("原因："))
        after_colon = reason_line.split("preflight[0] exited with 1：", 1)[1]
        self.assertEqual(len(after_colon), 200)
        self.assertTrue(after_colon.endswith("…"))
        _reset_comp()

        # 5) Silent failure unchanged (no trailing colon)
        self.h.commit_and_push({"app/ver.txt": "6", "app/preflight_case.txt": "silent"}, message="pf silent")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))["repos"][0]["status"], "PREFLIGHT_FAILED")
        msg_silent = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("原因：preflight[0] exited with 1\n", msg_silent)
        _reset_comp()

        # 6) ROLLED_BACK uses healthcheck's last error, NOT rollback's output
        self.h.commit_and_push({"app/ver.txt": "7", "app/preflight_case.txt": "ok", "app/healthcheck_case.txt": "hc_real"}, message="hc fail")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))["repos"][0]["status"], "ROLLED_BACK")
        msg_rb = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("healthcheck[0] exited with 1：hc-real-error", msg_rb)
        self.assertNotIn("rollback-ok", msg_rb)

        # 7) ROLLED_BACK_AND_PAUSED includes error line and unpause command
        self.h.commit_and_push({"app/ver.txt": "8", "app/healthcheck_case.txt": "hc_real"}, message="hc fail 2")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=35))["repos"][0]["status"], "ROLLED_BACK_AND_PAUSED")
        msg_rbp = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("healthcheck[0] exited with 1：hc-real-error", msg_rbp)
        self.assertIn("cd_puller.py unpause --component svc-main", msg_rbp)
        _reset_comp()

        # 8) ROLLBACK_FAILED includes rollback's last error line
        self.h.commit_and_push({"app/ver.txt": "9", "app/rollback_case.txt": "rb_fail"}, message="rb fail")
        v1_rb = self.h.runtime_root / "current" / "app" / "rollback_case.txt"
        v1_rb.write_text("rb_fail", encoding="utf-8")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=40))["repos"][0]["status"], "ROLLBACK_FAILED")
        msg_rbf = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("rb-boom-error", msg_rbf)
        v1_rb.write_text("ok", encoding="utf-8")
        _reset_comp()

        # 9) Long reason + state save failure preserves BOTH step output AND "記錄存不進去"
        long_msg = cd.format_cd_telegram(
            outcome="PREFLIGHT_FAILED",
            repo="qw2811569/demo",
            display_name="看板",
            component="svc-main",
            sha="a" * 40,
            prev_sha="b" * 40,
            detail=("X" * 350) + "（另注意：記錄存不進去：disk read-only）",
            receipt_path=None,
        )
        self.assertIn("記錄存不進去", long_msg)
        self.assertIn("disk read-only", long_msg)

        # Restore current symlink to v1 after case 8 (ROLLBACK_FAILED) so case 9 runs PREFLIGHT_FAILED
        # instead of STATE_MISMATCH.
        cd.atomic_symlink(self.h.runtime_root / "releases" / v1_sha, self.h.runtime_root / "current")
        self.api.telegram_calls.clear()
        self.h.commit_and_push({"app/ver.txt": "10", "app/preflight_case.txt": "long", "app/rollback_case.txt": "ok"}, message="pf long save fail")
        orig_atomic = cd.atomic_write_json
        saves = {"n": 0}

        def _fail_after_preflight(path, data, mode=0o600):
            if Path(path).name == "state.json":
                saves["n"] += 1
                if saves["n"] >= 2:
                    raise OSError("disk read-only")
            return orig_atomic(path, data, mode=mode)

        with patch.object(cd, "atomic_write_json", _fail_after_preflight), redirect_stderr(io.StringIO()):
            res_sf = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=45))
        self.assertEqual(res_sf["status"], "STATE_SAVE_FAILED")
        self.assertEqual(res_sf["repos"][0]["status"], "STATE_SAVE_FAILED")
        self.assertIn("preflight[0] exited with 1", res_sf["repos"][0]["detail"])
        alert_txt = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("preflight[0] exited with 1：LLLLLLLLLL", alert_txt)
        self.assertIn("記錄存不進去", alert_txt)
        self.assertIn("disk read-only", alert_txt)

    def test_jo74_r1_adopt_rejects_more_specific_sibling_nested_root(self) -> None:
        podcast_root = self.h.ssd_root / "podcast"
        feed_root = podcast_root / "share" / "feed"
        sha_main = "a" * 40
        sha_feed = "b" * 40
        for rt, sha in ((podcast_root, sha_main), (feed_root, sha_feed)):
            rel = rt / "releases" / sha
            rel.mkdir(parents=True, exist_ok=True)
            os.symlink(str(rel), str(rt / "current"))

        reg = json.loads(json.dumps(self.h.registry))
        reg["repos"] = [
            {
                "repo": "qw2811569/demo",
                "display_name": "Podcast",
                "release_branch": "release/main",
                "git_url": str(self.h.remote),
                "allowed_runtime_roots": [str(podcast_root)],
                "allowed_lock_roots": [str(self.h.ssd_root)],
                "enabled": False,
            },
            {
                "id": "podcast-drive-feed",
                "repo": "qw2811569/demo",
                "display_name": "Podcast 放料",
                "release_branch": "base/feed",
                "git_url": str(self.h.remote),
                "allowed_runtime_roots": [str(feed_root)],
                "allowed_lock_roots": [str(self.h.ssd_root)],
                "enabled": False,
            },
        ]
        self.h.cd_root.mkdir(parents=True, exist_ok=True)
        state_path = self.h.cd_root / "state.json"
        cd.atomic_write_json(state_path, cd.default_state(), mode=0o600)
        orig_bytes = state_path.read_bytes()

        # Wrongly passing bare repo name for feed_root must be rejected and name podcast-drive-feed.
        with self.assertRaises(cd.CdError) as ctx:
            cd.adopt_component(
                reg,
                repo="qw2811569/demo",
                component_id="drive-feed",
                sha=sha_feed,
                only_component=True,
                apply=True,
                runtime_root=str(feed_root),
                now_utc=SAFE_NOW,
            )
        self.assertEqual(ctx.exception.code, "MORE_SPECIFIC_REGISTRY_ENTRY")
        self.assertIn("podcast-drive-feed", ctx.exception.detail)
        self.assertEqual(state_path.read_bytes(), orig_bytes)

        # Adopting each entry with its matching key succeeds.
        res_feed = cd.adopt_component(
            reg,
            repo="podcast-drive-feed",
            component_id="drive-feed",
            sha=sha_feed,
            only_component=True,
            apply=True,
            runtime_root=str(feed_root),
            now_utc=SAFE_NOW,
        )
        self.assertEqual(res_feed["status"], "ADOPTED")
        self.assertEqual(res_feed["id"], "podcast-drive-feed")

        res_main = cd.adopt_component(
            reg,
            repo="qw2811569/demo",
            component_id="podcast-main",
            sha=sha_main,
            only_component=True,
            apply=True,
            runtime_root=str(podcast_root),
            now_utc=SAFE_NOW,
        )
        self.assertEqual(res_main["status"], "ADOPTED")
        self.assertNotIn("id", res_main)

    def test_jo74_r1_mixed_streams_timeout_output_c1_and_auth_redaction(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        helper = self.root / "r1_ops.py"
        helper.write_text(
            "import shutil, sys, time\n"
            "from pathlib import Path\n"
            "phase = sys.argv[1]\n"
            "src_or_cur = Path(sys.argv[2])\n"
            "mode_file = src_or_cur / 'app' / f'{phase}_case.txt'\n"
            "mode = mode_file.read_text(encoding='utf-8').strip() if mode_file.exists() else 'ok'\n"
            "if phase == 'prepare':\n"
            "    rel = Path(sys.argv[3])\n"
            "    shutil.copytree(src_or_cur / 'app', rel / 'app', dirs_exist_ok=True)\n"
            "if mode == 'ok':\n"
            "    sys.exit(0)\n"
            "if mode == 'mixed':\n"
            "    print('DeprecationWarning: old api', file=sys.stderr)\n"
            "    print('FATAL: config missing', file=sys.stdout)\n"
            "elif mode == 'mixed_long':\n"
            "    print('E' * 150, file=sys.stderr)\n"
            "    print('O' * 150, file=sys.stdout)\n"
            "elif mode == 'mixed_same':\n"
            "    print('same error', file=sys.stderr)\n"
            "    print('same error', file=sys.stdout)\n"
            "elif mode == 'c1_and_auth':\n"
            "    print('\\x80\\x9b31mclean-after-c1 Authorization: Basic dXNlcjpwYXNz', file=sys.stderr)\n"
            "    print('token Bearer eyJ.secret.token here', file=sys.stdout)\n"
            "elif mode == 'pf_timeout':\n"
            "    print('pf-stuck-waiting-db', file=sys.stderr, flush=True)\n"
            "    time.sleep(5)\n"
            "elif mode == 'hc_timeout':\n"
            "    print('hc-stuck-waiting-port', file=sys.stdout, flush=True)\n"
            "    time.sleep(5)\n"
            "elif mode == 'hc_noisy':\n"
            "    print('hc-real-error', file=sys.stderr)\n"
            "elif mode == 'rb_silent':\n"
            "    pass\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        cd_puller_py = str(HERE / "cd_puller.py")

        def _make_contract() -> dict:
            c = self.h.default_contract()
            comp = c["components"][0]
            comp["preflight"] = [[sys.executable, str(helper), "preflight", "{source_dir}"]]
            comp["prepare_release"] = [[sys.executable, str(helper), "prepare", "{source_dir}", "{release_dir}"]]
            comp["activate"] = [[sys.executable, cd_puller_py, "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]]
            comp["healthcheck"] = [[sys.executable, str(helper), "healthcheck", "{current_link}"]]
            comp["rollback"] = [
                [sys.executable, str(helper), "rollback", "{prev_release_dir}"],
                [sys.executable, cd_puller_py, "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"],
            ]
            return c

        def _reset_comp() -> None:
            st = cd.load_state(self.h.cd_root / "state.json")
            c_st = st["components"]["svc-main"]
            c_st["consecutive_failures"] = 0
            c_st["paused"] = False
            c_st["pause_reason"] = None
            c_st["paused_at_utc"] = None
            cd.atomic_write_json(self.h.cd_root / "state.json", st, mode=0o600)

        # Unit check: TimeoutExpired with bytes and None (Python 3.9 compatibility)
        with patch.object(
            cd.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["x"], timeout=1, output=b"out-bytes\n", stderr=None),
        ):
            ok_t, steps_t, err_t = cd.run_step_commands(
                [[sys.executable, "-V"]],
                {},
                phase="preflight",
                cwd=self.root,
                timeout_sec=1,
                secrets_to_redact=[],
            )
        self.assertFalse(ok_t)
        self.assertEqual(err_t, "preflight[0] timed out")
        self.assertEqual(steps_t[0]["stdout_tail"], "out-bytes\n")
        self.assertEqual(steps_t[0]["stderr_tail"], "")

        # Baseline deploy v1
        self.h.commit_and_push({"app/ver.txt": "1"}, contract=_make_contract(), message="v1")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        # 1) Mixed stderr + stdout: both included with ／, receipt keeps both fields separate
        self.h.commit_and_push({"app/ver.txt": "2", "app/preflight_case.txt": "mixed"}, message="mixed")
        r_mix = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        msg_mix = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("preflight[0] exited with 1：DeprecationWarning: old api／FATAL: config missing", msg_mix)
        rec_mix = json.loads(Path(r_mix["repos"][0]["receipt_path"]).read_text(encoding="utf-8"))
        pf_step = next(s for s in rec_mix["steps"] if s["phase"] == "preflight")
        self.assertIn("DeprecationWarning: old api", pf_step["stderr_tail"])
        self.assertIn("FATAL: config missing", pf_step["stdout_tail"])
        _reset_comp()

        # 2) Both stderr + stdout long (150 each) -> total <= 200, both sides visible
        self.h.commit_and_push({"app/ver.txt": "3", "app/preflight_case.txt": "mixed_long"}, message="mixed long")
        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        reason_line = next(ln for ln in self.api.telegram_calls[-1]["payload"]["text"].splitlines() if ln.startswith("原因："))
        after_colon = reason_line.split("preflight[0] exited with 1：", 1)[1]
        self.assertLessEqual(len(after_colon), 200)
        self.assertIn("／", after_colon)
        left, right = after_colon.split("／", 1)
        self.assertTrue(left.startswith("E") and left.endswith("…"))
        self.assertTrue(right.startswith("O") and right.endswith("…"))
        _reset_comp()

        # 3) Identical stderr + stdout -> deduplicated (no ／)
        self.h.commit_and_push({"app/ver.txt": "4", "app/preflight_case.txt": "mixed_same"}, message="mixed same")
        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertIn("preflight[0] exited with 1：same error\n", self.api.telegram_calls[-1]["payload"]["text"])
        _reset_comp()

        # 4) C1 control chars stripped and Authorization:/Bearer redacted
        self.h.commit_and_push({"app/ver.txt": "5", "app/preflight_case.txt": "c1_and_auth"}, message="c1 auth")
        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        msg_c1 = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertNotIn("\x80", msg_c1)
        self.assertNotIn("\x9b", msg_c1)
        self.assertNotIn("dXNlcjpwYXNz", msg_c1)
        self.assertNotIn("eyJ.secret.token", msg_c1)
        self.assertIn("Authorization: [REDACTED]", msg_c1)
        self.assertIn("Bearer [REDACTED]", msg_c1)
        self.assertIn("31mclean-after-c1", msg_c1)
        _reset_comp()

        # 5) Pre-activate timeout (2x WAIT_BUSY, 3rd PREFLIGHT_FAILED with captured output)
        self.h.commit_and_push({"app/ver.txt": "6", "app/preflight_case.txt": "pf_timeout"}, message="pf timeout")
        with patch.object(cd, "MIN_PHASE_TIMEOUT_SEC", 1):
            t1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25), budget_sec=1)
            t2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30), budget_sec=1)
            t3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=35), budget_sec=1)
        self.assertEqual(t1["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(t2["repos"][0]["status"], "WAIT_BUSY")
        self.assertEqual(t3["repos"][0]["status"], "PREFLIGHT_FAILED")
        self.assertIn("preflight[0] timed out：pf-stuck-waiting-db", self.api.telegram_calls[-1]["payload"]["text"])
        _reset_comp()

        # 6) Healthcheck timeout -> rollback includes captured stdout line
        self.h.commit_and_push({"app/ver.txt": "7", "app/preflight_case.txt": "ok", "app/healthcheck_case.txt": "hc_timeout"}, message="hc timeout")
        with patch.object(cd, "MIN_PHASE_TIMEOUT_SEC", 1):
            r_hct = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=40), budget_sec=1)
        self.assertEqual(r_hct["repos"][0]["status"], "ROLLED_BACK")
        self.assertIn("healthcheck[0] timed out：hc-stuck-waiting-port", self.api.telegram_calls[-1]["payload"]["text"])
        _reset_comp()

        # 7) Silent rollback failure after noisy healthcheck failure must NOT include healthcheck's output
        self.h.commit_and_push({"app/ver.txt": "8", "app/healthcheck_case.txt": "hc_noisy"}, message="rb silent")
        v1_rb = self.h.runtime_root / "current" / "app" / "rollback_case.txt"
        v1_rb.write_text("rb_silent", encoding="utf-8")
        r_rbs = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=45))
        self.assertEqual(r_rbs["repos"][0]["status"], "ROLLBACK_FAILED")
        msg_rbs = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertNotIn("hc-real-error", msg_rbs)

    def test_jo78_pr_check_recognition_and_rejections(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()

        # 1) Tree identical, PR green, main still running -> deploys THIS tick with ci_source=pr:42
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 via pr",
            mark_green=False,
        )
        head1 = "a" * 40
        self.h.set_ci(sha1, "in_progress", None, etag='"m1-pending"')
        self.h.set_pr(sha1, pr_number=42, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        self.h.set_ci(head1, "completed", "success", etag='"pr1-green"')
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        rep1 = r1["repos"][0]
        self.assertEqual(rep1["status"], "DEPLOYED")
        self.assertEqual(rep1["ci_source"], "pr:42")
        self.assertEqual(rep1["ci_pr_checks"], ["ci/test"])
        rec1 = json.loads(Path(rep1["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(rec1["ci_source"], "pr:42")
        self.assertEqual(rec1["ci_pr_checks"], ["ci/test"])
        self.assertEqual(
            self.api.telegram_calls[-1]["payload"]["text"],
            f"看板 裝好了\n這次改了什麼：\n- v1 via pr\n版號：{sha1[:12]}（前一版：無）",
        )

        # 2) Tree mismatch -> WAIT_CI, does NOT deploy, cached ineligible on next +5m tick
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="v2 tree mismatch", mark_green=False)
        head2 = "b" * 40
        self.h.set_ci(sha2, "in_progress", None, etag='"m2-pending"')
        self.h.set_pr(sha2, pr_number=43, head_sha=head2, tree_sha="f" * 40)
        self.h.set_ci(head2, "completed", "success", etag='"pr2-green"')
        pulls_before = self.api.pulls_calls
        commits_before = self.api.git_commit_calls
        r2a = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r2a["repos"][0]["status"], "WAIT_CI")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)
        self.assertEqual(self.api.pulls_calls, pulls_before + 1)
        self.assertEqual(self.api.git_commit_calls, commits_before + 1)
        r2b = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(r2b["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.pulls_calls, pulls_before + 1)
        self.assertEqual(self.api.git_commit_calls, commits_before + 1)

        # 3) Two PRs returned -> WAIT_CI, cached ineligible
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="v3 two prs", mark_green=False)
        head3 = "c" * 40
        self.h.set_ci(sha3, "in_progress", None, etag='"m3-pending"')
        pr_base = {
            "number": 44,
            "merged_at": "2026-12-12T01:10:00Z",
            "merge_commit_sha": sha3,
            "head": {"sha": head3},
            "base": {"ref": "main"},
        }
        with self.api.lock:
            self.api.pulls_by_sha[sha3] = [pr_base, dict(pr_base, number=45)]
            self.api.git_commits_by_sha[head3] = {"sha": head3, "tree": {"sha": self.h.git_tree_sha(sha3)}}
        self.h.set_ci(head3, "completed", "success", etag='"pr3-green"')
        pulls_before = self.api.pulls_calls
        r3a = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r3a["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.pulls_calls, pulls_before + 1)
        r3b = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.assertEqual(r3b["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.pulls_calls, pulls_before + 1)

        # 4) Wrong base.ref, wrong merge_commit_sha, unmerged -> each WAIT_CI
        rejection_cases = [
            ("wrong_base", {"base_ref": "other-branch"}),
            ("wrong_merge_sha", {"merge_commit_sha": "0" * 40}),
            ("unmerged", {"merged_at": None}),
        ]
        t_cur = SAFE_NOW + timedelta(minutes=30)
        for idx, (label, kwargs) in enumerate(rejection_cases, start=1):
            sha_r = self.h.commit_and_push({"app/ver.txt": f"rej-{label}"}, message=label, mark_green=False)
            head_r = f"{idx:040x}"
            self.h.set_ci(sha_r, "in_progress", None, etag=f'"m-rej-{idx}"')
            self.h.set_pr(sha_r, pr_number=50 + idx, head_sha=head_r, tree_sha=self.h.git_tree_sha(sha_r), **kwargs)
            self.h.set_ci(head_r, "completed", "success", etag=f'"pr-rej-{idx}"')
            res_r = cd.run_once(self.h.registry, now_utc=t_cur)
            self.assertEqual(res_r["repos"][0]["status"], "WAIT_CI", label)
            self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1, label)
            t_cur += timedelta(minutes=5)

        # 5) PR check reruns: latest success beats old failure -> deploys
        sha_rerun_ok = self.h.commit_and_push({"app/ver.txt": "rerun-ok"}, message="rerun ok", mark_green=False)
        head_ro = "d" * 40
        self.h.set_ci(sha_rerun_ok, "in_progress", None, etag='"m-ro"')
        self.h.set_pr(sha_rerun_ok, pr_number=60, head_sha=head_ro, tree_sha=self.h.git_tree_sha(sha_rerun_ok))
        with self.api.lock:
            self.api.check_runs_by_sha[head_ro] = [
                {"id": 100, "name": "ci/test", "status": "completed", "conclusion": "failure", "completed_at": "2026-12-12T01:00:00Z"},
                {"id": 200, "name": "ci/test", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:05:00Z"},
            ]
        r_ro = cd.run_once(self.h.registry, now_utc=t_cur)
        self.assertEqual(r_ro["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r_ro["repos"][0]["ci_source"], "pr:60")
        t_cur += timedelta(minutes=5)

        # 6) PR check reruns: latest failure beats old success -> WAIT_CI (NOT CI_FAILED, 0 alerts)
        sha_rerun_bad = self.h.commit_and_push({"app/ver.txt": "rerun-bad"}, message="rerun bad", mark_green=False)
        head_rb = "e" * 40
        self.h.set_ci(sha_rerun_bad, "in_progress", None, etag='"m-rb"')
        self.h.set_pr(sha_rerun_bad, pr_number=61, head_sha=head_rb, tree_sha=self.h.git_tree_sha(sha_rerun_bad))
        with self.api.lock:
            self.api.check_runs_by_sha[head_rb] = [
                {"id": 100, "name": "ci/test", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"},
                {"id": 200, "name": "ci/test", "status": "completed", "conclusion": "failure", "completed_at": "2026-12-12T01:05:00Z"},
            ]
        tg_before = len(self.api.telegram_calls)
        r_rb = cd.run_once(self.h.registry, now_utc=t_cur)
        self.assertEqual(r_rb["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(len(self.api.telegram_calls), tg_before)
        t_cur += timedelta(minutes=5)

        # 7) Direct push (empty []) -> WAIT_CI, retries every 5m until 15m settle as ineligible,
        #    deploys with ci_source=main when main turns green
        sha_direct = self.h.commit_and_push({"app/ver.txt": "direct"}, message="direct push", mark_green=False)
        self.h.set_ci(sha_direct, "in_progress", None, etag='"m-dir-1"')
        pulls_before = self.api.pulls_calls
        r_d1 = cd.run_once(self.h.registry, now_utc=t_cur)
        self.assertEqual(r_d1["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.pulls_calls, pulls_before + 1)
        r_d2 = cd.run_once(self.h.registry, now_utc=t_cur + timedelta(minutes=5))
        self.assertEqual(r_d2["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.pulls_calls, pulls_before + 2)
        r_d2b = cd.run_once(self.h.registry, now_utc=t_cur + timedelta(minutes=10))
        self.assertEqual(r_d2b["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.pulls_calls, pulls_before + 3)
        # 15m elapsed -> settles as ineligible (0 more /pulls calls)
        r_d2c = cd.run_once(self.h.registry, now_utc=t_cur + timedelta(minutes=15))
        self.assertEqual(r_d2c["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.pulls_calls, pulls_before + 3)
        self.h.set_ci(sha_direct, "completed", "success", etag='"m-dir-2"')
        r_d3 = cd.run_once(self.h.registry, now_utc=t_cur + timedelta(minutes=20))
        self.assertEqual(r_d3["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r_d3["repos"][0]["ci_source"], "main")
        self.assertNotIn("ci_pr_checks", r_d3["repos"][0])

    def test_jo78_per_check_pr_plus_main_only_and_main_red_priority(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()
        c["required_checks"] = ["c1", "c2", "c3", "c4", "backlog-tracker"]

        # 1) 4 checks green on PR + 1 main-only check missing on PR -> wait until main-only turns green
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 4pr+1main",
            mark_green=False,
        )
        head1 = "1" * 40
        self.h.set_pr(sha1, pr_number=70, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        with self.api.lock:
            self.api.check_runs_by_sha[head1] = [
                {"id": 10 + i, "name": f"c{i}", "status": "completed", "conclusion": "success"}
                for i in range(1, 5)
            ]
            self.api.check_runs_by_sha[sha1] = [
                {"id": 20 + i, "name": f"c{i}", "status": "in_progress", "conclusion": None}
                for i in range(1, 5)
            ]
            self.api.etag_by_sha[sha1] = '"m1-wait"'

        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r1["repos"][0]["ci_source"], "pr:70")
        self.assertEqual(r1["repos"][0]["ci_pr_checks"], ["c1", "c2", "c3", "c4"])
        self.assertEqual(r1["repos"][0]["detail"]["missing"], ["backlog-tracker"])

        with self.api.lock:
            self.api.check_runs_by_sha[sha1].append(
                {"id": 30, "name": "backlog-tracker", "status": "completed", "conclusion": "success"}
            )
            self.api.etag_by_sha[sha1] = '"m1-bt-green"'

        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r2["repos"][0]["ci_source"], "pr:70")
        self.assertEqual(r2["repos"][0]["ci_pr_checks"], ["c1", "c2", "c3", "c4"])
        rec2 = json.loads(Path(r2["repos"][0]["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(rec2["ci_source"], "pr:70")
        self.assertEqual(rec2["ci_pr_checks"], ["c1", "c2", "c3", "c4"])

        # 2) Main already RED while PR is GREEN -> CI_FAILED immediately, 0 /pulls calls
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="v2 main red", mark_green=False)
        head2 = "2" * 40
        self.h.set_pr(sha2, pr_number=71, head_sha=head2, tree_sha=self.h.git_tree_sha(sha2))
        with self.api.lock:
            self.api.check_runs_by_sha[head2] = [
                {"id": 100 + i, "name": nm, "status": "completed", "conclusion": "success"}
                for i, nm in enumerate(c["required_checks"])
            ]
            self.api.check_runs_by_sha[sha2] = [
                {"id": 200, "name": "c1", "status": "completed", "conclusion": "failure"},
            ]
            self.api.etag_by_sha[sha2] = '"m2-red"'
        pulls_before = self.api.pulls_calls
        tg_before = len(self.api.telegram_calls)
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r3["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(self.api.pulls_calls, pulls_before)
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)
        self.assertEqual(len(self.api.telegram_calls), tg_before + 1)
        self.assertIn("主線檢查沒過，這版沒裝", self.api.telegram_calls[-1]["payload"]["text"].splitlines()[0])

        # 3) Unit check: evaluate_required_checks_with_pr never lets PR green override main failure
        ev_st, ev_det, ev_pr = cd.evaluate_required_checks_with_pr(
            ["c1", "c2"],
            [
                {"id": 1, "name": "c1", "status": "completed", "conclusion": "failure"},
                {"id": 2, "name": "c2", "status": "in_progress", "conclusion": None},
            ],
            [
                {"id": 10, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 11, "name": "c2", "status": "completed", "conclusion": "success"},
            ],
        )
        self.assertEqual(ev_st, "FAILED")
        self.assertEqual(ev_det["failed"][0]["name"], "c1")
        self.assertEqual(ev_pr, [])

    def test_jo78_post_deploy_main_ci_watch_red_once_new_sha_and_24h_expiry(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()
        c["required_checks"] = ["c1", "c2"]

        # Deploy sha1 via PR while main c1, c2 still in_progress
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 pr deploy",
            mark_green=False,
        )
        head1 = "a" * 40
        self.h.set_pr(sha1, pr_number=80, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        with self.api.lock:
            self.api.check_runs_by_sha[head1] = [
                {"id": 1, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.check_runs_by_sha[sha1] = [
                {"id": 10, "name": "c1", "status": "in_progress", "conclusion": None},
                {"id": 11, "name": "c2", "status": "in_progress", "conclusion": None},
            ]
            self.api.etag_by_sha[sha1] = '"w1-pending"'

        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r1["repos"][0]["ci_source"], "pr:80")
        st1 = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st1["repos"]["qw2811569/demo"]["post_deploy_ci_watch"]["sha"], sha1)
        tg_after_deploy = len(self.api.telegram_calls)

        # +2m (< 5m): throttled, 0 API calls
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=2))
        self.assertEqual(r2["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(r2["api_calls"], 0)

        # +5m: checks main once with ETag (304), still pending, 0 alerts
        prev_304 = self.api.github_304s
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r3["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(r3["api_calls"], 1)
        self.assertEqual(self.api.github_304s, prev_304 + 1)
        self.assertEqual(len(self.api.telegram_calls), tg_after_deploy)

        # +10m: c1 turns RED on main while c2 still pending -> alert ONCE, no rollback, not blocked, not paused
        with self.api.lock:
            self.api.check_runs_by_sha[sha1] = [
                {"id": 10, "name": "c1", "status": "completed", "conclusion": "failure"},
                {"id": 11, "name": "c2", "status": "in_progress", "conclusion": None},
            ]
            self.api.etag_by_sha[sha1] = '"w1-red"'
        r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r4["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(r4["repos"][0]["post_deploy_ci"]["status"], "CI_FAILED")
        self.assertEqual(len(self.api.telegram_calls), tg_after_deploy + 1)
        alert_msg = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("主線檢查沒過，這版已經先裝好了，沒有自動退回", alert_msg.splitlines()[0])
        self.assertNotIn("這版沒裝", alert_msg)
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)
        st4 = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn(sha1, st4["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertIs(st4["components"]["svc-main"]["paused"], False)

        # +15m: still red/pending -> NO duplicate alert
        r5 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(r5["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(len(self.api.telegram_calls), tg_after_deploy + 1)

        # New commit sha2 pushed -> stops watching sha1
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="v2 main green", mark_green=False)
        with self.api.lock:
            self.api.check_runs_by_sha[sha2] = [
                {"id": 20, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 21, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
        calls_sha1_before = self.api.check_runs_calls_by_sha.get(sha1, 0)
        r6 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r6["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(self.api.check_runs_calls_by_sha.get(sha1, 0), calls_sha1_before)
        st6 = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn("post_deploy_ci_watch", st6["repos"]["qw2811569/demo"])

        # 24h expiry: deploy sha3 via PR, tick at +24h -> stops watching, 0 API calls, 0 alerts
        t3 = SAFE_NOW + timedelta(hours=1)
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="v3 expire 24h", mark_green=False)
        head3 = "c" * 40
        self.h.set_pr(sha3, pr_number=81, head_sha=head3, tree_sha=self.h.git_tree_sha(sha3))
        with self.api.lock:
            self.api.check_runs_by_sha[head3] = [
                {"id": 30, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 31, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.check_runs_by_sha[sha3] = [
                {"id": 40, "name": "c1", "status": "in_progress", "conclusion": None},
                {"id": 41, "name": "c2", "status": "in_progress", "conclusion": None},
            ]
            self.api.etag_by_sha[sha3] = '"w3-pending"'
        r7 = cd.run_once(self.h.registry, now_utc=t3)
        self.assertEqual(r7["repos"][0]["status"], "DEPLOYED")
        tg_before_exp = len(self.api.telegram_calls)
        r8 = cd.run_once(self.h.registry, now_utc=t3 + timedelta(hours=24))
        self.assertEqual(r8["repos"][0]["status"], "NO_CHANGE")
        self.assertEqual(r8["api_calls"], 0)
        self.assertEqual(r8["repos"][0]["post_deploy_ci"]["status"], "EXPIRED_24H")
        self.assertEqual(len(self.api.telegram_calls), tg_before_exp)
        st8 = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn("post_deploy_ci_watch", st8["repos"]["qw2811569/demo"])

        # Main turns GREEN post-deploy -> stops watching, next tick makes 0 API calls
        t4 = t3 + timedelta(hours=25)
        sha4 = self.h.commit_and_push({"app/ver.txt": "4"}, message="v4 turns green", mark_green=False)
        head4 = "d" * 40
        self.h.set_pr(sha4, pr_number=82, head_sha=head4, tree_sha=self.h.git_tree_sha(sha4))
        with self.api.lock:
            self.api.check_runs_by_sha[head4] = [
                {"id": 50, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 51, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.check_runs_by_sha[sha4] = [
                {"id": 60, "name": "c1", "status": "in_progress", "conclusion": None},
                {"id": 61, "name": "c2", "status": "in_progress", "conclusion": None},
            ]
            self.api.etag_by_sha[sha4] = '"w4-pending"'
        r9 = cd.run_once(self.h.registry, now_utc=t4)
        self.assertEqual(r9["repos"][0]["status"], "DEPLOYED")
        with self.api.lock:
            self.api.check_runs_by_sha[sha4] = [
                {"id": 60, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 61, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.etag_by_sha[sha4] = '"w4-green"'
        r10 = cd.run_once(self.h.registry, now_utc=t4 + timedelta(minutes=5))
        self.assertEqual(r10["repos"][0]["post_deploy_ci"]["status"], "GREEN")
        r11 = cd.run_once(self.h.registry, now_utc=t4 + timedelta(minutes=10))
        self.assertEqual(r11["api_calls"], 0)

    def test_jo78_api_errors_caching_etag_and_busiest_hour_budget(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()
        c["required_checks"] = ["ci/test", "backlog-tracker"]

        # 1) /pulls errors: 403 -> 404 -> timeout -> bad_json -> ok, then /git/commits 403 -> ok
        #    Intermediate +2m ticks make 0 API calls; 0 Telegram alerts throughout.
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 api errors",
            mark_green=False,
        )
        head1 = "1" * 40
        self.h.set_ci(sha1, "in_progress", None, etag='"err-m1"')
        err_seq = [
            ("http", 403, {"message": "rate limit"}),
            ("http", 404, {"message": "not found"}),
            "timeout",
            "bad_json",
        ]
        t_cur = SAFE_NOW
        orig_get_json = cd._github_get_json

        def _fast_get_json(url, **kwargs):
            kwargs["timeout"] = 0.15
            return orig_get_json(url, **kwargs)

        with patch.object(cd, "_github_get_json", side_effect=_fast_get_json):
            for err_val in err_seq:
                with self.api.lock:
                    self.api.pulls_by_sha[sha1] = err_val
                pulls_before = self.api.pulls_calls
                r_err = cd.run_once(self.h.registry, now_utc=t_cur)
                self.assertEqual(r_err["repos"][0]["status"], "WAIT_CI")
                self.assertEqual(self.api.pulls_calls, pulls_before + 1)
                self.assertEqual(self.api.telegram_calls, [])
                # +2m tick must NOT retry /pulls or check-runs
                r_mid = cd.run_once(self.h.registry, now_utc=t_cur + timedelta(minutes=2))
                self.assertEqual(r_mid["repos"][0]["status"], "WAIT_CI")
                self.assertEqual(r_mid["api_calls"], 0)
                t_cur += timedelta(minutes=5)

            # /pulls now succeeds, /git/commits returns 403
            self.h.set_pr(sha1, pr_number=90, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
            with self.api.lock:
                self.api.git_commits_by_sha[head1] = ("http", 403, {"message": "forbidden"})
            pulls_before = self.api.pulls_calls
            commits_before = self.api.git_commit_calls
            r_c_err = cd.run_once(self.h.registry, now_utc=t_cur)
            self.assertEqual(r_c_err["repos"][0]["status"], "WAIT_CI")
            self.assertEqual(self.api.pulls_calls, pulls_before + 1)
            self.assertEqual(self.api.git_commit_calls, commits_before + 1)
            t_cur += timedelta(minutes=5)

            # Retry /git/commits WITHOUT re-calling /pulls
            with self.api.lock:
                self.api.git_commits_by_sha[head1] = {"sha": head1, "tree": {"sha": self.h.git_tree_sha(sha1)}}
            self.h.set_ci(head1, "in_progress", None, etag='"pr-head-e1"')
            r_ok_meta = cd.run_once(self.h.registry, now_utc=t_cur)
            self.assertEqual(r_ok_meta["repos"][0]["status"], "WAIT_CI")
            self.assertEqual(self.api.pulls_calls, pulls_before + 1)
            self.assertEqual(self.api.git_commit_calls, commits_before + 2)
            t_cur += timedelta(minutes=5)

            # PR head check-runs ETag 304 (PR check-runs interval is 10 minutes)
            prev_304 = self.api.github_304s
            r_304_early = cd.run_once(self.h.registry, now_utc=t_cur)
            self.assertEqual(r_304_early["repos"][0]["status"], "WAIT_CI")
            self.assertEqual(self.api.github_304s, prev_304 + 1)  # 1 main only (PR throttled to 10m)
            t_cur += timedelta(minutes=5)
            r_304 = cd.run_once(self.h.registry, now_utc=t_cur)
            self.assertEqual(r_304["repos"][0]["status"], "WAIT_CI")
            self.assertEqual(self.api.github_304s, prev_304 + 3)  # +1 main + +1 PR head
            t_cur += timedelta(minutes=10)

            # PR head check-runs returns 403 -> WAIT_CI, 0 alerts, api_calls counts the failed call
            with self.api.lock:
                self.api.check_runs_error_by_sha[head1] = ("http", 403, {"message": "forbidden"})
            r_pr_403 = cd.run_once(self.h.registry, now_utc=t_cur)
            self.assertEqual(r_pr_403["repos"][0]["status"], "WAIT_CI")
            self.assertEqual(r_pr_403["api_calls"], 2)  # 1 main + 1 failed PR head
            self.assertEqual(self.api.telegram_calls, [])

        # 2) Busiest-hour simulation: 4 enabled branches (2 idle, 2 waiting simultaneously: 1 PR + 1 direct push),
        #    30 ticks x 2 min = 60 min -> total api_calls < 40
        h_list: list[CdHarness] = []
        reg_repos: list[dict] = []
        for idx in range(4):
            sub_root = self.root / f"busy-{idx}"
            sub_root.mkdir(parents=True, exist_ok=True)
            h_i = CdHarness(sub_root, self.api, self.port, branch=f"main-{idx}" if idx == 3 else "main")
            h_i.registry["repos"][0]["repo"] = f"qw2811569/busy-{idx}"
            h_i.registry["repos"][0]["id"] = f"busy-{idx}"
            h_list.append(h_i)
            c_i = h_i.default_contract()
            c_i["repo"] = f"qw2811569/busy-{idx}"
            c_i["components"][0]["id"] = f"svc-busy-{idx}"
            c_i["required_checks"] = ["ci/test", "backlog-tracker"]
            sha_init = h_i.commit_and_push({"app/ver.txt": "0"}, contract=c_i, message="init", mark_green=False)
            with self.api.lock:
                self.api.check_runs_by_sha[sha_init] = [
                    {"id": 1, "name": "ci/test", "status": "completed", "conclusion": "success"},
                    {"id": 2, "name": "backlog-tracker", "status": "completed", "conclusion": "success"},
                ]
            reg_repos.append(h_i.registry["repos"][0])

        busy_reg = dict(self.h.registry)
        busy_reg["cd_root"] = str(self.root / "busy-cd")
        busy_reg["ssd_mount_path"] = str(self.root)
        busy_reg["repos"] = reg_repos

        # Seed all 4 branches as deployed at sha_init
        for _ in range(4):
            cd.run_once(busy_reg, now_utc=SAFE_NOW + timedelta(hours=5))

        # Branch 0: waiting with eligible PR green (waiting on main-only backlog-tracker)
        b0_sha = h_list[0].commit_and_push({"app/ver.txt": "wait-pr"}, message="wait pr", mark_green=False)
        b0_head = "9" * 40
        h_list[0].set_pr(b0_sha, pr_number=101, head_sha=b0_head, tree_sha=h_list[0].git_tree_sha(b0_sha))
        with self.api.lock:
            self.api.check_runs_by_sha[b0_head] = [
                {"id": 10, "name": "ci/test", "status": "completed", "conclusion": "success"},
            ]
            self.api.check_runs_by_sha[b0_sha] = [
                {"id": 11, "name": "ci/test", "status": "in_progress", "conclusion": None},
            ]
        # Branch 1: waiting direct push (no PR)
        b1_sha = h_list[1].commit_and_push({"app/ver.txt": "wait-direct"}, message="wait direct", mark_green=False)
        with self.api.lock:
            self.api.pulls_by_sha[b1_sha] = []
            self.api.check_runs_by_sha[b1_sha] = [
                {"id": 21, "name": "ci/test", "status": "in_progress", "conclusion": None},
            ]

        total_hour_api_calls = 0
        t_hour = SAFE_NOW + timedelta(hours=6)
        for step in range(30):
            res_step = cd.run_once(busy_reg, now_utc=t_hour + timedelta(minutes=step * 2))
            total_hour_api_calls += res_step["api_calls"]
        self.assertLess(total_hour_api_calls, 40)

    def test_jo78_no_pr_compatibility_and_state_schema(self) -> None:
        # 1) Direct push (no PR) leaves state.json and Telegram untouched, only adds optional ci_source="main"
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="direct v1",
            mark_green=True,
        )
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r1["repos"][0]["ci_source"], "main")
        self.assertNotIn("ci_pr_checks", r1["repos"][0])
        st1 = json.loads((self.h.cd_root / "state.json").read_text(encoding="utf-8"))
        self.assertNotIn("pr_ci_cache", st1["repos"]["qw2811569/demo"])
        self.assertNotIn("post_deploy_ci_watch", st1["repos"]["qw2811569/demo"])
        self.assertNotIn("ci_poll_throttle", st1["repos"]["qw2811569/demo"])

        # 2) PR deploy writes v1-compatible state.json and trims pr_check_runs to the 6 minimal keys
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="pr v2", mark_green=False)
        head2 = "a" * 40
        self.h.set_pr(sha2, pr_number=99, head_sha=head2, tree_sha=self.h.git_tree_sha(sha2))
        with self.api.lock:
            self.api.check_runs_by_sha[sha2] = [
                {"id": 1, "name": "ci/test", "status": "in_progress", "conclusion": None}
            ]
            self.api.check_runs_by_sha[head2] = [
                {
                    "id": 2,
                    "name": "ci/test",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": "2026-12-12T01:00:00Z",
                    "completed_at": "2026-12-12T01:01:00Z",
                    "output": {"title": "huge", "text": "x" * 200},
                }
            ]
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        st2 = json.loads((self.h.cd_root / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(st2["schema"], "jcv.cd-state/v1")
        for k in ("last_completed_sha", "ci_green_sha", "approved_contract_sha256", "ci_cache", "blocked_shas", "manual_gate_shas"):
            self.assertIn(k, st2["repos"]["qw2811569/demo"])
        self.assertIn("post_deploy_ci_watch", st2["repos"]["qw2811569/demo"])

        # Simulate legacy fat pr_check_runs -> load_state trims to the 6 minimal keys
        st2["repos"]["qw2811569/demo"]["pr_ci_cache"] = {
            "sha": sha2,
            "status": "matched",
            "pr_number": 99,
            "head_sha": head2,
            "tree_sha": self.h.git_tree_sha(sha2),
            "pr_check_runs": [
                {
                    "id": 2,
                    "name": "ci/test",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": None,
                    "completed_at": None,
                    "output": {"text": "secret-should-trim"},
                }
            ],
        }
        cd.atomic_write_json(self.h.cd_root / "state.json", st2, mode=0o600)
        loaded = cd.load_state(self.h.cd_root / "state.json")
        cached_pr = loaded["repos"]["qw2811569/demo"]["pr_ci_cache"]["pr_check_runs"][0]
        self.assertEqual(set(cached_pr.keys()), {"id", "name", "status", "conclusion", "started_at", "completed_at"})

    def test_jo78_redaction_cjk_quotes_multiline_idempotent_and_length(self) -> None:
        cases = [
            ("cjk_bearer", "使用Bearer abc.def", ["abc.def"], ["使用Bearer [REDACTED]"]),
            ("dquote_bearer", 'Bearer "abc.def"', ["abc.def"], ["Bearer [REDACTED]"]),
            ("squote_bearer", "Bearer 'abc.def'", ["abc.def"], ["Bearer [REDACTED]"]),
            (
                "auth_multiline",
                "Authorization: Basic dXNlcjpwYXNz\nREAL ERROR: db timeout",
                ["dXNlcjpwYXNz"],
                ["Authorization: [REDACTED]\nREAL ERROR: db timeout"],
            ),
            (
                "auth_empty_eol",
                "Authorization:\nREAL ERROR: db timeout",
                [],
                ["REAL ERROR: db timeout"],
            ),
            (
                "plain_sentence_bearer",
                "bearer token missing",
                [],
                ["missing"],
            ),
            (
                "json_bearer",
                '{"auth": "Bearer abc.def"}',
                ["abc.def"],
                ['{"auth": "Bearer [REDACTED]"}'],
            ),
            (
                "sep_bearer",
                "Bearer abc.def／REAL ERROR",
                ["abc.def"],
                ["Bearer [REDACTED]／REAL ERROR"],
            ),
        ]
        for name, raw, forbidden, required in cases:
            r1 = cd.redact_secrets(raw, ())
            r2 = cd.redact_secrets(r1, ())
            r3 = cd.redact_secrets(r2, ())
            self.assertEqual(r1, r2, name)
            self.assertEqual(r2, r3, name)
            self.assertLessEqual(len(r3), 200, name)
            for bad in forbidden:
                self.assertNotIn(bad, r3, name)
            for good in required:
                self.assertIn(good, r3, name)

        # Long line passed through _extract_step_last_output_line stays <= 200 and idempotent across 3 passes
        long_raw = "使用Bearer " + ("a" * 260)
        line = cd._extract_step_last_output_line({"stderr_tail": long_raw, "stdout_tail": ""}, ())
        self.assertIsNotNone(line)
        assert line is not None
        l1 = cd.redact_secrets(line, ())
        l2 = cd.redact_secrets(l1, ())
        l3 = cd.redact_secrets(l2, ())
        self.assertEqual(l1, l2)
        self.assertEqual(l2, l3)
        self.assertLessEqual(len(l3), 200)
        self.assertNotIn("a" * 20, l3)

    def test_jo78_approve_gate_requires_sha_on_registered_branch(self) -> None:
        # 1) Dual-branch setup: bare repo name tracks main (no id), demo-feed tracks feed branch
        reg, rt_a, rt_b, work_b, branch_a, branch_b, contract_for, commit_branch = self._make_dual_branch_setup()
        sha_main_1 = commit_branch(
            self.h.work,
            branch_a,
            {"app/branch.txt": "main-v1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            message="main v1",
            contract=contract_for(branch_a, "svc-a", rt_a),
        )
        sha_feed_1 = commit_branch(
            work_b,
            branch_b,
            {"app/branch.txt": "feed-v1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            message="feed v1",
            contract=contract_for(branch_b, "svc-b", rt_b),
        )
        # Deploy v1 on both branches and fetch both into shared bare mirror
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][1]["status"], "DEPLOYED")

        # Add a manual-gate commit on main and a second commit on feed
        sha_main_2 = commit_branch(
            self.h.work,
            branch_a,
            {"app/branch.txt": "main-v2", "macmini/cd-puller/note.txt": "gated"},
            message="main gated",
        )
        sha_feed_2 = commit_branch(
            work_b,
            branch_b,
            {"app/branch.txt": "feed-v2", "macmini/cd-puller/note.txt": "feed gated"},
            message="feed gated",
        )
        r_gate = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r_gate["repos"][0]["status"], "MANUAL_GATE")
        self.assertEqual(r_gate["repos"][1]["status"], "MANUAL_GATE")

        state_path = self.h.cd_root / "state.json"
        orig_bytes = state_path.read_bytes()
        st_before = cd.load_state(state_path)
        self.assertIn(sha_main_2, st_before["repos"]["qw2811569/demo"]["manual_gate_shas"])

        # Case 1: Approving feed branch SHA against bare repo name (main) MUST fail,
        # list registered ids, and leave state.json byte-for-byte unchanged
        with self.assertRaises(cd.CdError) as ctx_wrong:
            cd.approve_gate(reg, "qw2811569/demo", sha_feed_2, now_utc=SAFE_NOW + timedelta(minutes=11))
        self.assertEqual(ctx_wrong.exception.code, "GATE_SHA_NOT_ON_BRANCH")
        self.assertIn("demo-feed", ctx_wrong.exception.detail)
        self.assertIn("qw2811569/demo", ctx_wrong.exception.detail)
        self.assertEqual(state_path.read_bytes(), orig_bytes)

        # Case 2: Approving feed branch ancestor and tip against the right id ("demo-feed") succeeds,
        # and leaves main's pending manual_gate_shas untouched
        res_anc = cd.approve_gate(reg, "demo-feed", sha_feed_1, now_utc=SAFE_NOW + timedelta(minutes=12))
        self.assertEqual(res_anc["id"], "demo-feed")
        self.assertEqual(res_anc["approved_gate_sha"], sha_feed_1)
        res_tip = cd.approve_gate(reg, "demo-feed", sha_feed_2, now_utc=SAFE_NOW + timedelta(minutes=13))
        self.assertEqual(res_tip["id"], "demo-feed")
        self.assertEqual(res_tip["approved_gate_sha"], sha_feed_2)
        st_after = cd.load_state(state_path)
        self.assertIn(sha_main_2, st_after["repos"]["qw2811569/demo"]["manual_gate_shas"])
        self.assertNotIn("approved_gate_sha", st_after["repos"]["qw2811569/demo"])
        self.assertEqual(st_after["repos"]["demo-feed"]["approved_gate_sha"], sha_feed_2)
        self.assertTrue(sha_main_1)  # silence unused

        # Case 3: Single-entry repo — mirror missing or SHA still missing after fetch -> reject
        single_root = self.root / "single-gate"
        single_root.mkdir(parents=True, exist_ok=True)
        h_single = CdHarness(single_root, self.api, self.port, branch="main")
        sha_unfetched = h_single.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=h_single.default_contract(),
            message="unfetched",
        )
        single_state = h_single.cd_root / "state.json"
        self.assertFalse(single_state.exists())
        with self.assertRaises(cd.CdError) as ctx_miss_mirror:
            cd.approve_gate(h_single.registry, "qw2811569/demo", sha_unfetched, now_utc=SAFE_NOW)
        self.assertEqual(ctx_miss_mirror.exception.code, "GATE_SHA_NOT_IN_MIRROR")
        self.assertIn("等下一輪再核准", ctx_miss_mirror.exception.detail)
        self.assertFalse(single_state.exists())

        # The mirror exists but the requested SHA is absent even on the remote.
        self.assertEqual(cd.run_once(h_single.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        single_orig = single_state.read_bytes()
        with self.assertRaises(cd.CdError) as ctx_miss_sha:
            cd.approve_gate(h_single.registry, "qw2811569/demo", "a" * 40, now_utc=SAFE_NOW + timedelta(minutes=1))
        self.assertEqual(ctx_miss_sha.exception.code, "GATE_SHA_NOT_IN_MIRROR")
        self.assertIn("等下一輪再核准", ctx_miss_sha.exception.detail)
        self.assertEqual(single_state.read_bytes(), single_orig)

        # Case 4: Single-entry repo — mirror HAS another branch's commit not on registered branch -> reject
        other_work = single_root / "other-work"
        subprocess.run(["git", "clone", str(h_single.remote), str(other_work)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(other_work), "config", "user.email", "test@jcv.invalid"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(other_work), "config", "user.name", "CD Test"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(other_work), "checkout", "-B", "side-branch", sha_unfetched], check=True, capture_output=True)
        (other_work / "app" / "ver.txt").write_text("side", encoding="utf-8")
        subprocess.run(["git", "-C", str(other_work), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(other_work), "commit", "-m", "side"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(other_work), "push", "origin", "side-branch"], check=True, capture_output=True)
        sha_side = subprocess.run(
            ["git", "-C", str(other_work), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        mirror_single = h_single.cd_root / "mirrors" / "qw2811569__demo.git"
        cd.ensure_bare_mirror_and_fetch(mirror_single, str(h_single.remote), "side-branch", sha_side)
        with self.assertRaises(cd.CdError) as ctx_side:
            cd.approve_gate(h_single.registry, "qw2811569/demo", sha_side, now_utc=SAFE_NOW + timedelta(minutes=2))
        self.assertEqual(ctx_side.exception.code, "GATE_SHA_NOT_ON_BRANCH")
        self.assertEqual(single_state.read_bytes(), single_orig)
        # Registered branch tip succeeds
        res_ok = cd.approve_gate(h_single.registry, "qw2811569/demo", sha_unfetched, now_utc=SAFE_NOW + timedelta(minutes=3))
        self.assertEqual(res_ok["approved_gate_sha"], sha_unfetched)

    def test_jo78_r1_major1_pr_stale_green_revoked_on_403_and_minor3_retry(self) -> None:
        # Exact R1 major 1 replay:
        # t=0: PR check A is green, main check B is pending -> WAIT_CI
        # t=10: main B turns green, PR re-check returns 403 -> MUST NOT deploy on stale PR A green; api_calls counts 403
        # t=12: PR check A is now red on server, throttled (0 PR calls) -> MUST STILL NOT deploy on stale green
        # t=20: PR re-check succeeds with A red -> WAIT_CI
        # t=30: PR check A reruns green -> DEPLOYED
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()
        c["required_checks"] = ["A", "B"]
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 stale pr",
            mark_green=False,
        )
        head1 = "a" * 40
        self.h.set_pr(sha1, pr_number=111, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        with self.api.lock:
            self.api.check_runs_by_sha[head1] = [{"id": 1, "name": "A", "status": "completed", "conclusion": "success"}]
            self.api.etag_by_sha[head1] = '"pr-0"'
            self.api.check_runs_by_sha[sha1] = [
                {"id": 10, "name": "A", "status": "in_progress", "conclusion": None},
                {"id": 11, "name": "B", "status": "in_progress", "conclusion": None},
            ]
            self.api.etag_by_sha[sha1] = '"m1-0"'

        r0 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r0["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r0["repos"][0]["ci_pr_checks"], ["A"])

        with self.api.lock:
            self.api.check_runs_by_sha[sha1] = [
                {"id": 10, "name": "A", "status": "in_progress", "conclusion": None},
                {"id": 11, "name": "B", "status": "completed", "conclusion": "success"},
            ]
            self.api.etag_by_sha[sha1] = '"m1-10"'
            self.api.check_runs_error_by_sha[head1] = ("http", 403, {"message": "rate limit"})
        r10 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r10["repos"][0]["status"], "WAIT_CI")
        self.assertFalse((self.h.runtime_root / "current").exists())
        self.assertEqual(r10["api_calls"], 2)  # 1 main + 1 failed PR

        # At t=12, PR A is red on server, still inside 10m throttle -> MUST NOT reuse stale green from t=0
        with self.api.lock:
            self.api.check_runs_error_by_sha.pop(head1, None)
            self.api.check_runs_by_sha[head1] = [{"id": 2, "name": "A", "status": "completed", "conclusion": "failure"}]
            self.api.etag_by_sha[head1] = '"pr-20"'
        pr_calls_before = self.api.check_runs_calls_by_sha.get(head1, 0)
        r12 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=12))
        self.assertEqual(r12["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r12["api_calls"], 0)
        self.assertEqual(self.api.check_runs_calls_by_sha.get(head1, 0), pr_calls_before)
        self.assertFalse((self.h.runtime_root / "current").exists())

        # t=20: PR re-check runs and sees A red -> WAIT_CI (minor 3: failed/missing PR check IS re-polled every 10m)
        r20 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r20["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(self.api.check_runs_calls_by_sha.get(head1, 0), pr_calls_before + 1)

        # t=30: PR A reruns green -> re-polled and deploys!
        with self.api.lock:
            self.api.check_runs_by_sha[head1] = [{"id": 3, "name": "A", "status": "completed", "conclusion": "success"}]
            self.api.etag_by_sha[head1] = '"pr-30"'
        r30 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))
        self.assertEqual(r30["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r30["repos"][0]["ci_source"], "pr:111")

    def test_jo78_r1_major2_main_403_after_green_blackout_preserves_unreachable_tracker(self) -> None:
        # Exact R1 major 2 replay:
        # Main is green during blackout -> WAIT_WINDOW.
        # After blackout, main API returns 403 -> MUST NOT deploy on stale green.
        # Next +2m tick (throttled) MUST still return error, NOT clear github_wait_tracker, and notify at 60m.
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract(
            blackout_windows=[
                {"kind": "weekly", "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "start": "15:00", "end": "16:00", "reason": "bw"}
            ]
        )
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 main blackout",
            mark_green=True,
        )
        t_bw = datetime(2026, 12, 12, 7, 30, 0, tzinfo=timezone.utc)  # 15:30 TPE
        r_wait = cd.run_once(self.h.registry, now_utc=t_bw)
        self.assertEqual(r_wait["repos"][0]["status"], "WAIT_WINDOW")

        # 16:05 TPE: blackout over, main API returns 403 -> MUST NOT deploy, api_calls == 1
        t_fail = datetime(2026, 12, 12, 8, 5, 0, tzinfo=timezone.utc)  # 16:05 TPE
        with self.api.lock:
            self.api.check_runs_error_by_sha[sha1] = ("http", 403, {"message": "forbidden"})
        r_403 = cd.run_once(self.h.registry, now_utc=t_fail)
        self.assertEqual(r_403["repos"][0]["status"], "GITHUB_API_HTTP_ERROR")
        self.assertEqual(r_403["api_calls"], 1)
        self.assertFalse((self.h.runtime_root / "current").exists())

        # 16:07 TPE: throttled (0 API calls), MUST keep github_wait_tracker and stay in error state
        r_403_mid = cd.run_once(self.h.registry, now_utc=t_fail + timedelta(minutes=2))
        self.assertEqual(r_403_mid["repos"][0]["status"], "GITHUB_API_HTTP_ERROR")
        self.assertEqual(r_403_mid["api_calls"], 0)
        self.assertFalse((self.h.runtime_root / "current").exists())
        st_mid = cd.load_state(self.h.cd_root / "state.json")
        self.assertIn("github_wait_tracker", st_mid["repos"]["qw2811569/demo"])

        # Advance to 17:05 TPE (60 min unreachable) -> sends GITHUB_UNREACHABLE notification once
        for m in range(6, 61, 6):
            r_step = cd.run_once(self.h.registry, now_utc=t_fail + timedelta(minutes=m))
            self.assertEqual(r_step["repos"][0]["status"], "GITHUB_API_HTTP_ERROR")
        self.assertEqual(len(self.api.telegram_calls), 1)
        self.assertIn("連不到 GitHub", self.api.telegram_calls[0]["payload"]["text"].splitlines()[0])

        # Recover at 17:12 -> deploys and clears github_wait_tracker
        with self.api.lock:
            self.api.check_runs_error_by_sha.pop(sha1, None)
        r_ok = cd.run_once(self.h.registry, now_utc=t_fail + timedelta(minutes=67))
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        st_ok = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn("github_wait_tracker", st_ok["repos"]["qw2811569/demo"])

    def test_jo78_r1_a5_pulls_empty_or_unmerged_retries_15m_then_settles(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()

        # 1) /pulls returns [] at t=0, still [] at t=5, PR appears at t=10 -> deploys via PR!
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 delayed pr",
            mark_green=False,
        )
        head1 = "1" * 40
        self.h.set_ci(sha1, "in_progress", None, etag='"a5-m1"')
        with self.api.lock:
            self.api.pulls_by_sha[sha1] = []
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "WAIT_CI")
        self.h.set_pr(sha1, pr_number=150, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        self.h.set_ci(head1, "completed", "success", etag='"a5-p1"')
        r_late = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r_late["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r_late["repos"][0]["ci_source"], "pr:150")

        # 2) /pulls returns unmerged PR at t=0, merged_at appears at t=5 -> deploys via PR!
        t2 = SAFE_NOW + timedelta(minutes=30)
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="v2 delayed merge", mark_green=False)
        head2 = "2" * 40
        self.h.set_ci(sha2, "in_progress", None, etag='"a5-m2"')
        self.h.set_pr(sha2, pr_number=151, head_sha=head2, tree_sha=self.h.git_tree_sha(sha2), merged_at=None)
        self.h.set_ci(head2, "completed", "success", etag='"a5-p2"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t2)["repos"][0]["status"], "WAIT_CI")
        self.h.set_pr(sha2, pr_number=151, head_sha=head2, tree_sha=self.h.git_tree_sha(sha2), merged_at="2026-12-12T01:44:00Z")
        r_m = cd.run_once(self.h.registry, now_utc=t2 + timedelta(minutes=5))
        self.assertEqual(r_m["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r_m["repos"][0]["ci_source"], "pr:151")

        # 3) Always unmerged for 15m -> retries at 0, 5, 10 then settles ineligible at 15m
        t3 = SAFE_NOW + timedelta(hours=1)
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="v3 stays unmerged", mark_green=False)
        head3 = "3" * 40
        self.h.set_ci(sha3, "in_progress", None, etag='"a5-m3"')
        self.h.set_pr(sha3, pr_number=152, head_sha=head3, tree_sha=self.h.git_tree_sha(sha3), merged_at=None)
        pb = self.api.pulls_calls
        for m in (0, 5, 10, 15, 20):
            cd.run_once(self.h.registry, now_utc=t3 + timedelta(minutes=m))
        self.assertEqual(self.api.pulls_calls, pb + 3)

    def test_jo78_r1_major5_all_four_busiest_hour_scenarios_under_40(self) -> None:
        def _run_scenario(mode: str) -> tuple[int, int]:
            sc_api = FakeApiState()
            sc_srv, sc_port = start_fake_server(sc_api)
            try:
                sc_root = self.root / f"sc-{mode}"
                sc_root.mkdir(parents=True, exist_ok=True)
                hs: list[CdHarness] = []
                repos: list[dict] = []
                for idx in range(4):
                    sr = sc_root / f"r{idx}"
                    sr.mkdir(parents=True, exist_ok=True)
                    hi = CdHarness(sr, sc_api, sc_port, branch="main")
                    hi.registry["repos"][0]["repo"] = f"qw2811569/sc-{idx}"
                    hi.registry["repos"][0]["id"] = f"sc-{idx}"
                    ci = hi.default_contract()
                    ci["repo"] = f"qw2811569/sc-{idx}"
                    ci["components"][0]["id"] = f"svc-sc-{idx}"
                    ci["required_checks"] = ["ci/test"]
                    if mode == "wait_window" and idx < 2:
                        ci["blackout_windows"] = [
                            {"kind": "weekly", "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "start": "09:00", "end": "11:00", "reason": "bw"}
                        ]
                    if mode == "wait_busy" and idx < 2:
                        busy_py = sr / "busy.py"
                        busy_py.write_text("import sys; sys.exit(75)\n", encoding="utf-8")
                        ci["components"][0]["preflight"] = [[sys.executable, str(busy_py)]]
                    s0 = hi.commit_and_push({"app/ver.txt": "0"}, contract=ci, message="init", mark_green=True)
                    hs.append(hi)
                    repos.append(hi.registry["repos"][0])
                sc_reg = dict(hs[0].registry)
                sc_reg["cd_root"] = str(sc_root / "cd")
                sc_reg["ssd_mount_path"] = str(sc_root)
                sc_reg["repos"] = repos
                t_seed = datetime(2026, 12, 12, 1, 15, 0, tzinfo=timezone.utc)
                for i in range(4):
                    if mode == "wait_busy" and i < 2:
                        # Seed last_completed_sha directly so active commit hits preflight 75
                        st_path = sc_root / "cd" / "state.json"
                        st_path.parent.mkdir(parents=True, exist_ok=True)
                        st = cd.load_state(st_path)
                        s0_i = subprocess.run(["git", "-C", str(hs[i].work), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
                        st["repos"][f"sc-{i}"] = {
                            "last_completed_sha": s0_i,
                            "ci_green_sha": s0_i,
                            "approved_contract_sha256": None,
                            "ci_cache": {},
                            "blocked_shas": {},
                            "manual_gate_shas": {},
                        }
                        cd.atomic_write_json(st_path, st, mode=0o600)
                    else:
                        cd.run_once(sc_reg, now_utc=t_seed + timedelta(minutes=i * 2))

                for idx in range(2):
                    sha_n = hs[idx].commit_and_push({"app/ver.txt": "new"}, message=f"{mode}-{idx}", mark_green=False)
                    if mode == "two_pr_waiting":
                        hd = f"{idx + 1:040x}"
                        hs[idx].set_pr(sha_n, pr_number=200 + idx, head_sha=hd, tree_sha=hs[idx].git_tree_sha(sha_n))
                        hs[idx].set_ci(sha_n, "in_progress", None, etag=f'"m-{idx}"')
                        hs[idx].set_ci(hd, "in_progress", None, etag=f'"p-{idx}"')
                    elif mode == "two_403":
                        with sc_api.lock:
                            sc_api.check_runs_error_by_sha[sha_n] = ("http", 403, {"message": "forbidden"})
                    elif mode in ("wait_window", "wait_busy"):
                        hs[idx].set_ci(sha_n, "completed", "success", etag=f'"g-{idx}"')

                t_start = datetime(2026, 12, 12, 1, 30, 0, tzinfo=timezone.utc)  # 09:30 TPE (inside wait_window 09:00-11:00)
                reported = 0
                raw_before = sc_api.github_calls
                for step in range(30):
                    r = cd.run_once(sc_reg, now_utc=t_start + timedelta(minutes=step * 2))
                    reported += r["api_calls"]
                actual = sc_api.github_calls - raw_before
                return reported, actual
            finally:
                sc_srv.shutdown()
                sc_srv.server_close()

        for mode in ("two_pr_waiting", "two_403", "wait_window", "wait_busy"):
            reported, actual = _run_scenario(mode)
            self.assertEqual(reported, actual, mode)
            self.assertLess(actual, 40, f"{mode}: actual={actual}")

    def test_jo78_r1_major6_main_ever_failed_blocks_pr_and_watch_ends_on_all_complete(self) -> None:
        # Part A: Pre-deploy main red -> rerun main pending -> MUST NOT borrow PR green!
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()
        c["required_checks"] = ["c1", "c2"]
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 main red then rerun",
            mark_green=False,
        )
        head1 = "a" * 40
        self.h.set_pr(sha1, pr_number=160, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        with self.api.lock:
            self.api.check_runs_by_sha[head1] = [
                {"id": 1, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.check_runs_by_sha[sha1] = [
                {"id": 10, "name": "c1", "status": "completed", "conclusion": "failure"},
                {"id": 11, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.etag_by_sha[sha1] = '"m6-red1"'
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "CI_FAILED")
        # Rerun makes main pending -> must WAIT for main, NOT deploy via PR!
        with self.api.lock:
            self.api.check_runs_by_sha[sha1] = [
                {"id": 20, "name": "c1", "status": "in_progress", "conclusion": None},
                {"id": 11, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.etag_by_sha[sha1] = '"m6-pend"'
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r2["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r2["repos"][0]["ci_source"], "main")
        self.assertFalse((self.h.runtime_root / "current").exists())

        # Main turns green -> deploys as main
        with self.api.lock:
            self.api.check_runs_by_sha[sha1] = [
                {"id": 20, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 11, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.etag_by_sha[sha1] = '"m6-green"'
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r3["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r3["repos"][0]["ci_source"], "main")

        # Part B: Separate pre/post dedup AND watch stops once all main checks complete (even red)
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="v2 post-deploy red", mark_green=False)
        head2 = "b" * 40
        self.h.set_pr(sha2, pr_number=161, head_sha=head2, tree_sha=self.h.git_tree_sha(sha2))
        with self.api.lock:
            self.api.check_runs_by_sha[head2] = [
                {"id": 31, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 32, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.check_runs_by_sha[sha2] = [
                {"id": 41, "name": "c1", "status": "in_progress", "conclusion": None},
                {"id": 42, "name": "c2", "status": "in_progress", "conclusion": None},
            ]
            self.api.etag_by_sha[sha2] = '"m6-v2p"'
        t2 = SAFE_NOW + timedelta(minutes=20)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t2)["repos"][0]["status"], "DEPLOYED")
        # Even if ci_failed_notified_sha was already set pre-deploy, post-deploy alert MUST STILL fire once!
        st_seed = cd.load_state(self.h.cd_root / "state.json")
        st_seed["repos"]["qw2811569/demo"]["ci_failed_notified_sha"] = sha2
        cd.atomic_write_json(self.h.cd_root / "state.json", st_seed, mode=0o600)

        with self.api.lock:
            self.api.check_runs_by_sha[sha2] = [
                {"id": 41, "name": "c1", "status": "completed", "conclusion": "failure"},
                {"id": 42, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.etag_by_sha[sha2] = '"m6-v2red"'
        tg_before = len(self.api.telegram_calls)
        r_red = cd.run_once(self.h.registry, now_utc=t2 + timedelta(minutes=5))
        self.assertEqual(r_red["repos"][0]["post_deploy_ci"]["status"], "CI_FAILED")
        self.assertEqual(len(self.api.telegram_calls), tg_before + 1)
        self.assertIn("這版已經先裝好了，沒有自動退回", self.api.telegram_calls[-1]["payload"]["text"].splitlines()[0])
        # All main checks completed -> watch cleared immediately (0 API calls next tick)
        st_after = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn("post_deploy_ci_watch", st_after["repos"]["qw2811569/demo"])
        self.assertEqual(cd.run_once(self.h.registry, now_utc=t2 + timedelta(minutes=10))["api_calls"], 0)

    def test_jo78_r1_major7_post_deploy_red_persists_in_pending_across_new_sha_and_green_rerun(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()
        c["required_checks"] = ["c1"]
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 pr pending alert",
            mark_green=False,
        )
        head1 = "a" * 40
        self.h.set_pr(sha1, pr_number=170, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        self.h.set_ci(head1, "completed", "success", name="c1", etag='"p170"')
        self.h.set_ci(sha1, "in_progress", None, name="c1", etag='"m170-p"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        # Main turns red while Telegram fails -> stored in pending_notifications
        self.h.set_ci(sha1, "completed", "failure", name="c1", etag='"m170-r"')
        with patch.object(cd, "dispatch_telegram", return_value=(False, "HTTP_500")):
            r_fail = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r_fail["repos"][0]["post_deploy_ci"]["status"], "CI_FAILED")
        st_pend = cd.load_state(self.h.cd_root / "state.json")
        self.assertTrue(any(p.get("kind") == "POST_DEPLOY_CI_FAILED" and p.get("sha") == sha1 for p in st_pend.get("pending_notifications", [])))

        # Branch gets a new green SHA before retry -> pending POST_DEPLOY_CI_FAILED MUST STILL be delivered!
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="v2 new sha", mark_green=False)
        self.h.set_ci(sha2, "completed", "success", name="c1", etag='"m171-g"')
        tg_before = len(self.api.telegram_calls)
        r_next = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r_next["repos"][0]["status"], "DEPLOYED")
        sent_texts = [x["payload"]["text"] for x in self.api.telegram_calls[tg_before:]]
        self.assertTrue(any("這版已經先裝好了，沒有自動退回" in txt and sha1[:12] in txt for txt in sent_texts), sent_texts)
        st_done = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_done.get("pending_notifications", []), [])

        # Also test rerun turning green on same SHA before retry -> pending alert STILL delivered!
        sha3 = self.h.commit_and_push({"app/ver.txt": "3"}, message="v3 rerun green", mark_green=False)
        head3 = "c" * 40
        self.h.set_pr(sha3, pr_number=172, head_sha=head3, tree_sha=self.h.git_tree_sha(sha3))
        self.h.set_ci(head3, "completed", "success", name="c1", etag='"p172"')
        self.h.set_ci(sha3, "in_progress", None, name="c1", etag='"m172-p"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))["repos"][0]["status"], "DEPLOYED")
        self.h.set_ci(sha3, "completed", "failure", name="c1", etag='"m172-r"')
        with patch.object(cd, "dispatch_telegram", return_value=(False, "HTTP_500")):
            cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.h.set_ci(sha3, "completed", "success", name="c1", etag='"m172-g"')
        tg_before2 = len(self.api.telegram_calls)
        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=30))
        sent_texts2 = [x["payload"]["text"] for x in self.api.telegram_calls[tg_before2:]]
        self.assertTrue(any("這版已經先裝好了，沒有自動退回" in txt and sha3[:12] in txt for txt in sent_texts2), sent_texts2)

    def test_jo78_r1_minor1_malformed_github_payload_does_not_abort_other_repos(self) -> None:
        h_bad = CdHarness(self.root / "bad-repo", self.api, self.port, branch="main")
        h_good = CdHarness(self.root / "good-repo", self.api, self.port, branch="main")
        h_bad.registry["repos"][0]["repo"] = "qw2811569/bad"
        h_bad.registry["repos"][0]["id"] = "bad"
        h_good.registry["repos"][0]["repo"] = "qw2811569/good"
        h_good.registry["repos"][0]["id"] = "good"
        c_bad = h_bad.default_contract(); c_bad["repo"] = "qw2811569/bad"; c_bad["components"][0]["id"] = "svc-bad"
        c_good = h_good.default_contract(); c_good["repo"] = "qw2811569/good"; c_good["components"][0]["id"] = "svc-good"
        sha_bad = h_bad.commit_and_push({"app/ver.txt": "1"}, contract=c_bad, mark_green=False)
        sha_good = h_good.commit_and_push({"app/ver.txt": "1"}, contract=c_good, mark_green=True)

        reg = dict(h_bad.registry)
        reg["cd_root"] = str(self.root / "m1-cd")
        reg["ssd_mount_path"] = str(self.root)
        reg["repos"] = [h_bad.registry["repos"][0], h_good.registry["repos"][0]]

        # 1) check_run id: "oops" -> bad repo returns error, good repo still deploys!
        with self.api.lock:
            self.api.check_runs_by_sha[sha_bad] = [{"id": "oops", "name": "ci/test", "status": "completed", "conclusion": "success"}]
        r1 = cd.run_once(reg, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "GITHUB_API_INVALID_PAYLOAD")
        self.assertEqual(r1["repos"][1]["status"], "DEPLOYED")
        self.assertEqual(r1["repos"][1]["sha"], sha_good)

        # 2) total_count: null -> raises CdError with api_calls=1 (never TypeError)
        with self.api.lock:
            self.api.check_runs_error_by_sha[sha_bad] = ("http", 200, {"total_count": None, "check_runs": []})
        with self.assertRaises(cd.CdError) as ctx_tc:
            cd.fetch_check_runs(h_bad.base_url, "qw2811569/bad", sha_bad)
        self.assertEqual(ctx_tc.exception.code, "GITHUB_API_INVALID_PAYLOAD")
        self.assertEqual(ctx_tc.exception.api_calls, 1)

    def test_jo78_r1_minor6_bearer_ascii_cjk_punctuation_and_safe_truncation(self) -> None:
        # 1) ASCII-only Bearer token preserves trailing CJK punctuation and error message
        raw_cjk = "Bearer abc.def，資料庫連線失敗"
        r_cjk = cd.redact_secrets(raw_cjk, ())
        self.assertEqual(r_cjk, "Bearer [REDACTED]，資料庫連線失敗")
        self.assertEqual(cd.redact_secrets(r_cjk, ()), r_cjk)

        # 2) Truncation right inside [REDACTED] or dangling Bearer/Authorization prefix never corrupts or grows
        for prefix_len in range(180, 198):
            for tail in ("[REDACTED] after", "Bearer secret.token.here", "Authorization: Basic dXNlcjpwYXNz"):
                sample = ("x" * prefix_len) + tail
                red1 = cd.redact_secrets(sample, ())
                t1 = cd._sanitize_single_line(red1, max_len=200)
                t2 = cd._sanitize_single_line(cd.redact_secrets(t1, ()), max_len=200)
                self.assertEqual(t1, t2, f"prefix={prefix_len}, tail={tail}")
                self.assertLessEqual(len(t2), 200, f"prefix={prefix_len}, tail={tail}")
                self.assertNotIn("secret.token.here", t2)
                self.assertNotIn("dXNlcjpwYXNz", t2)
                if "[" in t2:
                    self.assertNotIn("[REDAC", t2.replace("[REDACTED]", ""))

    def test_jo78_r2_major1_pre_deploy_freshness_uses_current_time(self) -> None:
        # Exact R2 major 1 replay:
        # t=0: main green, preflight exits 75 (WAIT_BUSY).
        # t=4m: unpinned run_once() starts; ls-remote/fetch takes 65s so now is t+305s (>= 300s).
        # Must NOT deploy on the expired green check — must WAIT_CI for next tick with 0 extra API calls.
        self.h.registry["repos"][0]["display_name"] = "看板"
        busy_py = self.root / "busy_once.py"
        busy_flag = self.root / "busy.flag"
        busy_flag.write_text("1", encoding="utf-8")
        busy_py.write_text(
            "import pathlib, sys\n"
            f"p = pathlib.Path({str(busy_flag)!r})\n"
            "sys.exit(75 if p.exists() else 0)\n",
            encoding="utf-8",
        )
        c = self.h.default_contract()
        c["components"][0]["preflight"] = [[sys.executable, str(busy_py)]]
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 freshness",
            mark_green=True,
        )
        t0 = datetime(2026, 12, 12, 1, 15, 0, tzinfo=timezone.utc)
        with patch.object(cd, "utc_now", return_value=t0):
            r0 = cd.run_once(self.h.registry)
        self.assertEqual(r0["repos"][0]["status"], "WAIT_BUSY")

        busy_flag.unlink()
        orig_fetch = cd.ensure_bare_mirror_and_fetch
        with patch.object(cd, "utc_now", return_value=t0 + timedelta(minutes=4)) as mock_now:
            def _slow_fetch(*args, **kwargs):
                orig_fetch(*args, **kwargs)
                mock_now.return_value += timedelta(seconds=65)

            with patch.object(cd, "ensure_bare_mirror_and_fetch", side_effect=_slow_fetch):
                r4 = cd.run_once(self.h.registry)
        self.assertEqual(r4["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r4["api_calls"], 0)
        self.assertFalse((self.h.runtime_root / "current").exists())

        # Next tick at t=6m re-polls main and deploys normally
        with patch.object(cd, "utc_now", return_value=t0 + timedelta(minutes=6)):
            r6 = cd.run_once(self.h.registry)
        self.assertEqual(r6["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

        # Also check PR freshness expiring during fetch
        busy_flag.write_text("1", encoding="utf-8")
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="v2 pr freshness", mark_green=False)
        head2 = "b" * 40
        self.h.set_pr(sha2, pr_number=210, head_sha=head2, tree_sha=self.h.git_tree_sha(sha2))
        self.h.set_ci(sha2, "in_progress", None, etag='"m2-f"')
        self.h.set_ci(head2, "completed", "success", etag='"p2-f"')
        t2 = t0 + timedelta(minutes=20)
        with patch.object(cd, "utc_now", return_value=t2):
            self.assertEqual(cd.run_once(self.h.registry)["repos"][0]["status"], "WAIT_BUSY")

        busy_flag.unlink()
        orig_diff = cd.git_changed_files
        bumped = [False]
        with patch.object(cd, "utc_now", return_value=t2 + timedelta(minutes=9)) as mock_now2:
            def _slow_diff(*args, **kwargs):
                res = orig_diff(*args, **kwargs)
                if not bumped[0]:
                    bumped[0] = True
                    mock_now2.return_value += timedelta(seconds=65)
                return res

            with patch.object(cd, "git_changed_files", side_effect=_slow_diff):
                r_pr_exp = cd.run_once(self.h.registry)
        self.assertEqual(r_pr_exp["repos"][0]["status"], "WAIT_CI")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, sha1)

    def test_jo78_r2_major2_upgrade_from_legacy_state_preserves_main_red_lock(self) -> None:
        # Exact legacy JO-74 state.json format (no JO-78 keys) where sha1 already failed main CI & notified.
        self.h.registry["repos"][0]["display_name"] = "看板"
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="v1 legacy red",
            mark_green=False,
        )
        head1 = "a" * 40
        self.h.set_pr(sha1, pr_number=220, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        self.h.set_ci(head1, "completed", "success", etag='"p220"')
        self.h.set_ci(sha1, "in_progress", None, etag='"m220-rerun"')

        self.h.cd_root.mkdir(parents=True, exist_ok=True)
        legacy_state = {
            "schema": "jcv.cd-state/v1",
            "updated_at_utc": "2026-12-31T01:00:00+00:00",
            "repos": {
                "qw2811569/demo": {
                    "last_completed_sha": None,
                    "ci_green_sha": None,
                    "approved_contract_sha256": None,
                    "ci_cache": {
                        "sha": sha1,
                        "etag": '"m220-old-red"',
                        "check_runs": [
                            {
                                "id": 100,
                                "name": "ci/test",
                                "status": "completed",
                                "conclusion": "failure",
                                "started_at": None,
                                "completed_at": None,
                            }
                        ],
                    },
                    "blocked_shas": {},
                    "manual_gate_shas": {},
                    "ci_failed_notified_sha": sha1,
                }
            },
            "components": {},
        }
        cd.atomic_write_json(self.h.cd_root / "state.json", legacy_state, mode=0o600)

        pulls_before = self.api.pulls_calls
        r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r1["repos"][0]["ci_source"], "main")
        self.assertEqual(self.api.pulls_calls, pulls_before)
        self.assertFalse((self.h.runtime_root / "current").exists())

    def test_jo78_r2_major3_main_red_recorded_before_fetch_failure_blocks_pr(self) -> None:
        # Exact R2 major 3 replay:
        # t=0: main API returns red required check, git fetch fails.
        # t=2m, t=4m: git fetch still fails (main check-runs throttled).
        # t=6m: git fetch recovers, main is now rerunning in_progress, PR is green.
        # Must NOT borrow PR green because main red was recorded before fetch failed!
        self.h.registry["repos"][0]["display_name"] = "看板"
        c = self.h.default_contract()
        c["required_checks"] = ["ci/test"]
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=c,
            message="v1 red before fetch fail",
            mark_green=False,
        )
        head1 = "a" * 40
        self.h.set_pr(sha1, pr_number=230, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        self.h.set_ci(head1, "completed", "success", etag='"p230"')
        self.h.set_ci(sha1, "completed", "failure", etag='"m230-red"')

        with patch.object(cd, "ensure_bare_mirror_and_fetch", side_effect=cd.CdError("GIT_FETCH_FAILED", "conn reset")):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "GIT_FETCH_FAILED")
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=2))["repos"][0]["status"], "GIT_FETCH_FAILED")
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=4))["repos"][0]["status"], "GIT_FETCH_FAILED")

        self.h.set_ci(sha1, "in_progress", None, etag='"m230-rerun"')
        pulls_before = self.api.pulls_calls
        r6 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=6))
        self.assertEqual(r6["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r6["repos"][0]["ci_source"], "main")
        self.assertEqual(self.api.pulls_calls, pulls_before)
        self.assertFalse((self.h.runtime_root / "current").exists())

        # A non-required failed check recorded before fetch fail must NOT block PR recognition
        sha2 = self.h.commit_and_push({"app/ver.txt": "2"}, message="v2 non-req red", mark_green=False)
        head2 = "b" * 40
        self.h.set_pr(sha2, pr_number=231, head_sha=head2, tree_sha=self.h.git_tree_sha(sha2))
        self.h.set_ci(head2, "completed", "success", etag='"p231"')
        with self.api.lock:
            self.api.check_runs_by_sha[sha2] = [
                {"id": 1, "name": "ci/test", "status": "in_progress", "conclusion": None},
                {"id": 2, "name": "optional/lint", "status": "completed", "conclusion": "failure"},
            ]
            self.api.etag_by_sha[sha2] = '"m231-opt"'
        with patch.object(cd, "ensure_bare_mirror_and_fetch", side_effect=cd.CdError("GIT_FETCH_FAILED", "conn reset")):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=12))["repos"][0]["status"], "GIT_FETCH_FAILED")
        r_ok = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=18))
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r_ok["repos"][0]["ci_source"], "pr:231")

    def test_jo78_r2_major4_multi_component_partial_deploy_notifies_once_with_uninstalled_list(self) -> None:
        # Exact R2 major 4 replay:
        # Multi-component repo (svc-main + svc-second).
        # t=0: svc-main deploys via PR (svc-second deferred).
        # t=6: main finishes ALL required checks with failure -> sends ONE alert saying「已經先裝好了」
        #      and lists svc-second as staying on old version; clears post_deploy_ci_watch.
        # t=12: svc-second still not deployed & main still red -> NO second「這版沒裝」notification!
        self.h.registry["repos"][0]["display_name"] = "看板"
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
        c["required_checks"] = ["c1", "c2"]
        sha1 = self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok", "other/x.txt": "1"},
            contract=c,
            message="v1 multi pr",
            mark_green=False,
        )
        head1 = "a" * 40
        self.h.set_pr(sha1, pr_number=240, head_sha=head1, tree_sha=self.h.git_tree_sha(sha1))
        with self.api.lock:
            self.api.check_runs_by_sha[head1] = [
                {"id": 1, "name": "c1", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.check_runs_by_sha[sha1] = [
                {"id": 10, "name": "c1", "status": "in_progress", "conclusion": None},
                {"id": 11, "name": "c2", "status": "in_progress", "conclusion": None},
            ]
            self.api.etag_by_sha[sha1] = '"m240-p"'

        r0 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r0["repos"][0]["component"], "svc-main")
        self.assertEqual(r0["repos"][0]["status"], "DEPLOYED")
        tg_after_deploy = len(self.api.telegram_calls)

        with self.api.lock:
            self.api.check_runs_by_sha[sha1] = [
                {"id": 10, "name": "c1", "status": "completed", "conclusion": "failure"},
                {"id": 11, "name": "c2", "status": "completed", "conclusion": "success"},
            ]
            self.api.etag_by_sha[sha1] = '"m240-red"'
        r6 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=6))
        self.assertEqual(r6["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(len(self.api.telegram_calls), tg_after_deploy + 1)
        alert1 = self.api.telegram_calls[-1]["payload"]["text"]
        self.assertIn("這版已經先裝好了，沒有自動退回", alert1.splitlines()[0])
        self.assertIn("svc-second", alert1)
        self.assertNotIn("這版沒裝", alert1)
        st6 = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn("post_deploy_ci_watch", st6["repos"]["qw2811569/demo"])

        # Next tick after watch is cleared -> MUST NOT send「這版沒裝」!
        r12 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=12))
        self.assertEqual(r12["repos"][0]["status"], "CI_FAILED")
        self.assertEqual(len(self.api.telegram_calls), tg_after_deploy + 1)

    def test_jo78_r3_major1_legacy_notified_sha_does_not_overwrite_newer_sha_failure(self) -> None:
        # Exact R3 major 1 replay:
        # sha_a failed previously and set ci_failed_notified_sha = sha_a.
        # sha_b arrives: t=0 main red & fetch fails -> saves main_failed_checks for sha_b.
        # t=2 load_state() runs -> MUST NOT overwrite sha_b's main_failed_checks with sha_a!
        # t=6 fetch recovers while sha_b is re-running in_progress and PR is green -> MUST WAIT_CI, not borrow PR.
        self.h.registry["repos"][0]["display_name"] = "看板"
        sha_a = self.h.commit_and_push(
            {"app/ver.txt": "a", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
            contract=self.h.default_contract(),
            message="sha_a red",
            mark_green=False,
        )
        self.h.set_ci(sha_a, "completed", "failure", etag='"r3-a-red"')
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "CI_FAILED")
        st_a = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_a["repos"]["qw2811569/demo"]["ci_failed_notified_sha"], sha_a)

        sha_b = self.h.commit_and_push({"app/ver.txt": "b"}, message="sha_b red then rerun", mark_green=False)
        head_b = "b" * 40
        self.h.set_pr(sha_b, pr_number=301, head_sha=head_b, tree_sha=self.h.git_tree_sha(sha_b))
        self.h.set_ci(head_b, "completed", "success", etag='"r3-pb"')
        self.h.set_ci(sha_b, "completed", "failure", etag='"r3-b-red"')

        t0 = SAFE_NOW + timedelta(minutes=10)
        with patch.object(cd, "ensure_bare_mirror_and_fetch", side_effect=cd.CdError("GIT_FETCH_FAILED", "conn reset")):
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t0)["repos"][0]["status"], "GIT_FETCH_FAILED")
            self.assertEqual(cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=2))["repos"][0]["status"], "GIT_FETCH_FAILED")

        st_mid = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st_mid["repos"]["qw2811569/demo"]["main_failed_checks"]["sha"], sha_b)

        self.h.set_ci(sha_b, "in_progress", None, etag='"r3-b-rerun"')
        pulls_before = self.api.pulls_calls
        r6 = cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=6))
        self.assertEqual(r6["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r6["repos"][0]["ci_source"], "main")
        self.assertEqual(self.api.pulls_calls, pulls_before)
        self.assertFalse((self.h.runtime_root / "current").exists())

    def test_jo78_r3_major2_freshness_rechecked_before_second_component(self) -> None:
        # Exact R3 major 2 replay:
        # Two components: svc-main (app/**) and svc-second (other/**).
        # t=0, t=2: both busy while main is GREEN (ci_poll.last_attempt_utc = t0).
        # t=4: fetch takes 5s, svc-main takes 58s and returns WAIT_BUSY -> elapsed is 303s (>= 300s).
        # Freshness MUST be rechecked before entering svc-second -> WAIT_CI, svc-second NOT deployed!
        self.h.registry["repos"][0]["display_name"] = "看板"
        second_root = self.h.ssd_root / "svc-second"
        self.h.registry["repos"][0]["allowed_runtime_roots"].append(str(second_root))
        busy_py = self.root / "r3_busy.py"
        busy_py.write_text("import sys; sys.exit(75)\n", encoding="utf-8")
        second_busy_flag = self.root / "r3_second_busy.flag"
        second_busy_flag.write_text("1", encoding="utf-8")
        second_busy_py = self.root / "r3_second_busy.py"
        second_busy_py.write_text(
            "import pathlib, sys\n"
            f"p = pathlib.Path({str(second_busy_flag)!r})\n"
            "sys.exit(75 if p.exists() else 0)\n",
            encoding="utf-8",
        )
        comp_b = {
            "id": "svc-second",
            "runtime_root": str(second_root),
            "path_filters": ["other/**"],
            "budget_sec": 120,
            "preflight": [[sys.executable, str(second_busy_py)]],
            "prepare_release": [[sys.executable, str(self.h.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
            "activate": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
            "healthcheck": [[sys.executable, str(self.h.ops_script), "check", "{current_link}", "health_mode"]],
            "rollback": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
        }
        c = self.h.default_contract(extra_components=[comp_b])
        c["components"][0]["preflight"] = [[sys.executable, str(busy_py)]]
        self.h.commit_and_push(
            {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok", "other/x.txt": "1"},
            contract=c,
            message="v1 two comps freshness",
            mark_green=True,
        )

        t0 = datetime(2026, 12, 12, 1, 15, 0, tzinfo=timezone.utc)
        with patch.object(cd, "utc_now", return_value=t0):
            r0 = cd.run_once(self.h.registry)
        self.assertEqual(r0["repos"][0]["status"], "WAIT_BUSY")

        second_busy_flag.unlink()

        orig_fetch = cd.ensure_bare_mirror_and_fetch
        orig_deploy = cd._deploy_component
        with patch.object(cd, "utc_now", return_value=t0 + timedelta(minutes=4)) as mock_now:
            def _slow_fetch(*args, **kwargs):
                orig_fetch(*args, **kwargs)
                mock_now.return_value += timedelta(seconds=5)

            def _slow_first_deploy(*args, **kwargs):
                res = orig_deploy(*args, **kwargs)
                if kwargs.get("comp", {}).get("id") == "svc-main":
                    mock_now.return_value += timedelta(seconds=58)
                return res

            with patch.object(cd, "ensure_bare_mirror_and_fetch", side_effect=_slow_fetch), patch.object(
                cd, "_deploy_component", side_effect=_slow_first_deploy
            ):
                r4 = cd.run_once(self.h.registry)

        self.assertEqual(r4["repos"][0]["status"], "WAIT_CI")
        self.assertEqual(r4["api_calls"], 0)
        self.assertFalse((second_root / "current").exists())
        self.assertFalse((self.h.runtime_root / "current").exists())

    def _jo82_write_prep_tx(self, sha: str, prev_sha: str | None, *, comp_id: str = "svc-main", repo_entry: dict | None = None, stg_name: str | None = None) -> tuple[Path, Path]:
        entry = repo_entry or self.h.registry["repos"][0]
        sname = stg_name or f"{comp_id}-{sha[:12]}-deadbeef"
        stg_dir = self.h.cd_root / "staging" / sname
        stg_dir.mkdir(parents=True, exist_ok=True)
        entry_id = entry.get("id") if isinstance(entry.get("id"), str) and entry.get("id") else None
        tp = cd._prep_tx_path(self.h.cd_root, entry, comp_id)
        cd._write_prep_tx(tp, {
            "schema": "jcv.cd-prepare-tx/v1", "repo": entry["repo"], "registry_id": entry_id,
            "component": comp_id, "sha": sha, "prev_sha": prev_sha, "staging_name": sname,
            "started_at_utc": cd.format_iso_utc(SAFE_NOW),
        })
        return tp, stg_dir

    def test_jo82_prep_tx_cleans_interrupted_update_and_initial_deploy_and_push_v3(self) -> None:
        # Initial deploy (prev_sha=None) interrupted in prepare
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        (self.h.runtime_root / "releases" / v1).mkdir(parents=True, exist_ok=True)
        tp1, stg1 = self._jo82_write_prep_tx(v1, None)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertFalse(tp1.exists())
        self.assertFalse(stg1.exists())

        # Update interrupted on v2, then v3 pushed -> cleans v2 & staging & tx, deploys v3
        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        (self.h.runtime_root / "releases" / v2).mkdir(parents=True, exist_ok=True)
        tp2, stg2 = self._jo82_write_prep_tx(v2, v1)
        v3 = self.h.commit_and_push({"app/ver.txt": "3"})
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r3["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, v3)
        self.assertFalse((self.h.runtime_root / "releases" / v2).exists())
        self.assertFalse(tp2.exists())
        self.assertFalse(stg2.exists())

        # Killed twice in prepare: v4 left again, still cleans and deploys cleanly
        v4 = self.h.commit_and_push({"app/ver.txt": "4"})
        (self.h.runtime_root / "releases" / v4).mkdir(parents=True, exist_ok=True)
        tp4, stg4 = self._jo82_write_prep_tx(v4, v3)
        # Dry-run must NOT delete half-baked dirs or prep_tx
        rd = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=8), dry_run=True)
        self.assertEqual(rd["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertTrue(tp4.exists())
        self.assertTrue(stg4.exists())
        r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r4["repos"][0]["status"], "DEPLOYED")
        self.assertFalse(tp4.exists())
        self.assertFalse(stg4.exists())

    def test_jo82_prep_tx_refuses_manual_switch_race_symlink_and_corrupt(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        v2_dir = self.h.runtime_root / "releases" / v2
        v2_dir.mkdir(parents=True, exist_ok=True)
        tp, stg = self._jo82_write_prep_tx(v2, v1)

        # Corrupt tx -> refused, kept
        raw_ok = tp.read_text(encoding="utf-8")
        tp.write_text("{bad", encoding="utf-8")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertTrue(v2_dir.exists() and tp.exists() and stg.exists())
        tp.write_text(raw_ok, encoding="utf-8")

        # Symlink staging parent -> refused, external sentinel intact
        ext_stg = self.root / "ext_stg"; ext_stg.mkdir()
        sentinel = ext_stg / "keep.txt"; sentinel.write_text("safe", encoding="utf-8")
        shutil.rmtree(self.h.cd_root / "staging")
        os.symlink(str(ext_stg), str(self.h.cd_root / "staging"))
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=6))["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertTrue(sentinel.exists() and v2_dir.exists() and tp.exists())
        (self.h.cd_root / "staging").unlink()
        stg.mkdir(parents=True, exist_ok=True)

        # Mid-check race: current switches right before _cleanup_release_dir -> refuses delete
        third = self.h.runtime_root / "releases" / ("e" * 40)
        shutil.copytree(self.h.runtime_root / "releases" / v1, third)
        orig_inspect = cd._inspect_live_current
        calls = {"n": 0}
        def _race_inspect(rt):
            calls["n"] += 1
            if calls["n"] == 2:
                cd.atomic_symlink(third, self.h.runtime_root / "current")
            return orig_inspect(rt)
        with patch.object(cd, "_inspect_live_current", _race_inspect):
            r_race = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=7))
        self.assertEqual(r_race["repos"][0]["status"], "STATE_MISMATCH")
        self.assertTrue(v2_dir.exists() and tp.exists())
        self.assertEqual((self.h.runtime_root / "current").resolve(), third.resolve())

    def test_jo82_prep_tx_unlink_errors_and_cleanup_keeps_tx(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        # FileNotFoundError treated as already deleted
        fake_p = self.h.cd_root / "tx" / "missing.json"
        self.assertEqual(cd._unlink_prep_tx(fake_p), (True, "ok"))

        # EIO / PermissionError right before activate aborts with PREPARE_FAILED and 0 switches
        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        tp2 = cd._prep_tx_path(self.h.cd_root, self.h.registry["repos"][0], "svc-main")
        orig_unlink = Path.unlink
        def _deny_eio(self_p: Path, missing_ok: bool = False):
            if self_p == tp2:
                raise OSError(errno.EIO if hasattr(errno, "EIO") else 5, "i/o error")
            return orig_unlink(self_p, missing_ok=missing_ok)
        import errno
        with patch.object(Path, "unlink", _deny_eio):
            r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r2["repos"][0]["status"], "PREPARE_FAILED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, v1)
        self.assertFalse((self.h.runtime_root / "releases" / v2).exists())

        # Unlink failure after prepare when release cleanup ALSO fails keeps prep_tx
        v3 = self.h.commit_and_push({"app/ver.txt": "3"})
        def _fail_prep(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                Path(bindings["release_dir"]).mkdir(parents=True, exist_ok=True)
                return False, [{"phase": "prepare_release", "index": 0, "argv": [], "returncode": 2, "duration_sec": 0.1}], "prep fail"
            return orig_run(cmds, bindings, **kw)
        orig_run = cd.run_step_commands
        with patch.object(cd, "run_step_commands", _fail_prep), patch.object(cd, "_cleanup_release_dir", return_value=(False, "denied")):
            r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r3["repos"][0]["status"], "PAUSED")
        self.assertTrue(tp2.exists())
        self.assertTrue((self.h.runtime_root / "releases" / v3).exists())

    def test_jo82_prep_tx_two_comps_same_sha_and_registry_id_isolation(self) -> None:
        self.h.registry["repos"][0]["id"] = "demo-a"
        second_rt = self.h.ssd_root / "svc-b"
        self.h.registry["repos"][0]["allowed_runtime_roots"].append(str(second_rt))
        extra = {
            "id": "svc-b", "runtime_root": str(second_rt), "path_filters": ["other/**"], "budget_sec": 120,
            "preflight": [],
            "prepare_release": [[sys.executable, str(self.h.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
            "activate": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
            "healthcheck": [[sys.executable, str(self.h.ops_script), "check", "{current_link}", "health_mode"]],
            "rollback": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
        }
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok", "other/ver.txt": "1"}, contract=self.h.default_contract(extra_components=[extra]))
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=1))["repos"][0]["status"], "DEPLOYED")
        v2 = self.h.commit_and_push({"app/ver.txt": "2", "other/ver.txt": "2"})
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "DEPLOYED")
        (second_rt / "releases" / v2).mkdir(parents=True, exist_ok=True)
        tp_b, stg_b = self._jo82_write_prep_tx(v2, v1, comp_id="svc-b")
        self.assertEqual(tp_b.name, "demo-a__svc-b.json")
        r_b = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r_b["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(r_b["repos"][0]["component"], "svc-b")
        self.assertFalse(tp_b.exists() or stg_b.exists())

    def test_jo82_mirror_init_recovery_and_pending_notif_saved_immediately(self) -> None:
        mirror_dir = self.h.cd_root / "mirrors" / "qw2811569__demo.git"
        mirror_dir.mkdir(parents=True, exist_ok=True)
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        save_calls = []
        orig_atomic = cd.atomic_write_json
        def _spy_save(path, data, mode=0o600):
            if Path(path).name == "state.json":
                save_calls.append(len(data.get("pending_notifications", [])))
            return orig_atomic(path, data, mode=mode)
        with patch.object(cd, "atomic_write_json", _spy_save):
            r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertTrue((mirror_dir / "HEAD").is_file())
        self.assertEqual((self.h.runtime_root / "current").resolve().name, v1)
        # Must save state.json immediately with empty pending_notifications after Telegram succeeded
        self.assertIn(0, save_calls[-2:])
        self.assertEqual(cd.load_state(self.h.cd_root / "state.json")["pending_notifications"], [])

    def test_jo82_prep_tx_r4_b1_rename_race_restores_release_and_resumes_old_release(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        v2_dir = self.h.runtime_root / "releases" / v2
        shutil.copytree(self.h.runtime_root / "releases" / v1, v2_dir)
        tp, stg = self._jo82_write_prep_tx(v2, v1)

        # Race: right after os.rename moves v2 to .old-release, operator switches current -> v2
        orig_rename = cd.os.rename
        sw = {"done": False}
        def _race_rename(src, dst, *a, **kw):
            out = orig_rename(src, dst, *a, **kw)
            if not sw["done"] and str(dst).endswith(".old-release"):
                sw["done"] = True
                cd.atomic_symlink(v2_dir, self.h.runtime_root / "current")
            return out
        with patch.object(cd.os, "rename", _race_rename):
            r_race = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r_race["repos"][0]["status"], "STATE_MISMATCH")
        self.assertTrue(v2_dir.is_dir())
        self.assertEqual((self.h.runtime_root / "current").resolve(), v2_dir.resolve())
        self.assertFalse((self.h.cd_root / "staging" / f"{stg.name}.old-release").exists())
        self.assertTrue(tp.exists())

        # Resume deletion of leftover .old-release when releases/v2 does not exist
        cd.atomic_symlink(self.h.runtime_root / "releases" / v1, self.h.runtime_root / "current")
        old_rel = self.h.cd_root / "staging" / f"{stg.name}.old-release"
        orig_rename(str(v2_dir), str(old_rel))
        r_res = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r_res["repos"][0]["status"], "DEPLOYED")
        self.assertFalse(old_rel.exists())
        self.assertFalse(tp.exists())

    def test_jo82_prep_tx_r4_m1_m2_blocked_sha_and_refused_stale_on_v3(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        v2_dir = self.h.runtime_root / "releases" / v2
        v2_dir.mkdir(parents=True, exist_ok=True)
        tp, _stg = self._jo82_write_prep_tx(v2, v1)
        st = cd.load_state(self.h.cd_root / "state.json")
        st["repos"]["qw2811569/demo"]["blocked_shas"][v2] = {"reason": "old engine", "at_utc": cd.format_iso_utc(SAFE_NOW)}
        cd.atomic_write_json(self.h.cd_root / "state.json", st, mode=0o600)

        # M1 + M2: blocked v2 is NOT deleted; pushing v3 moves old tx to .stale-<v2[:12]> and deploys v3
        v3 = self.h.commit_and_push({"app/ver.txt": "3"})
        r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertEqual(r3["repos"][0]["status"], "DEPLOYED")
        self.assertTrue(v2_dir.is_dir())
        self.assertTrue(tp.with_name(f"{tp.name}.stale-{v2[:12]}").is_file())
        self.assertFalse(tp.exists())

        # Corrupt tx + pushing v4 moves corrupt tx to .stale-bad and deploys v4
        tp.write_text("{bad json", encoding="utf-8")
        v4 = self.h.commit_and_push({"app/ver.txt": "4"})
        r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r4["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((self.h.runtime_root / "current").resolve().name, v4)
        self.assertTrue(tp.with_name(f"{tp.name}.stale-bad").is_file())
        self.assertTrue(v3)

        # os.replace failure when isolating refused stale tx -> PREPARE_FAILED
        tp.write_text("{bad2", encoding="utf-8")
        self.h.commit_and_push({"app/ver.txt": "5"})
        orig_rep = cd.os.replace
        def _deny_stale_rep(src, dst):
            if ".stale-" in str(dst):
                raise OSError("ro tx")
            return orig_rep(src, dst)
        with patch.object(cd.os, "replace", _deny_stale_rep):
            r5 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertEqual(r5["repos"][0]["status"], "PREPARE_FAILED")
        self.assertTrue(tp.exists())

    def test_jo82_r4_post_notify_save_single_eio_recovers_next_round(self) -> None:
        self.h.registry["repos"][0]["display_name"] = "看板"
        root_b = self.root / "repo_b"; root_b.mkdir()
        remote_b, work_b, rt_b = root_b / "remote.git", root_b / "work", self.h.ssd_root / "svc-b"
        subprocess.check_call(["git", "init", "--bare", "-b", "main", str(remote_b)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        work_b.mkdir()
        for cmd in (["init", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"], ["remote", "add", "origin", str(remote_b)]):
            subprocess.check_call(["git", "-C", str(work_b), *cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        c_b = {
            "schema": "jcv.cd-contract/v1", "repo": "qw2811569/demo-b", "release_branch": "main",
            "required_checks": ["ci/test"], "blackout_windows": [], "manual_gate_paths": [],
            "components": [{
                "id": "svc-b", "runtime_root": str(rt_b), "path_filters": ["app/**"], "budget_sec": 120,
                "lock_files": [], "preflight": [],
                "prepare_release": [[sys.executable, str(self.h.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
                "activate": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
                "healthcheck": [[sys.executable, str(self.h.ops_script), "check", "{current_link}", "health_mode"]],
                "rollback": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
                "natural_acceptance": ["ok"],
            }],
        }
        for k, v in {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}.items():
            p = work_b / k; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(v, encoding="utf-8")
        cp = work_b / "deploy" / "cd.json"; cp.parent.mkdir(parents=True, exist_ok=True); cp.write_text(json.dumps(c_b), encoding="utf-8")
        subprocess.check_call(["git", "-C", str(work_b), "add", "-A"])
        subprocess.check_call(["git", "-C", str(work_b), "commit", "-m", "b v1"], stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "-C", str(work_b), "push", "origin", "main"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        v1_b = subprocess.check_output(["git", "-C", str(work_b), "rev-parse", "HEAD"], text=True).strip()
        with self.api.lock:
            self.api.check_runs_by_sha[v1_b] = [{"id": 200, "name": "ci/test", "status": "completed", "conclusion": "success"}]
            self.api.etag_by_sha[v1_b] = '"ok-b"'
        self.h.registry["repos"].append({"repo": "qw2811569/demo-b", "display_name": "B", "release_branch": "main", "git_url": str(remote_b), "allowed_runtime_roots": [str(rt_b)], "allowed_lock_roots": [str(self.root)], "enabled": True})

        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        # Inject single EIO right on the post-Telegram state.json save (after pending_notifications was cleared)
        orig_atomic = cd.atomic_write_json
        injected = {"done": False}
        def _single_eio_after_tg(path, data, mode=0o600):
            if Path(path).name == "state.json" and self.api.telegram_calls and not injected["done"]:
                injected["done"] = True
                raise OSError(errno.EIO if hasattr(errno, "EIO") else 5, "transient eio")
            return orig_atomic(path, data, mode=mode)
        import errno
        with patch.object(cd, "atomic_write_json", _single_eio_after_tg), redirect_stderr(io.StringIO()):
            r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertTrue(injected["done"])
        self.assertEqual(r1["status"], "STATE_SAVE_FAILED")
        # Next round recovers cleanly; no duplicate notification for 看板; repo-b deploys normally
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertTrue(r2["ok"])
        self.assertEqual((self.h.runtime_root / "current").resolve().name, v1)
        self.assertEqual(r2["repos"][1]["status"], "DEPLOYED")
        self.assertEqual((rt_b / "current").resolve().name, v1_b)
        demo_msgs = [c["payload"]["text"] for c in self.api.telegram_calls if "看板 裝好了" in c["payload"]["text"]]
        self.assertEqual(len(demo_msgs), 1)
        self.assertEqual(cd.load_state(self.h.cd_root / "state.json")["pending_notifications"], [])

    def _jo82_write_archive_shim(self, ready_file: Path, release_file: Path | None, *, sleep_forever: bool = False) -> Path:
        import shlex
        shim_dir = self.root / f"git_shim_{ready_file.stem}"
        shim_dir.mkdir(parents=True, exist_ok=True)
        real_git = shutil.which("git") or "/usr/bin/git"
        if sleep_forever:
            wait_body = "exec sleep 30\n"
        else:
            rel_q = shlex.quote(str(release_file))
            wait_body = (
                "i=0\n"
                f"while [ ! -f {rel_q} ] && [ \"$i\" -lt 150 ]; do sleep 0.1; i=$((i+1)); done\n"
                "break\n"
            )
        shim = shim_dir / "git"
        shim.write_text(
            "#!/bin/sh\n"
            f"REAL_GIT={shlex.quote(real_git)}\n"
            "for a in \"$@\"; do\n"
            "  if [ \"$a\" = \"archive\" ]; then\n"
            f"    printf '%s %s\\n' \"$PPID\" \"$$\" > {shlex.quote(str(ready_file) + '.tmp')}\n"
            f"    mv {shlex.quote(str(ready_file) + '.tmp')} {shlex.quote(str(ready_file))}\n"
            f"    {wait_body}"
            "  fi\n"
            "done\n"
            "exec \"$REAL_GIT\" \"$@\"\n",
            encoding="utf-8",
        )
        shim.chmod(0o755)
        return shim_dir

    def _jo82_wait_exit(self, pid: int, timeout_sec: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.05)
        return False

    def test_jo82_r5_m2_export_worker_holds_lock_after_parent_sigkill(self) -> None:
        import signal
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        v2 = self.h.commit_and_push({"app/ver.txt": "2", "app/extra.txt": "hello"})
        reg_path = self.root / "reg_r5_hold.json"
        cd.atomic_write_json(reg_path, self.h.registry, mode=0o600)
        ready_file, release_file = self.root / "r5_hold.ready", self.root / "r5_hold.go"
        shim_dir = self._jo82_write_archive_shim(ready_file, release_file, sleep_forever=False)
        env = os.environ.copy()
        env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
        t0 = SAFE_NOW + timedelta(minutes=5)
        tg_before = len(self.api.telegram_calls)
        parent: subprocess.Popen | None = None
        worker_pid = git_pid = 0
        try:
            parent = subprocess.Popen(
                [sys.executable, str(HERE / "cd_puller.py"), "run", "--registry", str(reg_path), "--now", cd.format_iso_utc(t0)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            deadline = time.monotonic() + 10.0
            while not ready_file.exists() and time.monotonic() < deadline and parent.poll() is None:
                time.sleep(0.05)
            self.assertTrue(ready_file.exists(), f"archive shim not reached (parent rc={parent.poll()})")
            worker_pid, git_pid = map(int, ready_file.read_text(encoding="utf-8").split())
            os.kill(parent.pid, signal.SIGKILL)
            self.assertEqual(parent.wait(timeout=5), -signal.SIGKILL)
            # Worker survived parent SIGKILL and still holds cd.lock
            os.kill(worker_pid, 0)
            r_busy = cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=5))
            self.assertEqual(r_busy["status"], "LOCK_BUSY")
            self.assertEqual(len(self.api.telegram_calls), tg_before)
            st_mid = cd.load_state(self.h.cd_root / "state.json")
            self.assertNotIn(v2, st_mid["repos"]["qw2811569/demo"].get("blocked_shas", {}))
            tx_path = cd._prep_tx_path(self.h.cd_root, self.h.registry["repos"][0], "svc-main")
            self.assertTrue(tx_path.exists())
            # Release worker so it finishes real git archive + extraction and exits
            release_file.write_text("go\n", encoding="utf-8")
            self.assertTrue(self._jo82_wait_exit(worker_pid, 10.0))
            self._jo82_wait_exit(git_pid, 5.0)
            extracted = [p for p in (self.h.cd_root / "staging").rglob("extra.txt") if p.is_file()]
            self.assertTrue(extracted)
            # Next round cleans interrupted prepare and deploys v2
            r_ok = cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=10))
            self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
            self.assertEqual((self.h.runtime_root / "current").resolve().name, v2)
            self.assertFalse(tx_path.exists())
            self.assertNotEqual(v1, v2)
        finally:
            try: release_file.write_text("go\n", encoding="utf-8")
            except OSError: pass
            if parent is not None:
                if parent.poll() is None:
                    try: os.kill(parent.pid, signal.SIGKILL); parent.wait(timeout=3)
                    except OSError: pass
                for pipe in (parent.stdout, parent.stderr):
                    if pipe is not None: pipe.close()
            for pid in (worker_pid, git_pid):
                if pid > 0:
                    try: os.kill(pid, signal.SIGKILL)
                    except OSError: pass

    def test_jo82_r5_m2_export_worker_alarm_self_exits_and_releases_lock(self) -> None:
        import signal
        self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        reg_path = self.root / "reg_r5_alarm.json"
        cd.atomic_write_json(reg_path, self.h.registry, mode=0o600)
        ready_file = self.root / "r5_alarm.ready"
        shim_dir = self._jo82_write_archive_shim(ready_file, None, sleep_forever=True)
        env = os.environ.copy()
        env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
        t0 = SAFE_NOW + timedelta(minutes=5)
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import cd_puller; "
            "cd_puller.EXPORT_TIMEOUT_SEC = 2; "
            "raise SystemExit(cd_puller.main(['run', '--registry', sys.argv[2], '--now', sys.argv[3]]))"
        )
        parent: subprocess.Popen | None = None
        worker_pid = git_pid = 0
        try:
            parent = subprocess.Popen(
                [sys.executable, "-c", code, str(HERE), str(reg_path), cd.format_iso_utc(t0)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            deadline = time.monotonic() + 10.0
            while not ready_file.exists() and time.monotonic() < deadline and parent.poll() is None:
                time.sleep(0.05)
            self.assertTrue(ready_file.exists(), f"archive shim not reached (parent rc={parent.poll()})")
            worker_pid, git_pid = map(int, ready_file.read_text(encoding="utf-8").split())
            os.kill(parent.pid, signal.SIGKILL)
            self.assertEqual(parent.wait(timeout=5), -signal.SIGKILL)
            # Lock is held immediately after parent dies
            r_busy = cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=1))
            self.assertEqual(r_busy["status"], "LOCK_BUSY")
            # Worker and git child self-terminate via signal.alarm(2) and release cd.lock
            self.assertTrue(self._jo82_wait_exit(worker_pid, 8.0), "worker survived past alarm timeout")
            self.assertTrue(self._jo82_wait_exit(git_pid, 5.0), "git child survived past alarm timeout")
            r_ok = cd.run_once(self.h.registry, now_utc=t0 + timedelta(minutes=5))
            self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
            self.assertEqual((self.h.runtime_root / "current").resolve().name, v2)
        finally:
            if parent is not None:
                if parent.poll() is None:
                    try: os.kill(parent.pid, signal.SIGKILL); parent.wait(timeout=3)
                    except OSError: pass
                for pipe in (parent.stdout, parent.stderr):
                    if pipe is not None: pipe.close()
            for pid in (worker_pid, git_pid):
                if pid > 0:
                    try: os.kill(pid, signal.SIGKILL)
                    except OSError: pass

    def test_jo82_r5_m1_current_changed_during_cleanup_returns_state_mismatch(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        v2_dir = self.h.runtime_root / "releases" / v2
        shutil.copytree(self.h.runtime_root / "releases" / v1, v2_dir)
        self._jo82_write_prep_tx(v2, v1)
        v3 = self.h.commit_and_push({"app/ver.txt": "3"})
        tg_before = len(self.api.telegram_calls)
        orig_rename = cd.os.rename
        sw = {"done": False}
        def _race_switch_to_v2(src, dst, *a, **kw):
            out = orig_rename(src, dst, *a, **kw)
            if not sw["done"] and str(dst).endswith(".old-release"):
                sw["done"] = True
                cd.atomic_symlink(v2_dir, self.h.runtime_root / "current")
            return out
        with patch.object(cd.os, "rename", _race_switch_to_v2):
            r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertTrue(sw["done"])
        self.assertEqual(r1["repos"][0]["status"], "STATE_MISMATCH")
        self.assertTrue(v2_dir.is_dir())
        self.assertEqual((self.h.runtime_root / "current").resolve(), v2_dir.resolve())
        self.assertFalse((self.h.runtime_root / "releases" / v3).exists())
        st = cd.load_state(self.h.cd_root / "state.json")
        self.assertEqual(st["components"]["svc-main"]["current_sha"], v1)
        self.assertEqual(len(self.api.telegram_calls) - tg_before, 1)
        rpath = Path(st["components"]["svc-main"]["last_receipt"])
        self.assertEqual(json.loads(rpath.read_text(encoding="utf-8"))["outcome"], "STATE_MISMATCH")
        # Second round stays STATE_MISMATCH with no duplicate alert and still does not deploy v3
        r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r2["repos"][0]["status"], "STATE_MISMATCH")
        self.assertEqual(len(self.api.telegram_calls) - tg_before, 1)
        self.assertFalse((self.h.runtime_root / "releases" / v3).exists())

    def test_jo87_validate_registry_staging_fields(self) -> None:
        base = json.loads(json.dumps(self.h.registry))
        self.assertEqual(vc.validate_registry(base), [])
        # Top-level staging_root and staging_min_free_gib MUST be rejected
        for top_k, top_v in (("staging_root", str(self.root / "stg-top")), ("staging_root", None), ("staging_min_free_gib", 15)):
            reg = json.loads(json.dumps(base)); reg[top_k] = top_v
            self.assertTrue(any(f"registry.{top_k}" in e and "top level" in e for e in vc.validate_registry(reg)), (top_k, top_v))
        # Per-repo staging_root and staging_min_free_gib
        reg_ok = json.loads(json.dumps(base))
        reg_ok["repos"][0]["staging_root"] = str(self.root / "stg-repo")
        reg_ok["repos"][0]["staging_min_free_gib"] = 15
        self.assertEqual(vc.validate_registry(reg_ok), [])
        for ok_min in (1, 15, 15.5):
            reg = json.loads(json.dumps(base)); reg["repos"][0]["staging_min_free_gib"] = ok_min
            self.assertEqual(vc.validate_registry(reg), [], repr(ok_min))
        for bad_rsr in (None, "rel/path", "/a/../b", "/", "", 42, False):
            reg = json.loads(json.dumps(base)); reg["repos"][0]["staging_root"] = bad_rsr
            self.assertTrue(any("repos[0].staging_root" in e for e in vc.validate_registry(reg)), repr(bad_rsr))
        for bad_min in (None, 0, -1, True, "15", float("nan"), float("inf")):
            reg = json.loads(json.dumps(base)); reg["repos"][0]["staging_min_free_gib"] = bad_min
            self.assertTrue(any("repos[0].staging_min_free_gib" in e for e in vc.validate_registry(reg)), repr(bad_min))
        # jcv-podcast (both main & drive-feed entries) MUST be rejected with reason mentioning mirrors
        for pod_entry in (
            {"repo": "qw2811569/jcv-podcast", "release_branch": "release/p3-drive-flow-v3", "git_url": "https://github.com/qw2811569/jcv-podcast.git", "allowed_runtime_roots": ["/Volumes/JCV-Projects/runtime/jcv-podcast"], "staging_root": "/tmp/pod-stg"},
            {"id": "podcast-drive-feed", "repo": "qw2811569/jcv-podcast", "release_branch": "base/jp73-drive-feed", "git_url": "https://github.com/qw2811569/jcv-podcast.git", "allowed_runtime_roots": ["/Volumes/JCV-Projects/runtime/jcv-podcast/.host-runtime/share/jcv-podcast/drive-feed"], "staging_root": "/tmp/feed-stg"},
        ):
            reg = json.loads(json.dumps(base)); reg["repos"] = [pod_entry]
            errs = vc.validate_registry(reg)
            self.assertTrue(any("jcv-podcast" in e and "mirrors" in e for e in errs), errs)

    def _jo87_make_repo_b(self) -> tuple[dict, Path, Path]:
        root_b = self.root / "repo_b"; root_b.mkdir(exist_ok=True)
        remote_b, work_b, rt_b = root_b / "remote.git", root_b / "work", self.h.ssd_root / "svc-b"
        subprocess.check_call(["git", "init", "--bare", "-b", "main", str(remote_b)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        work_b.mkdir(exist_ok=True)
        for cmd in (["init", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"], ["remote", "add", "origin", str(remote_b)]):
            subprocess.check_call(["git", "-C", str(work_b), *cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        c_b = {
            "schema": "jcv.cd-contract/v1", "repo": "qw2811569/demo-b", "release_branch": "main",
            "required_checks": ["ci/test"], "blackout_windows": [], "manual_gate_paths": [],
            "components": [{
                "id": "svc-b", "runtime_root": str(rt_b), "path_filters": ["app/**"], "budget_sec": 120,
                "preflight": [],
                "prepare_release": [[sys.executable, str(self.h.ops_script), "prepare", "{source_dir}", "{release_dir}"]],
                "activate": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
                "healthcheck": [[sys.executable, str(self.h.ops_script), "check", "{current_link}", "health_mode"]],
                "rollback": [[sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
            }],
        }
        for k, v in {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}.items():
            p = work_b / k; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(v, encoding="utf-8")
        cp = work_b / "deploy" / "cd.json"; cp.parent.mkdir(parents=True, exist_ok=True); cp.write_text(json.dumps(c_b), encoding="utf-8")
        subprocess.check_call(["git", "-C", str(work_b), "add", "-A"])
        subprocess.check_call(["git", "-C", str(work_b), "commit", "-m", "b v1"], stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "-C", str(work_b), "push", "origin", "main"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        v1_b = subprocess.check_output(["git", "-C", str(work_b), "rev-parse", "HEAD"], text=True).strip()
        with self.api.lock:
            self.api.check_runs_by_sha[v1_b] = [{"id": 901, "name": "ci/test", "status": "completed", "conclusion": "success"}]
            self.api.etag_by_sha[v1_b] = '"ok-b"'
        entry_b = {
            "repo": "qw2811569/demo-b", "display_name": "B", "release_branch": "main",
            "git_url": str(remote_b), "allowed_runtime_roots": [str(rt_b)], "allowed_lock_roots": [str(self.root)],
            "enabled": True, "approved_contract_sha256": cd.hashlib.sha256(cp.read_bytes()).hexdigest(),
        }
        return entry_b, work_b, rt_b

    def test_jo87_staging_root_per_repo_isolation_and_cleanup(self) -> None:
        seen: list[str] = []
        orig_run = cd.run_step_commands
        def _spy_run(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                seen.append(bindings["source_dir"])
                nm = Path(bindings["source_dir"]) / "node_modules" / "pkg"
                nm.mkdir(parents=True, exist_ok=True); (nm / "a.js").write_text("x", encoding="utf-8")
            return orig_run(cmds, bindings, **kw)

        # 1. Unset -> uses <cd_root>/staging, no fallback, no prep_staging_root in state.json
        self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        with patch.object(cd, "run_step_commands", _spy_run):
            r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertNotIn("staging_fallback", r1["repos"][0])
        self.assertTrue(Path(seen[-1]).is_relative_to(self.h.cd_root / "staging"))
        self.assertNotIn("prep_staging_root", cd.load_state(self.h.cd_root / "state.json")["components"]["svc-main"])

        # 2. Per-repo staging_root auto-created with 0700 -> repo A uses new root, repo B stays on default
        alt_a = self.root / "alt-a"
        entry_b, _, _ = self._jo87_make_repo_b()
        self.h.registry["repos"].append(entry_b)
        self.h.registry["repos"][0]["staging_root"] = str(alt_a)
        self.h.commit_and_push({"app/ver.txt": "2"})
        with patch.object(cd, "run_step_commands", _spy_run):
            r2a = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
            r2b = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=6))
        self.assertEqual(r2a["repos"][0]["status"], "DEPLOYED")
        self.assertNotIn("staging_fallback", r2a["repos"][0])
        self.assertEqual(cd.stat.S_IMODE(os.lstat(str(alt_a)).st_mode), 0o700)
        self.assertTrue(Path(seen[-2]).is_relative_to(alt_a))
        self.assertEqual(r2b["repos"][1]["status"], "DEPLOYED")
        self.assertTrue(Path(seen[-1]).is_relative_to(self.h.cd_root / "staging"))
        self.assertEqual(list(alt_a.iterdir()), [])
        self.assertEqual(list((self.h.cd_root / "staging").iterdir()), [])

        # 3. Failed prepare AND failed healthcheck rollback both clean alt_a and default staging
        self.h.commit_and_push({"app/ver.txt": "3"})
        def _fail_prep(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                nm = Path(bindings["source_dir"]) / "node_modules" / "pkg"
                nm.mkdir(parents=True, exist_ok=True); (nm / "a.js").write_text("x", encoding="utf-8")
                return False, [{"phase": "prepare_release", "index": 0, "argv": [], "returncode": 2, "duration_sec": 0.1}], "prep fail"
            return orig_run(cmds, bindings, **kw)
        with patch.object(cd, "run_step_commands", _fail_prep):
            r3 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r3["repos"][0]["status"], "PREPARE_FAILED")
        self.assertEqual(list(alt_a.iterdir()), [])
        self.assertEqual(list((self.h.cd_root / "staging").iterdir()), [])

        self.h.commit_and_push({"app/ver.txt": "4", "app/health_mode.txt": "fail"})
        with patch.object(cd, "run_step_commands", _spy_run):
            r4 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertIn(r4["repos"][0]["status"], ("ROLLED_BACK", "ROLLED_BACK_AND_PAUSED"))
        self.assertEqual(list(alt_a.iterdir()), [])
        self.assertEqual(list((self.h.cd_root / "staging").iterdir()), [])

    def test_jo87_staging_root_fallback_on_space_15gib_symlink_mode_owner_and_file(self) -> None:
        self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        seen: list[str] = []
        orig_run = cd.run_step_commands
        def _spy_run(cmds, bindings, **kw):
            if kw.get("phase") == "prepare_release":
                seen.append(bindings["source_dir"])
            return orig_run(cmds, bindings, **kw)

        def _make_vfs(alt_path: Path, free_gib: int):
            FakeStat = type("FakeStat", (), {})
            def _vfs(path):
                st = FakeStat(); st.f_frsize = 1024; st.f_bsize = 1024
                st.f_bavail = (free_gib * 1024 * 1024) if str(path) == str(alt_path) else (50 * 1024 * 1024)
                return st
            return _vfs

        def _check_case(ver: str, alt_path: Path, *, expect_fallback: bool, statvfs_fn=os.statvfs, lstat_patch=None, min_offset: int = 5, custom_min: float | None = None):
            self.h.registry["repos"][0]["staging_root"] = str(alt_path)
            if custom_min is None: self.h.registry["repos"][0].pop("staging_min_free_gib", None)
            else: self.h.registry["repos"][0]["staging_min_free_gib"] = custom_min
            self.h.commit_and_push({"app/ver.txt": ver})
            tg_before = len(self.api.telegram_calls)
            ctx = patch.object(cd.os, "lstat", lstat_patch) if lstat_patch else patch.object(cd, "_NOOP", create=True)
            with patch.object(cd, "run_step_commands", _spy_run), ctx:
                res = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=min_offset), statvfs_fn=statvfs_fn)
            self.assertEqual(res["repos"][0]["status"], "DEPLOYED")
            if expect_fallback:
                self.assertIn("staging_fallback", res["repos"][0])
                self.assertTrue(Path(seen[-1]).is_relative_to(self.h.cd_root / "staging"))
            else:
                self.assertNotIn("staging_fallback", res["repos"][0])
                self.assertTrue(Path(seen[-1]).is_relative_to(alt_path))
            self.assertEqual(len(self.api.telegram_calls) - tg_before, 1)  # only DEPLOYED, no fallback alert

        # Default staging_min_free_gib = 15 GiB: 14 GiB falls back, 16 GiB uses alt_path
        ok_dir = self.root / "stg-space"; ok_dir.mkdir(mode=0o700); os.chmod(str(ok_dir), 0o700)
        _check_case("2", ok_dir, expect_fallback=True, statvfs_fn=_make_vfs(ok_dir, 14), min_offset=5)
        _check_case("3", ok_dir, expect_fallback=False, statvfs_fn=_make_vfs(ok_dir, 16), min_offset=10)
        # Custom per-repo staging_min_free_gib = 5 GiB: 4 GiB falls back, 6 GiB uses alt_path
        _check_case("4", ok_dir, expect_fallback=True, statvfs_fn=_make_vfs(ok_dir, 4), min_offset=15, custom_min=5)
        _check_case("5", ok_dir, expect_fallback=False, statvfs_fn=_make_vfs(ok_dir, 6), min_offset=20, custom_min=5)

        # Symlink & dangling symlink
        target = self.root / "real-target"; target.mkdir(mode=0o700)
        sym = self.root / "stg-sym"; os.symlink(str(target), str(sym))
        _check_case("6", sym, expect_fallback=True, min_offset=25)
        dsym = self.root / "stg-dsym"; os.symlink(str(self.root / "missing-target"), str(dsym))
        _check_case("7", dsym, expect_fallback=True, min_offset=30)

        # Wrong mode (0755) — must NOT chmod existing directory
        bad_mode = self.root / "stg-mode"; bad_mode.mkdir(mode=0o755); os.chmod(str(bad_mode), 0o755)
        _check_case("8", bad_mode, expect_fallback=True, min_offset=35)
        self.assertEqual(cd.stat.S_IMODE(os.lstat(str(bad_mode)).st_mode), 0o755)

        # Regular file & wrong owner (mocked lstat)
        reg_file = self.root / "stg-file"; reg_file.write_text("not dir", encoding="utf-8")
        _check_case("9", reg_file, expect_fallback=True, min_offset=40)
        bad_own = self.root / "stg-own"; bad_own.mkdir(mode=0o700); os.chmod(str(bad_own), 0o700)
        orig_lstat = os.lstat
        def _wrong_uid(path, *a, **kw):
            st = orig_lstat(path, *a, **kw)
            if str(path) == str(bad_own):
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, os.getuid() + 1, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
            return st
        _check_case("10", bad_own, expect_fallback=True, lstat_patch=_wrong_uid, min_offset=45)

    def test_jo87_sigkill_mid_prepare_cleans_new_staging_root_and_keeps_old_release_on_cd_root(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        alt_stg = self.root / "alt-kill-stg"; alt_stg.mkdir(mode=0o700); os.chmod(str(alt_stg), 0o700)
        self.h.registry["repos"][0]["staging_root"] = str(alt_stg)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        # Prepare a real subprocess SIGKILL mid-prepare using a shim script
        shim = self.root / "kill_prep.py"
        ready = self.root / "prep.ready"
        shim.write_text(
            "import pathlib, sys, time\n"
            "rel = pathlib.Path(sys.argv[1]); rel.mkdir(parents=True, exist_ok=True)\n"
            "(rel / 'partial.txt').write_text('half', encoding='utf-8')\n"
            f"pathlib.Path({str(ready)!r}).write_text('ready', encoding='utf-8')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        c2 = self.h.default_contract()
        c2["components"][0]["prepare_release"].insert(0, [sys.executable, str(shim), "{release_dir}"])
        v2 = self.h.commit_and_push({"app/ver.txt": "2"}, contract=c2)
        self.h.registry["repos"][0]["approved_contract_sha256"] = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        reg_path = self.root / "registry.json"
        reg_path.write_text(json.dumps(self.h.registry), encoding="utf-8")
        proc = subprocess.Popen([sys.executable, "-I", "-B", str(HERE / "cd_puller.py"), "run", "--registry", str(reg_path), "--now", cd.format_iso_utc(SAFE_NOW + timedelta(minutes=5))], start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 10
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready.exists())
        finally:
            try:
                os.killpg(proc.pid, cd.signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate(timeout=5)

        tx_p = cd._prep_tx_path(self.h.cd_root, self.h.registry["repos"][0], "svc-main")
        tx_doc = json.loads(tx_p.read_text(encoding="utf-8"))
        self.assertEqual(tx_doc["staging_root"], str(alt_stg))
        self.assertTrue((alt_stg / tx_doc["staging_name"]).is_dir())
        self.assertTrue((self.h.runtime_root / "releases" / v2).is_dir())

        # Remove shim so next run succeeds; spy os.rename to verify .old-release is under <cd_root>/staging
        v3 = self.h.commit_and_push({"app/ver.txt": "2"}, contract=self.h.default_contract())
        self.h.registry["repos"][0]["approved_contract_sha256"] = cd.hashlib.sha256((self.h.work / "deploy" / "cd.json").read_bytes()).hexdigest()
        old_renames: list[str] = []
        orig_rename = cd.os.rename
        def _spy_rename(src, dst, *a, **kw):
            if str(dst).endswith(".old-release"):
                old_renames.append(str(dst))
            return orig_rename(src, dst, *a, **kw)
        with patch.object(cd.os, "rename", _spy_rename):
            r_next = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r_next["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(len(old_renames), 1)
        self.assertTrue(Path(old_renames[0]).is_relative_to(self.h.cd_root / "staging"))
        self.assertFalse(tx_p.exists())
        self.assertEqual(list(alt_stg.iterdir()), [])
        self.assertEqual(list((self.h.cd_root / "staging").iterdir()), [])
        self.assertEqual((self.h.runtime_root / "current").resolve().name, v3)

    def test_jo87_config_change_and_removal_cleans_old_leftover_and_legacy_tx(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        # Legacy tx (no staging_root key) cleaned after enabling per-repo staging_root = alt_a
        alt_a = self.root / "alt-a"; alt_a.mkdir(mode=0o700); os.chmod(str(alt_a), 0o700)
        alt_b = self.root / "alt-b"; alt_b.mkdir(mode=0o700); os.chmod(str(alt_b), 0o700)
        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        (self.h.runtime_root / "releases" / v2).mkdir(parents=True, exist_ok=True)
        tp, stg_def = self._jo82_write_prep_tx(v2, v1)
        self.h.registry["repos"][0]["staging_root"] = str(alt_a)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))["repos"][0]["status"], "DEPLOYED")
        self.assertFalse(tp.exists() or stg_def.exists())
        st_after = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn("prep_staging_root", st_after["components"]["svc-main"])

        def _seed_tx(sha: str, prev: str, stg_dir: Path) -> tuple[Path, Path]:
            (self.h.runtime_root / "releases" / sha).mkdir(parents=True, exist_ok=True)
            name = f"svc-main-{sha[:12]}-deadbeef"
            sd = stg_dir / name; sd.mkdir(parents=True, exist_ok=True)
            tpath = cd._prep_tx_path(self.h.cd_root, self.h.registry["repos"][0], "svc-main")
            cd._write_prep_tx(tpath, {"schema": "jcv.cd-prepare-tx/v1", "repo": "qw2811569/demo", "registry_id": None, "component": "svc-main", "sha": sha, "prev_sha": prev, "staging_name": name, "staging_root": str(stg_dir), "started_at_utc": cd.format_iso_utc(SAFE_NOW)})
            return tpath, sd

        # R1 fix #2: tx pointing to old alt_a is REFUSED when staging_root is REMOVED or CHANGED to alt_b
        v3 = self.h.commit_and_push({"app/ver.txt": "3"})
        tp3, sd3 = _seed_tx(v3, v2, alt_a)
        self.h.registry["repos"][0].pop("staging_root", None)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertTrue(tp3.exists() and sd3.exists() and (self.h.runtime_root / "releases" / v3).exists())

        self.h.registry["repos"][0]["staging_root"] = str(alt_b)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertTrue(tp3.exists() and sd3.exists() and (self.h.runtime_root / "releases" / v3).exists())

    def test_jo87_r1_finalized_staging_sweep_and_guards(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        alt_stg = self.root / "alt-sweep"; alt_stg.mkdir(mode=0o700); os.chmod(str(alt_stg), 0o700)
        self.h.registry["repos"][0]["staging_root"] = str(alt_stg)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        st_path = self.h.cd_root / "state.json"
        def_stg = self.h.cd_root / "staging"
        def_stg.mkdir(parents=True, exist_ok=True)
        self.assertNotIn("prep_staging_root", cd.load_state(st_path)["components"]["svc-main"])

        # Clean NO_CHANGE round produces byte-for-byte identical output and state.json
        base_r1 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        base_s1 = st_path.read_bytes()
        base_r2 = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        base_s2 = st_path.read_bytes()
        self.assertEqual(json.dumps(base_r1, sort_keys=True), json.dumps(base_r2, sort_keys=True))
        self.assertEqual(base_s1, base_s2)
        self.assertNotIn("staging_cleanup_error", base_r1["repos"][0])

        # Deployed + state saved + killed before staging delete -> NO_CHANGE cleans both default & custom
        d_def = def_stg / f"svc-main-{v1[:12]}-1111aaaa"; (d_def / "source").mkdir(parents=True); (d_def / "source" / "f").write_text("x", encoding="utf-8")
        d_alt = alt_stg / f"svc-main-{v1[:12]}-2222bbbb"; (d_alt / "source").mkdir(parents=True); (d_alt / "source" / "f").write_text("x", encoding="utf-8")
        # Blocked SHA cleaned when current matches state.json (both default & custom)
        blk_sha = "b" * 40
        st = cd.load_state(st_path)
        st["repos"]["qw2811569/demo"].setdefault("blocked_shas", {})[blk_sha] = {"reason": "bad", "at_utc": cd.format_iso_utc(SAFE_NOW)}
        cd.atomic_write_json(st_path, st, mode=0o600)
        b_def = def_stg / f"svc-main-{blk_sha[:12]}-3333cccc"; b_def.mkdir()
        b_alt = alt_stg / f"svc-main-{blk_sha[:12]}-4444dddd"; b_alt.mkdir()

        # Guard entries that must NOT be deleted
        mid_sha = "c" * 40
        g_mid = alt_stg / f"svc-main-{mid_sha[:12]}-5555eeee"; g_mid.mkdir()
        g_other_comp = alt_stg / f"other-comp-{v1[:12]}-6666ffff"; g_other_comp.mkdir()
        g_11hex = alt_stg / f"svc-main-{v1[:11]}-7777aaaa"; g_11hex.mkdir()
        g_upper = alt_stg / f"svc-main-{v1[:12].upper()}-8888bbbb"; g_upper.mkdir()
        g_oldrel = def_stg / f"svc-main-{v1[:12]}-9999cccc.old-release"; g_oldrel.mkdir()
        g_extra = alt_stg / f"svc-main-{v1[:12]}-0000dddd-extra"; g_extra.mkdir()
        outside = self.root / "outside-keep"; outside.mkdir(); sentinel = outside / "keep.txt"; sentinel.write_text("safe", encoding="utf-8")
        g_sym = alt_stg / f"svc-main-{v1[:12]}-aaabbbcc"; os.symlink(str(outside), str(g_sym))
        g_file = alt_stg / f"svc-main-{v1[:12]}-cccdddee"; g_file.write_text("file", encoding="utf-8")
        g_uid = alt_stg / f"svc-main-{v1[:12]}-eeefff00"; g_uid.mkdir()

        orig_lstat = os.lstat
        def _fake_uid(path, *a, **kw):
            s = orig_lstat(path, *a, **kw)
            if str(path) == str(g_uid):
                return os.stat_result((s.st_mode, s.st_ino, s.st_dev, s.st_nlink, os.getuid() + 1, s.st_gid, s.st_size, s.st_atime, s.st_mtime, s.st_ctime))
            return s

        with patch.object(cd.os, "lstat", _fake_uid):
            r_sw = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual(r_sw["repos"][0]["status"], "NO_CHANGE")
        self.assertNotIn("staging_cleanup_error", r_sw["repos"][0])
        for gone in (d_def, d_alt, b_def, b_alt):
            self.assertFalse(gone.exists(), str(gone))
        for kept in (g_mid, g_other_comp, g_11hex, g_upper, g_oldrel, g_extra, g_sym, sentinel, g_file, g_uid):
            self.assertTrue(kept.exists() or kept.is_symlink(), str(kept))

        # Active _cd/tx/ skips component sweep; dry_run skips sweep; unsafe staging_root (0755/symlink) skips sweep
        d_tx = alt_stg / f"svc-main-{v1[:12]}-abcd1234"; d_tx.mkdir()
        tp = cd._prep_tx_path(self.h.cd_root, self.h.registry["repos"][0], "svc-main")
        tp.parent.mkdir(parents=True, exist_ok=True); tp.write_text("{}", encoding="utf-8")
        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertTrue(d_tx.exists())
        tp.unlink()

        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15), dry_run=True)
        self.assertTrue(d_tx.exists())

        os.chmod(str(alt_stg), 0o755)
        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertTrue(d_tx.exists())
        os.chmod(str(alt_stg), 0o700)

        # Symlinked custom staging_root skips sweep
        real_alt = self.root / "alt-sweep-real"
        shutil.move(str(alt_stg), str(real_alt))
        os.symlink(str(real_alt), str(alt_stg))
        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertTrue((real_alt / d_tx.name).exists())
        alt_stg.unlink()
        shutil.move(str(real_alt), str(alt_stg))

        # Live current drift / mismatch refuses to delete both current_sha and blocked_shas
        v_drift = self.h.runtime_root / "releases" / ("d" * 40)
        shutil.copytree(self.h.runtime_root / "releases" / v1, v_drift)
        cd.atomic_symlink(v_drift, self.h.runtime_root / "current")
        d_blk_drift = def_stg / f"svc-main-{blk_sha[:12]}-12345678"; d_blk_drift.mkdir()
        cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))
        self.assertTrue(d_tx.exists() and d_blk_drift.exists())
        cd.atomic_symlink(self.h.runtime_root / "releases" / v1, self.h.runtime_root / "current")

        # Cleanup failure reports staging_cleanup_error, does not block/notify/modify blocked_shas; next round retries & succeeds
        self.api.telegram_calls.clear()
        with patch.object(cd, "_cleanup_staging_dir", return_value=(False, "denied test")):
            r_err = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=20))
        self.assertEqual(r_err["repos"][0]["status"], "NO_CHANGE")
        self.assertIn("denied test", r_err["repos"][0].get("staging_cleanup_error", ""))
        self.assertEqual(self.api.telegram_calls, [])
        self.assertIn(blk_sha, cd.load_state(st_path)["repos"]["qw2811569/demo"]["blocked_shas"])
        self.assertTrue(d_tx.exists() and d_blk_drift.exists())

        r_ok = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=25))
        self.assertEqual(r_ok["repos"][0]["status"], "NO_CHANGE")
        self.assertNotIn("staging_cleanup_error", r_ok["repos"][0])
        self.assertFalse(d_tx.exists() or d_blk_drift.exists())

    def test_jo87_tampered_tx_staging_root_and_unsafe_dir_refused(self) -> None:
        v1 = self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        alt_stg = self.root / "alt-ok"; alt_stg.mkdir(mode=0o700); os.chmod(str(alt_stg), 0o700)
        victim = self.root / "victim"; victim.mkdir(mode=0o700); os.chmod(str(victim), 0o700)
        self.h.registry["repos"][0]["staging_root"] = str(alt_stg)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        v2_dir = self.h.runtime_root / "releases" / v2; v2_dir.mkdir(parents=True, exist_ok=True)
        name = f"svc-main-{v2[:12]}-deadbeef"
        victim_sub = victim / name; victim_sub.mkdir(); sentinel = victim_sub / "keep.txt"; sentinel.write_text("safe", encoding="utf-8")
        tp = cd._prep_tx_path(self.h.cd_root, self.h.registry["repos"][0], "svc-main")

        for bad_root in (str(victim), None, "", "../escape", 123):
            cd._write_prep_tx(tp, {"schema": "jcv.cd-prepare-tx/v1", "repo": "qw2811569/demo", "registry_id": None, "component": "svc-main", "sha": v2, "prev_sha": v1, "staging_name": name, "staging_root": bad_root, "started_at_utc": cd.format_iso_utc(SAFE_NOW)})
            r = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
            self.assertEqual(r["repos"][0]["status"], "RELEASE_EXISTS_REFUSED", repr(bad_root))
            self.assertTrue(sentinel.exists() and v2_dir.exists() and tp.exists())

        # Valid staging_root turned into 0755 or symlink after crash -> refused
        alt_sub = alt_stg / name; alt_sub.mkdir(); keep2 = alt_sub / "keep.txt"; keep2.write_text("safe", encoding="utf-8")
        cd._write_prep_tx(tp, {"schema": "jcv.cd-prepare-tx/v1", "repo": "qw2811569/demo", "registry_id": None, "component": "svc-main", "sha": v2, "prev_sha": v1, "staging_name": name, "staging_root": str(alt_stg), "started_at_utc": cd.format_iso_utc(SAFE_NOW)})
        os.chmod(str(alt_stg), 0o755)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=10))["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertTrue(keep2.exists() and v2_dir.exists() and tp.exists())

        os.chmod(str(alt_stg), 0o700)
        shutil.move(str(alt_stg), str(self.root / "alt-real"))
        os.symlink(str(self.root / "alt-real"), str(alt_stg))
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=15))["repos"][0]["status"], "RELEASE_EXISTS_REFUSED")
        self.assertTrue((self.root / "alt-real" / name / "keep.txt").exists() and v2_dir.exists() and tp.exists())

    def test_jo87_r2_staging_root_vanishes_before_scan_still_deploys(self) -> None:
        self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        alt_stg = self.root / "alt-vanish-scan"; alt_stg.mkdir(mode=0o700); os.chmod(str(alt_stg), 0o700)
        self.h.registry["repos"][0]["staging_root"] = str(alt_stg)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        orig_iterdir = Path.iterdir
        fired = {"done": False}
        def _vanish_in_deploy_scan(self_p: Path):
            if not fired["done"] and self_p == alt_stg and sys._getframe(1).f_code.co_name == "_deploy_component":
                fired["done"] = True
                shutil.rmtree(str(alt_stg))
            return orig_iterdir(self_p)

        with patch.object(Path, "iterdir", _vanish_in_deploy_scan):
            res = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        self.assertTrue(fired["done"])
        rep = res["repos"][0]
        self.assertEqual(rep["status"], "DEPLOYED")
        self.assertNotIn("staging_fallback", rep)
        self.assertEqual((self.h.runtime_root / "current").resolve().name, v2)
        st = cd.load_state(self.h.cd_root / "state.json")
        self.assertNotIn(v2, st["repos"]["qw2811569/demo"].get("blocked_shas", {}))
        self.assertTrue(alt_stg.is_dir() and not alt_stg.is_symlink())
        self.assertEqual(cd.stat.S_IMODE(os.lstat(str(alt_stg)).st_mode), 0o700)
        self.assertEqual(list(alt_stg.iterdir()), [])
        self.assertFalse((self.h.cd_root / "staging").exists())

    def test_jo87_r2_staging_root_vanishes_after_tx_under_umask_022_recreates_0700(self) -> None:
        self.h.commit_and_push({"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"}, contract=self.h.default_contract())
        alt_stg = self.root / "alt-vanish-tx"; alt_stg.mkdir(mode=0o700); os.chmod(str(alt_stg), 0o700)
        self.h.registry["repos"][0]["staging_root"] = str(alt_stg)
        self.assertEqual(cd.run_once(self.h.registry, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")

        v2 = self.h.commit_and_push({"app/ver.txt": "2"})
        orig_write_tx = cd._write_prep_tx
        fired = {"done": False}
        def _write_then_remove(tx_path: Path, doc: dict) -> None:
            orig_write_tx(tx_path, doc)
            if not fired["done"]:
                fired["done"] = True
                shutil.rmtree(str(alt_stg))

        old_umask = os.umask(0o022)
        try:
            with patch.object(cd, "_write_prep_tx", _write_then_remove):
                res = cd.run_once(self.h.registry, now_utc=SAFE_NOW + timedelta(minutes=5))
        finally:
            os.umask(old_umask)
        self.assertTrue(fired["done"])
        rep = res["repos"][0]
        self.assertEqual(rep["status"], "DEPLOYED")
        self.assertNotIn("staging_fallback", rep)
        self.assertEqual((self.h.runtime_root / "current").resolve().name, v2)
        self.assertTrue(alt_stg.is_dir() and not alt_stg.is_symlink())
        self.assertEqual(cd.stat.S_IMODE(os.lstat(str(alt_stg)).st_mode), 0o700)
        self.assertEqual(list(alt_stg.iterdir()), [])
        self.assertFalse((self.h.cd_root / "staging").exists())


SHARD_ENV_VAR = "CD_PULLER_SHARD"
_SHARD_RE = re.compile(r"^[1-9]\d*/[1-9]\d*$")


def parse_shard_spec(raw: str) -> tuple[int, int]:
    """Parse a 1-based shard spec 'i/n' with strict positive integers."""
    if not isinstance(raw, str) or not _SHARD_RE.fullmatch(raw):
        raise ValueError(f"invalid shard spec {raw!r}; expected 'i/n' with 1 <= i <= n")
    idx_str, count_str = raw.split("/", 1)
    shard_index = int(idx_str)
    shard_count = int(count_str)
    if shard_index > shard_count:
        raise ValueError(f"invalid shard spec {raw!r}; index {shard_index} exceeds count {shard_count}")
    return shard_index, shard_count


def _case_key(case: unittest.TestCase) -> str:
    return f"{type(case).__qualname__}.{case._testMethodName}"


def _iter_test_cases(suite: unittest.TestSuite) -> list[unittest.TestCase]:
    cases: list[unittest.TestCase] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            cases.extend(_iter_test_cases(item))
        else:
            cases.append(item)
    return cases


def discover_test_ids(module=None) -> list[str]:
    target = module if module is not None else sys.modules[__name__]
    suite = unittest.defaultTestLoader.loadTestsFromModule(target)
    return sorted(_case_key(case) for case in _iter_test_cases(suite))


def select_shard_tests(items: list, shard_index: int, shard_count: int, *, key=None) -> list:
    if shard_index < 1 or shard_count < 1 or shard_index > shard_count:
        raise ValueError(f"invalid shard {shard_index}/{shard_count}; expected 1 <= i <= n")
    ordered = sorted(items) if key is None else sorted(items, key=key)
    return ordered[shard_index - 1 :: shard_count]


class _ShardedTestLoader(unittest.TestLoader):
    def __init__(self, shard_index: int, shard_count: int) -> None:
        super().__init__()
        if shard_index < 1 or shard_count < 1 or shard_index > shard_count:
            raise ValueError(f"invalid shard {shard_index}/{shard_count}; expected 1 <= i <= n")
        self.shard_index = shard_index
        self.shard_count = shard_count

    def loadTestsFromModule(self, module, *args, **kwargs):
        suite = super().loadTestsFromModule(module, *args, **kwargs)
        cases = _iter_test_cases(suite)
        selected = select_shard_tests(cases, self.shard_index, self.shard_count, key=_case_key)
        return self.suiteClass(selected)


class CdPullerSevenScenariosTest(unittest.TestCase):
    """七種端對端回歸情境 + cd-07 + unblock + 舊 state 遷移（假 GitHub、假時鐘，<60s）。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="cd-7s-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _git(self, cwd: Path, *args: str) -> str:
        env = dict(
            os.environ,
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@t.invalid",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@t.invalid",
        )
        proc = subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env)
        return proc.stdout.strip()

    def _init_repo_and_mock(self, *, telegram_enabled: bool = True):
        state = {
            "main_runs": {},
            "pr_runs": {},
            "pulls": {},
            "trees": {},
            "tg": [],
            "custom_check_runs": None,
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _send_json(self, code: int, obj: object, etag: str | None = None) -> None:
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                if etag:
                    self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                import urllib.parse
                parsed = urllib.parse.urlsplit(self.path)
                parts = parsed.path.strip("/").split("/")
                if len(parts) == 6 and parts[3] == "commits" and parts[5] == "check-runs":
                    sha = parts[4]
                    qs = urllib.parse.parse_qs(parsed.query)
                    page = int(qs.get("page", ["1"])[0])
                    if state["custom_check_runs"] is not None:
                        custom = state["custom_check_runs"](self, sha, page)
                        if custom is not None:
                            return
                    runs = state["main_runs"].get(sha, state["pr_runs"].get(sha, []))
                    etag_digest = cd.hashlib.sha256(json.dumps(runs, sort_keys=True).encode("utf-8")).hexdigest()[:12]
                    etag = f'"{sha[:12]}-p{page}-{etag_digest}"'
                    if self.headers.get("If-None-Match") == etag:
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.end_headers()
                        return
                    self._send_json(200, {"total_count": len(runs), "check_runs": runs}, etag=etag)
                    return
                if len(parts) == 6 and parts[3] == "commits" and parts[5] == "pulls":
                    self._send_json(200, state["pulls"].get(parts[4], []))
                    return
                if len(parts) == 6 and parts[3] == "git" and parts[4] == "commits":
                    sha = parts[5]
                    if sha in state["trees"]:
                        self._send_json(200, {"sha": sha, "tree": {"sha": state["trees"][sha]}})
                        return
                self._send_json(404, {})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if "/sendMessage" in self.path:
                    state["tg"].append(json.loads(raw.decode("utf-8"))["text"])
                self._send_json(200, {"ok": True, "result": {}})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        case_dir = Path(tempfile.mkdtemp(dir=str(self.root)))
        remote = case_dir / "remote.git"
        work = case_dir / "work"
        cd_root = case_dir / "cd"
        env_file = case_dir / "tg.env"
        if telegram_enabled:
            env_file.write_text(
                f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={SECRET_TOKEN}\nTELEGRAM_CHAT_ID={SECRET_CHAT_ID}\n",
                encoding="utf-8",
            )
        else:
            env_file.write_text("TELEGRAM_ALERT_ENABLED=false\n", encoding="utf-8")
        env_file.chmod(0o600)

        subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-b", "main", str(work)], check=True, capture_output=True)
        self._git(work, "remote", "add", "origin", str(remote))

        ops_script = case_dir / "mock_ops.py"
        ops_script.write_text(
            "from pathlib import Path\n"
            "import shutil, sys\n"
            "cmd = sys.argv[1]\n"
            "if cmd == 'noop': sys.exit(0)\n"
            "if cmd == 'fail-if': sys.exit(1 if (Path(sys.argv[2]) / sys.argv[3] / 'fail.txt').exists() else 0)\n"
            "if cmd == 'prep-copy':\n"
            "    shutil.copytree(str(Path(sys.argv[2]) / sys.argv[4]), str(Path(sys.argv[3]) / sys.argv[4]), dirs_exist_ok=True)\n"
            "    sys.exit(0)\n"
            "if cmd == 'copy-file':\n"
            "    shutil.copyfile(sys.argv[2], sys.argv[3]); sys.exit(0)\n"
            "if cmd == 'hc-bad':\n"
            "    sys.exit(1 if (Path(sys.argv[2]) / 'app' / 'bad.txt').exists() else 0)\n"
            "sys.exit(2)\n",
            encoding="utf-8",
        )
        base_url = f"http://127.0.0.1:{port}"
        return case_dir, remote, work, cd_root, env_file, ops_script, base_url, state

    def _make_comp(self, ops_script: Path, comp_id: str, rt: Path, folder: str, **extra) -> dict:
        cd_py = str(HERE / "cd_puller.py")
        comp = {
            "id": comp_id,
            "runtime_root": str(rt),
            "path_filters": [f"{folder}/**"],
            "budget_sec": 60,
            "preflight": [[sys.executable, str(ops_script), "fail-if", "{source_dir}", folder]],
            "prepare_release": [[sys.executable, str(ops_script), "prep-copy", "{source_dir}", "{release_dir}", folder]],
            "activate": [[sys.executable, cd_py, "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
            "healthcheck": [[sys.executable, str(ops_script), "noop"]],
            "rollback": [[sys.executable, cd_py, "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
        }
        comp.update(extra)
        return comp

    def _make_registry(self, case_dir: Path, cd_root: Path, env_file: Path, base_url: str, remote: Path, allowed_rts: list[Path], **extra_repo) -> dict:
        repo_entry = {
            "repo": "qw2811569/demo",
            "display_name": "範例庫",
            "release_branch": "main",
            "git_url": str(remote),
            "allowed_runtime_roots": [str(p) for p in allowed_rts],
            "enabled": True,
        }
        repo_entry.update(extra_repo)
        return {
            "schema": "jcv.cd-registry/v1",
            "cd_root": str(cd_root),
            "ssd_mount_path": str(case_dir),
            "require_ssd_mounted": False,
            "min_free_gib": 0.001,
            "github_api_base": base_url,
            "allow_local_remotes": True,
            "telegram": {"env_file": str(env_file), "api_base": base_url, "timeout_seconds": 5},
            "repos": [repo_entry],
        }

    def _commit_push(self, work: Path, files: dict[str, str], msg: str, *, contract: dict | None = None) -> str:
        if contract is not None:
            files = dict(files)
            files["deploy/cd.json"] = json.dumps(contract)
        for rel, content in files.items():
            full = work / rel
            if content is None:
                if full.exists():
                    full.unlink()
                continue
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding="utf-8")
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", msg)
        self._git(work, "push", "origin", "main")
        return self._git(work, "rev-parse", "HEAD")

    def test_scenario_1_unmounted_ssd_no_lock_pollution_and_recovers(self) -> None:
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt = case_dir / "rt"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [self._make_comp(ops_script, "svc-main", rt, "app")],
        }
        v1 = self._commit_push(work, {"app/ver.txt": "1\n"}, "v1", contract=contract)
        api["main_runs"][v1] = [{"id": 1, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}]

        # 情境 A：掛載點為空目錄，不得建 runtime/_cd/cd.lock
        empty_mount = self.root / "empty-ssd"
        empty_mount.mkdir()
        reg_a = self._make_registry(empty_mount, empty_mount / "runtime" / "_cd", env_file, base_url, remote, [empty_mount / "rt"])
        reg_a["require_ssd_mounted"] = True
        r_a = cd.run_once(reg_a, now_utc=SAFE_NOW, ismount_fn=lambda _p: False)
        self.assertEqual(r_a["status"], "SSD_PREFLIGHT_FAILED")
        self.assertFalse(r_a["ok"])
        self.assertEqual(list(empty_mount.iterdir()), [])
        self.assertEqual(api["tg"], [])

        # 情境 B：父目錄唯讀且掛載點不存在，回傳 SSD_PREFLIGHT_FAILED 而非 PermissionError
        ro_parent = self.root / "ro-volumes"
        ro_parent.mkdir(mode=0o755)
        os.chmod(str(ro_parent), 0o555)
        try:
            missing_ssd = ro_parent / "JCV-Projects"
            reg_b = self._make_registry(missing_ssd, missing_ssd / "runtime" / "_cd", env_file, base_url, remote, [missing_ssd / "rt"])
            reg_b["require_ssd_mounted"] = True
            r_b = cd.run_once(reg_b, now_utc=SAFE_NOW, ismount_fn=lambda _p: False)
            self.assertEqual(r_b["status"], "SSD_PREFLIGHT_FAILED")
            self.assertFalse(r_b["ok"])
        finally:
            os.chmod(str(ro_parent), 0o755)

        # 管理指令（unpause / unblock）未掛載時也須先擋下且不建鎖檔
        with patch.object(cd.os.path, "ismount", return_value=False):
            with self.assertRaises(cd.CdError) as ctx_up:
                cd.unpause_component(reg_a, "svc-main", now_utc=SAFE_NOW)
            self.assertEqual(ctx_up.exception.code, "SSD_PREFLIGHT_FAILED")
            with self.assertRaises(cd.CdError) as ctx_ub:
                cd.unblock_sha(reg_a, v1, component_id="svc-main", now_utc=SAFE_NOW)
            self.assertEqual(ctx_ub.exception.code, "SSD_PREFLIGHT_FAILED")
        self.assertEqual(list(empty_mount.iterdir()), [])

        # 掛回外接碟後下一輪自動恢復並裝上 v1
        reg_ok = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt])
        reg_ok["require_ssd_mounted"] = True
        r_ok = cd.run_once(reg_ok, now_utc=SAFE_NOW + timedelta(minutes=2), ismount_fn=lambda _p: True)
        self.assertEqual(r_ok["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((rt / "current").resolve().name, v1)
        self.assertEqual(len(api["tg"]), 1)

    def test_scenario_2_skipped_does_not_overwrite_same_app_success(self) -> None:
        app_a = {"id": 15368, "slug": "github-actions"}
        app_b = {"id": 99999, "slug": "other-app"}

        # 單元：正序與反序清單，同 app 較晚 skipped 不蓋較早 success
        for runs in (
            [
                {"id": 100, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z", "app": app_a},
                {"id": 200, "name": "check", "status": "completed", "conclusion": "skipped", "completed_at": "2026-12-12T01:00:05Z", "app": app_a},
            ],
            [
                {"id": 200, "name": "check", "status": "completed", "conclusion": "skipped", "completed_at": "2026-12-12T01:00:05Z", "app": app_a},
                {"id": 100, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z", "app": app_a},
            ],
        ):
            st, det = cd.evaluate_required_checks(["check"], runs)
            self.assertEqual(st, "GREEN", det)
            pr_st, pr_det, pr_acc = cd.evaluate_required_checks_with_pr(["check"], [], runs)
            self.assertEqual((pr_st, pr_acc), ("GREEN", ["check"]), pr_det)

        # 不變鬆：只有 skipped、較晚 failure/cancelled、不同 app 的 skipped 皆為 FAILED
        for bad_runs in (
            [{"id": 200, "name": "check", "status": "completed", "conclusion": "skipped", "completed_at": "2026-12-12T01:00:05Z", "app": app_a}],
            [
                {"id": 100, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z", "app": app_a},
                {"id": 200, "name": "check", "status": "completed", "conclusion": "failure", "completed_at": "2026-12-12T01:00:05Z", "app": app_a},
            ],
            [
                {"id": 100, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z", "app": app_a},
                {"id": 200, "name": "check", "status": "completed", "conclusion": "cancelled", "completed_at": "2026-12-12T01:00:05Z", "app": app_a},
            ],
            [
                {"id": 100, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z", "app": app_a},
                {"id": 200, "name": "check", "status": "completed", "conclusion": "skipped", "completed_at": "2026-12-12T01:00:05Z", "app": app_b},
            ],
        ):
            st, _ = cd.evaluate_required_checks(["check"], bad_runs)
            self.assertEqual(st, "FAILED", bad_runs)

        # 端對端：同 app 較晚 skipped，直接裝上 v1、1 則裝好通知、不寫 main_failed_checks、下一輪 NO_CHANGE
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt = case_dir / "rt"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [self._make_comp(ops_script, "svc-main", rt, "app")],
        }
        v1 = self._commit_push(work, {"app/ver.txt": "1\n"}, "v1", contract=contract)
        api["main_runs"][v1] = [
            {"id": 100, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z", "app": app_a},
            {"id": 200, "name": "check", "status": "completed", "conclusion": "skipped", "completed_at": "2026-12-12T01:00:05Z", "app": app_a},
        ]
        reg = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt])
        r1 = cd.run_once(reg, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((rt / "current").resolve().name, v1)
        self.assertEqual(len(api["tg"]), 1)
        self.assertIn("裝好了", api["tg"][0])
        st_after = cd.load_state(cd_root / "state.json")
        self.assertIsNone(st_after["repos"]["qw2811569/demo"].get("main_failed_checks"))
        r2 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=6))
        self.assertEqual(r2["repos"][0]["status"], "NO_CHANGE")

    def test_scenario_3_multipage_check_runs_does_not_stick_on_304(self) -> None:
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt = case_dir / "rt"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [self._make_comp(ops_script, "svc-main", rt, "app")],
        }
        v1 = self._commit_push(work, {"app/ver.txt": "1\n"}, "v1", contract=contract)
        page1_runs = [
            {"id": i, "name": f"legacy-{i}", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}
            for i in range(1, 101)
        ]
        p2 = {"status": "in_progress", "conclusion": None, "completed_at": None, "p2_calls": 0}

        def _custom(handler, _sha, page):
            if page == 1:
                if handler.headers.get("If-None-Match") == '"p1-v1"':
                    handler.send_response(304)
                    handler.send_header("ETag", '"p1-v1"')
                    handler.end_headers()
                    return True
                handler._send_json(200, {"total_count": 101, "check_runs": page1_runs}, etag='"p1-v1"')
                return True
            if page == 2:
                p2["p2_calls"] += 1
                run = {"id": 999, "name": "check", "status": p2["status"], "conclusion": p2["conclusion"], "completed_at": p2["completed_at"]}
                handler._send_json(200, {"total_count": 101, "check_runs": [run]}, etag='"p2-v1"')
                return True
            return None

        api["custom_check_runs"] = _custom
        reg = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt])
        r1 = cd.run_once(reg, now_utc=SAFE_NOW)
        self.assertEqual(r1["repos"][0]["status"], "WAIT_CI")
        self.assertFalse((rt / "current").exists())
        self.assertEqual(api["tg"], [])

        p2.update({"status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:18:00Z"})
        r2 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=6))
        self.assertEqual(r2["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(p2["p2_calls"], 2)
        self.assertEqual((rt / "current").resolve().name, v1)
        self.assertEqual(len(api["tg"]), 1)
        r3 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=12))
        self.assertEqual(r3["repos"][0]["status"], "NO_CHANGE")

    def test_scenario_4_component_scoped_block_watch_unblock_and_legacy_state(self) -> None:
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt_a = case_dir / "rt-a"
        rt_b = case_dir / "rt-b"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [
                self._make_comp(ops_script, "svc-a", rt_a, "a"),
                self._make_comp(ops_script, "svc-b", rt_b, "b"),
            ],
        }
        sha1 = self._commit_push(work, {"a/ver.txt": "1\n", "b/ver.txt": "1\n"}, "v1", contract=contract)
        api["main_runs"][sha1] = [{"id": 1, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}]
        reg = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt_a, rt_b])
        cd.run_once(reg, now_utc=SAFE_NOW)
        cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=6))
        self.assertEqual((rt_a / "current").resolve().name, sha1)
        self.assertEqual((rt_b / "current").resolve().name, sha1)

        # 4a：sha2 靠 PR #12 借燈上線 svc-a，svc-b preflight 失敗，主線轉紅仍須發 POST_DEPLOY_CI_FAILED
        sha2 = self._commit_push(work, {"a/ver.txt": "2\n", "b/ver.txt": "2\n", "b/fail.txt": "boom\n"}, "v2")
        tree2 = self._git(work, "rev-parse", f"{sha2}^{{tree}}")
        pr_head = "a" * 40
        api["main_runs"][sha2] = [{"id": 10, "name": "check", "status": "in_progress", "conclusion": None, "started_at": "2026-12-12T01:20:00Z"}]
        api["pulls"][sha2] = [{"number": 12, "merged_at": "2026-12-12T01:20:00Z", "merge_commit_sha": sha2, "base": {"ref": "main"}, "head": {"sha": pr_head}}]
        api["trees"][pr_head] = tree2
        api["pr_runs"][pr_head] = [{"id": 11, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:19:00Z"}]

        t1 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=10))
        self.assertEqual((t1["repos"][0]["component"], t1["repos"][0]["status"]), ("svc-a", "DEPLOYED"))
        t2 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=16))
        self.assertEqual((t2["repos"][0]["component"], t2["repos"][0]["status"]), ("svc-b", "PREFLIGHT_FAILED"))
        st2 = cd.load_state(cd_root / "state.json")
        self.assertIn(sha2, st2["components"]["svc-b"].get("blocked_shas", {}))
        self.assertNotIn(sha2, st2["repos"]["qw2811569/demo"].get("blocked_shas", {}))

        tg_before = len(api["tg"])
        api["main_runs"][sha2] = [{"id": 10, "name": "check", "status": "completed", "conclusion": "failure", "completed_at": "2026-12-12T01:35:00Z"}]
        cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=22))
        post_red = [m for m in api["tg"][tg_before:] if "主線檢查沒過" in m]
        self.assertEqual(len(post_red), 1)
        self.assertEqual((rt_a / "current").resolve().name, sha2)
        self.assertEqual((rt_b / "current").resolve().name, sha1)

        # 4b：sha3 中 svc-a 失敗，健康的 svc-b 不被連坐、下一輪自動裝上 sha3
        sha3 = self._commit_push(work, {"b/fail.txt": None, "a/fail.txt": "boom\n", "a/ver.txt": "3\n", "b/ver.txt": "3\n"}, "v3")
        api["main_runs"][sha3] = [{"id": 20, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T02:00:00Z"}]
        t4 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=30))
        self.assertEqual((t4["repos"][0]["component"], t4["repos"][0]["status"]), ("svc-a", "PREFLIGHT_FAILED"))
        t5 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=36))
        self.assertEqual(t5["repos"][0]["status"], "DEPLOYED")
        self.assertEqual(t5["repos"][0]["component"], "svc-b")
        self.assertEqual((rt_b / "current").resolve().name, sha3)
        self.assertEqual((rt_a / "current").resolve().name, sha2)
        t6 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=42))
        self.assertEqual(t6["repos"][0]["status"], "BLOCKED_SHA")

        # 4c/4d：unblock 指令拒絕短版號、解除元件封鎖寫收據，並測舊 state.json 遷移與 repo 層封鎖看守
        with self.assertRaises(cd.CdError) as ctx_short:
            cd.unblock_sha(reg, sha3[:12], component_id="svc-a", now_utc=SAFE_NOW + timedelta(minutes=43))
        self.assertEqual(ctx_short.exception.code, "INVALID_SHA")
        ub = cd.unblock_sha(reg, sha3, component_id="svc-a", reason="fixed env", now_utc=SAFE_NOW + timedelta(minutes=44))
        self.assertEqual(ub["scope"], "component")
        self.assertTrue(Path(ub["receipt_path"]).is_file())
        ub_rec = json.loads(Path(ub["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(ub_rec["outcome"], "UNBLOCKED")
        st_ub = cd.load_state(cd_root / "state.json")
        self.assertNotIn(sha3, st_ub["components"]["svc-a"].get("blocked_shas", {}))

        # 4e：舊 state.json（僅 repo 層 blocked_shas + post_deploy_ci_watch，無 component blocked_shas/deployed_shas）
        legacy_state = {
            "schema": "jcv.cd-state/v1",
            "updated_at_utc": cd.format_iso_utc(SAFE_NOW),
            "repos": {
                "qw2811569/demo": {
                    "last_completed_sha": sha1,
                    "ci_green_sha": sha3,
                    "approved_contract_sha256": None,
                    "ci_cache": {},
                    "blocked_shas": {sha3: {"reason": "contract invalid", "at_utc": cd.format_iso_utc(SAFE_NOW)}},
                    "manual_gate_shas": {},
                    "post_deploy_ci_watch": {
                        "sha": sha3,
                        "prev_sha": sha1,
                        "pr_number": 99,
                        "required_checks": ["check"],
                        "pr_accepted_checks": ["check"],
                        "started_at_utc": cd.format_iso_utc(SAFE_NOW + timedelta(minutes=40)),
                        "last_checked_utc": cd.format_iso_utc(SAFE_NOW + timedelta(minutes=40)),
                        "notified": False,
                    },
                }
            },
            "components": {
                "svc-a": {"repo": "qw2811569/demo", "current_sha": sha2, "prev_sha": sha1, "consecutive_failures": 0, "paused": False, "pause_reason": None, "paused_at_utc": None, "last_receipt": None},
                "svc-b": {"repo": "qw2811569/demo", "current_sha": sha3, "prev_sha": sha1, "consecutive_failures": 0, "paused": False, "pause_reason": None, "paused_at_utc": None, "last_receipt": None},
            },
        }
        cd.atomic_write_json(cd_root / "state.json", legacy_state, mode=0o600)
        api["main_runs"][sha3] = [{"id": 21, "name": "check", "status": "completed", "conclusion": "failure", "completed_at": "2026-12-12T02:10:00Z"}]
        tg_before_legacy = len(api["tg"])
        r_leg = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=50))
        self.assertEqual(r_leg["repos"][0]["status"], "BLOCKED_SHA")
        self.assertEqual(len([m for m in api["tg"][tg_before_legacy:] if "主線檢查沒過" in m]), 1)
        ub_repo = cd.unblock_sha(reg, sha3, repo="qw2811569/demo", reason="contract fixed", now_utc=SAFE_NOW + timedelta(minutes=51))
        self.assertEqual(ub_repo["scope"], "repo")
        self.assertNotIn(sha3, cd.load_state(cd_root / "state.json")["repos"]["qw2811569/demo"].get("blocked_shas", {}))

    def test_scenario_5_rewritten_history_escalates_on_third_round_only(self) -> None:
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt = case_dir / "rt"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [self._make_comp(ops_script, "svc-main", rt, "app")],
        }
        sha1 = self._commit_push(work, {"app/ver.txt": "1\n"}, "v1", contract=contract)
        rel1 = rt / "releases" / sha1
        rel1.mkdir(parents=True)
        (rel1 / "app").mkdir()
        (rel1 / "app" / "ver.txt").write_text("1\n", encoding="utf-8")
        cd.atomic_symlink(rel1, rt / "current")

        reg = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt], enabled=False)
        cd.adopt_component(reg, repo="qw2811569/demo", component_id="svc-main", sha=sha1, only_component=True, apply=True, now_utc=SAFE_NOW)
        reg["repos"][0]["enabled"] = True

        # force-push 成無共同歷史的 orphan sha2（mirror 中無 sha1）
        self._git(work, "checkout", "--orphan", "fresh")
        (work / "app" / "ver.txt").write_text("2\n", encoding="utf-8")
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", "orphan v2")
        self._git(work, "push", "--force", "origin", "fresh:main")
        sha2 = self._git(work, "rev-parse", "HEAD")
        api["main_runs"][sha2] = [{"id": 1, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}]

        receipts_dir = cd_root / "receipts"
        # 前兩輪安靜等待，不發通知不寫收據
        for i in (0, 2):
            rr = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=i))
            self.assertEqual(rr["repos"][0]["status"], "GIT_DIFF_FAILED")
            self.assertEqual((rt / "current").resolve().name, sha1)
        self.assertEqual(len(api["tg"]), 0)
        self.assertFalse(receipts_dir.exists() and list(receipts_dir.glob("*.json")))

        # 第 3 輪升級為 MANUAL_GATE 並發 1 則通知 + 寫收據
        r3 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=4))
        self.assertEqual(r3["repos"][0]["status"], "MANUAL_GATE")
        self.assertEqual(len(api["tg"]), 1)
        self.assertEqual(len(list(receipts_dir.glob("*.json"))), 1)
        # 第 4 輪不再重複吵
        r4 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=6))
        self.assertEqual(r4["repos"][0]["status"], "MANUAL_GATE")
        self.assertEqual(len(api["tg"]), 1)

        # 人工核准後下一輪能裝上 sha2
        cd.approve_gate(reg, "qw2811569/demo", sha2, now_utc=SAFE_NOW + timedelta(minutes=7))
        r5 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=8))
        self.assertEqual(r5["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((rt / "current").resolve().name, sha2)

    def test_scenario_6_long_prepare_fresh_maintenance_marker(self) -> None:
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt = case_dir / "rt"
        marker_copy = case_dir / "observed_marker.json"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [
                self._make_comp(
                    ops_script,
                    "svc-main",
                    rt,
                    "app",
                    budget_sec=600,
                    maintenance_marker=True,
                    activate=[
                        [sys.executable, str(ops_script), "copy-file", str(cd_root / "maintenance" / "svc-main.json"), str(marker_copy)],
                        [sys.executable, str(HERE / "cd_puller.py"), "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"],
                    ],
                )
            ],
        }
        v1 = self._commit_push(work, {"app/ver.txt": "1\n"}, "v1", contract=contract)
        api["main_runs"][v1] = [{"id": 1, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}]
        reg = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt])

        clock = {"now": SAFE_NOW}
        orig_run_step = cd.run_step_commands

        def _spy_step(commands, bindings, **kwargs):
            res = orig_run_step(commands, bindings, **kwargs)
            if kwargs.get("phase") == "prepare_release":
                clock["now"] = SAFE_NOW + timedelta(minutes=6)
            return res

        with patch.object(cd, "utc_now", side_effect=lambda: clock["now"]), patch.object(cd, "run_step_commands", side_effect=_spy_step):
            r1 = cd.run_once(reg, now_utc=None, budget_sec=600)

        self.assertEqual(r1["repos"][0]["status"], "DEPLOYED")
        self.assertEqual((rt / "current").resolve().name, v1)
        self.assertEqual(len(api["tg"]), 1)
        marker = json.loads(marker_copy.read_text(encoding="utf-8"))
        actual_write = SAFE_NOW + timedelta(minutes=6)
        self.assertEqual(cd.parse_iso_dt(marker["started_at_utc"]), actual_write)
        self.assertGreaterEqual((cd.parse_iso_dt(marker["expires_at_utc"]) - actual_write).total_seconds(), 240)
        r2 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=12))
        self.assertEqual(r2["repos"][0]["status"], "NO_CHANGE")

    def test_scenario_7_rollback_retention_keeps_good_and_one_latest_bad(self) -> None:
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt = case_dir / "rt"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [
                self._make_comp(
                    ops_script,
                    "svc-main",
                    rt,
                    "app",
                    keep_releases=3,
                    healthcheck=[[sys.executable, str(ops_script), "hc-bad", "{release_dir}"]],
                )
            ],
        }
        reg = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt])
        base_mtime = 1700000000

        def _push(ver: str, bad: bool = False, with_contract: bool = False) -> str:
            sha = self._commit_push(
                work,
                {"app/ver.txt": f"{ver}\n", "app/bad.txt": "fail\n" if bad else None},
                ver,
                contract=contract if with_contract else None,
            )
            api["main_runs"][sha] = [{"id": 1, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}]
            return sha

        def _utime(sha: str, off: int) -> None:
            os.utime(rt / "releases" / sha, (base_mtime + off, base_mtime + off))

        v1 = _push("v1-good", with_contract=True)
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW)["repos"][0]["status"], "DEPLOYED")
        _utime(v1, 10)
        v2 = _push("v2-good")
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=6))["repos"][0]["status"], "DEPLOYED")
        _utime(v2, 20)
        v3 = _push("v3-bad", bad=True)
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=12))["repos"][0]["status"], "ROLLED_BACK")
        _utime(v3, 30)
        v4 = _push("v4-bad", bad=True)
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=18))["repos"][0]["status"], "ROLLED_BACK_AND_PAUSED")
        _utime(v4, 40)
        cd.unpause_component(reg, "svc-main", now_utc=SAFE_NOW + timedelta(minutes=20))
        v5 = _push("v5-good")
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=24))["repos"][0]["status"], "DEPLOYED")
        _utime(v5, 50)
        v6 = _push("v6-good")
        r6 = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=30))
        self.assertEqual(r6["repos"][0]["status"], "DEPLOYED")

        self.assertEqual((rt / "current").resolve().name, v6)
        labels = {v1: "v1-good", v2: "v2-good", v3: "v3-bad", v4: "v4-bad", v5: "v5-good", v6: "v6-good"}
        remaining = sorted(labels[p.name] for p in (rt / "releases").iterdir() if p.name in labels)
        self.assertEqual(remaining, ["v2-good", "v4-bad", "v5-good", "v6-good"])
        self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=36))["repos"][0]["status"], "NO_CHANGE")

    def test_adopt_keeps_existing_good_releases_in_retention(self) -> None:
        """首次接手已有多個好版的元件後再自動換版，可退回的好版不能被當成壞版清掉。"""
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt = case_dir / "rt"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [self._make_comp(ops_script, "svc-main", rt, "app", keep_releases=5)],
        }
        reg = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt])
        shas = []
        for idx in range(5):
            sha = self._commit_push(work, {"app/ver.txt": f"v{idx}\n"}, f"v{idx}", contract=contract if idx == 0 else None)
            api["main_runs"][sha] = [{"id": 1, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}]
            self.assertEqual(cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=6 * idx))["repos"][0]["status"], "DEPLOYED")
            os.utime(rt / "releases" / sha, (1700000000 + idx, 1700000000 + idx))
            shas.append(sha)
        # 模擬升級前的帳：沒有 deployed_shas，也沒有這個元件的紀錄。
        state_path = cd_root / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["components"].pop("svc-main")
        state_path.write_text(json.dumps(state), encoding="utf-8")
        reg["repos"][0]["enabled"] = False
        res = cd.adopt_component(
            reg, repo="qw2811569/demo", component_id="svc-main", sha=shas[-1], runtime_root=str(rt), apply=True,
            now_utc=SAFE_NOW + timedelta(minutes=40),
        )
        self.assertTrue(res["applied"], res)
        reg["repos"][0]["enabled"] = True
        sha6 = self._commit_push(work, {"app/ver.txt": "v5\n"}, "v5")
        api["main_runs"][sha6] = [{"id": 1, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}]
        out = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=46))
        self.assertEqual(out["repos"][0]["status"], "DEPLOYED", out)
        left = {p.name for p in (rt / "releases").iterdir()}
        self.assertEqual(left, set(shas[1:]) | {sha6})

    def test_cd07_multicomp_wait_busy_tracker_not_wiped_by_sibling_skip(self) -> None:
        case_dir, remote, work, cd_root, env_file, ops_script, base_url, api = self._init_repo_and_mock()
        rt_a = case_dir / "rt-a"
        rt_b = case_dir / "rt-b"
        busy_lock = case_dir / "busy.lock"
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "qw2811569/demo",
            "release_branch": "main",
            "required_checks": ["check"],
            "components": [
                self._make_comp(ops_script, "svc-a", rt_a, "a", lock_files=[str(busy_lock)]),
                self._make_comp(ops_script, "svc-b", rt_b, "b", requires_human=True),
            ],
        }
        v1 = self._commit_push(work, {"a/ver.txt": "1\n", "b/ver.txt": "1\n"}, "v1", contract=contract)
        api["main_runs"][v1] = [{"id": 1, "name": "check", "status": "completed", "conclusion": "success", "completed_at": "2026-12-12T01:00:00Z"}]
        reg = self._make_registry(case_dir, cd_root, env_file, base_url, remote, [rt_a, rt_b], allowed_lock_roots=[str(case_dir)])

        lock_fd = os.open(str(busy_lock), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for i in range(8):
                cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=10 * i))
            wait_tgs = [m for m in api["tg"] if "等超過 60 分鐘" in m]
            self.assertEqual(len(wait_tgs), 1)
            wait_receipts = [
                p for p in (cd_root / "receipts").glob("*.json")
                if json.loads(p.read_text(encoding="utf-8")).get("outcome") == "WAIT_TOO_LONG"
            ]
            self.assertEqual(len(wait_receipts), 1)
        finally:
            os.close(lock_fd)

        r_ok = cd.run_once(reg, now_utc=SAFE_NOW + timedelta(minutes=80))
        self.assertEqual((r_ok["repos"][0]["component"], r_ok["repos"][0]["status"]), ("svc-a", "DEPLOYED"))
        self.assertEqual((rt_a / "current").resolve().name, v1)


class CdPullerRegressionGuardsTest(unittest.TestCase):
    """AST 靜態檢查：防止同類漏洞重演，違規必印檔名與行號。"""

    def _parse_cd(self):
        import ast
        path = HERE / "cd_puller.py"
        src = path.read_text(encoding="utf-8")
        return path.name, ast.parse(src, filename=path.name)

    def _func_nodes(self, tree):
        import ast
        out = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.setdefault(node.name, []).append(node)
        return out

    def _call_name(self, call_node) -> str:
        import ast
        func = call_node.func
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
        return ""

    def test_guard_cd01_lock_requires_ssd_preflight_first(self) -> None:
        import ast
        fname, tree = self._parse_cd()
        allowed = {"_acquire_cd_lock"}
        violations = []
        for fn_name, nodes in self._func_nodes(tree).items():
            if fn_name in allowed:
                continue
            for fn in nodes:
                lock_calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and self._call_name(n) == "GlobalCdLock"]
                if not lock_calls:
                    continue
                check_lines = [
                    n.lineno for n in ast.walk(fn)
                    if isinstance(n, ast.Call) and self._call_name(n) in ("check_ssd_and_space", "_check_ssd_mount")
                ]
                if not check_lines or min(check_lines) > min(c.lineno for c in lock_calls):
                    violations.append(f"{fname}:{lock_calls[0].lineno} ({fn_name} 取得 GlobalCdLock 前未先檢查 SSD 掛載)")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_guard_cd02_trim_preserves_app_and_shared_resolver(self) -> None:
        import ast
        fname, tree = self._parse_cd()
        funcs = self._func_nodes(tree)
        trim_fn = funcs["_trim_check_runs"][0]
        has_app = any(isinstance(n, ast.Constant) and n.value == "app" for n in ast.walk(trim_fn))
        self.assertTrue(has_app, f"{fname}:{trim_fn.lineno} _trim_check_runs 未保留 app 欄位")
        self.assertIn("_check_run_app_key", funcs, f"{fname} 缺少共用 _check_run_app_key")

    def test_guard_cd03_fetch_check_runs_etag_single_page_only(self) -> None:
        import ast
        fname, tree = self._parse_cd()
        fn = self._func_nodes(tree)["fetch_check_runs"][0]
        src_seg = (HERE / "cd_puller.py").read_text(encoding="utf-8").splitlines()[fn.lineno - 1 : fn.end_lineno]
        body_text = "\n".join(src_seg)
        self.assertIn("len(cached_runs) < 100", body_text, f"{fname}:{fn.lineno} fetch_check_runs 未限制單頁才送 If-None-Match")

    def test_guard_cd04_only_contract_invalid_blocks_whole_repo(self) -> None:
        import ast
        fname, tree = self._parse_cd()
        # 允許名單：_block_invalid_contract（共用契約錯誤才封整庫）、_finalize_failure 不得寫入 repo 層
        funcs = self._func_nodes(tree)
        for forbidden_fn in ("_finalize_failure",):
            for fn in funcs.get(forbidden_fn, []):
                hits = [
                    n.lineno for n in ast.walk(fn)
                    if isinstance(n, ast.Call)
                    and self._call_name(n) == "setdefault"
                    and n.args
                    and isinstance(n.args[0], ast.Constant)
                    and n.args[0].value == "blocked_shas"
                    and isinstance(n.func, ast.Attribute)
                    and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == "repo_state"
                ]
                self.assertEqual(hits, [], f"{fname}:{hits} {forbidden_fn} 不得寫入 repo_state['blocked_shas']")

    def test_guard_cd05_git_changed_files_errors_escalate(self) -> None:
        fname, tree = self._parse_cd()
        funcs = self._func_nodes(tree)
        self.assertIn("_handle_git_diff_failed", set(funcs), f"{fname} 缺少共用 _handle_git_diff_failed")

    def test_guard_cd06_maintenance_marker_uses_live_now(self) -> None:
        import ast
        fname, tree = self._parse_cd()
        fn = self._func_nodes(tree)["_deploy_component"][0]
        violations = []
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and self._call_name(n) == "write_maintenance_marker":
                if len(n.args) >= 4 and isinstance(n.args[3], ast.Name) and n.args[3].id == "now_utc":
                    violations.append(f"{fname}:{n.lineno} write_maintenance_marker 不得傳入舊 now_utc")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_guard_cd07_multicomp_loop_uses_component_wait_tracker(self) -> None:
        fname, tree = self._parse_cd()
        fn = self._func_nodes(tree)["run_once"][0]
        lines = (HERE / "cd_puller.py").read_text(encoding="utf-8").splitlines()
        seg = lines[fn.lineno - 1 : fn.end_lineno]
        in_loop = False
        violations = []
        for off, line in enumerate(seg, start=fn.lineno):
            if "for idx, target_comp in enumerate(matching_comps):" in line:
                in_loop = True
            if in_loop and "assert handled_report is not None" in line:
                break
            if in_loop and 'repo_state' in line and '"wait_tracker"' in line:
                violations.append(f"{fname}:{off} matching_comps 迴圈不得操作 repo_state['wait_tracker']")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_guard_cd08_prune_calls_pass_good_shas(self) -> None:
        import ast
        fname, tree = self._parse_cd()
        fn = self._func_nodes(tree)["_deploy_component"][0]
        violations = []
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and self._call_name(n) in ("prune_old_releases", "plan_prune_releases"):
                kw_names = {kw.arg for kw in n.keywords}
                if "good_shas" not in kw_names:
                    violations.append(f"{fname}:{n.lineno} {self._call_name(n)} 未傳入 good_shas=")
        self.assertEqual(violations, [], "\n".join(violations))


if __name__ == "__main__":
    raw_shard = os.environ.get(SHARD_ENV_VAR)
    if raw_shard is None or raw_shard == "":
        unittest.main()
    else:
        shard_i, shard_n = parse_shard_spec(raw_shard)
        all_ids = discover_test_ids()
        selected_ids = select_shard_tests(all_ids, shard_i, shard_n)
        print(f"[cd-puller shard {shard_i}/{shard_n}: {len(selected_ids)}/{len(all_ids)} tests]", flush=True)
        unittest.main(testLoader=_ShardedTestLoader(shard_i, shard_n))
