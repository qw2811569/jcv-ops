#!/usr/bin/env python3
"""Offline end-to-end demonstration for jcv-ops CD-1 (deploy/cd.json + prod-watch).

Uses the real `deploy/cd.json`, `macmini/prod-watch/prod_watch.py`,
`macmini/prod-watch/release.py`, and `macmini/cd-puller/cd_puller.py` against a
temporary bare git remote and loopback HTTP mock servers. Never touches real
GitHub, Telegram, or `/Volumes/JCV-Projects`.

Demonstrates:
1. Validate real `deploy/cd.json` against `registry.example.json`
2. Deploy v1 -> `releases/<sha1>` + SHA256SUMS + `current` symlink + `--check` PASS -> DEPLOYED
3. Idle tick -> NO_CHANGE (0 API calls)
4. Deploy v2 (`macmini/prod-watch/**` change) -> atomic switch to `sha2`, external config preserved
5. Deploy broken v3 -> `healthcheck` fails -> auto-rollback to `sha2` -> ROLLED_BACK
6. Unrelated commit (`README.md`) -> NO_MATCHING_COMPONENTS
7. Manual-gate commit (`macmini/mount/**`) -> MANUAL_GATE
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

REPO_ROOT = Path(__file__).resolve().parents[2]
CD_PULLER_DIR = REPO_ROOT / "macmini" / "cd-puller"
if str(CD_PULLER_DIR) not in sys.path:
    sys.path.insert(0, str(CD_PULLER_DIR))

import cd_puller as cd  # noqa: E402
import validate_contract as vc  # noqa: E402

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


def _commit_and_push(work: Path, message: str) -> str:
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", message], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "push", "origin", "main"], check=True, capture_output=True)
    return _git(work, "rev-parse", "HEAD")


def _write_external_runtime_fixture(root: Path, runtime_root: Path) -> Path:
    runtime_root.mkdir(parents=True, exist_ok=True)
    state_dir = root / "pw-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    imap_data = root / "imap-data"
    imap_logs = root / "imap-logs"
    (imap_data / "site").mkdir(parents=True, exist_ok=True)
    (imap_data / "runs" / "attempts").mkdir(parents=True, exist_ok=True)
    (imap_logs / "launches").mkdir(parents=True, exist_ok=True)
    recent = (SAFE_NOW_UTC - timedelta(hours=1)).isoformat(timespec="seconds")
    next_exp = (SAFE_NOW_UTC + timedelta(hours=12)).isoformat(timespec="seconds")
    (imap_data / "site" / "status.json").write_text(
        json.dumps(
            {
                "schema": "imap.status/v1",
                "status": "normal",
                "reasonCode": "OK",
                "consecutiveFailures": 0,
                "lastAttemptAt": recent,
                "lastSuccessAt": recent,
                "nextExpectedAt": next_exp,
            }
        ),
        encoding="utf-8",
    )
    aid = "11111111-1111-4111-8111-111111111111"
    (imap_data / "runs" / "attempts" / f"{aid}-start.json").write_text(
        json.dumps(
            {
                "schema": "imap.attempt/v1",
                "attemptId": aid,
                "startedAt": recent,
                "state": "started",
                "scheduled": True,
                "historicalReplay": False,
            }
        ),
        encoding="utf-8",
    )
    (imap_data / "runs" / "attempts" / f"{aid}-finish.json").write_text(
        json.dumps(
            {
                "schema": "imap.attempt/v1",
                "attemptId": aid,
                "startedAt": recent,
                "state": "finished",
                "finishedAt": recent,
                "report": {"status": "LOCAL_PUBLISHED", "reasonCode": "OK"},
            }
        ),
        encoding="utf-8",
    )
    pw_env = root / "pw-telegram.env"
    pw_env.write_text(
        "TELEGRAM_ALERT_ENABLED=false\n"
        "TELEGRAM_BOT_TOKEN=demo_pw_token\n"
        "TELEGRAM_CHAT_ID=-100000\n",
        encoding="utf-8",
    )
    os.chmod(str(pw_env), 0o600)

    ext_cfg = {
        "schema": "jcv.prod-watch-config/v1",
        "host_label": "mac-mini-local-override",
        "state_dir": str(state_dir),
        "band_check": {"bundles": []},
        "feed_offload": False,
        "alerting": {"throttle_seconds": 21600, "desktop_notify": False},
        "telegram": {"env_file": str(pw_env), "api_base": "https://api.telegram.org", "timeout_seconds": 5},
        "disk": {
            "volumes": [{"name": "data", "path": str(root), "require_mounted": False, "warn_pct": 99.9}],
            "track_caches": False,
        },
        "http_checks": [],
        "imap": {
            "data_root": str(imap_data),
            "logs_dir": str(imap_logs),
            "max_receipt_age_hours": 60,
            "consecutive_stop_threshold": 2,
            "backup_label": "tw.jcv.imap-backup",
        },
        "launchd": {"restart_delta_threshold": 2, "services": []},
    }
    ext_cfg_path = runtime_root / "config.json"
    ext_cfg_path.write_text(json.dumps(ext_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ext_cfg_path


def run_demo() -> dict:
    real_contract_path = REPO_ROOT / "deploy" / "cd.json"
    real_registry_path = CD_PULLER_DIR / "registry.example.json"
    real_contract = json.loads(real_contract_path.read_text(encoding="utf-8"))
    real_registry = json.loads(real_registry_path.read_text(encoding="utf-8"))
    contract_errors = vc.validate_contract(real_contract, registry=real_registry)
    if contract_errors:
        raise RuntimeError(f"real deploy/cd.json failed validation: {contract_errors}")

    with tempfile.TemporaryDirectory(prefix="cd1-prod-watch-e2e-") as tmp_str:
        root = Path(tmp_str)
        remote_bare = root / "remote.git"
        work = root / "work"
        cd_root = root / "_cd"
        ssd_root = root / "runtime"
        runtime_root = ssd_root / "jcv-ops" / "prod-watch"
        ssd_root.mkdir(parents=True)

        ext_cfg_path = _write_external_runtime_fixture(root, runtime_root)
        ext_cfg_before = ext_cfg_path.read_text(encoding="utf-8")

        subprocess.run(["git", "init", "--bare", str(remote_bare)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(remote_bare), "symbolic-ref", "HEAD", "refs/heads/main"], check=True, capture_output=True)
        subprocess.run(["git", "clone", str(remote_bare), str(work)], check=True, capture_output=True)
        _git(work, "config", "user.email", "cd1-demo@jcv.invalid")
        _git(work, "config", "user.name", "CD-1 Demo")

        # Seed work repo with real prod-watch, mount path, and real contract (redirect runtime and Python for the isolated demo)
        pw_work = work / "macmini" / "prod-watch"
        pw_work.mkdir(parents=True, exist_ok=True)
        for fname in ("prod_watch.py", "produce_check.py", "band_check.py", "feed_offload.py", "release.py", "config.json"):
            shutil.copy2(REPO_ROOT / "macmini" / "prod-watch" / fname, pw_work / fname)

        mount_work = work / "macmini" / "mount"
        mount_work.mkdir(parents=True, exist_ok=True)
        (mount_work / "mount-jcv-projects.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        (work / "README.md").write_text("# jcv-ops CD-1 demo\n", encoding="utf-8")

        demo_contract = json.loads(json.dumps(real_contract))
        demo_contract["components"] = [
            c for c in demo_contract["components"] if c["id"] == "prod-watch"
        ]
        component = demo_contract["components"][0]
        component["runtime_root"] = str(runtime_root)
        for phase in ("preflight", "prepare_release", "activate", "healthcheck", "rollback"):
            for command in component[phase]:
                command[0] = sys.executable
        (work / "deploy").mkdir(parents=True, exist_ok=True)
        (work / "deploy" / "cd.json").write_text(json.dumps(demo_contract, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        cd_env_file = root / "cd-telegram.env"
        cd_env_file.write_text(
            "TELEGRAM_ALERT_ENABLED=true\n"
            "TELEGRAM_BOT_TOKEN=demo_cd_bot_token_12345\n"
            "TELEGRAM_CHAT_ID=-100999888777\n",
            encoding="utf-8",
        )
        os.chmod(str(cd_env_file), 0o600)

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
                "telegram": {"env_file": str(cd_env_file), "api_base": base_url, "timeout_seconds": 5},
                "repos": [
                    {
                        "repo": "qw2811569/jcv-ops",
                        "release_branch": "main",
                        "git_url": str(remote_bare),
                        "allowed_runtime_roots": [str(ssd_root / "jcv-ops")],
                        "enabled": True,
                    }
                ],
            }

            def _set_main_green(sha: str) -> None:
                with mock_state.lock:
                    mock_state.check_runs_by_sha[sha] = [
                        {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                        {"id": 2, "name": "check-3.9", "status": "completed", "conclusion": "success"},
                        {"id": 3, "name": "up-to-date", "status": "completed", "conclusion": "skipped"},
                    ]

            timeline: list[dict] = []
            orig_pw_source = (pw_work / "prod_watch.py").read_text(encoding="utf-8")

            # Step 1: Initial v1 deploy
            sha1 = _commit_and_push(work, "feat: initial prod-watch v1")
            _set_main_green(sha1)
            r1 = cd.run_once(registry, now_utc=SAFE_NOW_UTC)
            cur1 = (runtime_root / "current").resolve().name
            sum1_ok, _ = cd.verify_sha256sums(runtime_root / "releases" / sha1)
            if r1["repos"][0]["status"] != "DEPLOYED" or cur1 != sha1 or not sum1_ok:
                raise AssertionError(f"step 1 failed: {r1} cur={cur1} sum1_ok={sum1_ok}")
            timeline.append({
                "step": "1_deploy_v1",
                "sha": sha1[:12],
                "status": r1["repos"][0]["status"],
                "current": cur1[:12],
                "sha256sums_ok": sum1_ok,
                "api_calls": r1["api_calls"],
            })

            # Step 2: Idle tick -> NO_CHANGE, 0 API calls
            r2 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=1))
            if r2["repos"][0]["status"] != "NO_CHANGE" or r2["api_calls"] != 0:
                raise AssertionError(f"step 2 failed: {r2}")
            timeline.append({
                "step": "2_idle_tick",
                "sha": sha1[:12],
                "status": r2["repos"][0]["status"],
                "api_calls": r2["api_calls"],
            })

            # Step 3: Healthy v2 update in macmini/prod-watch/** -> DEPLOYED, current switches to sha2
            v2_source = orig_pw_source + "\n# release v2 benign update\n"
            (pw_work / "prod_watch.py").write_text(v2_source, encoding="utf-8")
            sha2 = _commit_and_push(work, "ops(prod-watch): release v2")
            _set_main_green(sha2)
            r3 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=2))
            cur3 = (runtime_root / "current").resolve().name
            sum2_ok, _ = cd.verify_sha256sums(runtime_root / "releases" / sha2)
            if r3["repos"][0]["status"] != "DEPLOYED" or cur3 != sha2 or r3["repos"][0]["prev_sha"] != sha1 or not sum2_ok:
                raise AssertionError(f"step 3 failed: {r3} cur={cur3} sum2_ok={sum2_ok}")
            timeline.append({
                "step": "3_deploy_v2",
                "sha": sha2[:12],
                "prev_sha": sha1[:12],
                "status": r3["repos"][0]["status"],
                "current": cur3[:12],
                "sha256sums_ok": sum2_ok,
            })

            # Step 4: Broken v3 healthcheck (valid Python syntax so preflight passes, runtime fails --check) -> auto-rollback to sha2
            broken_marker = "def main(argv=None):\n"
            if broken_marker not in v2_source:
                raise RuntimeError("expected def main(argv=None): in prod_watch.py")
            v3_broken = v2_source.replace(
                broken_marker,
                broken_marker + "    raise RuntimeError('simulated healthcheck failure in v3')\n",
                1,
            )
            (pw_work / "prod_watch.py").write_text(v3_broken, encoding="utf-8")
            sha3 = _commit_and_push(work, "ops(prod-watch): broken v3 for rollback test")
            _set_main_green(sha3)
            r4 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=3))
            cur4 = (runtime_root / "current").resolve().name
            if r4["repos"][0]["status"] != "ROLLED_BACK" or cur4 != sha2:
                raise AssertionError(f"step 4 failed: {r4} cur={cur4}")
            timeline.append({
                "step": "4_bad_v3_rollback",
                "sha": sha3[:12],
                "status": r4["repos"][0]["status"],
                "current": cur4[:12],
                "consecutive_failures": r4["repos"][0]["consecutive_failures"],
            })

            # Step 5: Revert broken v3 back to v2 + unrelated README change -> NO_MATCHING_COMPONENTS
            (pw_work / "prod_watch.py").write_text(v2_source, encoding="utf-8")
            (work / "README.md").write_text("# jcv-ops CD-1 demo\nupdated\n", encoding="utf-8")
            sha4 = _commit_and_push(work, "docs: update README only relative to v2")
            _set_main_green(sha4)
            r5 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=4))
            cur5 = (runtime_root / "current").resolve().name
            if r5["repos"][0]["status"] != "NO_MATCHING_COMPONENTS" or cur5 != sha2:
                raise AssertionError(f"step 5 failed: {r5} cur={cur5}")
            timeline.append({
                "step": "5_unrelated_commit",
                "sha": sha4[:12],
                "status": r5["repos"][0]["status"],
                "current": cur5[:12],
            })

            # Step 6: Manual gate path (macmini/mount/**) -> MANUAL_GATE
            (mount_work / "mount-jcv-projects.sh").write_text("#!/bin/bash\n# touched\nexit 0\n", encoding="utf-8")
            sha5 = _commit_and_push(work, "ops(mount): touch manual-gated path")
            _set_main_green(sha5)
            r6 = cd.run_once(registry, now_utc=SAFE_NOW_UTC + timedelta(hours=5))
            cur6 = (runtime_root / "current").resolve().name
            if r6["repos"][0]["status"] != "MANUAL_GATE" or cur6 != sha2:
                raise AssertionError(f"step 6 failed: {r6} cur={cur6}")
            timeline.append({
                "step": "6_manual_gate_path",
                "sha": sha5[:12],
                "status": r6["repos"][0]["status"],
                "current": cur6[:12],
                "detail": r6["repos"][0].get("detail"),
            })

            ext_cfg_after = ext_cfg_path.read_text(encoding="utf-8")
            if ext_cfg_after != ext_cfg_before:
                raise AssertionError("external runtime config.json was modified during CD")

            return {
                "demo": "cd-1-prod-watch-e2e-offline",
                "contract_valid": True,
                "contract_schema": real_contract["schema"],
                "required_checks": real_contract["required_checks"],
                "external_config_preserved": True,
                "timeline": timeline,
                "telegram_titles": [msg.splitlines()[0] for msg in mock_state.telegram_messages],
            }
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    print(json.dumps(run_demo(), ensure_ascii=False, indent=2))
