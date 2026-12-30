#!/usr/bin/env python3
"""Offline end-to-end demonstration for cd_puller.py (CD-0).

Uses a temporary local bare git remote + loopback HTTP mock servers for GitHub
check-runs and Telegram Bot API. Never touches real GitHub, Telegram, or mac-mini.

Demonstrates:
1. Detect SHA-1 -> CI green -> build immutable release -> switch `current` -> healthcheck PASS -> DEPLOYED
2. Idle tick on SHA-1 -> NO_CHANGE with 0 GitHub API calls
3. Detect SHA-2 -> CI green -> build release -> switch `current` -> healthcheck FAIL -> auto-rollback to SHA-1
4. Detect SHA-3 -> CI green -> build release -> switch `current` -> healthcheck FAIL -> auto-rollback to SHA-1 -> circuit breaker PAUSED
5. Detect SHA-4 -> blocked by circuit breaker (PAUSED_CIRCUIT_OPEN)
6. Manual `unpause --component demo-svc` -> circuit breaker cleared
7. Detect SHA-5 -> preflight returns exit code 75 twice (WAIT_BUSY) -> 3rd round succeeds -> DEPLOYED
8. Detect SHA-6 -> CI fails twice (CI_FAILED, single notification, not blocked) -> re-run turns green -> DEPLOYED
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import cd_puller as cd  # noqa: E402

SAFE_NOW_UTC = datetime(2026, 12, 12, 1, 15, 0, tzinfo=timezone.utc)  # Saturday 09:15 Asia/Taipei


class _MockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.check_runs_by_sha: dict[str, list[dict]] = {}
        self.github_api_calls: int = 0
        self.telegram_messages: list[str] = []


def _start_mock_server(mock_state: _MockState) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            parts = path.strip("/").split("/")
            if len(parts) == 6 and parts[0] == "repos" and parts[3] == "commits" and parts[5] == "check-runs":
                sha = parts[4]
                with mock_state.lock:
                    mock_state.github_api_calls += 1
                    runs = mock_state.check_runs_by_sha.get(sha, [])
                body = json.dumps({"total_count": len(runs), "check_runs": runs}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("ETag", f'"{sha[:12]}"')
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
            with mock_state.lock:
                mock_state.telegram_messages.append(payload.get("text", ""))
            body = json.dumps({"ok": True, "result": {"message_id": len(mock_state.telegram_messages)}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _commit_version(work: Path, rel_helper: Path, version: str, healthy: bool) -> str:
    app_dir = work / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "version.txt").write_text(f"{version}\n", encoding="utf-8")
    (app_dir / "health_mode.txt").write_text("ok\n" if healthy else "fail\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "app"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(work), "commit", "-m", f"release {version} (healthy={healthy})"],
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "-C", str(work), "push", "origin", "main"], check=True, capture_output=True)
    sha = _git(work, "rev-parse", "HEAD")
    return sha


def run_demo() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-puller-demo-") as tmp_str:
        root = Path(tmp_str)
        remote_bare = root / "remote.git"
        work = root / "work"
        cd_root = root / "_cd"
        runtime_root = root / "runtime" / "demo-repo"
        ssd_root = root / "runtime"
        ssd_root.mkdir(parents=True)

        subprocess.run(["git", "init", "--bare", str(remote_bare)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(remote_bare), "symbolic-ref", "HEAD", "refs/heads/main"], check=True, capture_output=True)
        subprocess.run(["git", "clone", str(remote_bare), str(work)], check=True, capture_output=True)
        _git(work, "config", "user.email", "demo@jcv.invalid")
        _git(work, "config", "user.name", "CD Demo")

        # Helper script invoked via fixed argv arrays (no shell strings)
        busy_counter = root / "busy_counter.txt"
        helper_script = root / "demo_ops.py"
        helper_script.write_text(
            "import shutil, sys\n"
            "from pathlib import Path\n"
            "action = sys.argv[1]\n"
            "if action == 'preflight':\n"
            "    counter = Path(sys.argv[2])\n"
            "    src = Path(sys.argv[3])\n"
            "    ver = (src / 'app' / 'version.txt').read_text().strip() if (src / 'app' / 'version.txt').exists() else ''\n"
            "    if ver == 'v5-busy-then-ok':\n"
            "        n = int(counter.read_text()) if counter.exists() else 0\n"
            "        counter.write_text(str(n + 1))\n"
            "        if n < 2:\n"
            "            print(f'scheduled job busy (round {n + 1})', file=sys.stderr)\n"
            "            sys.exit(75)\n"
            "    sys.exit(0)\n"
            "elif action == 'prepare':\n"
            "    src, rel = Path(sys.argv[2]), Path(sys.argv[3])\n"
            "    shutil.copytree(src / 'app', rel / 'app')\n"
            "elif action == 'healthcheck':\n"
            "    cur = Path(sys.argv[2])\n"
            "    mode = (cur / 'app' / 'health_mode.txt').read_text().strip()\n"
            "    print(f'healthcheck target={cur.resolve().name[:12]} mode={mode}')\n"
            "    sys.exit(0 if mode == 'ok' else 1)\n",
            encoding="utf-8",
        )

        cd_puller_py = str(Path(__file__).resolve().parent / "cd_puller.py")
        contract = {
            "schema": "jcv.cd-contract/v1",
            "repo": "demo/service",
            "release_branch": "main",
            "required_checks": ["ci/test"],
            "components": [
                {
                    "id": "demo-svc",
                    "runtime_root": str(runtime_root),
                    "path_filters": ["app/**"],
                    "budget_sec": 120,
                    "preflight": [[sys.executable, str(helper_script), "preflight", str(busy_counter), "{source_dir}"]],
                    "prepare_release": [[sys.executable, str(helper_script), "prepare", "{source_dir}", "{release_dir}"]],
                    "activate": [[sys.executable, cd_puller_py, "atomic-link", "--target", "{release_dir}", "--link", "{current_link}"]],
                    "healthcheck": [[sys.executable, str(helper_script), "healthcheck", "{current_link}"]],
                    "rollback": [[sys.executable, cd_puller_py, "atomic-link", "--target", "{prev_release_dir}", "--link", "{current_link}"]],
                    "natural_acceptance": ["確認 demo-svc 版本切換完成"],
                }
            ],
        }
        (work / "deploy").mkdir(parents=True)
        (work / "deploy" / "cd.json").write_text(json.dumps(contract, indent=2), encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "deploy/cd.json"], check=True, capture_output=True)

        env_file = root / "telegram.env"
        env_file.write_text(
            "TELEGRAM_ALERT_ENABLED=true\n"
            "TELEGRAM_BOT_TOKEN=demo_fake_bot_token_12345\n"
            "TELEGRAM_CHAT_ID=-100999888777\n",
            encoding="utf-8",
        )
        os.chmod(str(env_file), 0o600)

        mock_state = _MockState()
        server, port = _start_mock_server(mock_state)
        try:
            base_url = f"http://127.0.0.1:{port}"
            registry = {
                "schema": "jcv.cd-registry/v1",
                "cd_root": str(cd_root),
                "ssd_mount_path": str(ssd_root),
                "require_ssd_mounted": False,
                "min_free_gib": 0.01,
                "github_api_base": base_url,
                "allow_local_remotes": True,
                "telegram": {"env_file": str(env_file), "api_base": base_url, "timeout_seconds": 5},
                "repos": [
                    {
                        "repo": "demo/service",
                        "display_name": "範例服務",
                        "release_branch": "main",
                        "git_url": str(remote_bare),
                        "allowed_runtime_roots": [str(runtime_root)],
                        "enabled": True,
                    }
                ],
            }

            def _set_green(sha: str):
                with mock_state.lock:
                    mock_state.check_runs_by_sha[sha] = [
                        {"id": 1, "name": "ci/test", "status": "completed", "conclusion": "success"}
                    ]

            timeline: list[dict] = []

            # 1. v1 healthy -> DEPLOYED
            sha1 = _commit_version(work, helper_script, "v1", healthy=True)
            _set_green(sha1)
            r1 = cd.run_once(registry, now_utc=SAFE_NOW_UTC)
            cur1 = (runtime_root / "current").resolve().name
            timeline.append({"step": "1_deploy_v1", "sha": sha1[:12], "result": r1["repos"][0]["status"], "api_calls": r1["api_calls"], "current": cur1[:12]})

            # 2. Idle tick -> NO_CHANGE, 0 API calls (Saturday 10:15 Taipei)
            r2 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=1))
            timeline.append({"step": "2_idle_tick", "sha": sha1[:12], "result": r2["repos"][0]["status"], "api_calls": r2["api_calls"]})

            # 3. v2 broken healthcheck -> auto-rollback to sha1
            sha2 = _commit_version(work, helper_script, "v2-bad-hc", healthy=False)
            _set_green(sha2)
            r3 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=2))
            cur3 = (runtime_root / "current").resolve().name
            timeline.append({"step": "3_bad_v2_rollback", "sha": sha2[:12], "result": r3["repos"][0]["status"], "consecutive_failures": r3["repos"][0]["consecutive_failures"], "current": cur3[:12]})

            # 4. v3 broken healthcheck -> auto-rollback to sha1 + circuit breaker PAUSED
            sha3 = _commit_version(work, helper_script, "v3-bad-hc", healthy=False)
            _set_green(sha3)
            r4 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=3))
            cur4 = (runtime_root / "current").resolve().name
            timeline.append({"step": "4_bad_v3_circuit_break", "sha": sha3[:12], "result": r4["repos"][0]["status"], "paused": r4["repos"][0]["paused"], "consecutive_failures": r4["repos"][0]["consecutive_failures"], "current": cur4[:12]})

            # 5. v4 pushed while circuit open -> PAUSED_CIRCUIT_OPEN
            sha4 = _commit_version(work, helper_script, "v4-good-blocked", healthy=True)
            _set_green(sha4)
            r5 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=4))
            cur5 = (runtime_root / "current").resolve().name
            timeline.append({"step": "5_blocked_while_paused", "sha": sha4[:12], "result": r5["repos"][0]["status"], "current": cur5[:12]})

            # 6. Manual unpause
            u6 = cd.unpause_component(registry, "demo-svc", now_utc=SAFE_NOW_UTC + timedelta(hours=4, minutes=5))
            timeline.append({"step": "6_manual_unpause", "component": u6["component"], "was_paused": u6["was_paused"], "paused": u6["paused"]})

            # 7. v5 preflight busy (exit 75) twice, then deploys on 3rd round
            sha5 = _commit_version(work, helper_script, "v5-busy-then-ok", healthy=True)
            _set_green(sha5)
            r7a = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=5))
            timeline.append({"step": "7a_busy_round_1", "sha": sha5[:12], "result": r7a["repos"][0]["status"], "detail": r7a["repos"][0]["detail"]})
            r7b = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=5, minutes=5))
            timeline.append({"step": "7b_busy_round_2", "sha": sha5[:12], "result": r7b["repos"][0]["status"], "detail": r7b["repos"][0]["detail"]})
            r7c = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=5, minutes=10))
            cur7c = (runtime_root / "current").resolve().name
            timeline.append({"step": "7c_busy_recovered_deploy", "sha": sha5[:12], "result": r7c["repos"][0]["status"], "current": cur7c[:12]})

            # 8. v6 CI fails twice (not blocked, notified once), then turns green and deploys
            sha6 = _commit_version(work, helper_script, "v6-ci-red-then-green", healthy=True)
            with mock_state.lock:
                mock_state.check_runs_by_sha[sha6] = [
                    {"id": 10, "name": "ci/test", "status": "completed", "conclusion": "failure"}
                ]
            r8a = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=6))
            timeline.append({"step": "8a_ci_red_1", "sha": sha6[:12], "result": r8a["repos"][0]["status"]})
            r8b = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=6, minutes=5))
            timeline.append({"step": "8b_ci_red_2", "sha": sha6[:12], "result": r8b["repos"][0]["status"]})
            with mock_state.lock:
                mock_state.check_runs_by_sha[sha6] = [
                    {"id": 20, "name": "ci/test", "status": "completed", "conclusion": "success"}
                ]
            r8c = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=6, minutes=10))
            cur8c = (runtime_root / "current").resolve().name
            timeline.append({"step": "8c_ci_green_deploy", "sha": sha6[:12], "result": r8c["repos"][0]["status"], "current": cur8c[:12]})

            return {
                "demo": "cd-puller-e2e-offline",
                "timeline": timeline,
                "telegram_titles": [msg.splitlines()[0] for msg in mock_state.telegram_messages],
            }
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    print(json.dumps(run_demo(), ensure_ascii=False, indent=2))
