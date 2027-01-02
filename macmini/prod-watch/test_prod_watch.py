#!/usr/bin/env python3
"""Isolated tests for macmini/prod-watch/prod_watch.py.

Uses only fake launchctl outputs, fake statvfs objects, temporary directories,
and local 127.0.0.1 ThreadingHTTPServer mocks. Never reads real credentials,
never contacts real Telegram, and never modifies mac-mini.
"""

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from contextlib import contextmanager, redirect_stderr, redirect_stdout

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "prod_watch.py"
CONFIG_PATH = HERE / "config.json"
GIB = 1024 ** 3


def load_module():
    spec = importlib.util.spec_from_file_location("prod_watch_mod", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PW = load_module()
_REAL_RUN_SCAN = PW._run_scan


def make_statvfs(total_gib=100.0, used_gib=50.0, avail_gib=50.0, frsize=4096):
    total_blocks = int(round((total_gib * GIB) / frsize))
    used_blocks = int(round((used_gib * GIB) / frsize))
    avail_blocks = int(round((avail_gib * GIB) / frsize))
    bfree = max(0, total_blocks - used_blocks)
    return types.SimpleNamespace(
        f_frsize=frsize,
        f_bsize=frsize,
        f_blocks=total_blocks,
        f_bfree=bfree,
        f_bavail=avail_blocks,
    )


def make_base_config(root, port=18201, services=None, api_base="http://127.0.0.1:9", desktop_notify=False):
    state_dir = root / "state"
    env_file = root / "runtime.env"
    data_root = root / "imap-data"
    logs_dir = root / "imap-logs"
    if services is None:
        services = [
            {"label": "tw.jcv.course-site.gateway", "kind": "keep_alive", "group": "courses", "allowed_restart_exit_codes": [0, -15, 15]},
            {"label": "tw.jcv.imap-backup", "kind": "scheduled", "group": "imap", "allowed_exit_codes": [0]},
        ]
    return {
        "schema": "jcv.prod-watch-config/v1",
        "host_label": "mac-mini-test",
        "produce_check": {"enabled": False},  # never inspect live Podcast data in host fixtures
        "band_check": {"bundles": []},  # never inspect live T7 bundles in host fixtures
        "feed_offload": False,  # never offload live drive-feed files in host fixtures
        "state_dir": str(state_dir),
        "alerting": {"throttle_seconds": 21600, "desktop_notify": desktop_notify},
        "telegram": {"env_file": str(env_file), "api_base": api_base, "timeout_seconds": 5},
        "disk": {
            "volumes": [
                {"name": "data", "path": str(root / "vol-data"), "require_mounted": False, "warn_pct": 90.0, "low_gib": 20.0, "drop_gib": 2.0},
                {"name": "jcv-projects", "path": str(root / "vol-projects"), "require_mounted": True, "warn_pct": 90.0},
            ],
            "codex_growth_gib": 1.0,
        },
        "http_checks": [
            {
                "name": "course-site-gateway",
                "host": "127.0.0.1",
                "port": port,
                "timeout_seconds": 3,
                "probes": [
                    {"path": "/invest-class/materials/course-hub.html", "expected_status": 200},
                    {"path": "/invest-class/game-929/api/state", "expected_status": 200},
                    {"path": "/invest-class/game-929/real-v2/api/state", "expected_status": 200},
                    {"path": "/invest-class/api/pen-game/state", "expected_status": 200},
                    {"path": "/invest-class/presenter-sync/api/state", "expected_status": 403},
                ],
            }
        ],
        "imap": {
            "data_root": str(data_root),
            "logs_dir": str(logs_dir),
            "max_receipt_age_hours": 60,
            "consecutive_stop_threshold": 2,
            "backup_label": "tw.jcv.imap-backup",
            "backup_config": str(root / "backup-config.json"),
        },
        "launchd": {"restart_delta_threshold": 2, "services": services},
    }


def write_healthy_imap(root, now):
    data_root = root / "imap-data"
    (data_root / "site").mkdir(parents=True, exist_ok=True)
    (data_root / "runs" / "attempts").mkdir(parents=True, exist_ok=True)
    (root / "imap-logs" / "launches").mkdir(parents=True, exist_ok=True)
    recent = (now - timedelta(hours=2)).isoformat(timespec="seconds")
    next_exp = (now + timedelta(hours=12)).isoformat(timespec="seconds")
    (data_root / "site" / "status.json").write_text(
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
    (data_root / "runs" / "attempts" / f"{aid}-start.json").write_text(
        json.dumps({"schema": "imap.attempt/v1", "attemptId": aid, "startedAt": recent, "state": "started", "scheduled": True, "historicalReplay": False}),
        encoding="utf-8",
    )
    (data_root / "runs" / "attempts" / f"{aid}-finish.json").write_text(
        json.dumps({"schema": "imap.attempt/v1", "attemptId": aid, "startedAt": recent, "state": "finished", "finishedAt": recent, "report": {"status": "LOCAL_PUBLISHED", "reasonCode": "OK"}}),
        encoding="utf-8",
    )


def make_fake_launchctl(services_map):
    """services_map: label -> dict(pid, list_status, state, runs, print_pid, last_exit, print_rc)"""
    def runner(argv, timeout):
        if argv == ["/bin/launchctl", "list"]:
            lines = ["PID\tStatus\tLabel"]
            for label, info in services_map.items():
                pid_s = "-" if info.get("pid") is None else str(info["pid"])
                st_s = "-" if info.get("list_status") is None else str(info["list_status"])
                lines.append(f"{pid_s}\t{st_s}\t{label}")
            return subprocess.CompletedProcess(argv, 0, "\n".join(lines) + "\n", "")
        if len(argv) == 3 and argv[1] == "print":
            label = argv[2].split("/", 2)[-1]
            info = services_map.get(label)
            if not info or info.get("print_rc", 0) != 0:
                return subprocess.CompletedProcess(argv, 113, "", "Could not find service")
            lines = [f"gui/501/{label} = {{"]
            if info.get("state") is not None:
                lines.append(f"\tstate = {info['state']}")
            if info.get("runs") is not None:
                lines.append(f"\truns = {info['runs']}")
            if info.get("print_pid") is not None:
                lines.append(f"\tpid = {info['print_pid']}")
            if "last_exit" in info:
                lines.append(f"\tlast exit code = {info['last_exit']}")
            # Nested sub-blocks should never overwrite top-level state.
            lines.append("\t\tstate = active")
            lines.append("}")
            return subprocess.CompletedProcess(argv, 0, "\n".join(lines) + "\n", "")
        raise AssertionError(f"Unexpected command: {argv}")
    return runner


def start_gateway_server(overrides=None, require_host=True):
    overrides = overrides or {}
    expected_routes = {
        "/invest-class/materials/course-hub.html": 200,
        "/invest-class/game-929/api/state": 200,
        "/invest-class/game-929/real-v2/api/state": 200,
        "/invest-class/api/pen-game/state": 200,
        "/invest-class/presenter-sync/api/state": 403,
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if require_host:
                host_hdr = self.headers.get("Host", "")
                if host_hdr != f"127.0.0.1:{self.server.server_port}":
                    self.send_response(421)
                    self.end_headers()
                    return
            status = overrides.get(self.path, expected_routes.get(self.path, 404))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def start_telegram_server(token, mode_ref):
    """mode_ref: dict with keys status, ok, raw_body, calls."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            mode_ref["calls"].append({"path": self.path, "body": body})
            expected_path = f"/bot{token}/sendMessage"
            if self.path != expected_path:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b'{"ok":false}')
                return
            status = mode_ref.get("status", 200)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if "raw_body" in mode_ref and mode_ref["raw_body"] is not None:
                self.wfile.write(mode_ref["raw_body"])
            else:
                self.wfile.write(json.dumps({"ok": mode_ref.get("ok", True)}).encode("utf-8"))

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


class ConfigSanityTests(unittest.TestCase):
    def test_production_config_contract(self):
        cfg = PW.load_config(CONFIG_PATH)
        self.assertEqual(cfg["schema"], "jcv.prod-watch-config/v1")
        self.assertEqual(cfg["alerting"]["throttle_seconds"], 21600)
        self.assertEqual(cfg["telegram"]["env_file"], "~/.config/jcv/portfolio-dashboard/portfolio-runtime.env")
        services = cfg["launchd"]["services"]
        self.assertEqual(len(services), 31)
        keep_alive = [s["label"] for s in services if s["kind"] == "keep_alive"]
        scheduled = [s["label"] for s in services if s["kind"] == "scheduled"]
        self.assertEqual(len(keep_alive), 9)
        self.assertEqual(len(scheduled), 22)
        self.assertIn("tw.jcv.course-site.gateway", keep_alive)
        self.assertIn("tw.jcv.imap-backup", scheduled)
        self.assertIn("com.jiucai.mac-disk-watch", scheduled)
        self.assertIn("local.jcv.cd-puller", scheduled)
        for label in ("jcv-podcast-weekly-groups", "jcv-podcast-weekly-groups-grade"):
            self.assertIn(
                {"label": label, "kind": "scheduled", "group": "podcast", "allowed_exit_codes": [0]},
                services,
            )
        bands_svc = next((s for s in services if s["label"] == "local.jcv.prod-watch-bands"), None)
        self.assertEqual(
            bands_svc,
            {
                "label": "local.jcv.prod-watch-bands",
                "kind": "scheduled",
                "group": "ops",
                "allowed_exit_codes": [0],
            },
        )
        self.assertIn("local.jcv.drive-backup-pd-daily", scheduled)
        self.assertIn("local.jcv.drive-backup", scheduled)
        self.assertEqual(len({s["label"] for s in services}), len(services))
        self.assertEqual(cfg["http_checks"][0]["port"], 18201)
        self.assertEqual(cfg["disk"]["volumes"][0]["warn_pct"], 90.0)
        projects = next(v for v in cfg["disk"]["volumes"] if v["name"] == "jcv-projects")
        self.assertEqual(projects["low_gib"], 20.0)
        self.assertEqual(projects["drop_gib"], 2.0)
        ws = cfg["worker_stuck"]
        self.assertEqual(ws["hc_bin"], "~/.local/bin/hc")
        self.assertEqual(ws["min_minutes"], 15)
        self.assertEqual(ws["repeat_hours"], 24)
        self.assertEqual(ws["kinds"], ["permission", "question"])
        self.assertEqual(ws["ha_inbox"], "/Volumes/JCV-Projects/tools/handoff/HA-inbox.md")
        hygiene = cfg["hygiene"]
        self.assertEqual(hygiene["interval_hours"], 6)
        self.assertEqual(hygiene["max_seconds"], 60)
        self.assertEqual(hygiene["throttle_seconds"], 86400)
        self.assertEqual(
            hygiene["repo_roots"],
            [{"path": "~/app", "max_depth": 2}, {"path": "~", "max_depth": 2}],
        )
        for allow_p in ("~/.nvm", "~/.agents", "~/.claude", "~/.codex", "~/.gemini", "~/.local/share/TokenEconomizer", "~/Library", "~/Documents", "~/Desktop"):
            self.assertIn(allow_p, hygiene["repo_allow"])
        self.assertEqual(hygiene["repo_known"][0]["path"], "~/app/jcv-podcast")
        self.assertEqual(hygiene["repo_known"][0]["until"], "2026-12-19")
        self.assertEqual(len(hygiene["temp_roots"]), 3)
        self.assertEqual(hygiene["temp_roots"][0]["path"], "/private/tmp/claude-501/s")
        self.assertEqual(hygiene["temp_roots"][0]["min_idle_hours"], 48)
        self.assertEqual(hygiene["temp_roots"][0]["min_mib"], 200)
        self.assertEqual(hygiene["temp_roots"][1]["path"], "/Volumes/JCV-Projects/tmp")
        self.assertEqual(hygiene["temp_roots"][1]["min_idle_hours"], 72)
        self.assertEqual(hygiene["temp_roots"][1]["min_mib"], 500)
        self.assertEqual(hygiene["temp_roots"][1]["exclude"], ["worktree-archive-"])
        self.assertEqual(hygiene["temp_roots"][2]["name"], "worker-tmpdir")
        self.assertEqual(hygiene["temp_roots"][2]["path"], "/Volumes/JCV-Projects/cache/tmp")
        self.assertEqual(hygiene["temp_roots"][2]["min_idle_hours"], 72)
        self.assertEqual(hygiene["temp_roots"][2]["min_mib"], 500)
        self.assertEqual(hygiene["temp_roots"][2]["exclude"], [])

    def test_default_config_path_prefers_external_config_in_immutable_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime_root = root / "prod-watch"
            rel_dir = runtime_root / "releases" / ("a" * 40)
            rel_dir.mkdir(parents=True)
            rel_script = rel_dir / "prod_watch.py"
            rel_script.write_text("# stub\n", encoding="utf-8")
            ext_cfg = runtime_root / "config.json"
            ext_cfg.write_text('{"schema": "jcv.prod-watch-config/v1"}\n', encoding="utf-8")
            self.assertEqual(PW._default_config_path(rel_script), ext_cfg.resolve())
            # Sibling config.json still wins for flat or repo checkouts
            sibling_cfg = rel_dir / "config.json"
            sibling_cfg.write_text('{"schema": "jcv.prod-watch-config/v1"}\n', encoding="utf-8")
            self.assertEqual(PW._default_config_path(rel_script), sibling_cfg.resolve())


class LaunchdTests(unittest.TestCase):
    def test_weekly_groups_never_exited_is_ok_but_nonzero_alerts(self):
        label = "jcv-podcast-weekly-groups"
        services = PW.load_config(CONFIG_PATH)["launchd"]["services"]
        cfg = {"launchd": {"services": [s for s in services if s["label"] == label]}}
        runner = make_fake_launchctl({
            label: {"list_status": 0, "state": "not running", "runs": 0, "last_exit": "(never exited)"},
        })
        report, issues, _ = PW.check_launchd(cfg, {}, uid=501, run_cmd=runner)
        self.assertTrue(report["services"][label]["ok"])
        self.assertEqual(report["services"][label]["runs"], 0)
        self.assertIsNone(report["services"][label]["last_exit_code"])
        self.assertEqual(issues, [])

        runner = make_fake_launchctl({
            label: {"list_status": 127, "state": "not running", "runs": 1, "last_exit": "127"},
        })
        report, issues, _ = PW.check_launchd(cfg, {}, uid=501, run_cmd=runner)
        self.assertFalse(report["services"][label]["ok"])
        self.assertEqual([i["key"] for i in issues], [f"launchd:{label}:exit_nonzero"])

    def test_healthy_keepalive_with_historical_sigterm_does_not_alert(self):
        cfg = {
            "launchd": {
                "restart_delta_threshold": 2,
                "services": [
                    {"label": "com.jcv.live-edit.router", "kind": "keep_alive", "group": "live-edit", "allowed_restart_exit_codes": [0, -15, 15]},
                    {"label": "tw.jcv.imap-backup", "kind": "scheduled", "group": "imap", "allowed_exit_codes": [0]},
                ],
            }
        }
        runner = make_fake_launchctl({
            "com.jcv.live-edit.router": {"pid": 81665, "list_status": -15, "state": "running", "runs": 3, "print_pid": 81665, "last_exit": "-15"},
            "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 2, "last_exit": "0"},
        })
        report, issues, new_runs = PW.check_launchd(cfg, {"com.jcv.live-edit.router": 3}, uid=501, run_cmd=runner)
        self.assertTrue(report["ok"])
        self.assertEqual(issues, [])
        self.assertEqual(new_runs["com.jcv.live-edit.router"], 3)

    def test_unloaded_dead_nonzero_and_restart_loop(self):
        cfg = {
            "launchd": {
                "restart_delta_threshold": 2,
                "services": [
                    {"label": "com.jcv.missing", "kind": "scheduled", "group": "ops", "allowed_exit_codes": [0]},
                    {"label": "tw.jcv.imap-backup", "kind": "scheduled", "group": "imap", "allowed_exit_codes": [0]},
                    {"label": "local.jcv.pd-api", "kind": "keep_alive", "group": "pd", "allowed_restart_exit_codes": [0, -15, 15]},
                    {"label": "tw.jcv.course-site.gateway", "kind": "keep_alive", "group": "courses", "allowed_restart_exit_codes": [0, -15, 15]},
                    {"label": "com.jcv.live-edit.mcp", "kind": "keep_alive", "group": "live-edit", "allowed_restart_exit_codes": [0, -15, 15]},
                ],
            }
        }
        runner = make_fake_launchctl({
            "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 4, "last_exit": "75"},
            "local.jcv.pd-api": {"pid": None, "list_status": 1, "state": "not running", "runs": 5, "last_exit": "1"},
            "tw.jcv.course-site.gateway": {"pid": 9001, "list_status": 0, "state": "running", "runs": 8, "print_pid": 9001, "last_exit": "0"},
            "com.jcv.live-edit.mcp": {"pid": 9002, "list_status": 1, "state": "running", "runs": 4, "print_pid": 9002},
        })
        prev_runs = {"local.jcv.pd-api": 5, "tw.jcv.course-site.gateway": 5, "com.jcv.live-edit.mcp": 3}
        report, issues, _ = PW.check_launchd(cfg, prev_runs, uid=501, run_cmd=runner)
        keys = {i["key"] for i in issues}
        self.assertIn("launchd:com.jcv.missing:not_loaded", keys)
        self.assertIn("launchd:tw.jcv.imap-backup:exit_nonzero", keys)
        self.assertIn("launchd:local.jcv.pd-api:not_running", keys)
        self.assertIn("launchd:tw.jcv.course-site.gateway:restart_loop", keys)
        # Single crash exit 1 (runs 3 -> 4) also catches restart_loop via list_status fallback
        self.assertIn("launchd:com.jcv.live-edit.mcp:restart_loop", keys)
        self.assertFalse(report["services"]["tw.jcv.imap-backup"]["ok"])

    def test_sigterm_single_restart_does_not_trigger_restart_loop(self):
        cfg = {
            "launchd": {
                "restart_delta_threshold": 2,
                "services": [
                    {"label": "tw.jcv.course-site.gateway", "kind": "keep_alive", "group": "courses", "allowed_restart_exit_codes": [0, -15, 15]},
                ],
            }
        }
        runner = make_fake_launchctl({
            "tw.jcv.course-site.gateway": {"pid": 9001, "list_status": -15, "state": "running", "runs": 2, "print_pid": 9001, "last_exit": "-15"},
        })
        _, issues, _ = PW.check_launchd(cfg, {"tw.jcv.course-site.gateway": 1}, uid=501, run_cmd=runner)
        self.assertEqual(issues, [])

    def test_launchctl_command_failure_emits_single_issue(self):
        cfg = {
            "launchd": {
                "services": [
                    {"label": "a", "kind": "scheduled"},
                    {"label": "b", "kind": "keep_alive"},
                ]
            }
        }
        def broken(argv, timeout):
            return subprocess.CompletedProcess(argv, 1, "", "failed")
        report, issues, _ = PW.check_launchd(cfg, {}, uid=501, run_cmd=broken)
        self.assertFalse(report["ok"])
        self.assertEqual([i["key"] for i in issues], ["launchd:command_failed"])


class DiskHerdrTests(unittest.TestCase):
    def test_projects_space_alert_reaches_telegram_despite_ongoing_high_usage(self):
        with _isolated_temp_dir() as tmp:
            root = Path(tmp)
            cfg = make_base_config(root, services=[])
            cfg["disk"] = PW.load_config(CONFIG_PATH)["disk"]
            cfg["http_checks"] = []
            now = datetime(2026, 12, 20, tzinfo=timezone.utc)
            # Older samples contain only the internal disk's free space.
            state = root / "state"
            state.mkdir()
            (state / "latest.json").write_text(json.dumps({
                "at_utc": PW.format_iso_utc(now - timedelta(minutes=15)), "free_bytes": 50 * GIB,
            }))
            settings = dict(status="ok", enabled=True, missing_keys=[], token=None, chat_id=None)
            sender = mock.Mock(return_value={"ok": True})

            def poll(minutes, free):
                vols = {
                    "/System/Volumes/Data": make_statvfs(),
                    "/Volumes/JCV-Projects": make_statvfs(500, 500 - free, free),
                }
                with mock.patch.object(PW, "read_telegram_env", return_value=settings), \
                        mock.patch.object(PW, "_run_scan", return_value=({}, [])):
                    return PW.run_once(
                        cfg, now=now + timedelta(minutes=minutes), uid=501,
                        run_cmd=make_fake_launchctl({}), telegram_sender=sender,
                        statvfs_fn=vols.__getitem__, ismount_fn=lambda p: True, exists_fn=lambda p: True,
                        sample_caches_fn=lambda now, primary_metrics: {
                            "at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"],
                        },
                    )

            high = "disk:jcv-projects:high_usage"
            low = "disk:jcv-projects:low_space"
            self.assertEqual(poll(0, 21)["issues"], [high])
            sender.reset_mock()
            self.assertEqual(poll(15, 20)["issues"], [high])
            sender.assert_not_called()
            result = poll(30, 19)
            self.assertIn(low, result["issues"])
            self.assertEqual(result["alerts_due"], [low])
            sender.assert_called_once()
            text = sender.call_args.args[3]
            self.assertIn(low, text)
            self.assertIn("剩 19.0 GiB，CD 低於 10 GiB 會停", text)
            self.assertEqual(poll(45, 17)["alerts_due"], ["disk:jcv-projects:sudden_drop"])

    def test_herdr_formula_triggers_above_90_even_when_used_over_total_is_85(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_base_config(root)
            now = datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc)
            # used=850, avail=90 => used/(used+avail) = 850/940 = 90.43% (>= 90%), used/total = 85%
            vols = {
                str(root / "vol-data"): make_statvfs(total_gib=1000, used_gib=850, avail_gib=90),
                str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
            }
            report, issues = PW.check_disk(
                cfg,
                None,
                [],
                now,
                statvfs_fn=lambda p: vols[str(p)],
                ismount_fn=lambda p: True,
                exists_fn=lambda p: True,
                sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
            )
            keys = {i["key"] for i in issues}
            self.assertIn("disk:data:high_usage", keys)
            self.assertNotIn("disk:data:low_space", keys)
            self.assertGreaterEqual(report["volumes"][0]["used_pct"], 90.0)

    def test_low_space_sudden_drop_and_unmounted_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_base_config(root)
            now = datetime(2026, 12, 8, 14, 15, tzinfo=timezone.utc)
            prev = {"at_utc": "2026-12-08T14:00:00+00:00", "free_bytes": 22 * GIB}
            vols = {str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=150, avail_gib=19)}
            _, issues = PW.check_disk(
                cfg,
                prev,
                [],
                now,
                statvfs_fn=lambda p: vols[str(p)],
                ismount_fn=lambda p: False,
                exists_fn=lambda p: False,
                sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
            )
            keys = {i["key"] for i in issues}
            self.assertIn("disk:data:low_space", keys)
            self.assertIn("disk:data:sudden_drop", keys)
            self.assertIn("disk:jcv-projects:unmounted", keys)


class CourseGatewayHttpTests(unittest.TestCase):
    def test_gateway_probes_pass_and_detect_failures(self):
        server, _ = start_gateway_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = make_base_config(Path(tmp), port=server.server_port)
                rep, issues = PW.check_http(cfg)
                self.assertEqual(issues, [])
                self.assertTrue(rep[0]["ok"])
                self.assertEqual(len(rep[0]["probes"]), 5)
        finally:
            server.shutdown()
            server.server_close()

        bad_server, _ = start_gateway_server(overrides={"/invest-class/game-929/api/state": 502})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = make_base_config(Path(tmp), port=bad_server.server_port)
                rep, issues = PW.check_http(cfg)
                self.assertFalse(rep[0]["ok"])
                self.assertEqual([i["key"] for i in issues], ["http:course-site-gateway"])
                self.assertIn("HTTP 502", issues[0]["detail"])
        finally:
            bad_server.shutdown()
            bad_server.server_close()

        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_base_config(Path(tmp), port=9)
            rep, issues = PW.check_http(cfg)
            self.assertFalse(rep[0]["ok"])
            self.assertEqual([i["key"] for i in issues], ["http:course-site-gateway"])


class ImapBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = datetime(2026, 12, 20, 11, tzinfo=timezone.utc)
        self.cfg = make_base_config(self.root)
        self.cfg["launchd"]["services"] = self.cfg["launchd"]["services"][1:]
        self.cfg["http_checks"] = []
        self.cfg["disk"] = {"track_caches": False, "volumes": []}
        write_healthy_imap(self.root, self.now)
        self.label = self.cfg["imap"]["backup_label"]
        Path(self.cfg["imap"]["backup_config"]).write_text(json.dumps({"state": str(self.root)}))
        self.path = self.root / "last-run.json"
        self.reason = "export_failed:export_timeout_after_retry"
        self.last = {"status": "FAILED", "reasonCode": self.reason, "exportAttempts": 2,
                     "runId": "20261220T170500+0800-aaaaaaaa", "finishedAt": self.now.isoformat()}

    def check(self, code):
        services = {self.label: {"pid": None, "list_status": code, "state": "not running",
                                 "runs": 2, "last_exit": str(code)}}
        return PW.run_once(self.cfg, now=self.now, uid=501, run_cmd=make_fake_launchctl(services),
                           check_only=True)["issues"]

    def test_failed_reason_reaches_one_launchd_notification(self):
        self.path.write_text(json.dumps(self.last))
        issues = self.check(1)
        self.assertEqual([i["key"] for i in issues], [f"launchd:{self.label}:exit_nonzero"])
        self.assertIn(self.reason, issues[0]["detail"])
        self.assertIn(self.reason, PW.format_alert_message("test", self.now, issues, 1))

    def test_failed_without_launchd_and_untrusted_reason(self):
        self.path.write_text(json.dumps(self.last))
        report, issues = PW.check_imap(self.cfg, {}, self.now)
        self.assertFalse(report["backup"]["ok"])
        self.assertIn(self.reason, issues[0]["summary"])
        self.last["reasonCode"] = "export_failed:https://invalid.example"
        self.path.write_text(json.dumps(self.last))
        self.assertNotIn("invalid.example", json.dumps(PW.check_imap(self.cfg, {}, self.now)))

    def test_old_failed_reason_does_not_override_success_or_overlap(self):
        self.path.write_text(json.dumps(self.last))
        self.assertEqual(self.check(0), [])
        issues = self.check(75)
        self.assertEqual([i["key"] for i in issues], [f"launchd:{self.label}:exit_nonzero"])
        self.assertNotIn(self.reason, json.dumps(issues))

    def test_missing_damaged_or_success_uses_only_launchd(self):
        original = self.check(1)
        self.assertEqual([i["key"] for i in original], [f"launchd:{self.label}:exit_nonzero"])
        self.assertEqual(self.check(0), [])
        for raw in ("{", "[]", '{"status":"FAILED"}', json.dumps(dict(self.last, status="RUN_OK"))):
            with self.subTest(raw=raw):
                self.path.write_text(raw)
                self.assertEqual(self.check(1), original)
                self.assertEqual(self.check(0), [])


class ImapProducerTests(unittest.TestCase):
    def test_imap_stale_and_consecutive_stops_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc)
            cfg = make_base_config(root)
            write_healthy_imap(root, now)
            launchd_rep = {"services": {"tw.jcv.imap-backup": {"loaded": True, "last_exit_code": 0, "ok": True}}}

            rep, issues = PW.check_imap(cfg, launchd_rep, now)
            self.assertEqual(issues, [])
            self.assertEqual(rep["consecutive_stops"], 0)
            self.assertTrue(rep["backup"]["ok"])

            # Add 2 scheduled STOP attempts + 1 non-scheduled STOP (ignored) + 1 replay STOP (ignored)
            attempts = root / "imap-data" / "runs" / "attempts"
            for idx, (sched, replay, status, code) in enumerate([
                (True, False, "STOP", "G-DATA-02"),
                (False, False, "STOP", "MANUAL_IGNORED"),
                (True, True, "STOP", "REPLAY_IGNORED"),
                (True, False, "STOP", "G-DATA-03"),
            ], 2):
                aid = f"{idx:08d}-1111-4111-8111-111111111111"
                ts = (now - timedelta(minutes=30 - idx)).isoformat(timespec="seconds")
                (attempts / f"{aid}-start.json").write_text(
                    json.dumps({"schema": "imap.attempt/v1", "attemptId": aid, "startedAt": ts, "state": "started", "scheduled": sched, "historicalReplay": replay}),
                    encoding="utf-8",
                )
                (attempts / f"{aid}-finish.json").write_text(
                    json.dumps({"schema": "imap.attempt/v1", "attemptId": aid, "startedAt": ts, "state": "finished", "finishedAt": ts, "report": {"status": status, "reasonCode": code}}),
                    encoding="utf-8",
                )

            _, issues2 = PW.check_imap(cfg, launchd_rep, now)
            self.assertIn("imap:producer:consecutive_stop", [i["key"] for i in issues2])

            # Stale status.json + old receipt
            old_ts = (now - timedelta(hours=70)).isoformat(timespec="seconds")
            (root / "imap-data" / "site" / "status.json").write_text(
                json.dumps({"schema": "imap.status/v1", "status": "stale", "reasonCode": "IMAP_DEADLINE_MISSED", "consecutiveFailures": 2, "lastAttemptAt": old_ts}),
                encoding="utf-8",
            )
            for p in attempts.glob("*.json"):
                p.unlink()
            _, issues3 = PW.check_imap(cfg, launchd_rep, now)
            keys3 = {i["key"] for i in issues3}
            self.assertIn("imap:producer:stale", keys3)
            self.assertIn("imap:producer:receipt_stale", keys3)

    def test_imap_launch_stops_after_attempts_and_mtime_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc)
            cfg = make_base_config(root)
            write_healthy_imap(root, now)
            launchd_rep = {"services": {"tw.jcv.imap-backup": {"loaded": True, "last_exit_code": 0, "ok": True}}}

            # Newer launcher-stage STOPs after historical LOCAL_PUBLISHED attempt must trigger consecutive_stop
            launches = root / "imap-logs" / "launches"
            for offset_min, code in ((30, "G-DATA-02"), (15, "G-DATA-03")):
                ts = (now - timedelta(minutes=offset_min)).isoformat(timespec="seconds")
                fname = ts.replace(":", "-") + f"-live-{offset_min}.json"
                (launches / fname).write_text(
                    json.dumps({"schema": "imap.macos-launch/v1", "mode": "live", "status": "STOP", "reasonCode": code, "startedAt": ts, "finishedAt": ts}),
                    encoding="utf-8",
                )
            rep, issues = PW.check_imap(cfg, launchd_rep, now)
            self.assertEqual(rep["consecutive_stops"], 2)
            self.assertIn("imap:producer:consecutive_stop", [i["key"] for i in issues])

            # When attempts exceed MAX_ATTEMPT_FILES, newest mtime UUIDs (e.g. ff...) must win over older 00... UUIDs
            for f in launches.glob("*.json"):
                f.unlink()
            attempts = root / "imap-data" / "runs" / "attempts"
            for f in attempts.glob("*.json"):
                f.unlink()
            old_aid = "00000000-0000-4000-8000-000000000001"
            new_aid = "ffffffff-ffff-4fff-8fff-ffffffffffff"
            old_ts = (now - timedelta(hours=80)).isoformat(timespec="seconds")
            new_ts = (now - timedelta(hours=1)).isoformat(timespec="seconds")
            for aid, ts, st_val, mtime_off in (
                (old_aid, old_ts, "STOP", 1000.0),
                (new_aid, new_ts, "LOCAL_PUBLISHED", 2000.0),
            ):
                p1 = attempts / f"{aid}-start.json"
                p2 = attempts / f"{aid}-finish.json"
                p1.write_text(json.dumps({"schema": "imap.attempt/v1", "attemptId": aid, "startedAt": ts, "state": "started", "scheduled": True, "historicalReplay": False}), encoding="utf-8")
                p2.write_text(json.dumps({"schema": "imap.attempt/v1", "attemptId": aid, "startedAt": ts, "state": "finished", "finishedAt": ts, "report": {"status": st_val, "reasonCode": "OK"}}), encoding="utf-8")
                os.utime(str(p1), (mtime_off, mtime_off))
                os.utime(str(p2), (mtime_off, mtime_off))
            (root / "imap-data" / "site" / "status.json").write_text(
                json.dumps({"schema": "imap.status/v1", "status": "normal", "reasonCode": "OK", "consecutiveFailures": 0, "lastAttemptAt": new_ts}),
                encoding="utf-8",
            )
            orig_max = PW.MAX_ATTEMPT_FILES
            PW.MAX_ATTEMPT_FILES = 2
            try:
                rep2, issues2 = PW.check_imap(cfg, launchd_rep, now)
            finally:
                PW.MAX_ATTEMPT_FILES = orig_max
            self.assertEqual(rep2["consecutive_stops"], 0)
            self.assertEqual(issues2, [])


class ImapAttemptTests(unittest.TestCase):
    def setUp(self):
        tmp = _isolated_temp_dir()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = datetime(2026, 12, 19, 8, tzinfo=timezone.utc)
        self.cfg = make_base_config(self.root, services=[])
        self.cfg["http_checks"] = []
        self.cfg["disk"] = {"track_caches": False, "volumes": []}
        self.attempts = self.root / "imap-data/runs/attempts"
        self.attempts.mkdir(parents=True)

    def write_phase(self, number, phase, **fields):
        path = self.attempts / f"{number:036x}-{phase}.json"
        path.write_text(json.dumps(fields), encoding="utf-8")
        return path

    def test_long_stop_history_and_out_of_order_receipt(self):
        latest = self.now - timedelta(minutes=5)
        for n in range(1000):
            started = self.now - timedelta(hours=1001 - n)
            self.write_phase(n, "start", scheduled=True, startedAt=started.isoformat())
            status = "LOCAL_PUBLISHED" if n == 49 else "STOP"
            finish = self.write_phase(n, "finish", finishedAt=(latest if n == 0 else started).isoformat(),
                                      report={"status": status, "reasonCode": f"R{n}"})
            if n == 0:
                os.utime(finish, (1, 1))

        report, issues = PW.check_imap(self.cfg, {}, self.now)
        self.assertEqual(report["latest_receipt_at"], latest.isoformat())
        self.assertEqual(report["receipt_age_hours"], 0.08)
        self.assertEqual(report["consecutive_stops"], 950)
        self.assertEqual([i["key"] for i in issues], ["imap:producer:consecutive_stop"])
        self.assertIn("latest_reason=R999", issues[0]["detail"])

        # Populate state through the real worker, then count reads at the same
        # boundary in process. A read-only scan must not refresh the cache.
        PW.run_once(self.cfg, now=self.now, no_notify=True)
        self.assert_cached_scan(report, issues, reads=0)
        self.write_phase(1000, "busy", startedAt=self.now.isoformat())
        updated, updated_issues = PW.check_imap(self.cfg, {}, self.now)
        self.assertEqual(updated["consecutive_stops"], 951)
        self.assert_cached_scan(updated, updated_issues, reads=1)
        self.assert_cached_scan(updated, updated_issues, reads=1)

    def assert_cached_scan(self, expected, issues, reads):
        with mock.patch.object(PW, "_run_scan", lambda fn, seconds, **args: fn(**args)), \
             mock.patch.object(PW, "read_regular_json", wraps=PW.read_regular_json) as read:
            result = PW.run_once(self.cfg, now=self.now, check_only=True)
        calls = [call for call in read.call_args_list if call.args[0].parent == self.attempts]
        self.assertEqual(result["imap"], expected)
        self.assertEqual([i for i in result["issues"] if i["category"] == "imap"], issues)
        self.assertEqual(len(calls), reads)

    def test_cache_replacement_deletion_late_finish_and_corrupt_cache(self):
        first = self.write_phase(1, "busy", startedAt=(self.now - timedelta(hours=1)).isoformat())
        second = self.write_phase(2, "start", scheduled=True, startedAt=self.now.isoformat())
        PW.run_once(self.cfg, now=self.now, no_notify=True)
        self.assert_cached_scan(*PW.check_imap(self.cfg, {}, self.now), reads=0)

        first.unlink()
        info = second.stat()
        replacement = self.write_phase(3, "start", scheduled=True,
                                       startedAt=(self.now - timedelta(hours=2)).isoformat())
        self.assertEqual(info.st_size, replacement.stat().st_size)
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        replacement.replace(second)
        self.write_phase(2, "finish", report={"status": "STOP", "detail": "not-for-cache"})
        report, issues = PW.check_imap(self.cfg, {}, self.now)
        self.assertEqual(report["consecutive_stops"], 1)
        self.assertEqual(report["receipt_age_hours"], 2)
        self.assert_cached_scan(report, issues, reads=2)
        PW.run_once(self.cfg, now=self.now, no_notify=True)
        self.assert_cached_scan(report, issues, reads=0)
        cache = self.root / "state" / PW.IMAP_ATTEMPT_CACHE
        self.assertNotIn("not-for-cache", cache.read_text())
        self.assertNotIn(first.name, cache.read_text())
        cache.write_text("{", encoding="utf-8")
        self.assert_cached_scan(report, issues, reads=2)
        self.assertEqual(cache.read_text(), "{")

    def test_busy_start_precedence_incomplete_and_ignored_attempts(self):
        old = (self.now - timedelta(hours=80)).isoformat()
        recent = self.now.isoformat()
        self.write_phase(1, "busy", startedAt=old)
        self.write_phase(2, "busy", startedAt=recent)
        self.write_phase(2, "start", scheduled=False, startedAt=recent)
        self.write_phase(3, "start", scheduled=True, historicalReplay=True, startedAt=recent)
        self.write_phase(4, "finish", finishedAt=recent, report={"status": "LOCAL_PUBLISHED"})
        self.write_phase(5, "start", scheduled=True, startedAt=old)
        self.write_phase(5, "finish", finishedAt=recent, report=None)
        self.write_phase(6, "busy", startedAt="bad")
        report, issues = PW.check_imap(self.cfg, {}, self.now)
        self.assertEqual(report["latest_receipt_at"], old)
        self.assertEqual(report["consecutive_stops"], 2)
        self.assertEqual([i["key"] for i in issues],
                         ["imap:producer:receipt_stale", "imap:producer:consecutive_stop"])
        self.assertIn("IMAP_RUN_BUSY", issues[-1]["detail"])
        self.assert_cached_scan(report, issues, reads=6)
        PW.run_once(self.cfg, now=self.now, no_notify=True)
        self.assert_cached_scan(report, issues, reads=0)


class TelegramDedupeThrottleRecoveryAndSecurityTests(unittest.TestCase):
    def test_dedupe_6h_throttle_recovery_and_no_secret_leak(self):
        fake_token = "999999:FAKE_SECRET_TOKEN_XYZ"
        fake_chat = "-10099887766"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}", desktop_notify=True)
                (root / "runtime.env").write_text(
                    f"OTHER_SECRET=do_not_read\nTELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN='{fake_token}'\nexport TELEGRAM_CHAT_ID=\"{fake_chat}\"\n",
                    encoding="utf-8",
                )
                now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
                write_healthy_imap(root, now)
                osascript_calls = []

                def fake_osa(title, body):
                    osascript_calls.append((title, body))
                    return True

                healthy_services = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 1, "last_exit": "0"},
                }
                broken_services = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 2, "last_exit": "75"},
                }
                vols = {
                    str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=100, avail_gib=100),
                    str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
                }

                def invoke(ts, services):
                    buf_out = io.StringIO()
                    buf_err = io.StringIO()
                    with redirect_stdout(buf_out), redirect_stderr(buf_err):
                        res = PW.run_once(
                            cfg,
                            now=ts,
                            uid=501,
                            run_cmd=make_fake_launchctl(services),
                            statvfs_fn=lambda p: vols[str(p)],
                            ismount_fn=lambda p: True,
                            exists_fn=lambda p: True,
                            osascript_sender=fake_osa,
                            sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                        )
                    text = json.dumps(res) + buf_out.getvalue() + buf_err.getvalue()
                    self.assertNotIn(fake_token, text)
                    self.assertNotIn(fake_chat, text)
                    return res

                # T=0: failure -> 1 Telegram alert + 1 osascript
                r0 = invoke(now, broken_services)
                self.assertEqual(r0["telegram"]["alert_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 1)
                self.assertIn("[告警]", tg_state["calls"][0]["body"]["text"])
                self.assertEqual(len(osascript_calls), 1)

                # T=+1h & T=+5h59m: deduped
                r1 = invoke(now + timedelta(hours=1), broken_services)
                self.assertEqual(r1["telegram"]["alert_status"], "none")
                r2 = invoke(now + timedelta(hours=5, minutes=59), broken_services)
                self.assertEqual(r2["telegram"]["alert_status"], "none")
                self.assertEqual(len(tg_state["calls"]), 1)
                self.assertEqual(len(osascript_calls), 1)

                # T=+6h01m: 6h throttle expires -> reminder sent
                r3 = invoke(now + timedelta(hours=6, minutes=1), broken_services)
                self.assertEqual(r3["telegram"]["alert_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 2)
                self.assertEqual(len(osascript_calls), 2)

                # T=+6h15m: recovered -> 1 recovery sent
                r4 = invoke(now + timedelta(hours=6, minutes=15), healthy_services)
                self.assertEqual(r4["telegram"]["recovery_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 3)
                self.assertIn("[恢復]", tg_state["calls"][2]["body"]["text"])
                self.assertEqual(len(osascript_calls), 3)

                # T=+6h30m: stays healthy -> 0 notifications
                r5 = invoke(now + timedelta(hours=6, minutes=30), healthy_services)
                self.assertEqual(r5["telegram"]["alert_status"], "none")
                self.assertEqual(r5["telegram"]["recovery_status"], "none")
                self.assertEqual(len(tg_state["calls"]), 3)

                # Verify persisted state contains no secret
                state_raw = (root / "state" / "prod-watch-state.json").read_text(encoding="utf-8")
                self.assertNotIn(fake_token, state_raw)
                self.assertNotIn(fake_chat, state_raw)
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_telegram_failure_retries_without_leaking_token_and_preserves_recovery(self):
        fake_token = "888888:FAIL_TOKEN_ABC"
        fake_chat = "123456789"
        tg_state = {"status": 500, "ok": False, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
                write_healthy_imap(root, now)
                vols = {
                    str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=100, avail_gib=100),
                    str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
                }
                broken = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 1, "state": "not running", "runs": 2, "last_exit": "1"},
                }
                healthy = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 2, "last_exit": "0"},
                }

                # T=0 fails with HTTP 500 -> does not record as notified
                r0 = PW.run_once(
                    cfg,
                    now=now,
                    uid=501,
                    run_cmd=make_fake_launchctl(broken),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(r0["telegram"]["alert_status"], "HTTP_500_API_NOT_OK")
                self.assertNotIn(fake_token, json.dumps(r0))

                # T=+15m recovers Telegram -> alert succeeds
                tg_state["status"] = 200
                tg_state["ok"] = True
                r1 = PW.run_once(
                    cfg,
                    now=now + timedelta(minutes=15),
                    uid=501,
                    run_cmd=make_fake_launchctl(broken),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(r1["telegram"]["alert_status"], "sent")

                # T=+30m issue resolves while Telegram returns 500 -> pending_recoveries saved
                tg_state["status"] = 500
                tg_state["ok"] = False
                r2 = PW.run_once(
                    cfg,
                    now=now + timedelta(minutes=30),
                    uid=501,
                    run_cmd=make_fake_launchctl(healthy),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(r2["telegram"]["recovery_status"], "HTTP_500_API_NOT_OK")

                # T=+45m Telegram back up -> pending recovery delivers
                tg_state["status"] = 200
                tg_state["ok"] = True
                r3 = PW.run_once(
                    cfg,
                    now=now + timedelta(minutes=45),
                    uid=501,
                    run_cmd=make_fake_launchctl(healthy),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(r3["telegram"]["recovery_status"], "sent")
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_missing_env_file_retries_and_env_parsing_rules(self):
        fake_token = "444444:ENV_RETRY_TOKEN"
        fake_chat = "77665544"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
                write_healthy_imap(root, now)
                vols = {
                    str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=100, avail_gib=100),
                    str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
                }
                broken = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 1, "last_exit": "75"},
                }
                # Missing env file must report env_missing (not disabled) and retry once env appears
                r0 = PW.run_once(
                    cfg,
                    now=now,
                    uid=501,
                    run_cmd=make_fake_launchctl(broken),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(r0["telegram"]["alert_status"], "env_missing")

                # Inline comment + later override semantics
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=false\n"
                    f"TELEGRAM_ALERT_ENABLED=true # ops enabled\n"
                    f"TELEGRAM_BOT_TOKEN='{fake_token}' # token\n"
                    f"TELEGRAM_CHAT_ID={fake_chat} # chat\n",
                    encoding="utf-8",
                )
                r1 = PW.run_once(
                    cfg,
                    now=now + timedelta(minutes=15),
                    uid=501,
                    run_cmd=make_fake_launchctl(broken),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(r1["telegram"]["alert_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 1)

                # send_telegram rejects non-loopback http:// and malformed port
                self.assertEqual(PW.send_telegram("http://example.com", fake_token, fake_chat, "hi")["error"], "INVALID_API_BASE")
                self.assertEqual(PW.send_telegram("http://127.0.0.1:badport", fake_token, fake_chat, "hi")["error"], "INVALID_API_BASE")
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_telegram_disabled_still_notifies_osascript_and_tracks_state(self):
        fake_token = "555555:DISABLED_TOKEN"
        fake_chat = "99887766"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}", desktop_notify=True)
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=false\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
                write_healthy_imap(root, now)
                osa_calls = []
                vols = {
                    str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=100, avail_gib=100),
                    str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
                }
                broken = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 1, "last_exit": "75"},
                }
                healthy = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 2, "last_exit": "0"},
                }
                r0 = PW.run_once(
                    cfg,
                    now=now,
                    uid=501,
                    run_cmd=make_fake_launchctl(broken),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: osa_calls.append((t, b)) or True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(r0["telegram"]["alert_status"], "disabled")
                self.assertEqual(len(tg_state["calls"]), 0)
                self.assertEqual(len(osa_calls), 1)

                # T=+30m still broken -> osascript deduped
                PW.run_once(
                    cfg,
                    now=now + timedelta(minutes=30),
                    uid=501,
                    run_cmd=make_fake_launchctl(broken),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: osa_calls.append((t, b)) or True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(len(osa_calls), 1)

                # T=+45m recovered -> osascript recovery once, 0 Telegram calls
                r2 = PW.run_once(
                    cfg,
                    now=now + timedelta(minutes=45),
                    uid=501,
                    run_cmd=make_fake_launchctl(healthy),
                    statvfs_fn=lambda p: vols[str(p)],
                    ismount_fn=lambda p: True,
                    exists_fn=lambda p: True,
                    osascript_sender=lambda t, b: osa_calls.append((t, b)) or True,
                    sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                )
                self.assertEqual(r2["telegram"]["recovery_status"], "disabled")
                self.assertEqual(len(tg_state["calls"]), 0)
                self.assertEqual(len(osa_calls), 2)
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_python_isolated_subprocess_runs_with_dash_I(self):
        fake_token = "777777:ISO_TOKEN"
        fake_chat = "55443322"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                cfg["disk"]["volumes"] = [
                    {"name": "data", "path": str(root), "require_mounted": False, "warn_pct": 99.9}
                ]
                cfg["disk"]["track_caches"] = False
                cfg["launchd"]["services"] = []
                cfg_file = root / "cfg.json"
                cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                env = {"HOME": str(root), "TMPDIR": str(root), "PATH": "/usr/bin:/bin"}
                # Run --check first
                chk = subprocess.run(
                    [sys.executable, "-I", str(SCRIPT), "--config", str(cfg_file), "--check"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(chk.returncode, 0, chk.stderr)
                chk_data = json.loads(chk.stdout)
                self.assertEqual(chk_data["schema"], "jcv.prod-watch-check/v1")
                self.assertNotIn(fake_token, chk.stdout + chk.stderr)
                self.assertNotIn(fake_chat, chk.stdout + chk.stderr)

                # Run full cycle (missing imap data_root will alert fake Telegram)
                run_res = subprocess.run(
                    [sys.executable, "-I", str(SCRIPT), "--config", str(cfg_file)],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(run_res.returncode, 0, run_res.stderr)
                run_data = json.loads(run_res.stdout)
                self.assertEqual(run_data["issues"], ["imap:producer:receipt_missing"])
                self.assertEqual(run_data["telegram"]["alert_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 1)
                self.assertNotIn(fake_token, run_res.stdout + run_res.stderr)
                self.assertNotIn(fake_chat, run_res.stdout + run_res.stderr)
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_state_dir_read_only_still_sends_telegram_alert(self):
        fake_token = "666666:FULLDISK_TOKEN"
        fake_chat = "11223344"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                state_dir = root / "state"
                state_dir.mkdir(mode=0o500)
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
                vols = {
                    str(root / "vol-data"): make_statvfs(total_gib=100, used_gib=95, avail_gib=5),
                    str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
                }
                try:
                    buf_err = io.StringIO()
                    with redirect_stderr(buf_err):
                        res = PW.run_once(
                            cfg,
                            now=now,
                            uid=501,
                            run_cmd=make_fake_launchctl({
                                "tw.jcv.course-site.gateway": {"pid": 1, "list_status": 0, "state": "running", "runs": 1, "print_pid": 1, "last_exit": "0"},
                                "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 1, "last_exit": "0"},
                            }),
                            statvfs_fn=lambda p: vols[str(p)],
                            ismount_fn=lambda p: True,
                            exists_fn=lambda p: True,
                            osascript_sender=lambda t, b: True,
                            sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                        )
                    self.assertEqual(res["telegram"]["alert_status"], "sent")
                    self.assertEqual(len(tg_state["calls"]), 1)
                finally:
                    state_dir.chmod(0o700)
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()


def _isolated_temp_dir():
    repo_tmp = HERE.parents[1] / ".tmp"
    try:
        if not repo_tmp.exists() and not repo_tmp.is_symlink():
            repo_tmp.mkdir(mode=0o700, exist_ok=True)
        if not repo_tmp.is_symlink() and repo_tmp.is_dir() and os.access(str(repo_tmp), os.W_OK | os.X_OK):
            return tempfile.TemporaryDirectory(prefix="pw-hygiene-test-", dir=str(repo_tmp))
    except OSError:
        pass
    return tempfile.TemporaryDirectory(prefix="pw-hygiene-test-")


def _write_real_bytes(path, num_bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    chunk = b"J" * 65536
    with path.open("wb") as stream:
        rem = num_bytes
        while rem > 0:
            take = min(rem, len(chunk))
            stream.write(chunk[:take])
            rem -= take
        stream.flush()


def _set_tree_mtime(root_path, mtime_ts):
    for cur, dirs, files in os.walk(str(root_path), topdown=False, followlinks=False):
        for fname in files:
            fpath = os.path.join(cur, fname)
            if not os.path.islink(fpath):
                os.utime(fpath, (mtime_ts, mtime_ts))
        for dname in dirs:
            dpath = os.path.join(cur, dname)
            if not os.path.islink(dpath):
                os.utime(dpath, (mtime_ts, mtime_ts))
    if not os.path.islink(str(root_path)):
        os.utime(str(root_path), (mtime_ts, mtime_ts))


def _snapshot_tree(root_path):
    entries = []
    for cur, dirs, files in os.walk(str(root_path), topdown=True, followlinks=False):
        dirs.sort()
        files.sort()
        for name in dirs + files:
            full = os.path.join(cur, name)
            rel = os.path.relpath(full, str(root_path))
            st = os.lstat(full)
            entries.append((rel, stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns, st.st_ino))
    entries.sort()
    return entries


class CdHealthCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = _isolated_temp_dir()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config_path = self.root / "config.json"
        self.cfg = make_base_config(self.root, services=[])
        self.cfg["http_checks"] = []
        self.cfg["disk"] = {"track_caches": False}
        self.tree = self.root / "repos"
        self.tree.mkdir()
        self.cfg["hygiene"] = {
            "repo_roots": [{"path": str(self.tree), "max_depth": 2}],
            "temp_roots": [],
            "growth_watch": {"enabled": True, "roots": [{"path": str(self.tree), "depth": 1}]},
            "auto_clean": {"enabled": True},
        }

    def invoke(self, *args):
        self.config_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as output:
            rc = PW.main(["--config", str(self.config_path), *args])
        return rc, json.loads(output.getvalue())

    def test_check_skips_scans_history_and_notifications(self):
        self.cfg["disk"]["track_caches"] = True
        inspections = (
            "run_once", "read_history", "check_disk", "sample_caches", "allocated_bytes",
            "check_launchd", "check_http", "check_imap", "check_hygiene", "_growth_watch",
            "_auto_clean", "detect_worker_stuck", "read_telegram_env",
        )
        with mock.patch.multiple(PW, **dict.fromkeys(inspections, mock.DEFAULT)) as calls:
            rc, result = self.invoke("--check")
        self.assertEqual(rc, 0)
        for fn in calls.values():
            fn.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertTrue({"hygiene", "growth_watch", "auto_clean", "sample_caches"} <= set(result["skipped"]))
        self.assertFalse((self.root / "state").exists())

    def test_check_rejects_fail_on_issue_instead_of_reporting_false_success(self):
        with redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as exc:
            self.invoke("--check", "--fail-on-issue")
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("--check-only --fail-on-issue", errors.getvalue())

    def test_check_never_enumerates_large_tree_but_check_only_does(self):
        for index in range(1024):
            (self.tree / str(index)).touch()
        with mock.patch.object(os, "scandir", wraps=os.scandir) as scan, \
             mock.patch.object(PW, "_run_scan", lambda fn, seconds, **args: fn(**args)):
            rc, _ = self.invoke("--check")
            self.assertEqual(rc, 0)
            scan.assert_not_called()
            rc, full = self.invoke("--check-only", "--fail-on-issue")
            scan.assert_any_call(str(self.tree))
        self.assertIn("hygiene", full)
        self.assertEqual(rc, 1)  # The fixture intentionally has no IMAP receipts.

    def test_check_fails_on_unusable_state_without_overwriting_it(self):
        state = self.root / "state"
        state.write_text("keep", encoding="utf-8")
        rc, result = self.invoke("--check")
        self.assertEqual(rc, 1)
        self.assertFalse(result["ok"])
        self.assertEqual(state.read_text(encoding="utf-8"), "keep")

    def test_check_probes_existing_state_dir_and_leaves_no_files(self):
        state = self.root / "state"
        state.mkdir()
        (state / "prod-watch-state.json").write_text("{}", encoding="utf-8")
        before = _snapshot_tree(state)
        with mock.patch.object(tempfile, "TemporaryFile", wraps=tempfile.TemporaryFile) as probe:
            rc, result = self.invoke("--check")
            probe.assert_called_once_with(dir=state)
        self.assertEqual(rc, 0)
        self.assertEqual(result["mode"], "health")
        self.assertEqual(_snapshot_tree(state), before)

    def test_check_rejects_bad_config_before_state_probe(self):
        self.cfg = []
        with mock.patch.object(tempfile, "TemporaryFile") as probe:
            rc, result = self.invoke("--check")
            probe.assert_not_called()
        self.assertEqual(rc, 1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "invalid_config")


class BoundedScanTests(unittest.TestCase):
    def setUp(self):
        tmp = _isolated_temp_dir()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        home = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        home.start()
        self.addCleanup(home.stop)
        self.now = datetime(2026, 12, 19, 8, tzinfo=timezone.utc)
        self.cfg = make_base_config(self.root, services=[])
        self.cfg["http_checks"] = []
        self.cfg["disk"] = {"track_caches": False, "volumes": [{"name": "data", "path": str(self.root)}]}
        self.cfg["worker_stuck"] = {"hc_bin": sys.executable, "hc_socket": str(self.root / "fake")}
        self.cfg["hygiene"] = {"max_seconds": 2}
        self.state = self.root / "state/hygiene-state.json"
        write_healthy_imap(self.root, self.now)

    def run_tick(self, minutes=0):
        hc = mock.Mock(return_value=subprocess.CompletedProcess([], 0, '{"terminals":[]}', ""))
        result = PW.run_once(self.cfg, now=self.now + timedelta(minutes=minutes), no_notify=True,
                             hc_run_cmd=hc, core_running_fn=lambda path: ("running", None))
        hc.assert_called_once()
        self.assertFalse(result["worker_stuck"]["incomplete"])
        self.assertIsNotNone(result["free_gib"])
        self.assertFalse(any(key.startswith("imap:") for key in result["issues"]))
        return result

    @contextmanager
    def blocked(self, path, at_stat=False):
        # Inject only in the real isolated interpreter. The marker proves the
        # worker reached the specific scandir before the parent killed it.
        marker = self.root / "blocked.pid"
        worker = self.root / "blocked.py"
        worker.write_text(f"""
import os, runpy, shutil, threading  # Let shutil detect dir_fd support before patching.
real_scan = os.scandir
def maybe_block(info):
    if info.st_ino == {path.stat().st_ino} and info.st_dev == {path.stat().st_dev}:
        with open({str(marker)!r}, "w") as out:
            out.write(str(os.getpid()))
        threading.Timer(15, os._exit, args=[99]).start()  # Guard the test itself.
        threading.Event().wait()
def scan(path):
    if not {at_stat!r}:
        maybe_block(os.fstat(path) if isinstance(path, int) else os.stat(path))
    return real_scan(path)
if {at_stat!r}:
    from contextlib import contextmanager
    class Entry:
        def __init__(self, item):
            self.item = item
        def __getattr__(self, name):
            return getattr(self.item, name)
        def stat(self, **kwargs):
            info = self.item.stat(**kwargs)
            maybe_block(info)
            return info
    @contextmanager
    def scan(path):
        with real_scan(path) as items:
            yield (Entry(item) for item in items)
os.scandir = scan
runpy.run_path({str(SCRIPT)!r}, run_name="__main__")
""", encoding="utf-8")
        started = time.monotonic()
        with mock.patch.object(PW, "WORKER_SCRIPT", str(worker)), mock.patch.object(PW, "SCAN_GRACE_SECONDS", 1):
            yield
        self.assertLess(time.monotonic() - started, 7)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)

    def test_blocked_growth_keeps_other_checks_and_retries_on_cached_tick(self):
        folder = self.home / "logs/unlisted"
        folder.mkdir(parents=True)
        self.cfg["hygiene"]["growth_watch"] = {"roots": [{"path": "~", "depth": 2}]}
        with self.blocked(folder):
            report = self.run_tick()["hygiene"]
        self.assertFalse(report["incomplete"])
        self.assertTrue(report["growth_watch"]["pending"])
        self.assertIn("hard timeout", report["growth_watch"]["errors"][0])
        self.assertTrue(json.loads(self.state.read_text())["growth_watch"]["retry"])
        resumed = self.run_tick(15)["hygiene"]
        self.assertTrue(resumed["cached"])
        self.assertFalse(resumed["growth_watch"]["pending"])
        self.assertEqual(resumed["growth_watch"]["sampled"], 2)
        self.assertIn(str(folder), json.loads(self.state.read_text())["growth_watch"]["samples"])

    def test_repeat_growth_hang_defers_only_bad_tree_and_keeps_history(self):
        folder = self.home / "logs/unlisted"
        folder.mkdir(parents=True)
        other = self.home / "logs/other"
        other.mkdir()
        self.cfg["hygiene"]["growth_watch"] = {"roots": [{"path": "~", "depth": 2}]}
        self.run_tick()
        saved = json.loads(self.state.read_text())
        saved["growth_watch"]["alerts"][str(other)] = {"key": "hygiene:growth:expired"}
        PW.save_hygiene_state(self.state, saved)
        self.cfg["hygiene"]["temp_roots"] = []
        for tick in (1500, 1515):
            with self.blocked(folder):
                report = self.run_tick(tick)
            self.assertNotIn("hygiene:growth:expired", report["issues"])
            self.assertEqual(report["hygiene"]["growth_watch"]["last_path"], str(folder))
        self.assertIn("hygiene:growth_scan_error", report["issues"])
        resumed = self.run_tick(1530)["hygiene"]["growth_watch"]
        self.assertEqual(resumed["deferred"], [str(folder)])
        self.assertEqual(resumed["sampled"], 1)
        samples = json.loads(self.state.read_text())["growth_watch"]["samples"]
        self.assertEqual(len(samples[str(other)]), 2)
        self.assertEqual(len(samples[str(folder.parent)]), 1)  # No partial total.
        self.assertEqual(len(samples[str(folder)]), 1)
        full = self.run_tick(1860)
        self.assertNotIn("hygiene:growth_scan_error", full["issues"])
        self.assertEqual(full["hygiene"]["growth_watch"]["sampled"], 3)

    def test_late_cache_timeout_preserves_codex_sample(self):
        sessions = self.home / ".codex/sessions"
        sessions.mkdir(parents=True)
        (sessions / "log").write_bytes(b"x" * 4096)
        folder = self.home / "Library/Application Support/Claude/vm_bundles"
        folder.mkdir(parents=True)
        self.cfg["disk"]["track_caches"] = True
        with self.blocked(folder), mock.patch.object(PW, "CACHE_SCAN_SECONDS", 1):
            report = self.run_tick()
        self.assertIn("disk:cache_scan_error", report["issues"])
        sample = json.loads((self.state.parent / "latest.json").read_text())
        self.assertEqual(sample["codex_sessions_bytes"], PW.allocated_bytes(sessions))
        self.assertNotIn("claude_vm_bytes", sample)

    def test_imap_hard_timeout_records_error_and_retries(self):
        attempts = self.root / "imap-data/runs/attempts"
        with self.blocked(attempts), mock.patch.object(PW, "IMAP_SCAN_SECONDS", 1):
            result = PW.run_once(self.cfg, now=self.now, no_notify=True,
                                 hc_run_cmd=mock.Mock(return_value=subprocess.CompletedProcess(
                                     [], 0, '{"terminals":[]}', "")),
                                 core_running_fn=lambda path: ("running", None))
        self.assertIn("imap:scan_error", result["issues"])
        error = {"error": "check_imap: hard timeout"}
        self.assertEqual(result.get("imap"), error)
        latest = self.state.parent / "latest.json"
        self.assertEqual(json.loads(latest.read_text())["imap"], error)
        self.assertNotIn("imap", self.run_tick(15))
        self.assertNotIn("imap", json.loads(latest.read_text()))
        self.assertEqual(PW.IMAP_SCAN_SECONDS, 120)

    def test_invalid_scan_config_alerts_immediately_in_real_worker(self):
        for spec in ({"repo_roots": None}, {"temp_roots": [{"path": "~", "min_mib": "oops"}]}):
            self.cfg["hygiene"] = spec
            report = self.run_tick()
            self.assertIn("hygiene:config_error", report["issues"])
            self.assertFalse(report["hygiene"]["timed_out"])

    def test_still_stuck_after_kill_has_bounded_wait(self):
        proc = mock.Mock()
        proc.communicate.side_effect = subprocess.TimeoutExpired("scan", 2)
        proc.wait.side_effect = subprocess.TimeoutExpired("scan", 0.25)
        with mock.patch.object(subprocess, "Popen", return_value=proc), self.assertRaises(PW._ScanFailed):
            PW._run_scan(PW._scan_repo_roots, 2, now=self.now)
        proc.kill.assert_called_once_with()
        proc.wait.assert_called_once_with(timeout=0.25)
        proc.communicate.assert_called_once()

    def test_darwin_private_aliases_protect_cleanup_candidates(self):
        with mock.patch.object(sys, "platform", "darwin"):
            for prefix in ("tmp", "var", "etc"):
                deny = PW._ScanDeny({"scan_deny": [f"/{prefix}/cache/keep"]}, {})
                self.assertTrue(deny.skip(f"/private/{prefix}/cache", protect_tree=True))
                self.assertTrue(deny.skip(f"/System/Volumes/Data/private/{prefix}/cache/keep/item"))
                self.assertFalse(deny.skip(f"/private/{prefix}/cache/keep-other"))

    def test_growth_retries_survive_six_scheduled_passes(self):
        bad = self.home / "bad"
        other = self.home / "good"
        bad.mkdir()
        other.mkdir()
        hygiene = {"growth_watch": {"roots": [{"path": "~", "depth": 1}]}}
        self.state.parent.mkdir()
        # Fail at the worker boundary. The actual scheduler must supply
        # start_scan to both the worker and its parent-side timeout fallback.
        def tick(at, hang):
            def run(fn, seconds, **kwargs):
                if hang and fn is PW._growth_watch:
                    raise PW._ScanFailed("hard timeout", True, {"path": str(bad)})
                return fn(**kwargs)

            with mock.patch.object(PW, "_run_scan", run):
                report, issues, state, _ = PW.check_hygiene({"hygiene": hygiene}, self.state.parent, at)
            PW.save_hygiene_state(self.state, state)
            return report["growth_watch"], issues, state["growth_watch"]

        for cycle in range(7):
            at = self.now + timedelta(hours=6 * cycle)
            report, _, _ = tick(at, True)
            self.assertEqual(report["pass_failures"], 1, cycle)
            self.assertTrue(report["pending"])
            if cycle == 0:
                tick(at + timedelta(minutes=15), True)
            report, issues, state = tick(at + timedelta(minutes=30), False)
            self.assertIn("hygiene:growth_scan_error", [item["key"] for item in issues])
            self.assertEqual(report["sampled"], 1)
            self.assertEqual(len(state["samples"][str(other)]), cycle + 1)
            self.assertNotIn(str(bad), state["samples"])

    def test_temp_stat_hang_records_current_child_after_finished_subtree(self):
        folder = self.home / "tmp"
        first = folder / "a/sub"
        first.mkdir(parents=True)
        child = folder / "b"
        child.touch()
        for path in (first, first.parent, child):
            os.utime(path, (0, 0))
        self.cfg["hygiene"]["temp_roots"] = [{"path": str(folder)}]
        with self.blocked(child, at_stat=True):
            report = self.run_tick()["hygiene"]
        self.assertEqual(report["last_path"], str(child))

    def test_growth_stat_hang_records_child_instead_of_whole_home(self):
        child = self.home / "provider"
        child.mkdir()
        self.cfg["hygiene"]["growth_watch"] = {"roots": [{"path": "~", "depth": 1}]}
        with self.blocked(child, at_stat=True):
            growth = self.run_tick()["hygiene"]["growth_watch"]
        self.assertEqual(growth["last_path"], str(child))

    def test_blocked_cleanup_skips_candidate_on_next_tick_without_mutation(self):
        folder = self.home / ".npm/item"
        other = self.home / ".bun/other"
        folder.mkdir(parents=True)
        other.mkdir(parents=True)
        for path in (folder, other):
            os.utime(path, (0, 0))
        self.cfg["hygiene"]["auto_clean"] = {
            "enabled": True, "max_seconds": 1, "dry_run": True, "receipts": str(self.root / "receipt"),
            "trigger": {"volume": "data", "free_below_gib": 100000000, "stop_at_free_gib": 100000001},
            "rules": [{"name": name, "kind": "cache_children", "path": "~/." + name, "min_idle_hours": 0}
                      for name in ("npm", "bun")],
        }
        with self.blocked(folder):
            first = self.run_tick()["hygiene"]["auto_clean"]
        self.assertEqual(first["blocked"], {"path": str(folder), "rule": "npm"})
        second = self.run_tick(15)["hygiene"]["auto_clean"]
        self.assertEqual([row["items"] for row in second["rules"]], [0, 1])
        self.assertTrue(folder.exists() and other.exists())
        self.assertNotIn("auto_blocked", json.loads(self.state.read_text()))

    def test_blocked_temp_keeps_last_checkpoint_and_resumes(self):
        folder = self.home / "tmp"
        folder.mkdir()
        self.cfg["hygiene"]["temp_roots"] = [{"path": str(folder), "min_mib": 0}]
        self.run_tick()
        saved = json.loads(self.state.read_text())
        cursor = {"0": {"identity": [str(folder), folder.stat().st_dev, folder.stat().st_ino],
                        "after": "already-done", "matched": []}}
        saved.update(last_timed_out=True, temp_progress=cursor)
        PW.save_hygiene_state(self.state, saved)
        with self.blocked(folder):
            report = self.run_tick(15)["hygiene"]
        self.assertTrue(report["timed_out"])
        self.assertTrue(report["incomplete"])
        self.assertEqual(json.loads(self.state.read_text())["temp_progress"], cursor)
        self.assertFalse(self.run_tick(30)["hygiene"]["incomplete"])
        self.assertNotIn("temp_progress", json.loads(self.state.read_text()))

    def test_blocked_repo_retries_and_imap_deny_is_report_only(self):
        self.cfg["hygiene"]["repo_roots"] = [{"path": "~"}]
        self.cfg["imap"]["logs_dir"] = "~/Downloads"
        temp = self.root / "scratch"
        temp.mkdir()
        old = temp / "old"
        old.touch()
        os.utime(old, (0, 0))
        self.cfg["hygiene"]["temp_roots"] = [{"path": str(temp), "min_mib": 0}]
        for tick in (0, 15):
            with self.blocked(self.home):
                report = self.run_tick(tick)
            self.assertEqual(report["hygiene"]["last_path"], str(self.home))
            state = json.loads(self.state.read_text())
            self.assertEqual(state["last_report"]["temp"]["roots"][0]["matched_count"], 1)
            self.assertNotIn("temp_progress", state)
        self.assertEqual(report["imap_skipped_paths"], [str(self.home / "Downloads")])
        self.assertTrue(report["hygiene"]["timed_out"])
        self.assertIn("hard timeout", report["hygiene"]["errors"][0])
        self.assertFalse(self.run_tick(30)["hygiene"]["incomplete"])

    def test_blocked_cache_keeps_disk_metrics(self):
        folder = self.home / ".codex/sessions"
        folder.mkdir(parents=True)
        self.cfg["disk"]["track_caches"] = True
        self.state.parent.mkdir()
        watch = self.state.parent / "prod-watch-state.json"
        active = {"disk:data:codex_growth": {"last_notified_utc": self.now.isoformat()}}
        PW.save_watch_state(watch, {"active_issues": active})
        with self.blocked(folder), mock.patch.object(PW, "CACHE_SCAN_SECONDS", 1):
            report = self.run_tick()
        self.assertIn("hard timeout", report["cache_error"])
        self.assertEqual(report["recoveries_due"], [])
        remaining = json.loads(watch.read_text())["active_issues"]
        self.assertEqual(remaining.pop("disk:cache_scan_error")["last_summary"], "快取取樣未完成")
        self.assertEqual(remaining, active)
        self.assertNotIn("codex_sessions_bytes", json.loads((self.state.parent / "latest.json").read_text()))

    def test_blocked_cleanup_plan_returns_error_and_preserves_data(self):
        folder = self.home / ".npm"
        folder.mkdir()
        item = folder / "keep"
        item.touch()
        self.cfg["hygiene"]["auto_clean"] = {
            "enabled": True, "max_seconds": 1, "trigger": {"volume": "data"},
            "rules": [{"name": "npm", "kind": "cache_children", "path": "~/.npm", "min_idle_hours": 0}],
        }
        with self.blocked(folder):
            report, issues = PW._clean_pass(self.cfg, None, self.now, plan=True)
        self.assertTrue(report["timed_out"])
        self.assertIn("hard timeout", report["errors"][0])
        self.assertEqual(issues, [])
        self.assertTrue(item.exists())
        self.assertFalse(self.state.exists())


class InProcessScanTests(unittest.TestCase):
    """Keep injected clocks, syscall mocks and fake free space in the test process."""

    def setUp(self):
        patch = mock.patch.object(PW, "_run_scan", lambda fn, seconds, **args: fn(**args))
        patch.start()
        self.addCleanup(patch.stop)


class HygieneTests(InProcessScanTests):
    def _run_with_fakes(self, cfg, root, now, tg_port=9, check_only=False, monotonic_fn=None, **senders):
        vols = {
            str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=100, avail_gib=100),
            str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
        }
        services = {
            "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
            "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 1, "last_exit": "0"},
        }
        kwargs = {
            "now": now,
            "check_only": check_only,
            "uid": 501,
            "run_cmd": make_fake_launchctl(services),
            "statvfs_fn": lambda p: vols[str(p)],
            "ismount_fn": lambda p: True,
            "exists_fn": lambda p: True,
            "osascript_sender": lambda t, b: True,
            "sample_caches_fn": lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
        }
        if monotonic_fn is not None:
            kwargs["monotonic_fn"] = monotonic_fn
        kwargs.update(senders)
        return PW.run_once(cfg, **kwargs)

    def test_missing_hygiene_config_skips_completely(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port)
                write_healthy_imap(root, now)
                res = self._run_with_fakes(cfg, root, now)
                self.assertTrue(res["ok"])
                self.assertNotIn("hygiene", res)
                self.assertFalse((root / "state" / "hygiene-state.json").exists())
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_repo_markers_depth_dedupe_and_stop_descending(self):
        with _isolated_temp_dir() as tmp:
            root = Path(tmp)
            home = root / "home"
            app = home / "app"
            (app / "repo-git-dir" / ".git").mkdir(parents=True)
            # Nested repo inside a hit must NOT also be reported (stops descending)
            (app / "repo-git-dir" / "nested" / "sub-repo" / ".git").mkdir(parents=True)
            (app / "repo-git-file").mkdir(parents=True)
            (app / "repo-git-file" / ".git").write_text("gitdir: /tmp/x\n", encoding="utf-8")
            (app / "sub" / "repo-nm" / "node_modules").mkdir(parents=True)
            (app / "sub" / "repo-venv" / ".venv").mkdir(parents=True)
            (home / "pkg-proj").mkdir(parents=True)
            (home / "pkg-proj" / "package.json").write_text("{}\n", encoding="utf-8")
            # Depth 3 under ~/app exceeds max_depth=2
            (app / "sub" / "deep" / "too-deep" / ".git").mkdir(parents=True)

            now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
            cfg = {
                "hygiene": {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "repo_roots": [
                        {"path": str(app), "max_depth": 2},
                        {"path": str(home), "max_depth": 2},
                    ],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [],
                }
            }
            rep, issues, _, _ = PW.check_hygiene(cfg, root / "state", now, check_only=True)
            self.assertFalse(rep["incomplete"])
            hit_paths = [item["path"] for item in rep["repos"]["unexpected"]]
            self.assertEqual(
                sorted(hit_paths),
                sorted([
                    str(app / "repo-git-dir"),
                    str(app / "repo-git-file"),
                    str(app / "sub" / "repo-nm"),
                    str(app / "sub" / "repo-venv"),
                    str(home / "pkg-proj"),
                ]),
            )
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["key"], "hygiene:internal_repos")

    def test_symlinks_ignored_in_repo_and_temp_scans(self):
        with _isolated_temp_dir() as tmp:
            root = Path(tmp)
            external = root / "external"
            (external / "real-repo" / ".git").mkdir(parents=True)
            (external / "real-git").mkdir(parents=True)
            _write_real_bytes(external / "huge-file.bin", 2 * 1024 * 1024)
            old_ts = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc).timestamp()
            _set_tree_mtime(external, old_ts)

            home = root / "home"
            app = home / "app"
            app.mkdir(parents=True)
            os.symlink(str(external / "real-repo"), str(app / "link-to-repo"))
            fake_marker_dir = app / "fake-marker"
            fake_marker_dir.mkdir()
            os.symlink(str(external / "real-git"), str(fake_marker_dir / ".git"))

            temp_root = root / "temp"
            temp_root.mkdir()
            os.symlink(str(external), str(temp_root / "link-dir"))
            small_dir = temp_root / "small-with-link"
            small_dir.mkdir()
            _write_real_bytes(small_dir / "tiny.txt", 4096)
            os.symlink(str(external / "huge-file.bin"), str(small_dir / "link-to-huge"))
            _set_tree_mtime(small_dir, old_ts)

            now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
            cfg = {
                "hygiene": {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [{"name": "t", "path": str(temp_root), "min_idle_hours": 48, "min_mib": 1, "exclude": []}],
                }
            }
            rep, issues, _, _ = PW.check_hygiene(cfg, root / "state", now, check_only=True)
            self.assertFalse(rep["incomplete"])
            self.assertEqual(rep["repos"]["unexpected"], [])
            self.assertEqual(rep["temp"]["roots"][0]["matched_count"], 0)
            self.assertEqual(issues, [])

    def test_repo_allow_prefix_boundary_and_known_expiry(self):
        with _isolated_temp_dir() as tmp:
            root = Path(tmp)
            home = root / "home"
            (home / ".nvm" / ".git").mkdir(parents=True)
            (home / ".nvm-evil" / ".git").mkdir(parents=True)
            locked = home / "Library" / "Accounts"
            locked.mkdir(parents=True)
            (home / "app" / "jcv-podcast" / ".git").mkdir(parents=True)
            locked.chmod(0o000)
            try:
                cfg = {
                    "hygiene": {
                        "interval_hours": 6,
                        "max_seconds": 30,
                        "repo_roots": [{"path": str(home), "max_depth": 2}],
                        "repo_allow": [str(home / ".nvm"), str(home / "Library")],
                        "repo_known": [
                            {"path": str(home / "app" / "jcv-podcast"), "until": "2026-12-19", "reason": "scheduled migration"}
                        ],
                        "temp_roots": [],
                    }
                }
                before_exp = datetime(2026, 12, 19, 23, 59, tzinfo=timezone.utc)
                rep1, issues1, _, _ = PW.check_hygiene(cfg, root / "state", before_exp, check_only=True)
                self.assertFalse(rep1["incomplete"])
                self.assertEqual([h["path"] for h in rep1["repos"]["unexpected"]], [str(home / ".nvm-evil")])
                self.assertEqual(len(rep1["repos"]["known"]), 1)
                self.assertFalse(rep1["repos"]["known"][0]["expired"])
                self.assertEqual(len(issues1), 1)
                self.assertNotIn("jcv-podcast", issues1[0]["summary"])

                after_exp = datetime(2026, 12, 20, 0, 1, tzinfo=timezone.utc)
                rep2, issues2, _, _ = PW.check_hygiene(cfg, root / "state", after_exp, check_only=True)
                self.assertEqual(
                    sorted(h["path"] for h in rep2["repos"]["unexpected"]),
                    sorted([str(home / ".nvm-evil"), str(home / "app" / "jcv-podcast")]),
                )
                self.assertTrue(rep2["repos"]["known"][0]["expired"])
                self.assertIn("jcv-podcast", issues2[0]["summary"])

                # Invalid/malformed until must fail-safe as expired
                cfg["hygiene"]["repo_known"][0]["until"] = "not-a-date"
                rep3, issues3, _, _ = PW.check_hygiene(cfg, root / "state", before_exp, check_only=True)
                self.assertTrue(rep3["repos"]["known"][0]["expired"])
                self.assertIn("jcv-podcast", issues3[0]["summary"])
            finally:
                locked.chmod(0o755)

    def test_temp_scan_600k_files_finishes_in_three_60s_ticks(self):
        # One top-level item alone costs 150s of stat. Change scandir order
        # between processes so a raw directory offset cannot pass this test.
        with _isolated_temp_dir() as tmp:
            base = Path(tmp)
            roots = [base / name for name in ("first", "large", "last")]
            now = datetime(2026, 12, 17, 8, tzinfo=timezone.utc)
            old = (now - timedelta(days=5)).timestamp()
            for root in roots:
                (root / "item").mkdir(parents=True)
                os.utime(root / "item", (old, old))
            cfg = {"hygiene": {"max_seconds": 60, "interval_hours": 6,
                               "temp_roots": [{"path": str(p), "min_mib": 0} for p in roots]}}
            real_scan = os.scandir
            file_info = types.SimpleNamespace(st_dev=base.stat().st_dev, st_mode=stat.S_IFREG,
                                              st_mtime=old, st_blocks=16, st_nlink=1)
            visits = bytearray(600000)
            ticks = 0

            class Entry:
                def __init__(self, parent, number, directory=False):
                    self.number = number
                    self.name = f"{number:06}"
                    self.path = os.path.join(parent, self.name)
                    self.directory = directory

                def stat(self, *, follow_symlinks):
                    nonlocal ticks
                    if follow_symlinks:
                        raise AssertionError("followed symlink")
                    if self.directory:
                        return types.SimpleNamespace(st_dev=file_info.st_dev, st_mode=stat.S_IFDIR,
                                                     st_mtime=old, st_mtime_ns=int(old * 1e9),
                                                     st_ino=self.number, st_blocks=0, st_nlink=2)
                    visits[self.number] += 1
                    ticks += 1
                    return file_info

            big = str(roots[1] / "item")

            @contextmanager
            def scan(path):
                if path == big:
                    yield (Entry(path, i, True) for i in range(48))
                elif str(path).startswith(big + os.sep):
                    offset = int(os.path.basename(path)) * 12500
                    numbers = range(offset, offset + 12500)
                    yield (Entry(path, i) for i in (reversed(numbers) if attempt % 2 else numbers))
                else:
                    with real_scan(path) as entries:
                        yield entries

            path = base / "hygiene-state.json"
            with mock.patch.object(os, "scandir", scan):
                for attempt in range(3):
                    start = ticks
                    at = now + timedelta(minutes=15 * attempt)
                    report, issues, state, _ = PW.check_hygiene(cfg, base, at, monotonic_fn=lambda: ticks / 4000)
                    self.assertFalse(report["cached"])
                    self.assertLessEqual(ticks - start, 240000)
                    self.assertLessEqual(report["elapsed_seconds"], 60)
                    if attempt < 2:
                        self.assertTrue(report["timed_out"])
                        self.assertIsNone(state["last_complete_at_utc"])
                        self.assertEqual(state["last_timeout_root"], str(roots[1]))
                        self.assertEqual(state["consecutive_timeouts"], attempt + 1)
                        self.assertLess(len(json.dumps(state)), 8192)
                    PW.save_hygiene_state(path, state)
            self.assertFalse(report["incomplete"])
            self.assertEqual(state["last_complete_at_utc"], PW.format_iso_utc(at))
            self.assertEqual(visits.count(1), len(visits))
            self.assertEqual(len(issues), 3)
            self.assertEqual(report["temp"]["roots"][1]["total_bytes"],
                             600000 * 8192 + (roots[1] / "item").stat().st_blocks * 512)
            self.assertEqual(state["consecutive_timeouts"], 0)
            self.assertIsNone(state["last_timeout_root"])
            self.assertNotIn("temp_progress", state)
            cached, _, _, _ = PW.check_hygiene(cfg, base, at + timedelta(minutes=15))
            self.assertTrue(cached["cached"])

    def test_temp_resume_keeps_hardlinks_checks_late_mtime_and_ignores_check_only(self):
        with _isolated_temp_dir() as tmp:
            base = Path(tmp)
            root = base / "temp"
            item = root / "item"
            now = datetime(2026, 12, 17, tzinfo=timezone.utc)
            _write_real_bytes(item / "0", 4096)
            _write_real_bytes(item / "a", 65536)
            os.link(item / "a", item / "b")
            _write_real_bytes(item / "z", 4096)
            _set_tree_mtime(item, (now - timedelta(days=5)).timestamp())
            cfg = {"hygiene": {"temp_roots": [{"path": str(root), "min_mib": 0}]}}
            path = base / "hygiene-state.json"
            expected = sum(p.stat().st_blocks * 512 for p in (item, item / "0", item / "a", item / "z"))
            normal_entries = PW._temp_entries

            def pause_before_b(directory, frame, check_time):
                for entry in normal_entries(directory, frame, check_time):
                    if entry.name == "b":
                        raise TimeoutError()
                    yield entry

            with mock.patch.object(PW, "_temp_entries", pause_before_b):
                first, _, state, _ = PW.check_hygiene(cfg, base, now)
            self.assertTrue(first["timed_out"])
            PW.save_hygiene_state(path, state)
            later = now + timedelta(minutes=15)
            resumed, issues, _, _ = PW.check_hygiene(cfg, base, later)
            self.assertFalse(resumed["incomplete"])
            self.assertEqual(resumed["temp"]["roots"][0]["total_bytes"], expected)
            self.assertEqual(len(issues), 1)
            os.utime(item / "z", (now.timestamp(), now.timestamp()))
            _, issues, _, _ = PW.check_hygiene(cfg, base, later)
            self.assertEqual(issues, [])

            # A fresh check and a changed config must both visit the first file again.
            os.utime(item / "z", ((now - timedelta(days=5)).timestamp(),) * 2)
            os.utime(item / "0", (now.timestamp(), now.timestamp()))
            _, issues, dry_state, _ = PW.check_hygiene(cfg, base, later, check_only=True)
            self.assertIsNone(dry_state)
            self.assertEqual(issues, [])
            self.assertEqual(json.loads(path.read_text()), state)
            cfg["hygiene"]["max_seconds"] = 55
            _, issues, _, _ = PW.check_hygiene(cfg, base, later)
            self.assertEqual(issues, [])

    def test_temp_permission_error_does_not_reset_progress_or_allow_false_completion(self):
        with _isolated_temp_dir() as tmp:
            base = Path(tmp)
            root = base / "temp"
            at = datetime(2026, 12, 17, tzinfo=timezone.utc)
            cfg = {"hygiene": {"temp_roots": [{"path": str(root), "min_mib": 0}]}}
            for name in ("a-denied", "b", "c", "d"):
                (root / name).mkdir(parents=True)
            _set_tree_mtime(root, (at - timedelta(days=5)).timestamp())
            visits = []
            entries = PW._temp_entries

            def walk(directory, frame, check_time):
                if directory == str(root / "a-denied"):
                    raise PermissionError()
                for entry in entries(directory, frame, check_time):
                    if attempt < 2 and entry.name == ("c", "d")[attempt]:
                        raise TimeoutError()
                    visits.append(entry.name)
                    yield entry

            with mock.patch.object(PW, "_temp_entries", walk):
                for attempt in range(3):
                    report, _, state, _ = PW.check_hygiene(cfg, base, at + timedelta(minutes=15 * attempt))
                    self.assertEqual(report["timed_out"], attempt < 2)
                    self.assertEqual(report["error_count"], 1)
                    self.assertIn("PermissionError", state["last_errors"][0])
                    self.assertIsNone(state["last_complete_at_utc"])
                    PW.save_hygiene_state(base / "hygiene-state.json", state)
            self.assertEqual(visits, ["a-denied", "b", "c", "d"])
            self.assertTrue(report["incomplete"])
            self.assertEqual(state["consecutive_timeouts"], 0)
            self.assertNotIn("temp_progress", state)

    def test_temp_resume_rechecks_changed_subdirectory_and_recovers_bad_cursor(self):
        with _isolated_temp_dir() as tmp:
            base = Path(tmp)
            root = base / "temp"
            sub = root / "item" / "sub"
            at = datetime(2026, 12, 17, tzinfo=timezone.utc)
            cfg = {"hygiene": {"temp_roots": [{"path": str(root), "min_mib": 0}]}}
            _write_real_bytes(sub / "a", 4096)
            _write_real_bytes(sub / "b", 8192)
            old = (at - timedelta(days=5)).timestamp()
            _set_tree_mtime(root, old)
            entries = PW._temp_entries

            def pause(directory, frame, check_time):
                for entry in entries(directory, frame, check_time):
                    if entry.name == "b":
                        raise TimeoutError()
                    yield entry

            with mock.patch.object(PW, "_temp_entries", pause):
                _, _, state, _ = PW.check_hygiene(cfg, base, at)
            path = base / "hygiene-state.json"
            PW.save_hygiene_state(path, state)
            later = at + timedelta(minutes=15)
            os.utime(sub, (at.timestamp(), at.timestamp()))
            report, issues, _, _ = PW.check_hygiene(cfg, base, later)
            self.assertFalse(report["incomplete"])
            self.assertEqual(issues, [])
            os.utime(sub, (old + 1, old + 1))
            report, _, _, _ = PW.check_hygiene(cfg, base, later)
            self.assertFalse(report["incomplete"])
            self.assertEqual(report["temp"]["roots"][0]["total_bytes"], PW.allocated_bytes(sub.parent))
            del state["temp_progress"]["0"]["item"]["frames"]
            PW.save_hygiene_state(path, state)
            report, _, _, _ = PW.check_hygiene(cfg, base, later)
            self.assertFalse(report["incomplete"])
            self.assertEqual(report["temp"]["roots"][0]["total_bytes"], PW.allocated_bytes(sub.parent))

    def test_temp_retries_share_budget_with_growth_without_moving_its_schedule(self):
        with _isolated_temp_dir() as tmp:
            base = Path(tmp)
            at = datetime(2026, 12, 17, tzinfo=timezone.utc)
            cfg = {"hygiene": {"temp_roots": [{"path": str(base)}],
                               "growth_watch": {"enabled": True, "roots": []}}}
            starts, limits = [], []

            def growth(hygiene, prior, now, deadline, monotonic_fn, start_scan):
                starts.append(start_scan)
                self.assertEqual(deadline, 60)
                return {}, [], {"progress": {"pending": ["one"]} if prior is None else None}

            def scan(config, now, deadline, monotonic_fn, progress):
                limits.append(deadline)
                return {"roots": [], "error_count": 0, "errors": [], "timed_out": len(limits) < 3,
                        "timeout_root": str(base) if len(limits) < 3 else None}, []

            with mock.patch.object(PW, "_growth_watch", growth), mock.patch.object(PW, "_scan_temp_roots", scan):
                for minutes in (0, 15, 30, 45, 360):
                    _, _, state, _ = PW.check_hygiene(cfg, base, at + timedelta(minutes=minutes),
                                                      monotonic_fn=lambda: 0)
                    if state:
                        PW.save_hygiene_state(base / "hygiene-state.json", state)
            self.assertEqual(starts, [True, False, False, False, True])
            self.assertEqual(limits, [59.9, 29.9, 59.9, 59.9])

    def test_legacy_timeout_retries_next_tick_and_tracks_repo_root(self):
        with _isolated_temp_dir() as tmp:
            base = Path(tmp)
            at = datetime(2026, 12, 17, tzinfo=timezone.utc)
            cfg = {"hygiene": {"repo_roots": [{"path": str(base)}],
                               "temp_roots": [{"path": str(base / "other")}]}}
            old = PW.format_iso_utc(at - timedelta(hours=14))
            path = base / "hygiene-state.json"
            PW.save_hygiene_state(path, {
                "schema": PW.HYGIENE_STATE_SCHEMA, "config_hash": PW._hygiene_config_hash({"config": cfg["hygiene"], "scan_deny": PW.SCAN_DENY}),
                "last_timed_out": True, "last_status": "incomplete", "last_complete_at_utc": old,
                "last_attempt_at_utc": PW.format_iso_utc(at - timedelta(minutes=15)),
                "last_complete_issues": [PW.make_issue("hygiene:internal_repos", "hygiene", "old", "")],
            })
            ticks = iter([0, 60])
            report, issues, state, _ = PW.check_hygiene(cfg, base, at, monotonic_fn=lambda: next(ticks, 60))
            self.assertFalse(report["cached"])
            self.assertEqual(state["last_timeout_root"], str(base))
            self.assertEqual(state["consecutive_timeouts"], 2)
            self.assertEqual(state["last_complete_at_utc"], old)
            self.assertEqual({issue["key"] for issue in issues}, {"hygiene:internal_repos", "hygiene:scan_stale"})
            for n in range(1, 6):
                PW.save_hygiene_state(path, state)
                ticks = iter([0, 60])
                _, _, state, _ = PW.check_hygiene(cfg, base, at + timedelta(minutes=n * 15),
                                                   monotonic_fn=lambda: next(ticks, 60))
            PW.save_hygiene_state(path, state)
            cached, _, _, _ = PW.check_hygiene(cfg, base, at + timedelta(minutes=90))
            self.assertTrue(cached["cached"])
            retried, _, _, _ = PW.check_hygiene(cfg, base, at + timedelta(hours=6))
            self.assertFalse(retried["incomplete"])

    def test_temp_root_thresholds_descendant_mtime_hardlink_exclude_and_top5(self):
        with _isolated_temp_dir() as tmp:
            root = Path(tmp)
            temp_root = root / "tmp-scan"
            temp_root.mkdir()
            now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
            old_ts = (now - timedelta(hours=72)).timestamp()
            recent_ts = (now - timedelta(hours=47)).timestamp()
            very_recent_ts = (now - timedelta(hours=1)).timestamp()

            # Below idle threshold (47h < 48h)
            d_recent = temp_root / "too-recent"
            _write_real_bytes(d_recent / "a.bin", int(1.5 * 1024 * 1024))
            _set_tree_mtime(d_recent, recent_ts)

            # Below size threshold (0.5 MiB < 1 MiB)
            d_small = temp_root / "too-small"
            _write_real_bytes(d_small / "a.bin", 512 * 1024)
            _set_tree_mtime(d_small, old_ts)

            # Old parent, recent descendant -> must NOT match
            d_desc = temp_root / "recent-descendant"
            _write_real_bytes(d_desc / "big.bin", int(1.5 * 1024 * 1024))
            _write_real_bytes(d_desc / "sub" / "fresh.txt", 4096)
            _set_tree_mtime(d_desc, old_ts)
            os.utime(str(d_desc / "sub" / "fresh.txt"), (very_recent_ts, very_recent_ts))

            # Hard link inside one item: 0.6 MiB linked twice = 0.6 MiB actual (< 1 MiB)
            d_hl = temp_root / "hardlinked-below"
            _write_real_bytes(d_hl / "orig.bin", 600 * 1024)
            os.link(str(d_hl / "orig.bin"), str(d_hl / "alias.bin"))
            _set_tree_mtime(d_hl, old_ts)

            # Excluded prefix
            d_excl = temp_root / "worktree-archive-20261201"
            _write_real_bytes(d_excl / "a.bin", 2 * 1024 * 1024)
            _set_tree_mtime(d_excl, old_ts)

            # 7 qualifying items (6 dirs + 1 top-level regular file): verify single issue, total size = sum(all 7), top5 = largest 5
            expected_total = 0
            mib = 1024 * 1024
            for idx in range(1, 7):
                item_dir = temp_root / f"qual-{idx}"
                size_b = int((1.0 + idx * 0.2) * mib)
                _write_real_bytes(item_dir / "payload.bin", size_b)
                _set_tree_mtime(item_dir, old_ts)
                expected_total += PW.allocated_bytes(item_dir)
            top_file = temp_root / "qual-7"
            _write_real_bytes(top_file, int((1.0 + 7 * 0.2) * mib))
            os.utime(str(top_file), (old_ts, old_ts))
            expected_total += PW.allocated_bytes(top_file)

            cfg = {
                "hygiene": {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "repo_roots": [],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [
                        {
                            "name": "sandbox-tmp",
                            "path": str(temp_root),
                            "min_idle_hours": 48,
                            "min_mib": 1,
                            "exclude": ["worktree-archive-"],
                        }
                    ],
                }
            }
            rep, issues, _, _ = PW.check_hygiene(cfg, root / "state", now, check_only=True)
            self.assertFalse(rep["incomplete"])
            root_rep = rep["temp"]["roots"][0]
            self.assertEqual(root_rep["matched_count"], 7)
            self.assertEqual(root_rep["total_bytes"], expected_total)
            self.assertEqual([x["name"] for x in root_rep["top5"]], ["qual-7", "qual-6", "qual-5", "qual-4", "qual-3"])
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["key"], "hygiene:stale_temp:sandbox-tmp")
            for top_name in ("qual-7", "qual-6", "qual-5", "qual-4", "qual-3"):
                self.assertIn(top_name, issues[0]["summary"])
            self.assertNotIn("qual-1", issues[0]["summary"])
            self.assertNotIn("qual-2", issues[0]["summary"])

    def test_worker_temp_notifications_only_send_totals_even_with_old_state(self):
        with _isolated_temp_dir() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 11, tzinfo=timezone.utc)
            cfg = make_base_config(root, desktop_notify=True)
            cfg["http_checks"] = []
            write_healthy_imap(root, now)
            target = root / "tmp-scan" / "private-example-98765"
            _write_real_bytes(target / "payload", 2 * PW.MIB)
            _set_tree_mtime(target, (now - timedelta(hours=80)).timestamp())
            cfg["hygiene"] = {
                "throttle_seconds": 0,
                "temp_roots": [{"name": "worker-tmpdir", "path": str(target.parent),
                                "min_idle_hours": 72, "min_mib": 1}],
            }
            telegram, desktop = [], []
            settings = dict(status="ok", enabled=True, missing_keys=[], token=None, chat_id=None)

            def capture(base, token, chat, text, timeout):
                telegram.append(text)
                return {"ok": True}

            def notify(at):
                with mock.patch.object(PW, "read_telegram_env", return_value=settings):
                    self._run_with_fakes(cfg, root, at, telegram_sender=capture,
                                         osascript_sender=lambda title, body: desktop.append(body))

            notify(now)
            cache_file = root / "state/hygiene-state.json"
            cache = json.loads(cache_file.read_text())
            local = cache["last_report"]["temp"]["roots"][0]
            self.assertEqual(local["top5"][0]["name"], target.name)
            size = PW._format_size_bytes(local["total_bytes"])
            legacy = f"暫存目錄 {target.parent} 有 1 項閒置逾 72h（共 {size}）; 最大: {target.name} ({size})"
            cache["last_complete_issues"][0]["summary"] = legacy
            cache_file.write_text(json.dumps(cache))
            notify(now + timedelta(minutes=5))
            state_file = root / "state/prod-watch-state.json"
            state = json.loads(state_file.read_text())
            state["active_issues"]["hygiene:stale_temp:worker-tmpdir"]["last_summary"] = legacy
            state_file.write_text(json.dumps(state))
            _set_tree_mtime(target, now.timestamp())
            notify(now + timedelta(hours=7))

            for messages in (telegram, desktop):
                self.assertEqual(len(messages), 3, messages)
                for text in messages:
                    for private in ("private-example", "98765", str(target.parent)):
                        self.assertNotIn(private, text)
                for text in messages[:2]:
                    self.assertIn(f"施工暫存 1 項（共 {size}）", text)
                self.assertIn("施工暫存告警已解除", messages[2])

    def test_worker_scan_error_and_pending_recovery_hide_paths(self):
        now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        path = "/Volumes/JCV-Projects/cache/tmp/example-98765"
        stale = PW.make_issue("hygiene:scan_stale", "hygiene", f"{path}: PermissionError", path)
        pending = {"hygiene:stale_temp:worker-tmpdir": {"last_summary": path}}
        alerts, recoveries = PW.evaluate_notifications({"pending_recoveries": pending}, [stale], now, 0)
        self.assertNotIn("example-98765", alerts[0]["summary"])
        self.assertNotIn("example-98765", recoveries[0]["summary"])
        self.assertIn(path, stale["summary"])

    def test_interval_caching_and_prod_watch_state_schema_preserved(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port)
                write_healthy_imap(root, now)
                home = root / "home"
                app = home / "app"
                app.mkdir(parents=True)
                cfg["hygiene"] = {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [],
                }
                r0 = self._run_with_fakes(cfg, root, now)
                self.assertFalse(r0["hygiene"]["cached"])
                self.assertEqual(r0["issues"], [])
                hyg_state_path = root / "state" / "hygiene-state.json"
                self.assertTrue(hyg_state_path.exists())
                self.assertEqual(stat.S_IMODE(hyg_state_path.stat().st_mode), 0o600)

                pw_state = json.loads((root / "state" / "prod-watch-state.json").read_text(encoding="utf-8"))
                self.assertEqual(pw_state["schema"], "jcv.prod-watch-state/v1")
                self.assertEqual(
                    set(pw_state.keys()),
                    {"schema", "updated_at_utc", "active_issues", "pending_recoveries", "keepalive_runs"},
                )

                # Add unexpected repo during interval window -> cached result ignores until interval expires
                (app / "new-repo" / ".git").mkdir(parents=True)
                r1 = self._run_with_fakes(cfg, root, now + timedelta(hours=1))
                self.assertTrue(r1["hygiene"]["cached"])
                self.assertEqual(r1["issues"], [])

                r2 = self._run_with_fakes(cfg, root, now + timedelta(hours=6, minutes=1))
                self.assertFalse(r2["hygiene"]["cached"])
                self.assertIn("hygiene:internal_repos", r2["issues"])
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_incomplete_timeout_permission_vanished_no_false_recovery_and_stale_alert(self):
        fake_token = "333333:HYG_TOKEN"
        fake_chat = "1122334455"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                write_healthy_imap(root, now)
                home = root / "home"
                app = home / "app"
                bad_repo = app / "bad-repo"
                (bad_repo / ".git").mkdir(parents=True)
                perm_dir = app / "perm-dir"
                perm_dir.mkdir(parents=True)
                cfg["hygiene"] = {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [],
                }

                # T=0: complete scan detects bad-repo -> Telegram alert sent
                r0 = self._run_with_fakes(cfg, root, now)
                self.assertEqual(r0["issues"], ["hygiene:internal_repos"])
                self.assertEqual(r0["telegram"]["alert_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 1)

                # T=+6h01m: remove bad-repo, but timeout triggers -> incomplete, carries issue, NO recovery!
                (bad_repo / ".git").rmdir()
                bad_repo.rmdir()
                ticks = iter([0.0, 0.0, 100.0])
                r1 = self._run_with_fakes(cfg, root, now + timedelta(hours=6, minutes=1), monotonic_fn=lambda: next(ticks, 100.0))
                self.assertTrue(r1["hygiene"]["incomplete"])
                self.assertIn("hygiene:internal_repos", r1["issues"])
                self.assertEqual(r1["telegram"]["recovery_status"], "none")
                self.assertFalse(any("[恢復]" in c["body"]["text"] for c in tg_state["calls"]))

                # T=+12h02m: PermissionError (chmod 0o000 when non-root, plus vanished FileNotFoundError mock)
                # Exceeds 2 * interval_hours (12h) -> incomplete + emits hygiene:scan_stale, STILL no recovery!
                perm_dir.chmod(0o000)
                orig_scandir = os.scandir

                def scandir_with_vanished(path):
                    if os.path.normpath(str(path)) == os.path.normpath(str(perm_dir)):
                        raise PermissionError("denied")
                    return orig_scandir(path)

                try:
                    with mock.patch("os.scandir", side_effect=scandir_with_vanished):
                        r2 = self._run_with_fakes(cfg, root, now + timedelta(hours=12, minutes=2))
                    self.assertTrue(r2["hygiene"]["incomplete"])
                    self.assertIn("hygiene:internal_repos", r2["issues"])
                    self.assertIn("hygiene:scan_stale", r2["issues"])
                    self.assertFalse(any("[恢復]" in c["body"]["text"] for c in tg_state["calls"]))

                    # Also test FileNotFoundError (vanished mid-scan) at T=+18h03m
                    def scandir_vanished(path):
                        if os.path.normpath(str(path)) == os.path.normpath(str(perm_dir)):
                            raise FileNotFoundError("vanished")
                        return orig_scandir(path)

                    with mock.patch("os.scandir", side_effect=scandir_vanished):
                        r3 = self._run_with_fakes(cfg, root, now + timedelta(hours=18, minutes=3))
                    self.assertTrue(r3["hygiene"]["incomplete"])
                    self.assertIn("hygiene:internal_repos", r3["issues"])
                    self.assertIn("hygiene:scan_stale", r3["issues"])
                    self.assertFalse(any("[恢復]" in c["body"]["text"] for c in tg_state["calls"]))
                finally:
                    perm_dir.chmod(0o755)

                # T=+24h04m: permissions restored and bad-repo gone -> complete scan -> recovery sent!
                r4 = self._run_with_fakes(cfg, root, now + timedelta(hours=24, minutes=4))
                self.assertFalse(r4["hygiene"]["incomplete"])
                self.assertEqual(r4["issues"], [])
                self.assertEqual(r4["telegram"]["recovery_status"], "sent")
                self.assertTrue(any("[恢復]" in c["body"]["text"] for c in tg_state["calls"]))
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_check_only_writes_zero_files_and_preserves_filesystem_tree(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port)
                cfg["disk"]["volumes"] = [{"name": "data", "path": str(root), "require_mounted": False, "warn_pct": 99.9}]
                cfg["disk"]["track_caches"] = False
                cfg["launchd"]["services"] = []
                write_healthy_imap(root, now)
                app = root / "home" / "app"
                (app / "sample-repo" / ".git").mkdir(parents=True)
                temp_root = root / "temp"
                old_ts = (now - timedelta(hours=80)).timestamp()
                _write_real_bytes(temp_root / "leftover" / "a.bin", 2 * 1024 * 1024)
                _set_tree_mtime(temp_root / "leftover", old_ts)
                cfg["hygiene"] = {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [{"name": "t", "path": str(temp_root), "min_idle_hours": 48, "min_mib": 1, "exclude": []}],
                }
                cfg_file = root / "cfg.json"
                cfg_file.write_text(json.dumps(cfg), encoding="utf-8")

                before_tree = _snapshot_tree(root)
                env = {"HOME": str(root / "home"), "TMPDIR": str(root), "PATH": "/usr/bin:/bin"}
                proc = subprocess.run(
                    [sys.executable, "-I", "-B", str(SCRIPT), "--config", str(cfg_file), "--check-only"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                after_tree = _snapshot_tree(root)

                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(payload["schema"], "jcv.prod-watch-check/v1")
                self.assertIn("hygiene", payload)
                self.assertFalse((root / "state").exists())
                self.assertEqual(before_tree, after_tree)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_root_marker_stops_descending_and_ignores_node_modules_children(self):
        with _isolated_temp_dir() as tmp:
            root = Path(tmp)
            app = root / "home" / "app"
            (app / ".git").mkdir(parents=True)
            (app / "node_modules" / "pkg").mkdir(parents=True)
            (app / "node_modules" / "pkg" / "package.json").write_text("{}\n", encoding="utf-8")
            (app / "nested-repo" / ".git").mkdir(parents=True)

            now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
            cfg = {
                "hygiene": {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [],
                }
            }
            rep, issues, _, _ = PW.check_hygiene(cfg, root / "state", now, check_only=True)
            self.assertFalse(rep["incomplete"])
            self.assertEqual([h["path"] for h in rep["repos"]["unexpected"]], [str(app)])
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["key"], "hygiene:internal_repos")

    def test_malformed_hygiene_config_does_not_suppress_core_alerts(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port)
                write_healthy_imap(root, now)
                for bad_hygiene in (
                    {"interval_hours": "6h", "repo_roots": []},
                    {"interval_hours": 6, "repo_roots": None, "temp_roots": []},
                ):
                    cfg["hygiene"] = bad_hygiene
                    vols = {
                        str(root / "vol-data"): make_statvfs(total_gib=100, used_gib=95, avail_gib=5),
                        str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
                    }
                    services = {
                        "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                        "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 1, "last_exit": "0"},
                    }
                    res = PW.run_once(
                        cfg,
                        now=now,
                        uid=501,
                        run_cmd=make_fake_launchctl(services),
                        statvfs_fn=lambda p: vols[str(p)],
                        ismount_fn=lambda p: True,
                        exists_fn=lambda p: True,
                        osascript_sender=lambda t, b: True,
                        sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                    )
                    self.assertIn("disk:data:high_usage", res["issues"])
                    self.assertIn("disk:data:low_space", res["issues"])
                    self.assertIn("hygiene:config_error", res["issues"])
                    self.assertTrue(res["hygiene"]["incomplete"])
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_incomplete_merges_new_hits_recovers_corrupt_state_and_invalidates_config_change(self):
        fake_token = "222222:MERGE_TOKEN"
        fake_chat = "99881122"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                write_healthy_imap(root, now)
                app = root / "home" / "app"
                repo1 = app / "repo1"
                (repo1 / ".git").mkdir(parents=True)
                perm_dir = app / "perm-dir"
                perm_dir.mkdir(parents=True)
                temp_root = root / "tmp-scan"
                temp_root.mkdir()
                old_ts = (now - timedelta(hours=80)).timestamp()
                cfg["hygiene"] = {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [{"name": "t", "path": str(temp_root), "min_idle_hours": 48, "min_mib": 1, "exclude": []}],
                }

                # T=0: complete scan finds repo1
                r0 = self._run_with_fakes(cfg, root, now)
                self.assertEqual(r0["issues"], ["hygiene:internal_repos"])
                self.assertEqual(r0["hygiene"]["error_count"], 0)

                # T=+1h: changing repo_allow invalidates cache immediately without waiting 6h
                cfg["hygiene"]["repo_allow"] = [str(repo1)]
                r1 = self._run_with_fakes(cfg, root, now + timedelta(hours=1))
                self.assertFalse(r1["hygiene"]["cached"])
                self.assertEqual(r1["issues"], [])

                # T=+7h05m: repo1 un-allowed again, plus stale temp appears, AND perm_dir fails AND hygiene-state.json corrupt
                cfg["hygiene"]["repo_allow"] = []
                r_pre = self._run_with_fakes(cfg, root, now + timedelta(hours=7, minutes=5))
                self.assertEqual(r_pre["issues"], ["hygiene:internal_repos"])

                _write_real_bytes(temp_root / "stale-new" / "a.bin", 2 * 1024 * 1024)
                _set_tree_mtime(temp_root / "stale-new", old_ts)
                (root / "state" / "hygiene-state.json").write_text("{corrupt", encoding="utf-8")
                orig_scandir = os.scandir

                def scandir_perm(path):
                    if os.path.normpath(str(path)) == os.path.normpath(str(perm_dir)):
                        raise PermissionError("denied")
                    return orig_scandir(path)

                with mock.patch("os.scandir", side_effect=scandir_perm):
                    # T=+13h06m: corrupt state + incomplete scan still carries hygiene:internal_repos from prod-watch-state.json
                    # AND alerts on newly found hygiene:stale_temp:t!
                    r2 = self._run_with_fakes(cfg, root, now + timedelta(hours=13, minutes=6))
                self.assertTrue(r2["hygiene"]["incomplete"])
                self.assertEqual(r2["hygiene"]["error_count"], 1)
                self.assertIn(str(perm_dir), r2["hygiene"]["errors"][0])
                self.assertIn("hygiene:internal_repos", r2["issues"])
                self.assertIn("hygiene:stale_temp:t", r2["issues"])
                self.assertEqual(r2["telegram"]["recovery_status"], "none")

                # T=+26h: still failing past 2*interval -> hygiene:scan_stale summary includes first error path
                with mock.patch("os.scandir", side_effect=scandir_perm):
                    rep_stale, stale_issues, _, _ = PW.check_hygiene(
                        cfg, root / "state", now + timedelta(hours=26), check_only=True
                    )
                self.assertTrue(rep_stale["incomplete"])
                stale_map = {item["key"]: item for item in stale_issues}
                self.assertIn("hygiene:scan_stale", stale_map)
                self.assertIn(str(perm_dir), stale_map["hygiene:scan_stale"]["summary"])

                # Active (is_recent) temp item with vanished file must NOT mark scan incomplete
                recent_item = temp_root / "active-job"
                _write_real_bytes(recent_item / "sub" / "fresh.txt", 4096)
                os.utime(str(recent_item), (old_ts, old_ts))
                vanish_sub = recent_item / "vanishing"
                vanish_sub.mkdir()
                os.utime(str(vanish_sub), (old_ts, old_ts))

                def scandir_recent_vanish(path):
                    if os.path.normpath(str(path)) == os.path.normpath(str(vanish_sub)):
                        raise FileNotFoundError("vanished")
                    return orig_scandir(path)

                with mock.patch("os.scandir", side_effect=scandir_recent_vanish):
                    rep_clean, _, _, _ = PW.check_hygiene(
                        {
                            "hygiene": {
                                "interval_hours": 6,
                                "max_seconds": 30,
                                "repo_roots": [],
                                "repo_allow": [],
                                "repo_known": [],
                                "temp_roots": [{"name": "t", "path": str(temp_root), "min_idle_hours": 48, "min_mib": 1, "exclude": []}],
                            }
                        },
                        root / "state-clean",
                        now + timedelta(hours=27),
                        check_only=True,
                    )
                self.assertFalse(rep_clean["incomplete"])
                self.assertEqual(rep_clean["error_count"], 0)
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_hygiene_24h_throttle_while_other_categories_remain_6h(self):
        fake_token = "111111:THROTTLE_24H"
        fake_chat = "10203040"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                write_healthy_imap(root, now)
                app = root / "home" / "app"
                (app / "bad-repo" / ".git").mkdir(parents=True)
                cfg["hygiene"] = {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "throttle_seconds": 86400,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [],
                }
                vols = {
                    str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=100, avail_gib=100),
                    str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
                }
                broken_services = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 2, "last_exit": "75"},
                }

                def invoke(ts):
                    return PW.run_once(
                        cfg,
                        now=ts,
                        uid=501,
                        run_cmd=make_fake_launchctl(broken_services),
                        statvfs_fn=lambda p: vols[str(p)],
                        ismount_fn=lambda p: True,
                        exists_fn=lambda p: True,
                        osascript_sender=lambda t, b: True,
                        sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                    )

                # T=0h: both hygiene and launchd alert
                r0 = invoke(now)
                self.assertEqual(sorted(r0["alerts_due"]), ["hygiene:internal_repos", "launchd:tw.jcv.imap-backup:exit_nonzero"])
                self.assertEqual(len(tg_state["calls"]), 1)

                # T=+6h01m: launchd re-alerts (6h), hygiene stays suppressed (24h)
                r1 = invoke(now + timedelta(hours=6, minutes=1))
                self.assertEqual(r1["alerts_due"], ["launchd:tw.jcv.imap-backup:exit_nonzero"])
                self.assertEqual(len(tg_state["calls"]), 2)
                self.assertNotIn("hygiene:internal_repos", tg_state["calls"][-1]["body"]["text"])

                # T=+23h59m: launchd re-alerts again, hygiene still suppressed (< 24h)
                r2 = invoke(now + timedelta(hours=23, minutes=59))
                self.assertEqual(r2["alerts_due"], ["launchd:tw.jcv.imap-backup:exit_nonzero"])
                self.assertEqual(len(tg_state["calls"]), 3)

                # T=+24h01m: >= 24h -> hygiene re-alerts
                r3 = invoke(now + timedelta(hours=24, minutes=1))
                self.assertIn("hygiene:internal_repos", r3["alerts_due"])
                self.assertEqual(len(tg_state["calls"]), 4)
                self.assertIn("hygiene:internal_repos", tg_state["calls"][-1]["body"]["text"])
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_hygiene_reappear_within_24h_suppressed_and_no_spurious_recovery(self):
        fake_token = "111111:REAPPEAR_24H"
        fake_chat = "10203041"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                write_healthy_imap(root, now)
                app = root / "home" / "app"
                bad_git = app / "bad-repo" / ".git"
                bad_git.mkdir(parents=True)
                cfg["hygiene"] = {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "throttle_seconds": 86400,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [],
                }

                # T=0h: alert sent
                r0 = self._run_with_fakes(cfg, root, now)
                self.assertEqual(r0["alerts_due"], ["hygiene:internal_repos"])
                self.assertEqual(r0["telegram"]["alert_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 1)

                # T=+6h01m: disappears -> recovery sent, last_notified_by_key preserved in hygiene-state.json
                bad_git.rmdir()
                (app / "bad-repo").rmdir()
                r1 = self._run_with_fakes(cfg, root, now + timedelta(hours=6, minutes=1))
                self.assertEqual(r1["recoveries_due"], ["hygiene:internal_repos"])
                self.assertEqual(r1["telegram"]["recovery_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 2)
                hyg_state = json.loads((root / "state" / "hygiene-state.json").read_text(encoding="utf-8"))
                self.assertEqual(hyg_state["last_notified_by_key"].get("hygiene:internal_repos"), PW.format_iso_utc(now))
                pw_state = json.loads((root / "state" / "prod-watch-state.json").read_text(encoding="utf-8"))
                self.assertEqual(
                    set(pw_state.keys()),
                    {"schema", "updated_at_utc", "active_issues", "pending_recoveries", "keepalive_runs"},
                )

                # T=+12h02m: reappears within 24h -> suppressed (0 alerts)
                bad_git.mkdir(parents=True)
                r2 = self._run_with_fakes(cfg, root, now + timedelta(hours=12, minutes=2))
                self.assertEqual(r2["issues"], ["hygiene:internal_repos"])
                self.assertEqual(r2["alerts_due"], [])
                self.assertEqual(r2["telegram"]["alert_status"], "none")
                self.assertEqual(len(tg_state["calls"]), 2)

                # T=+18h03m: disappears again after suppressed occurrence -> NO spurious recovery!
                bad_git.rmdir()
                (app / "bad-repo").rmdir()
                r3 = self._run_with_fakes(cfg, root, now + timedelta(hours=18, minutes=3))
                self.assertEqual(r3["issues"], [])
                self.assertEqual(r3["recoveries_due"], [])
                self.assertEqual(r3["telegram"]["recovery_status"], "none")
                self.assertEqual(len(tg_state["calls"]), 2)

                # T=+24h05m: reappears after 24h -> alert sent, then disappears at T=+30h06m -> recovery sent
                bad_git.mkdir(parents=True)
                r4 = self._run_with_fakes(cfg, root, now + timedelta(hours=24, minutes=5))
                self.assertEqual(r4["alerts_due"], ["hygiene:internal_repos"])
                self.assertEqual(r4["telegram"]["alert_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 3)

                bad_git.rmdir()
                (app / "bad-repo").rmdir()
                r5 = self._run_with_fakes(cfg, root, now + timedelta(hours=30, minutes=6))
                self.assertEqual(r5["recoveries_due"], ["hygiene:internal_repos"])
                self.assertEqual(r5["telegram"]["recovery_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 4)
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_hygiene_throttle_only_records_on_real_delivery_not_failure_no_notify_or_check_only(self):
        fake_token = "111111:RETRY_24H"
        fake_chat = "10203042"
        tg_state = {"status": 500, "ok": False, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                write_healthy_imap(root, now)
                app = root / "home" / "app"
                (app / "bad-repo" / ".git").mkdir(parents=True)
                cfg["hygiene"] = {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "throttle_seconds": 86400,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [],
                }
                vols = {
                    str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=100, avail_gib=100),
                    str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
                }
                services = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 1, "last_exit": "0"},
                }

                def invoke(ts, check_only=False, no_notify=False):
                    return PW.run_once(
                        cfg,
                        now=ts,
                        check_only=check_only,
                        no_notify=no_notify,
                        uid=501,
                        run_cmd=make_fake_launchctl(services),
                        statvfs_fn=lambda p: vols[str(p)],
                        ismount_fn=lambda p: True,
                        exists_fn=lambda p: True,
                        osascript_sender=lambda t, b: True,
                        sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                    )

                # T=0: Telegram 500 failure -> must NOT record timestamp
                r0 = invoke(now)
                self.assertEqual(r0["telegram"]["alert_status"], "HTTP_500_API_NOT_OK")
                hs0 = json.loads((root / "state" / "hygiene-state.json").read_text(encoding="utf-8"))
                self.assertEqual(hs0["last_notified_by_key"], {})

                # T=+15m: no_notify=True -> must NOT record timestamp
                r1 = invoke(now + timedelta(minutes=15), no_notify=True)
                self.assertEqual(r1["telegram"]["alert_status"], "suppressed")
                hs1 = json.loads((root / "state" / "hygiene-state.json").read_text(encoding="utf-8"))
                self.assertEqual(hs1["last_notified_by_key"], {})

                # T=+20m: check_only=True -> zero writes, timestamp still empty
                r2 = invoke(now + timedelta(minutes=20), check_only=True)
                self.assertEqual(r2["issue_count"], 1)
                hs2 = json.loads((root / "state" / "hygiene-state.json").read_text(encoding="utf-8"))
                self.assertEqual(hs2["last_notified_by_key"], {})

                # T=+30m (still inside 6h cache window): Telegram recovers -> alert succeeds & records T+30m
                tg_state["status"] = 200
                tg_state["ok"] = True
                t_ok = now + timedelta(minutes=30)
                r3 = invoke(t_ok)
                self.assertEqual(r3["telegram"]["alert_status"], "sent")
                hs3 = json.loads((root / "state" / "hygiene-state.json").read_text(encoding="utf-8"))
                self.assertEqual(hs3["last_notified_by_key"].get("hygiene:internal_repos"), PW.format_iso_utc(t_ok))

                # T=+6h31m: suppressed (within 24h of T+30m)
                r4 = invoke(now + timedelta(hours=6, minutes=31))
                self.assertEqual(r4["alerts_due"], [])
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_hygiene_corrupt_state_does_not_spam_across_active_and_reappear(self):
        fake_token = "111111:CORRUPT_24H"
        fake_chat = "10203043"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
                cfg = make_base_config(root, port=gw_srv.server_port, api_base=f"http://127.0.0.1:{tg_srv.server_port}")
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                write_healthy_imap(root, now)
                app = root / "home" / "app"
                bad_git = app / "bad-repo" / ".git"
                bad_git.mkdir(parents=True)
                cfg["hygiene"] = {
                    "interval_hours": 6,
                    "max_seconds": 30,
                    "throttle_seconds": 86400,
                    "repo_roots": [{"path": str(app), "max_depth": 2}],
                    "repo_allow": [],
                    "repo_known": [],
                    "temp_roots": [],
                }

                # T=0: alert sent, then corrupt hygiene-state.json
                r0 = self._run_with_fakes(cfg, root, now)
                self.assertEqual(r0["telegram"]["alert_status"], "sent")
                (root / "state" / "hygiene-state.json").write_text("{corrupt", encoding="utf-8")

                # T=+6h01m: still active -> suppressed (seeded from prod-watch-state.json) and repairs hygiene-state.json
                r1 = self._run_with_fakes(cfg, root, now + timedelta(hours=6, minutes=1))
                self.assertEqual(r1["alerts_due"], [])
                self.assertEqual(len(tg_state["calls"]), 1)
                repaired = json.loads((root / "state" / "hygiene-state.json").read_text(encoding="utf-8"))
                self.assertEqual(repaired["last_notified_by_key"].get("hygiene:internal_repos"), PW.format_iso_utc(now))

                # T=+12h02m: resolved -> recovery sent, T0 retained
                bad_git.rmdir()
                (app / "bad-repo").rmdir()
                r2 = self._run_with_fakes(cfg, root, now + timedelta(hours=12, minutes=2))
                self.assertEqual(r2["telegram"]["recovery_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 2)

                # T=+18h03m: reappears -> still suppressed (< 24h)
                bad_git.mkdir(parents=True)
                r3 = self._run_with_fakes(cfg, root, now + timedelta(hours=18, minutes=3))
                self.assertEqual(r3["alerts_due"], [])
                self.assertEqual(len(tg_state["calls"]), 2)
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()


class AutoCleanGrowthTests(InProcessScanTests):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory(prefix="pw-jo15-")
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve() / "home"
        self.home.mkdir()
        home_env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        home_env.start()
        self.addCleanup(home_env.stop)
        self.now = datetime(2026, 12, 13, 2, tzinfo=timezone.utc)
        self.volume = self.home.parent / "data"
        self.volume.mkdir()
        self.state = self.home / "state"
        self.receipts = self.home / "logs/auto-clean.jsonl"
        self.config = {
            "produce_check": {"enabled": False},
            "band_check": {"bundles": []},
            "feed_offload": False,
            "disk": {"volumes": [{"name": "data", "path": str(self.volume)}]},
            "hygiene": {
                "interval_hours": 6, "max_seconds": 60,
                "auto_clean": {
                    "enabled": True, "dry_run": False, "receipts": str(self.receipts),
                    "trigger": {"volume": "data", "free_below_gib": 15, "stop_at_free_gib": 22},
                    "rules": [self.rule("npm", "~/.npm/cache")],
                },
            },
        }

    def rule(self, name, path, kind="cache_children", hours=24, **extra):
        return {"name": name, "path": path, "kind": kind, "min_idle_hours": hours, **extra}

    def old(self, relative, directory=False):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if directory:
            path.mkdir(exist_ok=True)
        else:
            path.write_bytes(b"x" * 4096)
        old = (self.now - timedelta(days=8)).timestamp()
        os.utime(path, (old, old), follow_symlinks=False)
        return path

    def receipt(self):
        return [json.loads(line) for line in self.receipts.read_text().splitlines()]

    def hygiene(self, free=(14,), now=None, check_only=False, clock=None, persist=True):
        available = iter(free)
        last = free[-1]

        def statvfs(path):
            self.assertEqual(path, str(self.volume))
            sampled = next(available, last)
            if isinstance(sampled, OSError):
                raise sampled
            return make_statvfs(avail_gib=sampled)

        report, issues, next_state, skipped = PW.check_hygiene(
            self.config, self.state, now or self.now, check_only=check_only,
            statvfs_fn=statvfs, monotonic_fn=clock or (lambda: 0),
        )
        self.assertFalse(skipped)
        if next_state is not None and persist:
            self.state.mkdir(exist_ok=True)
            PW.save_hygiene_state(self.state / "hygiene-state.json", next_state)
        return report, {issue["key"]: issue for issue in issues}

    def growth(self, *roots, ignore=()):
        self.config["hygiene"]["growth_watch"] = {
            "enabled": True, "roots": [{"path": path, "depth": depth} for path, depth in roots],
            "window_hours": 24, "alert_growth_gib": 0.125,
            "ignore": [{"path": path, "reason": "test"} for path in ignore],
        }

    def grow(self, *paths, hours=6):
        # Fake allocated block counts without writing hundreds of MiB.
        stat_at = os.stat
        changed = {path.stat().st_ino for path in paths}

        def blocks(path, *args, **kwargs):
            info = stat_at(path, *args, **kwargs)
            if info.st_ino not in changed:
                return info
            fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
            fields["st_blocks"] += 150 * 1024 ** 2 // 512
            return types.SimpleNamespace(**fields)

        # DirEntry.stat calls libc directly. Substitute entries for the growth scan only.
        scandir = os.scandir

        @contextmanager
        def entries(fd):
            with scandir(fd) as found:
                yield (
                    types.SimpleNamespace(
                        name=entry.name,
                        stat=lambda follow_symlinks, name=entry.name: blocks(
                            name, dir_fd=fd, follow_symlinks=follow_symlinks
                        ),
                    )
                    for entry in found
                )

        with mock.patch.object(PW.os, "scandir", side_effect=entries):
            return self.hygiene(free=(30,), now=self.now + timedelta(hours=hours))

    def test_threshold_and_check_only_leave_candidates_and_receipts_untouched(self):
        old = self.old(".npm/cache/old")
        self.hygiene(free=(15,))
        self.hygiene(check_only=True)
        self.assertTrue(old.exists())
        self.assertFalse(self.receipts.exists())
        self.assertFalse((self.state / "auto-clean-state.json").exists())

    def test_cached_round_cleans_rules_in_order_and_stops_at_measured_target(self):
        self.config["hygiene"]["auto_clean"]["rules"] += [
            self.rule("bun", "~/.bun/cache"), self.rule("pip", "~/Library/Caches/pip"),
        ]
        old = [self.old(f"{root}/old") for root in (".npm/cache", ".bun/cache", "Library/Caches/pip")]
        self.hygiene(free=(16,))
        report, issues = self.hygiene(free=(14.2, 16, 22), now=self.now + timedelta(minutes=15))
        self.assertTrue(report["cached"])
        self.assertEqual([path.exists() for path in old], [False, False, True])
        self.assertEqual([row["name"] for row in self.receipt()[0]["rules"]], ["npm", "bun"])
        self.assertEqual(issues["hygiene:auto_clean"]["severity"], "info")
        self.assertNotIn("hygiene:auto_clean_insufficient", issues)

    def test_run_once_honors_check_only_and_emits_cleanup_info_when_scheduled(self):
        old = self.old(".npm/cache/old")
        self.config["state_dir"] = str(self.state)
        self.config["telegram"] = {"env_file": str(self.home / "no-env")}
        desktop = mock.Mock()
        free = iter((30, 30, 14, 22, 30))
        args = {
            "now": self.now,
            "statvfs_fn": lambda path: make_statvfs(avail_gib=next(free)),
            "osascript_sender": desktop,
            "sample_caches_fn": lambda now, primary_metrics: {
                "at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"],
            },
        }
        with mock.patch.object(PW, "check_launchd", return_value=({}, [], {})), \
             mock.patch.object(PW, "check_imap", return_value=({}, [])):
            checked = PW.run_once(self.config, check_only=True, **args)
            self.assertTrue(old.exists())
            self.assertFalse(self.receipts.exists())
            self.assertNotIn("auto_clean", checked["hygiene"])
            scheduled = PW.run_once(self.config, **args)
            cleanup_title = desktop.call_args.args[0]
            args["now"] += timedelta(minutes=15)
            with mock.patch.object(PW, "check_hygiene", side_effect=ValueError("scan failed")):
                failed = PW.run_once(self.config, **args)
            self.assertEqual(failed["alerts_due"], ["hygiene:config_error"])
            self.assertEqual(failed["recoveries_due"], [])
        self.assertTrue(scheduled["ok"])
        self.assertEqual(scheduled["issue_count"], 0)
        self.assertIn("[資訊]", cleanup_title)
        self.assertFalse(old.exists())
        self.assertIn("hygiene:auto_clean", scheduled["alerts_due"])
        self.assertEqual(scheduled["hygiene"]["auto_clean"]["rules"][0]["items"], 1)

    def test_format_alert_message_counts_only_alerts(self):
        info = {"key": "hygiene:auto_clean", "severity": "info", "summary": "完成清理"}
        error = {"key": "hygiene:auto_clean_error", "summary": "無法讀取剩餘空間"}
        info_only = PW.format_alert_message("test", self.now, [info], 0)
        self.assertTrue(info_only.startswith("[資訊]"))
        mixed = PW.format_alert_message("test", self.now, [info, error], 1)
        self.assertTrue(mixed.startswith("[告警]"))
        self.assertIn("1 項新/續報，共 1 項進行中", mixed)
        self.assertIn("[資訊] 完成清理", mixed)
        self.assertIn("無法讀取剩餘空間", mixed)

    def test_each_real_cleanup_notification_bypasses_hygiene_throttle(self):
        first = self.old(".npm/cache/first")
        _, first_issues = self.hygiene()
        second = self.old(".npm/cache/second")
        now = self.now + timedelta(hours=2)
        _, second_issues = self.hygiene(now=now)
        key = "hygiene:auto_clean"
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        stamp = PW.format_iso_utc(self.now)
        previous = {"active_issues": {issue["key"]: {
            "last_notified_utc": stamp, "last_summary": issue["summary"],
        } for issue in first_issues.values()}}
        alerts, _ = PW.evaluate_notifications(
            previous, list(second_issues.values()), now, 900, 86400, {key: stamp},
        )
        self.assertEqual([issue["key"] for issue in alerts], [key])

    def test_latest_descendant_mtime_and_stale_include_leave_other_items(self):
        self.config["hygiene"]["auto_clean"]["rules"] = [
            self.rule("ticket", "~/.cache", "stale_children", include=["jp[0-9]*"]),
        ]
        recent = self.old(".cache/jp1/new-file")
        self.old(".cache/jp1", directory=True)
        os.utime(recent, (self.now.timestamp(), self.now.timestamp()))
        old = self.old(".cache/jp2/old-file")
        self.old(".cache/jp2", directory=True)
        excluded = self.old(".cache/journal/important")
        self.old(".cache/journal", directory=True)
        self.hygiene()
        self.assertTrue(recent.exists())
        self.assertTrue(excluded.exists())
        self.assertFalse(old.parent.exists())

    def test_mtime_depth_only_limits_age_checks(self):
        auto = self.config["hygiene"]["auto_clean"]
        auto["rules"][0]["mtime_depth"] = 1
        deep = self.old(".npm/cache/eligible/dir/recent")
        self.old(".npm/cache/eligible/dir", directory=True)
        self.old(".npm/cache/eligible", directory=True)
        shallow = self.old(".npm/cache/keep/recent")
        self.old(".npm/cache/keep", directory=True)
        foreign = self.old(".npm/cache/foreign/dir/child")
        self.old(".npm/cache/foreign/dir", directory=True)
        self.old(".npm/cache/foreign", directory=True)
        for path in (deep, shallow):
            os.utime(path, (self.now.timestamp(), self.now.timestamp()))
        raw_stat = os.stat

        def stat_entry(path, *args, **kwargs):
            info = raw_stat(path, *args, **kwargs)
            if path == foreign.name and "dir_fd" in kwargs:
                fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
                fields["st_uid"] += 1
                return types.SimpleNamespace(**fields)
            return info

        with mock.patch.object(PW.os, "stat", side_effect=stat_entry):
            report, _ = self.hygiene()
        self.assertFalse(deep.parent.parent.exists())
        self.assertTrue(shallow.exists())
        self.assertTrue(foreign.exists())
        self.assertEqual(report["auto_clean"]["error_count"], 1)

    def test_invalid_mtime_depth_rejects_rule(self):
        old = self.old(".npm/cache/old")
        self.config["hygiene"]["auto_clean"]["rules"] = [
            self.rule(f"bad-{i}", "~/.npm/cache", mtime_depth=value)
            for i, value in enumerate((-1, True, 1.5, "1", None))
        ]
        report, issues = self.hygiene()
        self.assertTrue(old.exists())
        self.assertEqual(report["auto_clean"]["error_count"], 5)
        self.assertIn("hygiene:auto_clean_config_error", issues)

    def test_symlink_children_are_unlinked_but_their_targets_are_untouched(self):
        target = self.old("Pictures/keep")
        symlink = self.home / ".npm/cache/link"
        symlink.parent.mkdir(parents=True)
        symlink.symlink_to(target.parent)
        timestamp = target.stat().st_mtime
        os.utime(symlink, (timestamp, timestamp), follow_symlinks=False)
        old = self.old(".npm/cache/folder/keep")
        nested = old.with_name("nested-link")
        nested.symlink_to(target)
        os.utime(nested, (timestamp, timestamp), follow_symlinks=False)
        self.old(".npm/cache/folder", directory=True)
        self.hygiene()
        self.assertFalse(symlink.is_symlink())
        self.assertFalse(nested.is_symlink())
        self.assertTrue(target.exists())

    def test_symlink_rule_root_and_ancestor_are_skipped(self):
        target = self.old("Pictures/real/keep")
        prefix = self.home / ".npm"
        prefix.mkdir()
        (prefix / "cache").symlink_to(target.parent)
        (self.home / ".bun").symlink_to(target.parent.parent)
        self.config["hygiene"]["auto_clean"]["rules"].append(self.rule("bun", "~/.bun/real"))
        report, _ = self.hygiene()
        self.assertTrue(target.exists())
        self.assertEqual(report["auto_clean"]["error_count"], 2)
        self.assertIn("real directory", report["auto_clean"]["errors"][0])

    def test_bad_paths_and_rule_kinds_are_config_errors(self):
        source = self.old(".npm/cache/keep")
        forbidden = [raw + "/keep" for raw in PW.AUTO_CLEAN_DENY if raw not in PW.SCAN_DENY]
        bad = forbidden + ["/", "~", ".npm/cache", "~/.npm/../Pictures", "~/.npm-evil/cache", "//tmp"]
        self.config["hygiene"]["auto_clean"]["rules"] = [
            self.rule(f"bad-{i}", path) for i, path in enumerate(bad)
        ] + [self.rule("bad-kind", "~/.npm/cache", "anything"),
             self.rule("bad-include", "~/.npm/cache", "stale_children", include=[])]
        # The sandbox may put the temporary HOME inside a production allowlisted SSD root.
        with mock.patch.object(PW, "AUTO_CLEAN_ALLOW", [p for p in PW.AUTO_CLEAN_ALLOW if p.startswith("~")]):
            report, issues = self.hygiene()
        self.assertEqual(report["auto_clean"]["error_count"], len(bad) + 2)
        self.assertTrue(all("config_error" in error for error in report["auto_clean"]["errors"]))
        self.assertIn("hygiene:auto_clean_config_error", issues)
        self.assertTrue(source.exists())
        self.assertFalse(self.receipts.exists())

    def test_foreign_owner_or_filesystem_preserves_the_whole_candidate(self):
        owner = self.old(".npm/cache/foreign")
        child = self.old(".npm/cache/folder/foreign-child")
        self.old(".npm/cache/folder", directory=True)
        other_fs = self.old(".npm/cache/mount")
        root = self.home / ".bun/cache"
        root.mkdir(parents=True)
        self.config["hygiene"]["auto_clean"]["rules"].append(self.rule("bun", "~/.bun/cache"))
        raw_lstat = Path.lstat
        raw_stat = os.stat

        def stat_entry(path, *args, **kwargs):
            result = raw_stat(path, *args, **kwargs)
            if path not in (owner.name, child.name, other_fs.name):
                return result
            fields = {name: getattr(result, name) for name in dir(result) if name.startswith("st_")}
            if path == other_fs.name:
                fields["st_dev"] += 1
            else:
                fields["st_uid"] += 1
            return types.SimpleNamespace(**fields)

        def lstat_entry(path):
            if path == root:
                return types.SimpleNamespace(st_mode=stat.S_IFDIR, st_uid=os.getuid() + 1)
            return raw_lstat(path)

        with mock.patch.object(PW.os, "stat", side_effect=stat_entry), mock.patch.object(Path, "lstat", lstat_entry):
            report, _ = self.hygiene()
        self.assertEqual(report["auto_clean"]["error_count"], 4)
        self.assertTrue(all(path.exists() for path in (owner, child, other_fs, root)))

    def test_rule_root_on_another_device_is_skipped_in_cleanup_and_plan(self):
        foreign = self.old(".npm/cache/foreign")
        local = self.old(".bun/cache/local")
        self.config["hygiene"]["auto_clean"]["rules"].append(self.rule("bun", "~/.bun/cache"))
        config_path = self.home / "test.json"
        config_path.write_text(json.dumps(self.config))
        raw_lstat = Path.lstat

        def lstat_entry(path):
            info = raw_lstat(path)
            if path != foreign.parent:
                return info
            fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
            fields["st_dev"] += 1
            return types.SimpleNamespace(**fields)

        with mock.patch.object(Path, "lstat", lstat_entry):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(PW.main(["--auto-clean-plan", "--config", str(config_path)]), 0)
            planned = json.loads(output.getvalue())
            self.assertEqual([item["path"] for item in planned["candidates"]], [str(local)])
            report, _ = self.hygiene()
        for result in (report["auto_clean"], planned):
            self.assertIn("another filesystem", result["rules"][0]["skipped"])
            self.assertEqual(result["rules"][0]["items"], 0)
        self.assertTrue(foreign.exists())
        self.assertFalse(local.exists())

    def test_worktree_rule_only_removes_real_idle_dot_tmp_directories(self):
        self.config["hygiene"]["auto_clean"]["rules"] = [
            self.rule("trees", "~/.cache/trees", "worktree_tmp", hours=168),
        ]
        deleted = self.old(".cache/trees/task/.tmp/build")
        self.old(".cache/trees/task/.tmp", directory=True)
        kept = self.old(".cache/trees/task/README")
        external = self.old("Documents/elsewhere/.tmp/personal")
        linked_tmp = self.home / ".cache/trees/task2/.tmp"
        linked_tmp.parent.mkdir()
        linked_tmp.symlink_to(external.parent)
        (linked_tmp.parent.parent / "linked-worktree").symlink_to(external.parent.parent)
        plain_tmp = self.old(".cache/trees/task3/.tmp")
        self.hygiene()
        self.assertFalse(deleted.parent.exists())
        self.assertTrue(all(path.exists() for path in (kept, external, linked_tmp, plain_tmp)))

    def test_rmtree_without_symlink_protection_disables_all_deletion(self):
        old = self.old(".npm/cache/old")
        with mock.patch.object(PW.shutil.rmtree, "avoids_symlink_attacks", False):
            report, issues = self.hygiene()
        self.assertTrue(old.exists())
        self.assertFalse(self.receipts.exists())
        self.assertIn("symlink attack protection", report["auto_clean"]["errors"][0])
        self.assertIn("hygiene:auto_clean_config_error", issues)

    def test_dry_run_and_receipt_permissions_and_top5_limit(self):
        paths = [self.old(f".npm/cache/old-{i}") for i in range(7)]
        auto = self.config["hygiene"]["auto_clean"]
        auto["dry_run"] = True
        self.receipts.parent.mkdir()
        self.receipts.touch(mode=0o644)
        _, issues = self.hygiene()
        self.assertNotIn("hygiene:auto_clean", issues)
        self.assertTrue(all(path.exists() for path in paths))
        dry, = self.receipt()
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["rules"][0]["items"], 7)
        auto["dry_run"] = False
        self.hygiene(now=self.now + timedelta(minutes=15))
        dry, applied = self.receipt()
        self.assertFalse(applied["dry_run"])
        self.assertEqual(applied["rules"][0]["items"], 7)
        self.assertEqual(stat.S_IMODE(self.receipts.stat().st_mode), 0o600)
        self.assertEqual(len(applied["top5"]), 5)
        self.assertNotIn(str(paths[-1]), json.dumps(applied))

    def test_plan_is_read_only_and_reports_candidates_and_allocated_size(self):
        old = self.old(".npm/cache/old")
        config_path = self.home / "test.json"
        config_path.write_text(json.dumps(self.config))
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(PW.main(["--auto-clean-plan", "--config", str(config_path)]), 0)
        planned, = json.loads(output.getvalue())["candidates"]
        self.assertEqual(planned, {"path": str(old), "rule": "npm", "bytes": old.stat().st_blocks * 512})
        self.assertTrue(old.exists())
        self.assertFalse(self.state.exists())
        self.assertFalse(self.receipts.exists())
        raw_open = os.open

        def denied(path, flags, *args, **kwargs):
            if path == "cache":
                raise PermissionError("sandbox")
            return raw_open(path, flags, *args, **kwargs)

        with mock.patch.object(PW.os, "open", side_effect=denied), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(PW.main(["--auto-clean-plan", "--config", str(config_path)]), 0)
        skipped = json.loads(output.getvalue())
        self.assertEqual(skipped["candidates"], [])
        self.assertEqual(skipped["error_count"], 1)
        self.assertTrue(old.exists())

    def test_one_hour_cooldown_persists_across_cached_ticks_and_config_edits(self):
        self.old(".npm/cache/first")
        self.hygiene()
        second = self.old(".npm/cache/second")
        auto = self.config["hygiene"]["auto_clean"]
        auto["trigger"]["stop_at_free_gib"] = 23
        report, _ = self.hygiene(now=self.now + timedelta(minutes=59))
        self.assertTrue(second.exists())
        self.assertEqual(report["auto_clean"]["rules"][0]["skipped"], "cooldown")
        self.hygiene(now=self.now + timedelta(hours=1))
        self.assertFalse(second.exists())
        self.assertEqual(len(self.receipt()), 2)

    def test_timeout_before_mtime_scan_finishes_preserves_candidate(self):
        child = self.old(".npm/cache/dir/child")
        self.old(".npm/cache/dir", directory=True)
        ticks = iter(range(1000))
        self.config["hygiene"]["auto_clean"]["max_seconds"] = 6
        report, _ = self.hygiene(clock=lambda: next(ticks))
        self.assertTrue(report["auto_clean"]["timed_out"])
        self.assertTrue(child.exists())
        self.assertEqual(self.receipt(), [])

    def test_timeout_defers_expensive_candidate_and_next_tick_reaches_later_rule(self):
        child = self.old(".npm/cache/dir/child")
        self.old(".npm/cache/dir", directory=True)
        other = self.old(".bun/cache/old")
        self.config["hygiene"]["auto_clean"]["rules"].append(self.rule("bun", "~/.bun/cache"))
        raw = PW._clean_item

        def size(parent, name, cutoff, dev, check_time, mtime_depth):
            if name == "dir":
                raise TimeoutError("inspection took too long")
            return raw(parent, name, cutoff, dev, check_time, mtime_depth)

        with mock.patch.object(PW, "_clean_item", side_effect=size):
            first, _ = self.hygiene()
            second, _ = self.hygiene(now=self.now + timedelta(minutes=15))
        self.assertTrue(first["auto_clean"]["timed_out"])
        self.assertFalse(second["auto_clean"]["timed_out"])
        self.assertTrue(child.exists())
        self.assertFalse(other.exists())

    def test_auto_clean_budget_is_independent_of_hygiene_budget(self):
        self.old(".npm/cache/old")
        hygiene = self.config["hygiene"]
        hygiene["max_seconds"] = 5
        clock = [0]

        def slow_item(parent, name, cutoff, dev, check_time, mtime_depth):
            clock[0] = 19
            check_time()
            clock[0] = 20
            check_time()

        scan_repos = PW._scan_repo_roots

        def repo_scan(hygiene_cfg, now, deadline, monotonic_fn):
            self.assertEqual(deadline, 25)
            self.assertEqual(deadline - monotonic_fn(), hygiene["max_seconds"])
            return scan_repos(hygiene_cfg, now, deadline, monotonic_fn=monotonic_fn)

        with mock.patch.object(PW, "_clean_item", side_effect=slow_item), \
             mock.patch.object(PW, "_scan_repo_roots", side_effect=repo_scan) as scan:
            report, _ = self.hygiene(clock=lambda: clock[0])
        scan.assert_called_once()
        self.assertTrue(report["auto_clean"]["timed_out"])
        self.assertFalse(report["timed_out"])

    def test_rmtree_stops_before_an_uninspected_or_out_of_budget_mutation(self):
        child = self.old(".npm/cache/dir/child")
        self.old(".npm/cache/dir", directory=True)
        rmtree = PW.shutil.rmtree
        clock = [0]

        def delayed(name, **kwargs):
            clock[0] = 61
            return rmtree(name, **kwargs)

        with mock.patch.object(PW.shutil, "rmtree", side_effect=delayed) as patched:
            patched.avoids_symlink_attacks = True
            report, _ = self.hygiene(clock=lambda: clock[0])
        self.assertTrue(report["auto_clean"]["timed_out"])
        self.assertTrue(child.exists())
        self.assertEqual(self.receipt(), [])

    def test_failure_to_remeasure_stops_before_the_next_rule(self):
        first = self.old(".npm/cache/first")
        second = self.old(".bun/cache/second")
        self.config["hygiene"]["auto_clean"]["rules"].append(self.rule("bun", "~/.bun/cache"))
        report, issues = self.hygiene(free=(14, OSError("stat failed")))
        self.assertIn("hygiene:auto_clean_error", issues)
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        self.assertIn("cannot remeasure", report["auto_clean"]["errors"][0])
        receipt, = self.receipt()
        self.assertIsNone(receipt["free_after_gib"])

    def test_receipt_link_does_not_write_or_allow_deletion(self):
        old = self.old(".npm/cache/old")
        protected = self.old("Pictures/log")
        self.receipts.parent.mkdir()
        self.receipts.symlink_to(protected)
        before = protected.read_bytes()
        report, issues = self.hygiene()
        self.assertIn("hygiene:auto_clean_error", issues)
        self.assertTrue(old.exists())
        self.assertEqual(protected.read_bytes(), before)
        self.assertEqual(report["auto_clean"]["error_count"], 1)

    def test_runtime_error_repeats_only_after_hygiene_throttle(self):
        old = self.old(".npm/cache/old")
        _, issues = self.hygiene(free=(OSError("stat failed"),))
        key = "hygiene:auto_clean_error"
        self.assertEqual(set(issues), {key})
        self.assertTrue(old.exists())
        self.assertFalse(self.receipts.exists())
        prior = {"active_issues": {key: {"last_notified_utc": PW.format_iso_utc(self.now)}}}
        for hours, expected in ((6, []), (24, [issues[key]])):
            alerts, recoveries = PW.evaluate_notifications(
                prior, list(issues.values()), self.now + timedelta(hours=hours), 21600, 86400,
            )
            self.assertEqual(alerts, expected)
            self.assertEqual(recoveries, [])

    def test_corrupt_state_is_quarantined_rebuilt_and_cleanup_resumes(self):
        self.state.mkdir()
        state = self.state / "auto-clean-state.json"
        old = self.old(".npm/cache/old")
        for raw in ("{", '{"last_clean_at": {"npm": "invalid"}}'):
            with self.subTest(raw=raw):
                state.write_text(raw)
                _, issues = self.hygiene()
                self.assertIn("hygiene:auto_clean_error", issues)
                backups = self.state.glob("auto-clean-state.json.*")
                self.assertIn(raw, [path.read_text() for path in backups])
                self.assertIsInstance(json.loads(state.read_text())["last_clean_at"], dict)
                self.assertTrue(old.exists())
        _, issues = self.hygiene(free=(14, 22), now=self.now + timedelta(hours=2))
        self.assertNotIn("hygiene:auto_clean_error", issues)
        self.assertFalse(old.exists())

    def test_default_npm_plan_selects_only_content_v2_children(self):
        auto = self.config["hygiene"]["auto_clean"]
        defaults = PW.load_config(CONFIG_PATH)["hygiene"]["auto_clean"]
        auto["rules"] = [rule for rule in defaults["rules"] if rule["name"] == "npm-old"]
        root = ".npm/_cacache"
        self.old(f"{root}/index-v5/entry")
        self.old(f"{root}/tmp/entry")
        leaf = self.old(f"{root}/content-v2/sha512/aa/blob")
        for directory in (leaf.parent, leaf.parent.parent):
            os.utime(directory, (leaf.stat().st_mtime,) * 2)
        report, _ = PW._auto_clean(self.config, None, self.now, lambda: 0, None, os.path.ismount, plan=True)
        self.assertEqual([item["path"] for item in report["candidates"]], [str(leaf.parent)])
        self.assertFalse(report["timed_out"])

    def test_scan_deny_precedes_stat_open_and_traversal_including_explicit_roots(self):
        protected = {"Library/CloudStorage", "Library/Mobile Documents", "Documents",
                     "Desktop", "Downloads", "Library/Extra"}
        paths = {self.home / p for p in protected}
        for name in protected:
            self.old(name + "/provider/.git")
        neighbor = self.old("Library/CloudStorage-local/file").parent
        roots = ["~", "~/Library", "~/documents/provider", *(str(p) for p in paths)]
        self.growth(*[(path, 1) for path in roots])
        cfg = self.config["hygiene"]
        cfg.update(scan_deny=["~/Library/Extra"],
                   repo_roots=[{"path": path, "max_depth": 3} for path in roots],
                   temp_roots=[{"path": path, "min_idle_hours": 0} for path in roots])
        cfg["auto_clean"]["rules"] = [self.rule("skip" + str(i), str(p)) for i, p in enumerate(paths)]
        raw_open, raw_lstat, raw_scan = os.open, os.lstat, os.scandir

        def guard(fn):
            def guarded(path, *args, **kwargs):
                if not isinstance(path, int):
                    self.assertNotIn(Path(path).name.casefold(), {p.name.casefold() for p in paths})
                    self.assertFalse(any(p == Path(path) or p in Path(path).parents for p in paths))
                return fn(path, *args, **kwargs)
            return guarded

        with mock.patch.object(os, "open", side_effect=guard(raw_open)), \
             mock.patch.object(os, "lstat", side_effect=guard(raw_lstat)), \
             mock.patch.object(os, "scandir", side_effect=guard(raw_scan)):
            report, issues = self.hygiene(free=(30,))
        self.assertEqual(issues, {})
        self.assertFalse(report["incomplete"])
        for section in (report, report["growth_watch"], report["auto_clean"]):
            self.assertEqual(set(section["skipped_paths"]), {str(p) for p in paths})
            self.assertEqual(section["errors"], [])
        state, _ = PW.load_hygiene_state(self.state / "hygiene-state.json")
        self.assertIn(str(neighbor), state["growth_watch"]["samples"])
        self.assertTrue(PW._ScanDeny({}, {}).skip("/System/Volumes/Data" + str(self.home / "desktop/a")))

    def test_scan_deny_protects_whole_cleanup_candidate_and_cache_subtree(self):
        protected = self.old(".npm/cache/item/keep")
        self.old(".npm/cache/item", directory=True)
        other = self.old(".npm/cache/other")
        cfg = self.config["hygiene"]
        cfg["scan_deny"] = [str(protected), "~/.cache/huggingface"]
        report, _ = self.hygiene(free=(14,))
        self.assertTrue(protected.exists())
        self.assertFalse(other.exists())
        self.assertEqual(report["auto_clean"]["skipped_paths"], [str(protected)])
        with mock.patch.object(Path, "lstat", side_effect=AssertionError("read denied cache")):
            row = {}
            PW.allocated_bytes(self.home / ".cache/huggingface", PW._ScanDeny(cfg, row))
        self.assertEqual(row["skipped_paths"], [str(self.home / ".cache/huggingface")])

    def test_default_growth_ignores_tcc_directories_when_scanning_home(self):
        protected = [self.old(f"Library/{name}/entry") for name in
                     ("Containers", "Group Containers", "Mail", "Messages", "Mobile Documents")]
        neighbor = self.old("Library/Mail Archive/entry")
        self.growth(("~", 1), ("~/Library", 1), ignore=("~/state",))
        config = self.config["hygiene"]["growth_watch"]
        config["ignore"].extend(PW.load_config(CONFIG_PATH)["hygiene"]["growth_watch"]["ignore"])
        self.hygiene(free=(30,))
        _, issues = self.grow(*protected)
        self.assertEqual(issues, {})
        saved, _ = PW.load_hygiene_state(self.state / "hygiene-state.json")
        samples = saved["growth_watch"]["samples"]
        self.assertIn(str(neighbor.parent), samples)
        for item in protected:
            self.assertNotIn(str(item.parent), samples)

    def test_replacement_during_rmtree_is_not_deleted(self):
        child = self.old(".npm/cache/dir/child")
        self.old(".npm/cache/dir", directory=True)
        outside = self.old("Pictures/keep")
        rmtree = PW.shutil.rmtree

        def replace_child():
            child.unlink()
            child.symlink_to(outside)

        def replaced(name, **kwargs):
            writer = threading.Thread(target=replace_child)
            writer.start()
            writer.join()
            rmtree(name, **kwargs)

        with mock.patch.object(PW.shutil, "rmtree", side_effect=replaced) as patched:
            patched.avoids_symlink_attacks = True
            report, _ = self.hygiene()
        self.assertTrue(child.is_symlink())
        self.assertTrue(outside.exists())
        self.assertEqual(report["auto_clean"]["rules"][0]["items"], 0)

    def test_growth_alert_includes_owner_creation_start_and_largest_children(self):
        child = self.old("app/logs/events")
        self.old("app/logs/other")
        self.growth(("~/app", 1))
        self.hygiene(free=(30,))
        _, issues = self.grow(child)
        summary, = [value["summary"] for key, value in issues.items() if key.startswith("hygiene:growth:")]
        owner = PW.pwd.getpwuid(os.getuid()).pw_name
        expected_start = PW.format_iso_utc(self.now + timedelta(hours=6))
        for text in (str(child.parent), owner, "建立", expected_start, "150.0 MiB", "events", "修改", "other"):
            self.assertIn(text, summary)

    def test_growth_auto_clean_patterns_and_ignores_do_not_alert_ancestors(self):
        self.config["hygiene"]["auto_clean"]["rules"] = [
            self.rule("ticket", "~/.cache", "stale_children", include=["jp[0-9]*"]),
        ]
        covered = self.old(".cache/jp99/events")
        ignored = self.old(".cache/personal/events")
        outside = self.old(".cache/other/events")
        self.growth(("~", 1), ("~/.cache", 1), ignore=("~/.cache/personal",))
        self.hygiene(free=(30,))
        _, suppressed = self.grow(covered, ignored)
        self.assertEqual(suppressed, {})
        _, issues = self.grow(covered, ignored, outside, hours=12)
        summary, = [value["summary"] for key, value in issues.items() if key.startswith("hygiene:growth:")]
        self.assertIn(str(outside.parent), summary)
        self.assertNotIn("jp99", summary)
        self.assertNotIn("personal", summary)

    def test_growth_never_opens_samples_or_alerts_on_protected_paths(self):
        # Keep the runtime path inside the fixture along with the home-relative paths.
        denied = (*PW.AUTO_CLEAN_DENY[:-1], "~/runtime")
        protected = [self.old(path[2:] + f"/private-{i}/event") for i, path in enumerate(denied)]
        safe = self.old("Library/logs/other/event")
        roots = [("~", 1), ("~/Library", 1), ("~/documents", 1), *((path, 1) for path in denied)]
        self.growth(*roots, ignore=("~/state",))
        guarded = [PW.expand_path(path) for path in denied] + [PW.expand_path("~/documents")]
        open_directory = PW._open_directory

        def open_allowed(path, *args, **kwargs):
            self.assertFalse(any(path == root or root in path.parents for root in guarded))
            return open_directory(path, *args, **kwargs)

        with mock.patch.object(PW, "AUTO_CLEAN_DENY", denied), \
             mock.patch.object(PW, "_open_directory", side_effect=open_allowed):
            self.hygiene(free=(30,))
            _, issues = self.grow(*protected)
            self.assertEqual(issues, {})
            _, issues = self.grow(*protected, safe, hours=12)
        summary, = [value["summary"] for value in issues.values()]
        self.assertIn(str(safe.parent.parent), summary)
        self.assertNotIn("private-", summary)
        saved, _ = PW.load_hygiene_state(self.state / "hygiene-state.json")
        self.assertEqual(set(saved["growth_watch"]["samples"]), {str(safe.parent.parent), str(safe.parent.parent.parent)})

    def test_growth_recoveries_do_not_reveal_legacy_paths_or_clues(self):
        key = "hygiene:growth:Users-test-Documents-private-name"
        low = "hygiene:auto_clean_insufficient"
        stamp = PW.format_iso_utc(self.now)
        legacy = {"last_notified_utc": stamp, "last_summary": "Documents/private-name"}
        prior = {"active_issues": {key: legacy}, "pending_recoveries": {low: legacy}}
        _, recoveries = PW.evaluate_notifications(prior, [], self.now, 900)
        self.assertEqual({item["key"] for item in recoveries}, {key, low})
        self.assertNotIn("private-name", json.dumps([item["summary"] for item in recoveries]))
        self.assertNotIn("private-name", PW.format_recovery_message("test", self.now, recoveries))

    def test_growth_skips_symlink_roots_and_keeps_only_deepest_alert(self):
        child = self.old("app/logs/archive/events")
        (self.home / "link").symlink_to(child.parent.parent)
        self.growth(("~/app", 2), ("~/link", 1))
        self.hygiene(free=(30,))
        _, issues = self.grow(child)
        summary, = [value["summary"] for key, value in issues.items() if key.startswith("hygiene:growth:")]
        self.assertIn(str(child.parent), summary)
        saved, _ = PW.load_hygiene_state(self.state / "hygiene-state.json")
        self.assertEqual(set(saved["growth_watch"]["samples"]), {str(child.parent), str(child.parent.parent)})

    def test_growth_resumes_nested_scan_and_reads_existing_state_schema(self):
        self.growth(("~/app", 1))
        child = self.old("app/logs/nested/old")
        self.state.mkdir()
        PW.save_hygiene_state(self.state / "hygiene-state.json", {"schema": PW.HYGIENE_STATE_SCHEMA})
        clock = [0]
        ignored = PW._growth_ignored

        def pause_at_child(path, ignores):
            if path == child:
                clock[0] = self.config["hygiene"]["max_seconds"]
            return ignored(path, ignores)

        with mock.patch.object(PW, "_growth_ignored", side_effect=pause_at_child):
            first, _ = self.hygiene(free=(30,), clock=lambda: clock[0])
        saved, _ = PW.load_hygiene_state(self.state / "hygiene-state.json")
        self.assertTrue(first["growth_watch"]["pending"])
        self.assertEqual(len(saved["growth_watch"]["progress"]["stack"]), 2)
        report, _ = self.hygiene(free=(30,), now=self.now + timedelta(minutes=15))
        self.assertTrue(report["cached"])
        self.assertFalse(report["growth_watch"]["pending"])
        self.assertEqual(report["growth_watch"]["sampled"], 1)

    def test_growth_resumes_independent_children_after_root_mtime_changes(self):
        self.growth(("~", 1))
        branches = [self.old(f"{name}/first").parent for name in ("app", "other")]
        for branch in branches:
            self.old(f"{branch.name}/second")
        self.config["hygiene"]["max_seconds"] = 8
        ticks = iter(range(1000))
        first, _ = self.hygiene(free=(30,), clock=lambda: next(ticks))
        self.assertTrue(first["growth_watch"]["pending"])
        saved, _ = PW.load_hygiene_state(self.state / "hygiene-state.json")
        progress = saved["growth_watch"]["progress"]
        self.assertEqual({name for name, _ in progress["pending"]}, {str(branch) for branch in branches})
        frame, = progress["stack"]
        finished, = frame["done"]
        root = Path(frame["path"])
        for path in (self.home, root):
            os.utime(path, (self.now.timestamp(), self.now.timestamp()))
        scandir = os.scandir

        @contextmanager
        def entries(fd):
            with scandir(fd) as found:
                for_root = os.path.samestat(os.fstat(fd), root.stat())

                def check_entry(entry):
                    if for_root and entry.name == finished:
                        return types.SimpleNamespace(name=entry.name, stat=mock.Mock(side_effect=AssertionError("already counted")))
                    return entry

                yield (check_entry(entry) for entry in found)

        with mock.patch.object(PW.os, "scandir", side_effect=entries):
            resumed, _ = self.hygiene(free=(30,), now=self.now + timedelta(minutes=15))
        self.assertFalse(resumed["growth_watch"]["pending"])
        self.assertEqual(resumed["growth_watch"]["sampled"], 2)

    def test_growth_exception_preserves_prior_samples_alerts_and_progress(self):
        child = self.old("app/logs/archive/events")
        self.growth(("~/app", 2))
        self.hygiene(free=(30,))
        _, active = self.grow(child)
        self.assertEqual(len(active), 1)
        state_path = self.state / "hygiene-state.json"
        saved, _ = PW.load_hygiene_state(state_path)
        prior = saved["growth_watch"]
        prior["progress"] = {"roots": [], "seen": [], "pending": [[str(child.parent), child.stat().st_dev]], "stack": []}
        PW.save_hygiene_state(state_path, saved)

        def failed_scan(roots, ignores, rules, state, now, window, threshold, check_time, report, deny):
            state["progress"]["pending"].clear()
            state["samples"][str(child.parent)].clear()
            state["alerts"].clear()
            raise ValueError("injected scan failure")

        with mock.patch.object(PW, "_growth_scan", side_effect=failed_scan):
            now = self.now + timedelta(hours=12)
            report, issues = self.hygiene(free=(30,), now=now)
        self.assertEqual(issues, active)
        notified = {key: {"last_notified_utc": PW.format_iso_utc(self.now)} for key in active}
        self.assertEqual(PW.evaluate_notifications({"active_issues": notified}, list(issues.values()),
                                                   now, 21600, 86400), ([], []))
        self.assertIn("injected scan failure", report["growth_watch"]["errors"][0])
        after, _ = PW.load_hygiene_state(state_path)
        self.assertEqual(after["growth_watch"], prior)

    def test_growth_samples_older_than_seven_days_are_pruned(self):
        child = self.old("app/logs/events")
        self.growth(("~/app", 1))
        self.hygiene(free=(30,))
        self.hygiene(free=(30,), now=self.now + timedelta(days=7, seconds=1))
        saved, _ = PW.load_hygiene_state(self.state / "hygiene-state.json")
        samples = saved["growth_watch"]["samples"][str(child.parent)]
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0][0], PW.format_iso_utc(self.now + timedelta(days=7, seconds=1)))

    def test_insufficient_free_space_alert_includes_growth_sources(self):
        child = self.old("app/logs/events")
        self.growth(("~/app", 1))
        self.hygiene(free=(30,))
        self.grow(child)
        _, issues = self.hygiene(now=self.now + timedelta(hours=6, minutes=15))
        self.assertIn(str(child.parent), issues["hygiene:auto_clean_insufficient"]["summary"])


class WorkerStuckTests(unittest.TestCase):
    def _setup_env(self, root, now, tg_port=9, gw_port=18201, with_ha_inbox=True):
        cfg = make_base_config(root, port=gw_port, api_base=f"http://127.0.0.1:{tg_port}")
        write_healthy_imap(root, now)
        fake_hc_bin = root / "fake-hc"
        fake_hc_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(str(fake_hc_bin), 0o755)
        ha_inbox = root / "HA-inbox.md"
        if with_ha_inbox:
            ha_inbox.write_text("# HA Inbox\n", encoding="utf-8")
        cfg["worker_stuck"] = {
            "hc_bin": str(fake_hc_bin),
            "min_minutes": 15,
            "repeat_hours": 24,
            "kinds": ["permission", "question"],
            "ha_inbox": str(ha_inbox),
            "hc_socket": str(root / "hc-fake.sock"),
        }
        vols = {
            str(root / "vol-data"): make_statvfs(total_gib=200, used_gib=100, avail_gib=100),
            str(root / "vol-projects"): make_statvfs(total_gib=500, used_gib=100, avail_gib=400),
        }
        services = {
            "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
            "tw.jcv.imap-backup": {"pid": None, "list_status": 0, "state": "not running", "runs": 1, "last_exit": "0"},
        }
        return cfg, ha_inbox, vols, services

    def _make_fake_hc(self, ls_terminals, get_map, send_behavior=None, calls_log=None):
        def runner(argv, timeout):
            args = argv[1:]
            if calls_log is not None:
                calls_log.append((list(args), timeout))
            if args == ["ls", "--json"]:
                payload = ls_terminals() if callable(ls_terminals) else ls_terminals
                if isinstance(payload, Exception):
                    raise payload
                if isinstance(payload, tuple):
                    rc, out, err = payload
                    return subprocess.CompletedProcess(argv, rc, out, err)
                return subprocess.CompletedProcess(argv, 0, json.dumps({"hidden_finished": 0, "terminals": payload}), "")
            if len(args) == 3 and args[0] == "get" and args[2] == "--json":
                addr = args[1]
                doc = get_map(addr) if callable(get_map) else get_map.get(addr)
                if isinstance(doc, Exception):
                    raise doc
                if isinstance(doc, tuple):
                    rc, out, err = doc
                    return subprocess.CompletedProcess(argv, rc, out, err)
                if doc is None:
                    return subprocess.CompletedProcess(argv, 3, "", '{"error":{"kind":"not_found"}}')
                return subprocess.CompletedProcess(argv, 0, json.dumps(doc), "")
            if len(args) == 3 and args[0] == "send":
                addr, text = args[1], args[2]
                if send_behavior is not None:
                    res = send_behavior(addr, text)
                    if isinstance(res, Exception):
                        raise res
                    if isinstance(res, tuple):
                        rc, out, err = res
                        return subprocess.CompletedProcess(argv, rc, out, err)
                return subprocess.CompletedProcess(argv, 0, '{"turn":1}', "")
            raise AssertionError(f"Disallowed fake hc call: {argv}")

        return runner

    def _run(self, cfg, root, now, vols, services, hc_run_cmd, core_running_fn=None, check_only=False, no_notify=False, telegram_sender=None, monotonic_fn=None):
        kwargs = {
            "now": now,
            "check_only": check_only,
            "no_notify": no_notify,
            "uid": 501,
            "run_cmd": make_fake_launchctl(services),
            "statvfs_fn": lambda p: vols[str(p)],
            "ismount_fn": lambda p: True,
            "exists_fn": lambda p: True,
            "osascript_sender": lambda t, b: True,
            "sample_caches_fn": lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
            "hc_run_cmd": hc_run_cmd,
            "core_running_fn": core_running_fn or (lambda sock: ("running", None)),
        }
        if telegram_sender is not None:
            kwargs["telegram_sender"] = telegram_sender
        if monotonic_fn is not None:
            kwargs["monotonic_fn"] = monotonic_fn
        return PW.run_once(cfg, **kwargs)

    def test_missing_none_or_disabled_worker_stuck_skips_completely(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                calls = []
                hc_cmd = self._make_fake_hc([], {}, calls_log=calls)

                # Missing block
                cfg_missing = dict(cfg)
                del cfg_missing["worker_stuck"]
                r1 = self._run(cfg_missing, root, now, vols, services, hc_cmd)
                self.assertTrue(r1["ok"])
                self.assertNotIn("worker_stuck", r1)

                # None block
                cfg_none = dict(cfg)
                cfg_none["worker_stuck"] = None
                r2 = self._run(cfg_none, root, now, vols, services, hc_cmd)
                self.assertNotIn("worker_stuck", r2)

                # enabled=False
                cfg_off = dict(cfg)
                cfg_off["worker_stuck"] = dict(cfg["worker_stuck"], enabled=False)
                r3 = self._run(cfg_off, root, now, vols, services, hc_cmd)
                self.assertNotIn("worker_stuck", r3)

                self.assertEqual(calls, [])
                self.assertFalse((root / "state" / "worker-stuck-state.json").exists())
                self.assertEqual(ha_inbox.read_text(encoding="utf-8"), "# HA Inbox\n")
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_threshold_14m59s_vs_15m00s_and_no_dedupe_before_trigger(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                status_ms = int((now - timedelta(minutes=14, seconds=59)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done", "where": "jcv-ops / Claude Code"},
                    {"address": "t1j4", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {"where": "jcv-ops / Claude Code"}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "2.1.340", "argv": ["claude", "--model", "opus"]}},
                    "t1j4": {"address": "t1j4", "state": "live", "parent": "t8", "labels": {"herdr.task": "Volumes-JCV-Projects-app-jcv-ops#11", "herdr.agent": "agy"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission", "msg": "Run this command? rm -rf /secret"}, "status_ms": status_ms},
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)

                # 14m59s: must NOT notify
                r0 = self._run(cfg, root, now, vols, services, hc_cmd)
                self.assertEqual(r0["worker_stuck"]["stuck_count"], 0)
                self.assertEqual(len(r0["worker_stuck"]["below_threshold"]), 1)
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                self.assertEqual(ha_inbox.read_text(encoding="utf-8"), "# HA Inbox\n")

                # 15m00s: must notify both coordinator and HA-inbox, without status.msg
                r1 = self._run(cfg, root, now + timedelta(seconds=1), vols, services, hc_cmd)
                self.assertEqual(r1["worker_stuck"]["stuck_count"], 1)
                send_calls = [c for c in calls if c[0][0] == "send"]
                self.assertEqual(len(send_calls), 1)
                self.assertEqual(send_calls[0][0][1], "t8")
                self.assertEqual(send_calls[0][1], 90.0)
                sent_text = send_calls[0][0][2]
                self.assertIn("t1j4", sent_text)
                self.assertIn("jcv-ops#11", sent_text)
                self.assertIn("15 分鐘", sent_text)
                self.assertIn("t8", sent_text)
                self.assertIn("hc read t1j4", sent_text)
                self.assertNotIn("`", sent_text)
                self.assertIn("未替它按任何選項", sent_text)
                self.assertIn("HA-inbox", sent_text)
                self.assertNotIn("Run this command?", sent_text)
                self.assertNotIn("/secret", sent_text)

                inbox_text = ha_inbox.read_text(encoding="utf-8")
                self.assertIn("2026-12-11 21:00｜prod-watch（自動）｜jcv-ops#11 t1j4｜", inbox_text)
                self.assertNotIn("/secret", inbox_text)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_auth_and_agy_approve_plan_ignored_while_question_and_none_kind_notify(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                old_ms = int((now - timedelta(minutes=20)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "codex", "state": "live", "status": "idle"},
                    {"address": "t_auth", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t_plan", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t_q", "agent": "claude-code", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t_nokind", "agent": "codex", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "codex", "state": "idle"}, "foreground": {"name": "codex", "argv": ["/opt/bin/codex"]}},
                    "t_auth": {"address": "t_auth", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#1"}, "status": {"app": "antigravity", "state": "blocked", "kind": "auth", "msg": "Sign in"}, "status_ms": old_ms},
                    "t_plan": {"address": "t_plan", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#2", "herdr.agent": "agy"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission", "msg": "Approve plan"}, "status_ms": old_ms},
                    "t_q": {"address": "t_q", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#3"}, "status": {"app": "claude-code", "state": "blocked", "kind": "question", "msg": "Pick option A/B"}, "status_ms": old_ms},
                    "t_nokind": {"address": "t_nokind", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#4"}, "status": {"app": "codex", "state": "blocked", "msg": "Waiting"}, "status_ms": old_ms},
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)
                res = self._run(cfg, root, now, vols, services, hc_cmd)
                ws = res["worker_stuck"]
                self.assertEqual(ws["stuck_count"], 2)
                self.assertEqual({item["address"] for item in ws["stuck"]}, {"t_q", "t_nokind"})
                self.assertEqual(
                    {(item["address"], item["reason"]) for item in ws["ignored"]},
                    {("t_auth", "auth"), ("t_plan", "agy_approve_plan")},
                )
                send_targets = [c[0][1] for c in calls if c[0][0] == "send"]
                self.assertEqual(send_targets, ["t8", "t8"])
                inbox_lines = [ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
                self.assertEqual(len(inbox_lines), 2)
                inbox_joined = "\n".join(inbox_lines)
                self.assertIn("jcv-ops#3 t_q", inbox_joined)
                self.assertIn("jcv-ops#4 t_nokind", inbox_joined)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_status_changed_after_ls_and_coordinator_self_blocked_skipped(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                old_ms = int((now - timedelta(minutes=30)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "blocked"},
                    {"address": "t_changed", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t_plain", "agent": "claude-code", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    # Coordinator itself blocked (no parent) -> ignored
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    # Was blocked in ls, now working in get -> skipped
                    "t_changed": {"address": "t_changed", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "working"}, "status_ms": old_ms},
                    # Has parent, but no herdr.task anywhere -> skipped
                    "t_plain": {"address": "t_plain", "state": "live", "parent": "t8", "labels": {}, "status": {"app": "claude-code", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)
                res = self._run(cfg, root, now, vols, services, hc_cmd)
                self.assertEqual(res["worker_stuck"]["stuck_count"], 0)
                self.assertEqual(res["worker_stuck"]["error_count"], 0)
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                self.assertEqual(ha_inbox.read_text(encoding="utf-8"), "# HA Inbox\n")
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_parent_cycle_zsh_target_and_cross_worker_reviewer_chain(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                old_ms = int((now - timedelta(minutes=25)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t_coord", "agent": "antigravity", "state": "live", "status": "idle"},
                    {"address": "t_zsh", "agent": "zsh", "state": "live"},
                    {"address": "t_cyc_a", "agent": "claude-code", "state": "live", "status": "blocked", "parent": "t_cyc_b"},
                    {"address": "t_cyc_b", "agent": "claude-code", "state": "live", "status": "idle", "parent": "t_cyc_a"},
                    {"address": "t_under_zsh", "agent": "claude-code", "state": "live", "status": "blocked", "parent": "t_zsh"},
                    {"address": "t_worker", "agent": "codex", "state": "live", "status": "done", "parent": "t_coord"},
                    {"address": "t_rev", "agent": "claude-code", "state": "live", "status": "blocked", "parent": "t_worker"},
                ]
                get_map = {
                    "t_coord": {"address": "t_coord", "state": "live", "parent": None, "labels": {}, "status": {"app": "antigravity", "state": "idle"}, "foreground": {"name": "agy", "argv": ["agy"]}},
                    "t_zsh": {"address": "t_zsh", "state": "live", "parent": None, "labels": {}, "status": None, "foreground": {"name": "zsh", "argv": ["/bin/zsh", "-l"]}},
                    "t_cyc_a": {"address": "t_cyc_a", "state": "live", "parent": "t_cyc_b", "labels": {"herdr.task": "jcv-ops#5"}, "status": {"app": "claude-code", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    "t_cyc_b": {"address": "t_cyc_b", "state": "live", "parent": "t_cyc_a", "labels": {"herdr.task": "jcv-ops#5"}, "status": {"app": "claude-code", "state": "idle"}},
                    "t_under_zsh": {"address": "t_under_zsh", "state": "live", "parent": "t_zsh", "labels": {"herdr.task": "jcv-ops#6"}, "status": {"app": "claude-code", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    "t_worker": {"address": "t_worker", "state": "live", "parent": "t_coord", "labels": {"herdr.task": "Volumes-JCV-Projects-app-jcv-ops#7"}, "status": {"app": "codex", "state": "done"}},
                    "t_rev": {"address": "t_rev", "state": "live", "parent": "t_worker", "labels": {"herdr.role": "reviewer", "herdr.task": "Volumes-JCV-Projects-app-jcv-ops#7"}, "status": {"app": "claude-code", "state": "blocked", "kind": "question"}, "status_ms": old_ms + 1000},
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)
                res = self._run(cfg, root, now, vols, services, hc_cmd)
                ws = res["worker_stuck"]
                self.assertEqual(ws["stuck_count"], 3)

                # ONLY t_rev -> t_coord should receive hc send! NEVER t_zsh!
                send_calls = [c for c in calls if c[0][0] == "send"]
                self.assertEqual(len(send_calls), 1)
                self.assertEqual(send_calls[0][0][1], "t_coord")
                self.assertIn("t_rev", send_calls[0][0][2])
                self.assertIn("jcv-ops#7", send_calls[0][0][2])

                inbox_text = ha_inbox.read_text(encoding="utf-8")
                lines = [ln for ln in inbox_text.splitlines() if ln.startswith("- ")]
                self.assertEqual(len(lines), 3)
                by_addr = {ln.split("｜")[2].split()[1]: ln for ln in lines}
                self.assertIn("找不到主控", by_addr["t_cyc_a"])
                self.assertIn("找不到主控", by_addr["t_under_zsh"])
                self.assertIn("已通知主控 t_coord", by_addr["t_rev"])
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_dedupe_24h_repeat_and_new_status_ms_resets_timer(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                t0 = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, t0, gw_port=gw_srv.server_port)
                dialog1_ms = int((t0 - timedelta(minutes=16)).timestamp() * 1000)
                state_ref = {"status_ms": dialog1_ms}
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]

                def get_map(addr):
                    if addr == "t8":
                        return {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}}
                    return {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": state_ref["status_ms"]}

                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)

                # T=0: notifies
                self._run(cfg, root, t0, vols, services, hc_cmd)
                self.assertEqual(len([c for c in calls if c[0][0] == "send"]), 1)

                # T=+15m & T=+23h59m: no duplicate
                self._run(cfg, root, t0 + timedelta(minutes=15), vols, services, hc_cmd)
                self._run(cfg, root, t0 + timedelta(hours=23, minutes=59), vols, services, hc_cmd)
                self.assertEqual(len([c for c in calls if c[0][0] == "send"]), 1)

                # T=+24h00m: repeats once
                self._run(cfg, root, t0 + timedelta(hours=24), vols, services, hc_cmd)
                self.assertEqual(len([c for c in calls if c[0][0] == "send"]), 2)

                # New dialog at T=+24h10m -> restarts 15m timer
                t_new = t0 + timedelta(hours=24, minutes=10)
                state_ref["status_ms"] = int(t_new.timestamp() * 1000)
                self._run(cfg, root, t_new + timedelta(minutes=14), vols, services, hc_cmd)
                self.assertEqual(len([c for c in calls if c[0][0] == "send"]), 2)
                self._run(cfg, root, t_new + timedelta(minutes=15), vols, services, hc_cmd)
                self.assertEqual(len([c for c in calls if c[0][0] == "send"]), 3)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_partial_delivery_failure_retries_only_failed_side_and_send_timeout_uncertain(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                t0 = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, t0, gw_port=gw_srv.server_port)
                old_ms = int((t0 - timedelta(minutes=20)).timestamp() * 1000)
                send_mode = {"mode": "fail"}
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }

                def send_behavior(addr, text):
                    m = send_mode["mode"]
                    if m == "fail":
                        return (1, "", "error")
                    if m == "timeout":
                        raise subprocess.TimeoutExpired(["hc", "send"], 90)
                    return (0, '{"turn":1}', "")

                hc_cmd = self._make_fake_hc(ls_data, get_map, send_behavior=send_behavior, calls_log=calls)

                # Case A: coord fails, HA-inbox succeeds -> next round retries ONLY coord
                r0 = self._run(cfg, root, t0, vols, services, hc_cmd)
                self.assertEqual(r0["worker_stuck"]["notified"][0]["coordinator_status"], "failed")
                self.assertEqual(r0["worker_stuck"]["notified"][0]["ha_inbox_status"], "appended")
                ha_count_0 = len([ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")])
                self.assertEqual(ha_count_0, 1)

                send_mode["mode"] = "ok"
                r1 = self._run(cfg, root, t0 + timedelta(minutes=15), vols, services, hc_cmd)
                self.assertEqual(r1["worker_stuck"]["notified"][0]["coordinator_status"], "sent")
                self.assertEqual(r1["worker_stuck"]["notified"][0]["ha_inbox_status"], "already_appended")
                ha_count_1 = len([ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")])
                self.assertEqual(ha_count_1, 1)

                # Case B: coord succeeds, HA-inbox fails (removed temporarily) -> next round retries ONLY HA-inbox
                old_ms_2 = int((t0 + timedelta(minutes=30) - timedelta(minutes=20)).timestamp() * 1000)
                get_map["t1"]["status_ms"] = old_ms_2
                ha_inbox.unlink()
                sends_before = len([c for c in calls if c[0][0] == "send"])
                r2 = self._run(cfg, root, t0 + timedelta(minutes=30), vols, services, hc_cmd)
                self.assertEqual(r2["worker_stuck"]["notified"][0]["coordinator_status"], "sent")
                self.assertTrue(r2["worker_stuck"]["notified"][0]["ha_inbox_status"].startswith("failed:"))
                self.assertFalse(ha_inbox.exists())

                ha_inbox.write_text("# HA Inbox\n", encoding="utf-8")
                r3 = self._run(cfg, root, t0 + timedelta(minutes=45), vols, services, hc_cmd)
                self.assertEqual(r3["worker_stuck"]["notified"][0]["coordinator_status"], "already_sent")
                self.assertEqual(r3["worker_stuck"]["notified"][0]["ha_inbox_status"], "appended")
                self.assertEqual(len([c for c in calls if c[0][0] == "send"]), sends_before + 1)

                # Case C: hc send timeout -> recorded uncertain, NOT resent, HA-inbox clearly mentions 逾時/不確定
                old_ms_3 = int((t0 + timedelta(hours=1) - timedelta(minutes=20)).timestamp() * 1000)
                get_map["t1"]["status_ms"] = old_ms_3
                send_mode["mode"] = "timeout"
                r4 = self._run(cfg, root, t0 + timedelta(hours=1), vols, services, hc_cmd)
                self.assertEqual(r4["worker_stuck"]["notified"][0]["coordinator_status"], "uncertain")
                self.assertEqual(r4["worker_stuck"]["notified"][0]["ha_inbox_status"], "appended")
                last_line = ha_inbox.read_text(encoding="utf-8").splitlines()[-1]
                self.assertIn("逾時", last_line)
                self.assertIn("不確定", last_line)

                sends_after_timeout = len([c for c in calls if c[0][0] == "send"])
                send_mode["mode"] = "ok"
                r5 = self._run(cfg, root, t0 + timedelta(hours=1, minutes=15), vols, services, hc_cmd)
                self.assertEqual(r5["worker_stuck"]["notified"], [])
                self.assertEqual(len([c for c in calls if c[0][0] == "send"]), sends_after_timeout)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_unwritable_state_blocks_notify_and_emits_state_error_to_telegram(self):
        fake_token = "111111:WS_STATE_ERR"
        fake_chat = "10203099"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        state_dir = None
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, tg_port=tg_srv.server_port, gw_port=gw_srv.server_port)
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                state_dir = root / "state"
                state_dir.mkdir(parents=True)
                os.chmod(str(state_dir), 0o500)
                old_ms = int((now - timedelta(minutes=20)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)
                res = self._run(cfg, root, now, vols, services, hc_cmd)
                self.assertIn("worker_stuck:state_error", res["issues"])
                self.assertEqual(res["telegram"]["alert_status"], "sent")
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                self.assertEqual(ha_inbox.read_text(encoding="utf-8"), "# HA Inbox\n")
        finally:
            if state_dir is not None and state_dir.exists():
                os.chmod(str(state_dir), 0o700)
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_broken_hc_4_failures_alert_recovery_and_existing_alerts_sent_first(self):
        fake_token = "111111:WS_FAIL_4"
        fake_chat = "10203098"
        tg_state = {"status": 200, "ok": True, "calls": []}
        tg_srv, _ = start_telegram_server(fake_token, tg_state)
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                t0 = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, t0, tg_port=tg_srv.server_port, gw_port=gw_srv.server_port)
                (root / "runtime.env").write_text(
                    f"TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN={fake_token}\nTELEGRAM_CHAT_ID={fake_chat}\n",
                    encoding="utf-8",
                )
                # Rounds 1..3: missing binary, exit != 0, invalid json -> incomplete, NO Telegram issue yet
                real_hc = cfg["worker_stuck"]["hc_bin"]
                cfg["worker_stuck"]["hc_bin"] = str(root / "no-such-hc")
                r1 = self._run(cfg, root, t0, vols, services, self._make_fake_hc([], {}))
                self.assertTrue(r1["worker_stuck"]["incomplete"])
                self.assertEqual(r1["worker_stuck"]["consecutive_failures"], 1)
                self.assertEqual(r1["issues"], [])

                cfg["worker_stuck"]["hc_bin"] = real_hc
                r2 = self._run(cfg, root, t0 + timedelta(minutes=15), vols, services, self._make_fake_hc((1, "", "boom"), {}))
                self.assertEqual(r2["worker_stuck"]["consecutive_failures"], 2)
                self.assertEqual(r2["issues"], [])

                r3 = self._run(cfg, root, t0 + timedelta(minutes=30), vols, services, self._make_fake_hc((0, "{bad-json", ""), {}))
                self.assertEqual(r3["worker_stuck"]["consecutive_failures"], 3)
                self.assertEqual(r3["issues"], [])
                self.assertEqual(len(tg_state["calls"]), 0)

                # Round 4: timeout -> 4th consecutive failure -> Telegram alert
                r4 = self._run(cfg, root, t0 + timedelta(minutes=45), vols, services, self._make_fake_hc(subprocess.TimeoutExpired(["hc", "ls"], 10), {}))
                self.assertEqual(r4["worker_stuck"]["consecutive_failures"], 4)
                self.assertEqual(r4["issues"], ["worker_stuck:check_failed"])
                self.assertEqual(r4["telegram"]["alert_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 1)

                # Round 5: hc recovers -> Telegram recovery sent, counter resets
                r5 = self._run(cfg, root, t0 + timedelta(hours=1), vols, services, self._make_fake_hc([], {}))
                self.assertFalse(r5["worker_stuck"]["incomplete"])
                self.assertEqual(r5["worker_stuck"]["consecutive_failures"], 0)
                self.assertEqual(r5["recoveries_due"], ["worker_stuck:check_failed"])
                self.assertEqual(r5["telegram"]["recovery_status"], "sent")
                self.assertEqual(len(tg_state["calls"]), 2)

                # Ordering: existing launchd issue Telegram alert MUST be sent BEFORE hc send runs
                event_order = []
                broken_services = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 2, "last_exit": "75"},
                }
                old_ms = int((t0 + timedelta(hours=1, minutes=15) - timedelta(minutes=20)).timestamp() * 1000)
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }

                def ordered_tg(api_base, token, chat_id, text, timeout=10):
                    event_order.append("telegram")
                    return {"ok": True, "status": 200}

                def ordered_send(addr, text):
                    event_order.append("hc_send")
                    return (0, '{"turn":1}', "")

                hc_ord = self._make_fake_hc(ls_data, get_map, send_behavior=ordered_send)
                r6 = self._run(cfg, root, t0 + timedelta(hours=1, minutes=15), vols, broken_services, hc_ord, telegram_sender=ordered_tg)
                self.assertIn("launchd:tw.jcv.imap-backup:exit_nonzero", r6["issues"])
                self.assertNotIn("worker_stuck:check_failed", r6["issues"])
                self.assertEqual(event_order, ["telegram", "hc_send"])
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_invalid_status_ms_check_only_no_notify_and_malicious_fields(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                old_ms = int((now - timedelta(minutes=25)).timestamp() * 1000)
                future_ms = int((now + timedelta(minutes=5)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_missing", "agent": "codex", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t_str", "agent": "codex", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t_bool", "agent": "codex", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t_future", "agent": "codex", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t;rm", "agent": "codex", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t11", "agent": "codex", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t_missing": {"address": "t_missing", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#1"}, "status": {"app": "codex", "state": "blocked", "kind": "permission"}},
                    "t_str": {"address": "t_str", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#2"}, "status": {"app": "codex", "state": "blocked", "kind": "permission"}, "status_ms": "12345"},
                    "t_bool": {"address": "t_bool", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#3"}, "status": {"app": "codex", "state": "blocked", "kind": "permission"}, "status_ms": True},
                    "t_future": {"address": "t_future", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#4"}, "status": {"app": "codex", "state": "blocked", "kind": "permission"}, "status_ms": future_ms},
                    "t11": {
                        "address": "t11",
                        "name": "badname\nrm -rf /",
                        "state": "live",
                        "parent": "t8",
                        "labels": {"herdr.task": "bad;task\n#99"},
                        "status": {"app": "codex", "state": "blocked", "kind": "permission", "msg": "SECRET_CMD $(curl evil)"},
                        "status_ms": old_ms,
                    },
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)

                # check_only: zero files written, zero sends
                rc = self._run(cfg, root, now, vols, services, hc_cmd, check_only=True)
                self.assertEqual(rc["worker_stuck"]["stuck_count"], 1)
                self.assertGreaterEqual(rc["worker_stuck"]["error_count"], 5)
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                self.assertFalse((root / "state" / "worker-stuck-state.json").exists())
                self.assertEqual(ha_inbox.read_text(encoding="utf-8"), "# HA Inbox\n")

                # no_notify: zero sends, zero HA-inbox, and NOT marked as notified
                rn = self._run(cfg, root, now, vols, services, hc_cmd, no_notify=True)
                self.assertEqual(rn["worker_stuck"]["stuck_count"], 1)
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                self.assertFalse((root / "state" / "worker-stuck-state.json").exists())
                self.assertEqual(ha_inbox.read_text(encoding="utf-8"), "# HA Inbox\n")

                # Real notify: MUST still send now because no_notify did not mark notified,
                # and malicious name/task/address/msg never leak into text!
                rr = self._run(cfg, root, now, vols, services, hc_cmd)
                send_calls = [c for c in calls if c[0][0] == "send"]
                self.assertEqual(len(send_calls), 1)
                sent_text = send_calls[0][0][2]
                inbox_text = ha_inbox.read_text(encoding="utf-8")
                for forbidden in ("badname", "rm -rf", "SECRET_CMD", "curl", "evil", "t;rm", "bad;task"):
                    self.assertNotIn(forbidden, sent_text)
                    self.assertNotIn(forbidden, inbox_text)
                self.assertIn("unknown#unknown", sent_text)
                self.assertIn("unknown#unknown", inbox_text)
                self.assertEqual(len(rr["worker_stuck"]["notified"]), 1)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_ha_inbox_symlink_missing_and_no_trailing_newline(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port, with_ha_inbox=False)
                old_ms = int((now - timedelta(minutes=20)).timestamp() * 1000)
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map)

                # 1. Missing HA-inbox: MUST NOT create it
                r0 = self._run(cfg, root, now, vols, services, hc_cmd)
                self.assertTrue(r0["worker_stuck"]["notified"][0]["ha_inbox_status"].startswith("failed:"))
                self.assertFalse(ha_inbox.exists())

                # 2. Symlink HA-inbox: MUST refuse and leave target untouched
                target = root / "real-target.md"
                target.write_text("# Target\n", encoding="utf-8")
                os.symlink(str(target), str(ha_inbox))
                r1 = self._run(cfg, root, now + timedelta(minutes=15), vols, services, hc_cmd)
                self.assertTrue(r1["worker_stuck"]["notified"][0]["ha_inbox_status"].startswith("failed:"))
                self.assertEqual(target.read_text(encoding="utf-8"), "# Target\n")
                ha_inbox.unlink()

                # 3. Regular file WITHOUT trailing newline: MUST prepend \n before line
                ha_inbox.write_text("- existing entry without newline", encoding="utf-8")
                r2 = self._run(cfg, root, now + timedelta(minutes=30), vols, services, hc_cmd)
                self.assertEqual(r2["worker_stuck"]["notified"][0]["ha_inbox_status"], "appended")
                lines = ha_inbox.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), 2)
                self.assertEqual(lines[0], "- existing entry without newline")
                self.assertTrue(lines[1].startswith("- 2026-12-11 21:30｜prod-watch（自動）｜jcv-ops#11 t1｜"))
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_hc_verb_whitelist(self):
        for valid in (
            ["ls", "--json"],
            ["get", "t1j4", "--json"],
            ["get", "mac-mini/t1j4", "--json"],
            ["send", "t8", "[prod-watch 自動通知] hello"],
            ["server", "status", "--json"],
        ):
            PW.validate_hc_command(valid)

        for invalid in (
            [],
            ["keys", "t1", "enter"],
            ["interrupt", "t1"],
            ["kill", "t1"],
            ["rm", "t1"],
            ["run", "echo", "hi"],
            ["exec", "id"],
            ["server", "stop"],
            ["server", "start"],
            ["server", "restart"],
            ["send", "t8", "--force"],
            ["send", "--force", "t8", "hi"],
            ["send", "t8", "line1\nline2"],
            ["get", "--all", "--json"],
            ["get", "../t8", "--json"],
            ["ls", "--all", "--json"],
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {invalid}"):
                PW.validate_hc_command(invalid)

    def test_real_unix_socket_probe_prevents_hc_autostart_and_prunes_state(self):
        gw_srv, _ = start_gateway_server()
        # Use short path under /tmp for AF_UNIX 104-byte macOS limit, cleaned up by TemporaryDirectory.
        with tempfile.TemporaryDirectory(prefix="pw-sock-", dir="/tmp") as sock_dir:
            sock_path = Path(sock_dir) / "hc.sock"
            try:
                with _isolated_temp_dir() as tmp:
                    root = Path(tmp)
                    now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                    cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                    cfg["worker_stuck"]["hc_socket"] = str(sock_path)
                    # Real executable script that fails loudly if invoked when core isn't running
                    marker = root / "hc-invoked.flag"
                    fake_exec = root / "real-exec-hc"
                    fake_exec.write_text(
                        f"#!/bin/sh\ntouch '{marker}'\nprintf '{{\"hidden_finished\":0,\"terminals\":[]}}\\n'\n",
                        encoding="utf-8",
                    )
                    os.chmod(str(fake_exec), 0o755)
                    cfg["worker_stuck"]["hc_bin"] = str(fake_exec)

                    # 1. Socket absent -> MUST NOT invoke fake_exec at all
                    r0 = PW.run_once(
                        cfg,
                        now=now,
                        uid=501,
                        run_cmd=make_fake_launchctl(services),
                        statvfs_fn=lambda p: vols[str(p)],
                        ismount_fn=lambda p: True,
                        exists_fn=lambda p: True,
                        osascript_sender=lambda t, b: True,
                        sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                    )
                    self.assertFalse(r0["worker_stuck"]["core_running"])
                    self.assertFalse(r0["worker_stuck"]["incomplete"])
                    self.assertFalse(marker.exists())

                    # 2. Listening AF_UNIX socket -> invokes fake_exec, writes 0600 state, prunes stale resolved events
                    state_file = root / "state" / "worker-stuck-state.json"
                    old_state = {
                        "schema": PW.WORKER_STUCK_STATE_SCHEMA,
                        "updated_at_utc": PW.format_iso_utc(now - timedelta(hours=1)),
                        "consecutive_failures": 0,
                        "events": {
                            "t_old:123": {"address": "t_old", "status_ms": 123, "last_seen_utc": PW.format_iso_utc(now - timedelta(hours=1))}
                        },
                    }
                    PW.save_worker_stuck_state(state_file, old_state)

                    srv_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    srv_sock.bind(str(sock_path))
                    srv_sock.listen(1)
                    try:
                        r1 = PW.run_once(
                            cfg,
                            now=now + timedelta(minutes=15),
                            uid=501,
                            run_cmd=make_fake_launchctl(services),
                            statvfs_fn=lambda p: vols[str(p)],
                            ismount_fn=lambda p: True,
                            exists_fn=lambda p: True,
                            osascript_sender=lambda t, b: True,
                            sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                        )
                    finally:
                        srv_sock.close()

                    self.assertTrue(r1["worker_stuck"]["core_running"])
                    self.assertFalse(r1["worker_stuck"]["incomplete"])
                    self.assertTrue(marker.exists())
                    mode = stat.S_IMODE(state_file.stat().st_mode)
                    self.assertEqual(mode, 0o600)
                    saved = json.loads(state_file.read_text(encoding="utf-8"))
                    self.assertEqual(saved["events"], {})
                    pw_state = json.loads((root / "state" / "prod-watch-state.json").read_text(encoding="utf-8"))
                    self.assertEqual(
                        set(pw_state.keys()),
                        {"schema", "updated_at_utc", "active_issues", "pending_recoveries", "keepalive_runs"},
                    )
            finally:
                gw_srv.shutdown()
                gw_srv.server_close()

    def test_total_180s_budget_stops_remaining_work(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                old_ms = int((now - timedelta(minutes=20)).timestamp() * 1000)
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t2", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#1"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    "t2": {"address": "t2", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#2"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 1000},
                }
                # Advance monotonic past 30s detect budget after first get
                ticks = iter([0.0, 1.0, 2.0, 35.0, 35.0, 35.0])
                hc_cmd = self._make_fake_hc(ls_data, get_map)
                res = self._run(cfg, root, now, vols, services, hc_cmd, monotonic_fn=lambda: next(ticks, 35.0))
                self.assertTrue(res["worker_stuck"]["incomplete"])
                self.assertIn("detect_budget_exceeded", res["worker_stuck"]["errors"])
                self.assertEqual(res["worker_stuck"]["candidates_checked"], 1)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_gone_parent_not_found_4_rounds_no_check_failed_and_vanished_candidate_skipped(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                t0 = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, t0, gw_port=gw_srv.server_port)
                old_ms = int((t0 - timedelta(minutes=20)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t_vanished", "agent": "codex", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_gone_parent"},
                ]
                get_map = {
                    # t_vanished and t_gone_parent intentionally missing -> exit 3 not_found
                    "t1": {"address": "t1", "state": "live", "parent": "t_gone_parent", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)

                for i in range(4):
                    res = self._run(cfg, root, t0 + timedelta(minutes=15 * i), vols, services, hc_cmd)
                    self.assertFalse(res["worker_stuck"]["incomplete"])
                    self.assertEqual(res["worker_stuck"]["consecutive_failures"], 0)
                    self.assertEqual(res["issues"], [])

                self.assertFalse(any(c[0][0] == "send" for c in calls))
                inbox_lines = [ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
                self.assertEqual(len(inbox_lines), 1)
                self.assertIn("找不到主控", inbox_lines[0])
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_recheck_before_send_catches_coord_becoming_zsh_and_worker_unblocking(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                (root / "runtime.env").write_text(
                    "TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN=111:AAA\nTELEGRAM_CHAT_ID=123\n",
                    encoding="utf-8",
                )
                old_ms = int((now - timedelta(minutes=20)).timestamp() * 1000)
                calls = []
                # Include a broken launchd service so telegram_sender fires between Phase 1 and Phase 2!
                broken_services = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 2, "last_exit": "75"},
                }
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t2", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    "t2": {"address": "t2", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#12"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 1000},
                }

                def mutate_between_phases(api_base, token, chat_id, text, timeout=10):
                    # Coordinator drops to zsh, and t2 unblocks before Phase 2!
                    get_map["t8"] = {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": None, "foreground": {"name": "zsh", "argv": ["/bin/zsh", "-l"]}}
                    get_map["t2"]["status"] = {"app": "antigravity", "state": "working"}
                    return {"ok": True, "status": 200}

                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)
                res = self._run(cfg, root, now, vols, broken_services, hc_cmd, telegram_sender=mutate_between_phases)
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                inbox_lines = [ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
                self.assertEqual(len(inbox_lines), 1)
                self.assertIn("jcv-ops#11 t1", inbox_lines[0])
                self.assertIn("找不到主控", inbox_lines[0])
                self.assertEqual(len(res["worker_stuck"]["notified"]), 1)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_fail_then_timeout_updates_ha_inbox_with_uncertain(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                t0 = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, t0, gw_port=gw_srv.server_port)
                old_ms = int((t0 - timedelta(minutes=20)).timestamp() * 1000)
                send_mode = {"mode": "fail"}
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }

                def send_behavior(addr, text):
                    if send_mode["mode"] == "fail":
                        return (1, "", "err")
                    if send_mode["mode"] == "timeout":
                        raise subprocess.TimeoutExpired(["hc", "send"], 90)
                    return (0, '{"turn":1}', "")

                hc_cmd = self._make_fake_hc(ls_data, get_map, send_behavior=send_behavior, calls_log=calls)

                # Round 1: send fails -> HA-inbox logs failure
                r0 = self._run(cfg, root, t0, vols, services, hc_cmd)
                self.assertEqual(r0["worker_stuck"]["notified"][0]["coordinator_status"], "failed")
                self.assertEqual(r0["worker_stuck"]["notified"][0]["ha_inbox_status"], "appended")

                # Round 2: send times out -> uncertain AND HA-inbox gets an update line showing 逾時/不確定!
                send_mode["mode"] = "timeout"
                r1 = self._run(cfg, root, t0 + timedelta(minutes=15), vols, services, hc_cmd)
                self.assertEqual(r1["worker_stuck"]["notified"][0]["coordinator_status"], "uncertain")
                self.assertEqual(r1["worker_stuck"]["notified"][0]["ha_inbox_status"], "appended")
                inbox_lines = [ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
                self.assertEqual(len(inbox_lines), 2)
                self.assertIn("失敗", inbox_lines[0])
                self.assertIn("逾時", inbox_lines[1])
                self.assertIn("不確定", inbox_lines[1])

                # Round 3: still blocked -> no duplicate hc send
                sends_after = len([c for c in calls if c[0][0] == "send"])
                send_mode["mode"] = "ok"
                self._run(cfg, root, t0 + timedelta(minutes=30), vols, services, hc_cmd)
                self.assertEqual(len([c for c in calls if c[0][0] == "send"]), sends_after)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_budget_under_90s_defers_send_parent_error_defers_ha_and_repo_without_hash(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                old_ms = int((now - timedelta(minutes=20)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t2", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_err"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    "t2": {"address": "t2", "state": "live", "parent": "t_err", "labels": {"herdr.task": "jcv-ops#2"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 1000},
                    "t_err": subprocess.TimeoutExpired(["hc", "get"], 10),
                }
                # Phase 1 consumes 10s (< 30s detect budget), leaving remaining=80s < 90s in Phase 2
                ticks = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 10.0, 100.0, 100.0, 100.0, 100.0, 100.0])
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)
                res = self._run(cfg, root, now, vols, services, hc_cmd, monotonic_fn=lambda: next(ticks, 100.0))
                ws = res["worker_stuck"]
                self.assertTrue(ws["incomplete"])
                self.assertIn("send_budget_deferred", ws["errors"])
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                by_addr = {item["address"]: item for item in ws["notified"]}
                self.assertEqual(by_addr["t1"]["coordinator_status"], "deferred")
                self.assertEqual(by_addr["t1"]["ha_inbox_status"], "appended")
                self.assertEqual(by_addr["t2"]["ha_inbox_status"], "deferred_parent_error")
                inbox_lines = [ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
                self.assertEqual(len(inbox_lines), 1)
                self.assertIn("jcv-ops#unknown t1", inbox_lines[0])
                self.assertIn("延至下輪", inbox_lines[0])
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_shell_wrapped_claude_coordinator_vs_shells_and_stale_status(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                now = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, now, gw_port=gw_srv.server_port)
                (root / "runtime.env").write_text(
                    "TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN=111:AAA\nTELEGRAM_CHAT_ID=123\n",
                    encoding="utf-8",
                )
                old_ms = int((now - timedelta(minutes=20)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t_script", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_semver", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_direct", "agent": "codex", "state": "live", "status": "idle"},
                    {"address": "t_zsh", "agent": "zsh", "state": "live"},
                    {"address": "t_stale", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_dashc", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_rcfile", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_initfile", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_bash_O", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_emulate", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_fish_C", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_missing_fg", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_bad_fg", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_noname", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_noargv", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_ssh", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_tmux", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_py", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t_nostatus", "agent": "claude-code", "state": "live"},
                    {"address": "w_ok", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_script"},
                    {"address": "w_semver", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_semver"},
                    {"address": "w_direct", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_direct"},
                    {"address": "w_zsh", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_zsh"},
                    {"address": "w_stale", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_stale"},
                    {"address": "w_dashc", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_dashc"},
                    {"address": "w_rcfile", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_rcfile"},
                    {"address": "w_initfile", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_initfile"},
                    {"address": "w_bash_O", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_bash_O"},
                    {"address": "w_emulate", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_emulate"},
                    {"address": "w_fish_C", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_fish_C"},
                    {"address": "w_missing_fg", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_missing_fg"},
                    {"address": "w_bad_fg", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_bad_fg"},
                    {"address": "w_noname", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_noname"},
                    {"address": "w_noargv", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_noargv"},
                    {"address": "w_ssh", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_ssh"},
                    {"address": "w_tmux", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_tmux"},
                    {"address": "w_py", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_py"},
                    {"address": "w_nostatus", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_nostatus"},
                ]
                get_map = {
                    # Allowed shape 1: shell + 2-elem [shell, /abs/path] (real t8-t12)
                    "t_script": {"address": "t_script", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "bash", "argv": ["sh", "/volumes/jcv/podcast.sh"]}},
                    # Allowed shape 2: semver name + argv[0] claude (real t1fy)
                    "t_semver": {"address": "t_semver", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "2.1.340", "argv": ["/opt/bin/claude", "--model", "opus"]}},
                    # Allowed shape 3: claude/codex/agy direct
                    "t_direct": {"address": "t_direct", "state": "live", "parent": None, "labels": {}, "status": {"app": "codex", "state": "idle"}, "foreground": {"name": "codex", "argv": ["codex"]}},
                    # Disallowed shapes
                    "t_zsh": {"address": "t_zsh", "state": "live", "parent": None, "labels": {}, "status": None, "foreground": {"name": "zsh", "argv": ["/bin/zsh", "-l"]}},
                    "t_stale": {"address": "t_stale", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "zsh", "argv": ["/bin/zsh", "-l"]}},
                    "t_dashc": {"address": "t_dashc", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "bash", "argv": ["sh", "-c", "claude"]}},
                    "t_rcfile": {"address": "t_rcfile", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "bash", "argv": ["bash", "--rcfile", "/x/rc"]}},
                    "t_initfile": {"address": "t_initfile", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "bash", "argv": ["bash", "--init-file", "/x/rc", "-i"]}},
                    "t_bash_O": {"address": "t_bash_O", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "bash", "argv": ["bash", "-O", "extglob"]}},
                    "t_emulate": {"address": "t_emulate", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "zsh", "argv": ["zsh", "--emulate", "sh"]}},
                    "t_fish_C": {"address": "t_fish_C", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "fish", "argv": ["fish", "-C", "source x"]}},
                    "t_missing_fg": {"address": "t_missing_fg", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}},
                    "t_bad_fg": {"address": "t_bad_fg", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": "bash"},
                    "t_noname": {"address": "t_noname", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"argv": ["claude"]}},
                    "t_noargv": {"address": "t_noargv", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "bash"}},
                    "t_ssh": {"address": "t_ssh", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "ssh", "argv": ["ssh", "host"]}},
                    "t_tmux": {"address": "t_tmux", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "tmux", "argv": ["tmux"]}},
                    "t_py": {"address": "t_py", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "python3", "argv": ["python3", "/tmp/x.py"]}},
                    "t_nostatus": {"address": "t_nostatus", "state": "live", "parent": None, "labels": {}, "status": None, "foreground": {"name": "bash", "argv": ["sh", "/volumes/jcv/podcast.sh"]}},
                    "w_ok": {"address": "w_ok", "state": "live", "parent": "t_script", "labels": {"herdr.task": "jcv-ops#1"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    "w_semver": {"address": "w_semver", "state": "live", "parent": "t_semver", "labels": {"herdr.task": "jcv-ops#2"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 1},
                    "w_direct": {"address": "w_direct", "state": "live", "parent": "t_direct", "labels": {"herdr.task": "jcv-ops#3"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 2},
                    "w_zsh": {"address": "w_zsh", "state": "live", "parent": "t_zsh", "labels": {"herdr.task": "jcv-ops#4"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 3},
                    "w_stale": {"address": "w_stale", "state": "live", "parent": "t_stale", "labels": {"herdr.task": "jcv-ops#5"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 4},
                    "w_dashc": {"address": "w_dashc", "state": "live", "parent": "t_dashc", "labels": {"herdr.task": "jcv-ops#6"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 5},
                    "w_rcfile": {"address": "w_rcfile", "state": "live", "parent": "t_rcfile", "labels": {"herdr.task": "jcv-ops#7"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 6},
                    "w_initfile": {"address": "w_initfile", "state": "live", "parent": "t_initfile", "labels": {"herdr.task": "jcv-ops#8"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 7},
                    "w_bash_O": {"address": "w_bash_O", "state": "live", "parent": "t_bash_O", "labels": {"herdr.task": "jcv-ops#9"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 8},
                    "w_emulate": {"address": "w_emulate", "state": "live", "parent": "t_emulate", "labels": {"herdr.task": "jcv-ops#10"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 9},
                    "w_fish_C": {"address": "w_fish_C", "state": "live", "parent": "t_fish_C", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 10},
                    "w_missing_fg": {"address": "w_missing_fg", "state": "live", "parent": "t_missing_fg", "labels": {"herdr.task": "jcv-ops#12"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 11},
                    "w_bad_fg": {"address": "w_bad_fg", "state": "live", "parent": "t_bad_fg", "labels": {"herdr.task": "jcv-ops#13"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 12},
                    "w_noname": {"address": "w_noname", "state": "live", "parent": "t_noname", "labels": {"herdr.task": "jcv-ops#14"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 13},
                    "w_noargv": {"address": "w_noargv", "state": "live", "parent": "t_noargv", "labels": {"herdr.task": "jcv-ops#15"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 14},
                    "w_ssh": {"address": "w_ssh", "state": "live", "parent": "t_ssh", "labels": {"herdr.task": "jcv-ops#16"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 15},
                    "w_tmux": {"address": "w_tmux", "state": "live", "parent": "t_tmux", "labels": {"herdr.task": "jcv-ops#17"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 16},
                    "w_py": {"address": "w_py", "state": "live", "parent": "t_py", "labels": {"herdr.task": "jcv-ops#18"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 17},
                    "w_nostatus": {"address": "w_nostatus", "state": "live", "parent": "t_nostatus", "labels": {"herdr.task": "jcv-ops#19"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 18},
                }

                # Also verify strict allowlist helper edge cases
                self.assertEqual(PW._is_allowed_coordinator_foreground({"name": "agy", "argv": ["agy"]}), (True, "ok"))
                self.assertEqual(PW._is_allowed_coordinator_foreground({"name": "2.1.340", "argv": ["/opt/python3"]}), (False, "foreground_unrecognized"))
                self.assertEqual(PW._is_allowed_coordinator_foreground({"name": "bash", "argv": ["bash", "-e", "/tmp/run.sh"]}), (False, "foreground_shell:bash"))
                self.assertEqual(PW._is_allowed_coordinator_foreground({"name": "sh", "argv": ["sh", "rel.sh"]}), (False, "foreground_shell:sh"))

                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)
                res = self._run(cfg, root, now, vols, services, hc_cmd)
                send_calls = [c for c in calls if c[0][0] == "send"]
                self.assertEqual([c[0][1] for c in send_calls], ["t_script", "t_semver", "t_direct"])
                for _, text in [c[0][1:] for c in send_calls]:
                    self.assertNotIn("`", text)

                by_addr = {item["address"]: item for item in res["worker_stuck"]["notified"]}
                for ok_w in ("w_ok", "w_semver", "w_direct"):
                    self.assertEqual(by_addr[ok_w]["coordinator_status"], "sent")
                for bad_worker in (
                    "w_zsh", "w_stale", "w_dashc", "w_rcfile", "w_initfile", "w_bash_O",
                    "w_emulate", "w_fish_C", "w_missing_fg", "w_bad_fg", "w_noname",
                    "w_noargv", "w_ssh", "w_tmux", "w_py", "w_nostatus",
                ):
                    self.assertEqual(by_addr[bad_worker]["coordinator_status"], "no_coordinator")

                # Phase 2 re-check must also run the same wrapper/shell check when t_script drops to zsh -l
                calls.clear()
                get_map["w_ok2"] = {"address": "w_ok2", "state": "live", "parent": "t_script", "labels": {"herdr.task": "jcv-ops#7"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 10}
                ls_data.append({"address": "w_ok2", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t_script"})
                broken_services = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 2, "last_exit": "75"},
                }

                def drop_to_zsh_between_phases(api_base, token, chat_id, text, timeout=10):
                    get_map["t_script"] = {"address": "t_script", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "zsh", "argv": ["/bin/zsh", "-l"]}}
                    return {"ok": True, "status": 200}

                res2 = self._run(cfg, root, now + timedelta(minutes=1), vols, broken_services, hc_cmd, telegram_sender=drop_to_zsh_between_phases)
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                by_addr2 = {item["address"]: item for item in res2["worker_stuck"]["notified"]}
                self.assertEqual(by_addr2["w_ok2"]["coordinator_status"], "no_coordinator")
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_coordinator_blocked_or_error_defers_send_and_backfills_on_recovery(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                t0 = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, t0, gw_port=gw_srv.server_port)
                (root / "runtime.env").write_text(
                    "TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN=111:AAA\nTELEGRAM_CHAT_ID=123\n",
                    encoding="utf-8",
                )
                old_ms = int((t0 - timedelta(minutes=20)).timestamp() * 1000)
                calls = []
                ls_data = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "blocked"},
                    {"address": "t9", "agent": "claude-code", "state": "live", "status": "error"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t2", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t9"},
                ]
                get_map = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "blocked", "kind": "permission"}, "foreground": {"name": "bash", "argv": ["sh", "/volumes/jcv/ops.sh"]}},
                    "t9": {"address": "t9", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "error"}, "foreground": {"name": "bash", "argv": ["sh", "/volumes/jcv/sm.sh"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#11"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    "t2": {"address": "t2", "state": "live", "parent": "t9", "labels": {"herdr.task": "jcv-self-media#2"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 1000},
                }
                hc_cmd = self._make_fake_hc(ls_data, get_map, calls_log=calls)

                # Round 1: t8 is blocked, t9 is error -> MUST NOT send hc send; HA-inbox notes coordinators stopped
                r0 = self._run(cfg, root, t0, vols, services, hc_cmd)
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                by_addr0 = {item["address"]: item for item in r0["worker_stuck"]["notified"]}
                self.assertEqual(by_addr0["t1"]["coordinator_status"], "coordinator_blocked")
                self.assertEqual(by_addr0["t2"]["coordinator_status"], "coordinator_error")
                inbox_lines0 = [ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
                self.assertEqual(len(inbox_lines0), 2)
                self.assertIn("主控 t8 目前也停住了（blocked", inbox_lines0[0])
                self.assertIn("主控 t9 目前也停住了（error", inbox_lines0[1])

                # Round 2: t8 & t9 recover to done -> MUST backfill hc send without duplicating HA-inbox!
                get_map["t8"]["status"] = {"app": "claude-code", "state": "done"}
                get_map["t9"]["status"] = {"app": "claude-code", "state": "working"}
                r1 = self._run(cfg, root, t0 + timedelta(minutes=15), vols, services, hc_cmd)
                send_targets = [c[0][1] for c in calls if c[0][0] == "send"]
                self.assertEqual(send_targets, ["t8", "t9"])
                by_addr1 = {item["address"]: item for item in r1["worker_stuck"]["notified"]}
                self.assertEqual(by_addr1["t1"]["coordinator_status"], "sent")
                self.assertEqual(by_addr1["t1"]["ha_inbox_status"], "already_appended")
                self.assertEqual(by_addr1["t2"]["coordinator_status"], "sent")
                self.assertEqual(by_addr1["t2"]["ha_inbox_status"], "already_appended")
                inbox_lines1 = [ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
                self.assertEqual(len(inbox_lines1), 2)

                # Also verify Phase 2 re-check catches coordinator becoming blocked right before send
                calls.clear()
                get_map["t3"] = {"address": "t3", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#12"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 2000}
                ls_data.append({"address": "t3", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"})
                broken_services = {
                    "tw.jcv.course-site.gateway": {"pid": 100, "list_status": 0, "state": "running", "runs": 1, "print_pid": 100, "last_exit": "0"},
                    "tw.jcv.imap-backup": {"pid": None, "list_status": 75, "state": "not running", "runs": 2, "last_exit": "75"},
                }

                def block_coord_between_phases(api_base, token, chat_id, text, timeout=10):
                    get_map["t8"]["status"] = {"app": "claude-code", "state": "blocked", "kind": "permission"}
                    return {"ok": True, "status": 200}

                r2 = self._run(cfg, root, t0 + timedelta(minutes=30), vols, broken_services, hc_cmd, telegram_sender=block_coord_between_phases)
                self.assertFalse(any(c[0][0] == "send" for c in calls))
                by_addr2 = {item["address"]: item for item in r2["worker_stuck"]["notified"]}
                self.assertEqual(by_addr2["t3"]["coordinator_status"], "coordinator_blocked")
                inbox_lines2 = [ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
                self.assertEqual(len(inbox_lines2), 3)
                self.assertIn("主控 t8 目前也停住了（blocked", inbox_lines2[2])
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()

    def test_r3_regressions_m1_m2_m3_m4_m6_and_fresh_now(self):
        gw_srv, _ = start_gateway_server()
        try:
            with _isolated_temp_dir() as tmp:
                root = Path(tmp)
                t0 = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
                cfg, ha_inbox, vols, services = self._setup_env(root, t0, gw_port=gw_srv.server_port)
                old_ms = int((t0 - timedelta(minutes=20)).timestamp() * 1000)

                # m-1: Round 1 blocked coordinator -> Round 2 parent_fetch_failed must NOT write 找不到主控
                ls_m1 = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "blocked"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_m1 = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "blocked", "kind": "permission"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#1"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }
                hc_m1 = self._make_fake_hc(ls_m1, get_m1)
                self._run(cfg, root, t0, vols, services, hc_m1)
                get_m1["t8"] = subprocess.TimeoutExpired(["hc", "get"], 10)
                r_m1 = self._run(cfg, root, t0 + timedelta(minutes=15), vols, services, hc_m1)
                self.assertEqual(r_m1["worker_stuck"]["notified"][0]["coordinator_status"], "parent_fetch_failed")
                self.assertEqual(r_m1["worker_stuck"]["notified"][0]["ha_inbox_status"], "already_appended")
                self.assertEqual(len([ln for ln in ha_inbox.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]), 1)

                # m-2: Round 1 fail -> Round 2 timeout + HA write fails -> Round 3 retries HA with 逾時/不確定 and NO extra send
                ha_inbox.write_text("# HA Inbox\n", encoding="utf-8")
                (root / "state" / "worker-stuck-state.json").unlink()
                send_mode = {"mode": "fail"}
                calls_m2 = []
                get_m2 = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#2"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                }

                def send_beh(addr, text):
                    if send_mode["mode"] == "fail":
                        return (1, "", "err")
                    if send_mode["mode"] == "timeout":
                        raise subprocess.TimeoutExpired(["hc", "send"], 90)
                    return (0, '{"turn":1}', "")

                hc_m2 = self._make_fake_hc(ls_m1, get_m2, send_behavior=send_beh, calls_log=calls_m2)
                self._run(cfg, root, t0, vols, services, hc_m2)
                send_mode["mode"] = "timeout"
                ha_inbox.unlink()
                r_m2_2 = self._run(cfg, root, t0 + timedelta(minutes=15), vols, services, hc_m2)
                self.assertEqual(r_m2_2["worker_stuck"]["notified"][0]["coordinator_status"], "uncertain")
                self.assertTrue(r_m2_2["worker_stuck"]["notified"][0]["ha_inbox_status"].startswith("failed:"))
                ha_inbox.write_text("# HA Inbox\n", encoding="utf-8")
                sends_before = len([c for c in calls_m2 if c[0][0] == "send"])
                r_m2_3 = self._run(cfg, root, t0 + timedelta(minutes=30), vols, services, hc_m2)
                self.assertEqual(len([c for c in calls_m2 if c[0][0] == "send"]), sends_before)
                self.assertEqual(r_m2_3["worker_stuck"]["notified"][0]["ha_inbox_status"], "appended")
                self.assertIn("逾時", ha_inbox.read_text(encoding="utf-8").splitlines()[-1])

                # m-4: Round 1 send succeeds + HA fails -> Round 2 coord becomes zsh -> HA shows t8, NOT None
                ha_inbox.unlink()
                (root / "state" / "worker-stuck-state.json").unlink()
                send_mode["mode"] = "ok"
                self._run(cfg, root, t0, vols, services, hc_m2)
                ha_inbox.write_text("# HA Inbox\n", encoding="utf-8")
                get_m2["t8"] = {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": None, "foreground": {"name": "zsh", "argv": ["/bin/zsh", "-l"]}}
                self._run(cfg, root, t0 + timedelta(minutes=15), vols, services, hc_m2)
                last_m4 = ha_inbox.read_text(encoding="utf-8").splitlines()[-1]
                self.assertIn("先前已通知主控 t8", last_m4)
                self.assertNotIn("None", last_m4)

                # m-3: Recompute remaining budget right before hc send after Phase 2 hc get eats time
                (root / "state" / "worker-stuck-state.json").unlink()
                get_m2["t8"] = {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}}
                calls_m3 = []
                hc_m3 = self._make_fake_hc(ls_m1, get_m2, calls_log=calls_m3)
                ticks_m3 = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 50.0, 50.0, 51.0, 52.0, 150.0, 150.0, 150.0])
                r_m3 = self._run(cfg, root, t0, vols, services, hc_m3, monotonic_fn=lambda: next(ticks_m3, 150.0))
                self.assertIn("send_budget_deferred", r_m3["worker_stuck"]["errors"])
                self.assertFalse(any(c[0][0] == "send" for c in calls_m3))
                self.assertEqual(r_m3["worker_stuck"]["notified"][0]["coordinator_status"], "deferred")

                # m-6: Mid-loop state_save_failed stops sending subsequent events + fresh now avoids false future_status_ms
                (root / "state" / "worker-stuck-state.json").unlink()
                ls_m6 = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                    {"address": "t2", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_m6 = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#1"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms},
                    "t2": {"address": "t2", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#2"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": old_ms + 1000},
                }
                calls_m6 = []
                hc_m6 = self._make_fake_hc(ls_m6, get_m6, calls_log=calls_m6)
                orig_save = PW.save_worker_stuck_state
                save_calls = {"n": 0}

                def flaky_save(path, st):
                    save_calls["n"] += 1
                    if save_calls["n"] == 2:
                        raise OSError("disk full")
                    return orig_save(path, st)

                with mock.patch.object(PW, "save_worker_stuck_state", side_effect=flaky_save):
                    r_m6 = self._run(cfg, root, t0, vols, services, hc_m6)
                self.assertEqual(len([c for c in calls_m6 if c[0][0] == "send"]), 1)
                self.assertTrue(any(e.startswith("state_save_failed:") for e in r_m6["worker_stuck"]["errors"]))

                # Fresh now=None in run_once handles status_ms created 1s after run_once started
                (root / "state" / "worker-stuck-state.json").unlink()
                t_start = PW.utc_now()
                real_now_ms = int((t_start + timedelta(seconds=1)).timestamp() * 1000)
                ls_fn = [
                    {"address": "t8", "agent": "claude-code", "state": "live", "status": "done"},
                    {"address": "t1", "agent": "antigravity", "state": "live", "status": "blocked", "parent": "t8"},
                ]
                get_fn = {
                    "t8": {"address": "t8", "state": "live", "parent": None, "labels": {}, "status": {"app": "claude-code", "state": "done"}, "foreground": {"name": "claude", "argv": ["claude"]}},
                    "t1": {"address": "t1", "state": "live", "parent": "t8", "labels": {"herdr.task": "jcv-ops#1"}, "status": {"app": "antigravity", "state": "blocked", "kind": "permission"}, "status_ms": real_now_ms},
                }
                utc_seq = iter([t_start, t_start + timedelta(seconds=2), t_start + timedelta(seconds=2)])
                with mock.patch.object(PW, "utc_now", side_effect=lambda: next(utc_seq, t_start + timedelta(seconds=2))):
                    r_fn = PW.run_once(
                        cfg,
                        now=None,
                        check_only=True,
                        uid=501,
                        run_cmd=make_fake_launchctl(services),
                        statvfs_fn=lambda p: vols[str(p)],
                        ismount_fn=lambda p: True,
                        exists_fn=lambda p: True,
                        osascript_sender=lambda t, b: True,
                        sample_caches_fn=lambda now=None, primary_metrics=None: {"at_utc": PW.format_iso_utc(now), "free_bytes": primary_metrics["avail_bytes"]},
                        hc_run_cmd=self._make_fake_hc(ls_fn, get_fn),
                        core_running_fn=lambda sock: ("running", None),
                    )
                self.assertEqual(r_fn["worker_stuck"]["errors"], [])
                self.assertEqual(len(r_fn["worker_stuck"]["below_threshold"]), 1)
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()


class AutoCleanExtraTests(InProcessScanTests):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory(prefix="pw-jo53-")
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve() / "home"
        self.home.mkdir()
        home_env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        home_env.start()
        self.addCleanup(home_env.stop)
        self.now = datetime(2026, 12, 23, 6, tzinfo=timezone.utc)
        self.volume = self.home.parent / "data"
        self.volume.mkdir()
        self.ext_vol = self.home.parent / "jcv-projects"
        self.ext_vol.mkdir()
        self.state = self.home / "state"
        self.receipts = self.home / "logs/auto-clean.jsonl"
        self.ext_receipts = self.home / "logs/auto-clean-jcv-projects.jsonl"
        self.cbm_dir = self.home / ".cache/codebase-memory-mcp"
        self.tmp_dir = self.home / ".cache/tmp"
        self.cbm_dir.mkdir(parents=True)
        self.tmp_dir.mkdir(parents=True)
        self.config = {
            "produce_check": {"enabled": False},
            "band_check": {"bundles": []},
            "feed_offload": False,
            "disk": {
                "volumes": [
                    {"name": "data", "path": str(self.volume)},
                    {"name": "jcv-projects", "path": str(self.ext_vol)},
                ],
            },
            "hygiene": {
                "interval_hours": 6, "max_seconds": 60,
                "auto_clean": {
                    "enabled": True, "dry_run": False, "receipts": str(self.receipts),
                    "trigger": {"volume": "data", "free_below_gib": 15, "stop_at_free_gib": 22},
                    "rules": [{"name": "npm", "path": "~/.npm/cache", "kind": "cache_children", "min_idle_hours": 24}],
                },
            },
        }

    def receipt(self):
        return [json.loads(line) for line in self.receipts.read_text().splitlines()]

    def _ext_group(self, dry_run=False, name="jcv-projects", low=45.0, stop=70.0, receipts=None):
        return {
            "name": name,
            "enabled": True,
            "dry_run": dry_run,
            "max_seconds": 30,
            "trigger": {"volume": "jcv-projects", "free_below_gib": low, "stop_at_free_gib": stop},
            "receipts": str(receipts or self.ext_receipts),
            "rules": [
                {
                    "name": "cbm-old",
                    "kind": "stale_children",
                    "path": str(self.cbm_dir),
                    "min_idle_hours": 168,
                    "include": ["[!_]*.db", "[!_]*.db-*", "[!_]*.db.stage.*"],
                },
                {
                    "name": "worker-tmp-old",
                    "kind": "cache_children",
                    "path": str(self.tmp_dir),
                    "min_idle_hours": 72,
                },
            ],
        }

    def _touch(self, path, age_hours):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 4096)
        ts = (self.now - timedelta(hours=age_hours)).timestamp()
        os.utime(path, (ts, ts), follow_symlinks=False)
        return path

    def _run_both(self, data_free=(30,), ext_free=(30,), now=None, ismount_fn=os.path.ismount):
        seqs = {str(self.volume): iter(data_free), str(self.ext_vol): iter(ext_free)}
        lasts = {str(self.volume): data_free[-1], str(self.ext_vol): ext_free[-1]}

        def statvfs(path):
            val = next(seqs[path], lasts[path])
            if isinstance(val, OSError):
                raise val
            return make_statvfs(avail_gib=val)

        report, issues, next_state, skipped = PW.check_hygiene(
            self.config, self.state, now or self.now,
            statvfs_fn=statvfs, ismount_fn=ismount_fn, monotonic_fn=lambda: 0,
        )
        self.assertFalse(skipped)
        if next_state is not None:
            self.state.mkdir(parents=True, exist_ok=True)
            PW.save_hygiene_state(self.state / "hygiene-state.json", next_state)
        return report, {i["key"]: i for i in issues}

    def test_without_auto_clean_extra_behavior_unchanged(self):
        old = self._touch(self.home / ".npm/cache/old", 48)
        cfg_path = self.home / "legacy.json"
        cfg_path.write_text(json.dumps(self.config), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(PW.main(["--auto-clean-plan", "--config", str(cfg_path)]), 0)
        plan = json.loads(out.getvalue())
        self.assertNotIn("extra", plan)

        report, issues = self._run_both(data_free=(14, 22))
        self.assertNotIn("auto_clean_extra", report)
        self.assertFalse(old.exists())
        self.assertIn("hygiene:auto_clean", issues)
        self.assertNotIn("hygiene:auto_clean:jcv-projects", issues)
        self.assertTrue((self.state / "auto-clean-state.json").exists())
        self.assertEqual(list(self.state.glob("auto-clean-state-*.json")), [])

    def test_extra_group_triggers_stops_and_respects_dry_run_and_plan(self):
        old_db = self._touch(self.cbm_dir / "old-proj.db", 200)
        old_wal = self._touch(self.cbm_dir / "old-proj.db-wal", 200)
        old_stage = self._touch(self.cbm_dir / "live.db.stage.AbC1", 200)
        recent_db = self._touch(self.cbm_dir / "recent.db", 100)
        config_db = self._touch(self.cbm_dir / "_config.db", 500)
        old_tmp = self._touch(self.tmp_dir / "task-old", 100)
        recent_tmp = self._touch(self.tmp_dir / "task-new", 24)

        # dry_run: true and --auto-clean-plan delete nothing
        self.config["hygiene"]["auto_clean_extra"] = [self._ext_group(dry_run=True)]
        cfg_path = self.home / "ext.json"
        cfg_path.write_text(json.dumps(self.config), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out, mock.patch.object(PW, "utc_now", lambda: self.now):
            self.assertEqual(PW.main(["--auto-clean-plan", "--config", str(cfg_path)]), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(len(plan["extra"]), 1)
        planned_paths = {c["path"] for c in plan["extra"][0]["candidates"]}
        self.assertEqual(planned_paths, {str(old_db), str(old_wal), str(old_stage), str(old_tmp)})
        self.assertNotIn(str(config_db), planned_paths)

        report_dry, issues_dry = self._run_both(data_free=(30,), ext_free=(40,))
        self.assertNotIn("hygiene:auto_clean:jcv-projects", issues_dry)
        self.assertEqual(report_dry["auto_clean_extra"][0]["error_count"], 0)
        for p in (old_db, old_wal, old_stage, recent_db, config_db, old_tmp, recent_tmp):
            self.assertTrue(p.exists())
        self.assertTrue(self.ext_receipts.exists())
        self.assertTrue(json.loads(self.ext_receipts.read_text().splitlines()[0])["dry_run"])

        # Above threshold (45 GiB) -> does not trigger
        self.config["hygiene"]["auto_clean_extra"] = [self._ext_group(dry_run=False)]
        self._run_both(data_free=(30,), ext_free=(45,), now=self.now + timedelta(minutes=15))
        self.assertTrue(old_db.exists())
        self.assertTrue(old_tmp.exists())

        # Below 45 GiB -> cleans cbm-old first, stops when free reaches 70 GiB
        _, issues_stop = self._run_both(
            data_free=(30,), ext_free=(40, 50, 60, 70), now=self.now + timedelta(minutes=30),
        )
        self.assertIn("hygiene:auto_clean:jcv-projects", issues_stop)
        self.assertEqual(issues_stop["hygiene:auto_clean:jcv-projects"]["severity"], "info")
        self.assertEqual(sum(not p.exists() for p in (old_db, old_wal, old_stage)), 3)
        self.assertTrue(old_tmp.exists(), "must stop once free reaches 70 GiB")
        self.assertTrue(recent_db.exists())
        self.assertTrue(config_db.exists())
        self.assertTrue(recent_tmp.exists())

    def test_primary_and_extra_isolate_state_receipts_and_cooldowns(self):
        data_old1 = self._touch(self.home / ".npm/cache/d1", 48)
        ext_old1 = self._touch(self.cbm_dir / "e1.db", 200)
        self.config["hygiene"]["auto_clean_extra"] = [self._ext_group(dry_run=False)]

        self._run_both(data_free=(14, 22), ext_free=(30,))
        self.assertFalse(data_old1.exists())
        self.assertFalse(ext_old1.exists())

        # Within 1h cooldown for both; verify separate state files and receipt files exist
        self.assertTrue((self.state / "auto-clean-state.json").exists())
        self.assertTrue((self.state / "auto-clean-state-jcv-projects.json").exists())
        self.assertEqual(len(self.receipt()), 1)
        ext_lines = [json.loads(x) for x in self.ext_receipts.read_text().splitlines()]
        self.assertEqual(len(ext_lines), 1)
        self.assertEqual(ext_lines[0]["rules"][0]["name"], "cbm-old")
        self.assertEqual(self.receipt()[0]["rules"][0]["name"], "npm")

        # Run again 30m later with new extra file: extra's cooldown blocks only extra;
        # after clearing primary state only, primary cleans while extra stays in cooldown.
        data_old2 = self._touch(self.home / ".npm/cache/d2", 48)
        ext_old2 = self._touch(self.cbm_dir / "e2.db", 200)
        (self.state / "auto-clean-state.json").unlink()
        self._run_both(data_free=(14, 22), ext_free=(30, 70), now=self.now + timedelta(minutes=30))
        self.assertFalse(data_old2.exists())
        self.assertTrue(ext_old2.exists())

    def test_error_in_one_group_does_not_block_the_other(self):
        data_old = self._touch(self.home / ".npm/cache/d1", 48)
        ext_old = self._touch(self.cbm_dir / "e1.db", 200)
        self.config["disk"]["volumes"][1]["require_mounted"] = True
        self.config["hygiene"]["auto_clean_extra"] = [
            self._ext_group(dry_run=False),
            self._ext_group(dry_run=False, name="jcv-projects"),  # duplicate name
            "not-a-dict",
        ]
        report, issues = self._run_both(
            data_free=(14, 22), ext_free=(30,), ismount_fn=lambda p: p != str(self.ext_vol),
        )
        self.assertFalse(data_old.exists())
        self.assertTrue(ext_old.exists())
        self.assertIn("hygiene:auto_clean", issues)
        self.assertIn("hygiene:auto_clean_error:jcv-projects", issues)
        self.assertIn("hygiene:auto_clean_config_error:jcv-projects", issues)
        self.assertIn("hygiene:auto_clean_config_error:extra", issues)
        self.assertEqual(len(report["auto_clean_extra"]), 3)

        # Primary statvfs error does not block valid extra group
        self.config["disk"]["volumes"][1]["require_mounted"] = False
        self.config["hygiene"]["auto_clean_extra"] = [self._ext_group(dry_run=False)]
        _, issues2 = self._run_both(
            data_free=(OSError("data stat failed"),),
            ext_free=(30, 70),
            now=self.now + timedelta(hours=2),
        )
        self.assertIn("hygiene:auto_clean_error", issues2)
        self.assertFalse(ext_old.exists())
        self.assertIn("hygiene:auto_clean:jcv-projects", issues2)

    def test_extra_notifications_throttle_bypass_and_recovery(self):
        stamp = PW.format_iso_utc(self.now)
        prior = {
            "active_issues": {
                "hygiene:auto_clean:jcv-projects": {"last_notified_utc": stamp, "last_summary": "cleaned"},
                "hygiene:auto_clean_insufficient:jcv-projects": {"last_notified_utc": stamp, "last_summary": "low"},
            }
        }
        alerts, recs = PW.evaluate_notifications(
            prior,
            [{"key": "hygiene:auto_clean:jcv-projects", "category": "hygiene", "severity": "info", "summary": "cleaned2"}],
            self.now + timedelta(minutes=15), 21600, 86400, {"hygiene:auto_clean:jcv-projects": stamp},
        )
        self.assertEqual([a["key"] for a in alerts], ["hygiene:auto_clean:jcv-projects"])
        self.assertEqual([r["key"] for r in recs], ["hygiene:auto_clean_insufficient:jcv-projects"])
        self.assertIn("解除", recs[0]["summary"])

    def test_auto_clean_allow_narrowed_to_cbm_and_tmp_only(self):
        self.assertIn("/Volumes/JCV-Projects/cache/codebase-memory-mcp", PW.AUTO_CLEAN_ALLOW)
        self.assertIn("/Volumes/JCV-Projects/cache/tmp", PW.AUTO_CLEAN_ALLOW)
        self.assertNotIn("/Volumes/JCV-Projects/cache", PW.AUTO_CLEAN_ALLOW)
        deny = PW._ScanDeny({}, {})
        _, errs = PW._auto_clean_rules(
            {"rules": [
                {"name": "bad-root", "kind": "cache_children", "path": "/Volumes/JCV-Projects/cache", "min_idle_hours": 0},
                {"name": "bad-sib", "kind": "cache_children", "path": "/Volumes/JCV-Projects/cache/other", "min_idle_hours": 0},
            ]},
            deny,
        )
        self.assertEqual(len(errs), 2)
        self.assertTrue(all("allowlist" in e for e in errs))

    def test_default_config_has_jcv_projects_extra_and_unchanged_growth_watch(self):
        cfg = PW.load_config(CONFIG_PATH)
        hygiene = cfg["hygiene"]
        self.assertIn("rules", hygiene["auto_clean"])
        extra = hygiene["auto_clean_extra"]
        self.assertEqual(len(extra), 1)
        ext = extra[0]
        self.assertEqual(ext["name"], "jcv-projects")
        self.assertTrue(ext["dry_run"])
        self.assertEqual(ext["trigger"]["volume"], "jcv-projects")
        self.assertEqual(ext["trigger"]["free_below_gib"], 45.0)
        self.assertEqual(ext["trigger"]["stop_at_free_gib"], 70.0)
        by_name = {r["name"]: r for r in ext["rules"]}
        self.assertEqual(set(by_name), {"cbm-old", "worker-tmp-old"})
        self.assertEqual(by_name["cbm-old"]["kind"], "stale_children")
        self.assertEqual(by_name["cbm-old"]["min_idle_hours"], 168)
        self.assertEqual(by_name["cbm-old"]["path"], "/Volumes/JCV-Projects/cache/codebase-memory-mcp")
        self.assertEqual(by_name["worker-tmp-old"]["kind"], "cache_children")
        self.assertEqual(by_name["worker-tmp-old"]["min_idle_hours"], 72)
        self.assertEqual(by_name["worker-tmp-old"]["path"], "/Volumes/JCV-Projects/cache/tmp")
        for root in hygiene["growth_watch"]["roots"]:
            self.assertFalse(root["path"].startswith("/Volumes/JCV-Projects"))


class BandCheckTests(InProcessScanTests):
    BAND_BYTES = 8 * 1024 * 1024
    TAIPEI = timezone(timedelta(hours=8))

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="jo65-pw-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.bundle_a = self.root / "JCV-Projects.sparsebundle"
        self.bundle_b = self.root / "JCV-Archive.sparsebundle"
        (self.bundle_a / "bands").mkdir(parents=True)
        (self.bundle_b / "bands").mkdir(parents=True)
        self.state_dir = self.root / "state"
        self.env_file = self.root / "runtime.env"
        self.env_file.write_text(
            "TELEGRAM_ALERT_ENABLED=true\n"
            "TELEGRAM_BOT_TOKEN=fake_band_token\n"
            "TELEGRAM_CHAT_ID=-100123\n",
            encoding="utf-8",
        )
        os.chmod(str(self.env_file), 0o600)
        self.sent_messages = []
        self.cfg = make_base_config(self.root, services=[])
        self.cfg["http_checks"] = []
        self.cfg["disk"] = {"volumes": [], "track_caches": False}
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a), str(self.bundle_b)]}

    def _tw(self, day, hour, minute=0):
        return datetime(2026, 12, day, hour, minute, tzinfo=self.TAIPEI)

    def _write_band(self, bundle_dir, name, size=None, zero_tail=0, mtime=None, head_zero=False):
        size = self.BAND_BYTES if size is None else size
        bands_dir = bundle_dir / "bands"
        bands_dir.mkdir(parents=True, exist_ok=True)
        path = bands_dir / name
        with path.open("wb") as handle:
            handle.truncate(size)
            if not head_zero and size > 0 and zero_tail < size:
                handle.seek(0)
                handle.write(b"\x5a")
            if size > 0 and zero_tail < size:
                handle.seek(size - zero_tail - 1)
                handle.write(b"\x5a")
            handle.flush()
            os.fsync(handle.fileno())
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def _fake_tg(self, api_base, token, chat_id, text, timeout=10):
        self.sent_messages.append(text)
        return {"ok": True}

    def _run(self, now, check_only=False, no_notify=False, telegram_sender=None):
        write_healthy_imap(self.root, now)
        return PW.run_once(
            self.cfg,
            now=now,
            check_only=check_only,
            no_notify=no_notify,
            uid=501,
            run_cmd=make_fake_launchctl({}),
            statvfs_fn=lambda p: make_statvfs(200, 100, 100),
            ismount_fn=lambda p: True,
            exists_fn=lambda p: True,
            telegram_sender=telegram_sender or self._fake_tg,
            osascript_sender=lambda t, b: True,
        )

    def _run_bands(self, now, check_only=False, no_notify=False, telegram_sender=None):
        return PW.run_bands_only(
            self.cfg,
            now=now,
            check_only=check_only,
            no_notify=no_notify,
            telegram_sender=telegram_sender or self._fake_tg,
        )

    def _read_bands(self):
        return json.loads((self.state_dir / "bands.json").read_text(encoding="utf-8"))

    def test_baseline_then_new_bad_notifies_once_and_never_repeats(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "1a", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "1b", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_b, "2a", zero_tail=0, mtime=old_mtime)

        r_base = self._run_bands(self._tw(27, 7, 5))
        self.assertTrue(r_base["ok"], r_base)
        self.assertEqual(len(self.sent_messages), 2)
        self.assertIn("外接碟檢查建立基準：JCV-Projects 2 段", self.sent_messages[0])
        self.assertIn("外接碟檢查建立基準：JCV-Archive 1 段", self.sent_messages[1])
        saved = self._read_bands()
        self.assertEqual(saved["bundles"][str(self.bundle_a)]["seen"], ["1a", "1b"])
        self.assertEqual(saved["bundles"][str(self.bundle_a)]["bad"], [])
        self.assertEqual(saved["bundles"][str(self.bundle_b)]["seen"], ["2a"])
        # latest.json is NOT written by bands-only; regular run_once carries band_check report
        self.assertFalse((self.state_dir / "latest.json").exists())
        r_watch = self._run(self._tw(27, 7, 15))
        self.assertTrue(r_watch["ok"], r_watch)
        self.assertEqual(r_watch["issue_count"], 0)
        self.assertEqual(r_watch["issues"], [])
        latest = json.loads((self.state_dir / "latest.json").read_text(encoding="utf-8"))
        self.assertIn("band_check", latest)

        # Day 2: 1 good + 1 bad -> only 1 bad notification, regular ok/issue_count/active_issues untouched
        self._write_band(self.bundle_a, "b0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "b1", zero_tail=16384, mtime=old_mtime)
        r_d2 = self._run_bands(self._tw(28, 7, 5))
        self.assertTrue(r_d2["ok"], r_d2)
        self.assertEqual(len(self.sent_messages), 3)
        self.assertIn("外接碟 JCV-Projects 有 1 段尾巴變成 0，可能有檔案寫壞：b1", self.sent_messages[2])
        self.assertNotIn("b0", self.sent_messages[2])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["told"], ["b1"])
        r_watch2 = self._run(self._tw(28, 7, 15))
        self.assertTrue(r_watch2["ok"])
        self.assertEqual(r_watch2["issue_count"], 0)
        self.assertEqual(r_watch2["issues"], [])
        pw_state = json.loads((self.state_dir / "prod-watch-state.json").read_text(encoding="utf-8"))
        self.assertEqual(pw_state["active_issues"], {})

        # Same day & next day: never repeats, no recovery
        r_same = self._run_bands(self._tw(28, 7, 20))
        r_d3 = self._run_bands(self._tw(29, 7, 5))
        self.assertTrue(r_same["ok"])
        self.assertTrue(r_d3["ok"])
        self.assertEqual(len(self.sent_messages), 3)
        r_watch3 = self._run(self._tw(29, 7, 15))
        self.assertEqual(r_watch3["recoveries_due"], [])

    def test_delivery_failure_retries_and_save_failure_blocks_send(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_b, "a2", zero_tail=0, mtime=old_mtime)
        self._run_bands(self._tw(27, 7, 5))
        self.sent_messages.clear()

        self._write_band(self.bundle_a, "b1", zero_tail=16384, mtime=old_mtime)

        # Save failure must NOT send
        orig_save = PW._save_json_state

        def fail_bands_save(path, state, indent=None):
            if Path(path).name == "bands.json":
                raise OSError(28, "disk full")
            return orig_save(path, state, indent=indent)

        with mock.patch.object(PW, "_save_json_state", side_effect=fail_bands_save):
            r_unwritable = self._run_bands(self._tw(28, 7, 5))
        self.assertFalse(r_unwritable["ok"])
        self.assertIn("state_error", r_unwritable["band_check"])
        self.assertEqual(self.sent_messages, [])

        # Save works, delivery fails -> told stays empty and ok is False
        def fail_tg(api_base, token, chat_id, text, timeout=10):
            return {"ok": False, "error": "network"}

        r_fail_tg = self._run_bands(self._tw(28, 7, 20), telegram_sender=fail_tg)
        self.assertFalse(r_fail_tg["ok"])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["bad"], ["b1"])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["told"], [])

        # m7: same day cached retry (no scan) while save fails must NOT send
        with mock.patch.object(PW, "_save_json_state", side_effect=fail_bands_save), \
             mock.patch.object(PW, "_band_scan", side_effect=AssertionError("should not rescan same day")):
            r_retry_fail = self._run_bands(self._tw(28, 7, 30))
        self.assertFalse(r_retry_fail["ok"])
        self.assertEqual(self.sent_messages, [])

        # Next round delivery succeeds -> told recorded, ok True, subsequent round silent
        r_ok = self._run_bands(self._tw(28, 7, 45))
        self.assertTrue(r_ok["ok"])
        self.assertEqual(len(self.sent_messages), 1)
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["told"], ["b1"])
        self._run_bands(self._tw(28, 8, 0))
        self.assertEqual(len(self.sent_messages), 1)

    def test_bundle_isolation_and_noon_error_once_per_day(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_b, "b0", zero_tail=0, mtime=old_mtime)
        self._run_bands(self._tw(27, 7, 5))
        self.sent_messages.clear()

        self._write_band(self.bundle_a, "a1", zero_tail=16384, mtime=old_mtime)
        orig_scan = PW._band_scan

        def timeout_b(bundle, seen, now, **kwargs):
            if str(bundle) == str(self.bundle_b):
                raise PW._ScanFailed("_band_scan: hard timeout", timed_out=True)
            return orig_scan(bundle, seen, now, **kwargs)

        with mock.patch.object(PW, "_band_scan", side_effect=timeout_b):
            r_am = self._run_bands(self._tw(28, 7, 5))
            self.assertFalse(r_am["ok"])
            self.assertEqual(r_am["band_check"]["bundles"]["JCV-Projects"]["bad_count"], 1)
            self.assertEqual(r_am["band_check"]["bundles"]["JCV-Archive"]["error"], "逾時")
            self.assertEqual(len(self.sent_messages), 1)
            self.assertIn("a1", self.sent_messages[0])
            self.assertFalse(any("沒查成" in m for m in self.sent_messages))

            # After 12:00 -> sends 1 "沒查成" for B, only once per day
            r_noon = self._run_bands(self._tw(28, 12, 5))
            self.assertFalse(r_noon["ok"])
            self.assertEqual(len(self.sent_messages), 2)
            self.assertIn("外接碟檢查今天還沒查成：JCV-Archive", self.sent_messages[1])
            r_noon2 = self._run_bands(self._tw(28, 12, 20))
            self.assertFalse(r_noon2["ok"])
            self.assertEqual(len(self.sent_messages), 2)

    def test_non_hex_ignored_and_state_reloads_cleanly(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "1a", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "copy", zero_tail=16384, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self._run_bands(self._tw(27, 7, 5))
        saved = self._read_bands()
        self.assertEqual(saved["bundles"][str(self.bundle_a)]["seen"], ["1a"])
        state, status = PW._load_band_state(self.state_dir / "bands.json")
        self.assertEqual(status, "ok")
        self.assertEqual(state["bundles"][str(self.bundle_a)]["seen"], ["1a"])

    def test_immature_bands_deferred_to_next_day(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self._run_bands(self._tw(27, 7, 5))
        self.sent_messages.clear()

        self._write_band(self.bundle_a, "c0", size=self.BAND_BYTES - 4096, zero_tail=16384, mtime=old_mtime)
        recent = self._write_band(self.bundle_a, "c1", zero_tail=16384, mtime=self._tw(28, 6, 50).timestamp())
        self._run_bands(self._tw(28, 7, 5))
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["seen"], ["a0"])
        self.assertEqual(self.sent_messages, [])

        self._write_band(self.bundle_a, "c0", size=self.BAND_BYTES, zero_tail=16384, mtime=old_mtime)
        os.utime(recent, (old_mtime, old_mtime))
        self._run_bands(self._tw(29, 7, 5))
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("c0、c1", self.sent_messages[0])

    def test_corrupt_state_renames_to_bad_rebaselines_and_stabilizes(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "bands.json").write_text("{bad json", encoding="utf-8")

        r1 = self._run_bands(self._tw(28, 7, 5))
        self.assertTrue(r1["ok"])
        bad_files = list(self.state_dir.glob("bands.*.bad"))
        self.assertEqual(len(bad_files), 1)
        self.assertEqual(bad_files[0].read_text(encoding="utf-8"), "{bad json")
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("外接碟檢查紀錄壞掉，重新建立基準：JCV-Projects 1 段", self.sent_messages[0])

        # Next round does not re-rename or resend
        r2 = self._run_bands(self._tw(28, 7, 20))
        self.assertTrue(r2["ok"])
        self.assertEqual(len(list(self.state_dir.glob("bands.*.bad"))), 1)
        self.assertEqual(len(self.sent_messages), 1)

    def test_rollback_to_old_version_and_upgrade_back(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self.cfg["hygiene"] = {"repo_roots": [], "temp_roots": [], "throttle_seconds": 86400}
        self._run_bands(self._tw(27, 7, 5))
        self._write_band(self.bundle_a, "b1", zero_tail=16384, mtime=old_mtime)
        self._run_bands(self._tw(28, 7, 5))
        self.assertEqual(len(self.sent_messages), 2)
        self.sent_messages.clear()

        # Simulate old version running against the same state_dir with hygiene enabled (fixed fake bundle + scan guard)
        write_healthy_imap(self.root, self._tw(28, 7, 20))
        cfg_old = dict(self.cfg)
        cfg_old["band_check"] = {"bundles": [str(self.bundle_a)]}
        with mock.patch.object(PW, "_read_band_report", return_value={}), \
             mock.patch.object(PW, "_band_scan", side_effect=AssertionError("must not scan in rollback test")):
            r_old = PW.run_once(
                cfg_old, now=self._tw(28, 7, 20), uid=501, run_cmd=make_fake_launchctl({}),
                statvfs_fn=lambda p: make_statvfs(200, 100, 100), ismount_fn=lambda p: True,
                exists_fn=lambda p: True, telegram_sender=self._fake_tg, osascript_sender=lambda t, b: True,
            )
        self.assertEqual(r_old["recoveries_due"], [])
        self.assertEqual(self.sent_messages, [])

        # Upgrade back with a new bad band c1 during rollback -> b1 not re-sent, c1 caught & sent
        self._write_band(self.bundle_a, "c1", zero_tail=16384, mtime=old_mtime)
        self._run_bands(self._tw(29, 7, 5))
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("c1", self.sent_messages[0])
        self.assertNotIn("b1", self.sent_messages[0])

    def test_check_only_and_no_notify_behavior(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}

        r_chk = self._run_bands(self._tw(27, 7, 5), check_only=True)
        self.assertIn("band_check", r_chk)
        self.assertFalse(self.state_dir.exists())
        self.assertEqual(self.sent_messages, [])

        self._run_bands(self._tw(27, 7, 5), no_notify=True)
        self.assertEqual(self.sent_messages, [])
        self._write_band(self.bundle_a, "b1", zero_tail=16384, mtime=old_mtime)
        self._run_bands(self._tw(28, 7, 5), no_notify=True)
        self.assertEqual(self.sent_messages, [])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["bad"], ["b1"])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["told"], [])

        # First normal run delivers pending notification
        self._run_bands(self._tw(28, 7, 20))
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("b1", self.sent_messages[0])

    def test_band_watch_exception_isolated_from_rest_of_prod_watch(self):
        self.cfg["launchd"] = {
            "restart_delta_threshold": 2,
            "services": [{"label": "tw.jcv.imap-backup", "kind": "scheduled", "group": "imap", "allowed_exit_codes": [0]}],
        }
        now = self._tw(28, 7, 5)
        write_healthy_imap(self.root, now)
        bad_launchctl = make_fake_launchctl({"tw.jcv.imap-backup": {"pid": None, "list_status": 1, "state": "not running", "runs": 1, "last_exit": "1"}})
        cfg_off = dict(self.cfg)
        cfg_off["state_dir"] = str(self.root / "state-off")
        cfg_off["band_check"] = {"bundles": []}
        cfg_boom = dict(self.cfg)
        cfg_boom["state_dir"] = str(self.root / "state-boom")
        msgs_off, msgs_boom = [], []
        r_off = PW.run_once(
            cfg_off, now=now, uid=501, run_cmd=bad_launchctl,
            statvfs_fn=lambda p: make_statvfs(200, 100, 100), ismount_fn=lambda p: True,
            exists_fn=lambda p: True,
            telegram_sender=lambda a, t, c, txt, timeout=10: (msgs_off.append(txt) or {"ok": True}),
            osascript_sender=lambda t, b: True,
        )
        with mock.patch.object(PW, "_read_band_report", side_effect=RuntimeError("boom")):
            r_boom = PW.run_once(
                cfg_boom, now=now, uid=501, run_cmd=bad_launchctl,
                statvfs_fn=lambda p: make_statvfs(200, 100, 100), ismount_fn=lambda p: True,
                exists_fn=lambda p: True,
                telegram_sender=lambda a, t, c, txt, timeout=10: (msgs_boom.append(txt) or {"ok": True}),
                osascript_sender=lambda t, b: True,
            )
        self.assertEqual(r_boom["ok"], r_off["ok"])
        self.assertEqual(r_boom["issue_count"], r_off["issue_count"])
        self.assertEqual(r_boom["issues"], r_off["issues"])
        self.assertEqual(msgs_boom, msgs_off)
        self.assertIn("RuntimeError: boom", r_boom["band_check"]["error"])

    def test_invalid_config_falls_back_to_default_with_report_error(self):
        cfg_bad = dict(self.cfg)
        cfg_bad["band_check"] = {"bundles": "not-a-list"}
        with mock.patch.object(PW, "_band_scan", return_value={"full": [], "zero": [], "unchecked": []}) as scan_mock:
            rep = PW._band_watch(cfg_bad, self.state_dir, self._tw(27, 7, 5), True, False, lambda t: (True, "sent"))
        self.assertIn("config_error", rep)
        self.assertEqual([c.kwargs["bundle"] for c in scan_mock.call_args_list], list(PW.BAND_DEFAULT_BUNDLES))

    def test_m1_real_subprocess_timeout_saves_and_notifies_partial_bad(self):
        import shutil
        rel = self.root / "rel"
        rel.mkdir()
        shutil.copy2(HERE / "prod_watch.py", rel / "prod_watch.py")
        bc_src = (HERE / "band_check.py").read_text(encoding="utf-8")
        bc_hook = (
            "\n_real_pread_exact = _pread_exact\n"
            "_reads = 0\n"
            "def _pread_exact(fd, length, offset):\n"
            "    global _reads\n"
            "    _reads += 1\n"
            "    if _reads >= 2:\n"
            "        time.sleep(10)\n"
            "    return _real_pread_exact(fd, length, offset)\n"
        )
        (rel / "band_check.py").write_text(bc_src + bc_hook, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("rel_pw_m1", str(rel / "prod_watch.py"))
        rel_pw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rel_pw)
        rel_pw.BAND_SCAN_SECONDS = 0.5
        rel_pw.SCAN_GRACE_SECONDS = 0.5

        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        cfg = {"band_check": {"bundles": [str(self.bundle_a)]}}
        sent = []
        dispatch = lambda text: (sent.append(text) or True, "sent")
        rel_pw._band_watch(cfg, self.state_dir, self._tw(27, 7, 5), False, False, dispatch)
        sent.clear()

        self._write_band(self.bundle_a, "aa", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "bb", zero_tail=0, mtime=old_mtime)
        rep1 = rel_pw._band_watch(cfg, self.state_dir, self._tw(28, 7, 5), False, False, dispatch)
        self.assertEqual(rep1["bundles"]["JCV-Projects"]["error"], "逾時")
        self.assertEqual(len(sent), 1)
        self.assertIn("aa", sent[0])
        saved = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(saved["day"], "2026-12-27")
        self.assertIn("aa", saved["seen"])
        self.assertIn("aa", saved["bad"])
        self.assertIn("aa", saved["told"])

        # Next round: aa is NOT re-sent even though bb times out again
        rel_pw._band_watch(cfg, self.state_dir, self._tw(28, 7, 20), False, False, dispatch)
        self.assertEqual(len(sent), 1)

    def test_m1_baseline_save_failure_reverts_in_memory_state(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_b, "b0", zero_tail=0, mtime=old_mtime)
        orig_save = PW._save_json_state
        calls = {"n": 0}

        def fail_first_save(path, state, indent=None):
            if Path(path).name == "bands.json":
                calls["n"] += 1
                if calls["n"] == 1:
                    raise OSError(28, "disk full")
            return orig_save(path, state, indent=indent)

        with mock.patch.object(PW, "_save_json_state", side_effect=fail_first_save):
            r1 = self._run_bands(self._tw(27, 7, 5))
        self.assertFalse(r1["ok"])
        saved1 = self._read_bands()["bundles"]
        self.assertNotIn(str(self.bundle_a), saved1)
        self.assertIn(str(self.bundle_b), saved1)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("JCV-Archive", self.sent_messages[0])

        # Next round: bundle A builds baseline and sends its baseline message
        r2 = self._run_bands(self._tw(27, 7, 20))
        self.assertTrue(r2["ok"])
        saved2 = self._read_bands()["bundles"]
        self.assertIn(str(self.bundle_a), saved2)
        self.assertEqual(len(self.sent_messages), 2)
        self.assertIn("JCV-Projects", self.sent_messages[1])

    def test_m3_state_read_oserror_does_not_rename_or_rebaseline(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self._run_bands(self._tw(27, 7, 5))
        before = (self.state_dir / "bands.json").read_text(encoding="utf-8")
        self.sent_messages.clear()

        orig_read = PW.read_regular_json

        def fail_bands_read(path, max_bytes=2 * 1024 * 1024):
            if Path(path).name == "bands.json":
                raise PermissionError(13, "denied")
            return orig_read(path, max_bytes=max_bytes)

        with mock.patch.object(PW, "read_regular_json", side_effect=fail_bands_read), \
             mock.patch.object(PW, "_band_scan", side_effect=AssertionError("should not scan on read error")):
            r = self._run_bands(self._tw(28, 7, 5))
        self.assertFalse(r["ok"])
        self.assertIn("暫時讀不到", r["band_check"]["error"])
        self.assertEqual(list(self.state_dir.glob("bands.*.bad")), [])
        self.assertEqual((self.state_dir / "bands.json").read_text(encoding="utf-8"), before)
        self.assertEqual(self.sent_messages, [])

        # Next round without error resumes normally
        r_ok = self._run_bands(self._tw(28, 7, 20))
        self.assertTrue(r_ok["ok"])
        self.assertNotIn("error", r_ok["band_check"])
        self.assertEqual(r_ok["band_check"]["bundles"]["JCV-Projects"]["day"], "2026-12-28")

    def test_m6_report_uses_seen_count_consistently(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "a1", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self._run_bands(self._tw(27, 7, 5))

        self._write_band(self.bundle_a, "b0", size=self.BAND_BYTES - 4096, zero_tail=0, mtime=old_mtime)
        r_scan = self._run_bands(self._tw(28, 7, 5))
        r_cached = self._run_bands(self._tw(28, 7, 20))
        for res in (r_scan, r_cached):
            info = res["band_check"]["bundles"]["JCV-Projects"]
            self.assertNotIn("total", info)
            self.assertEqual(info["seen_count"], 2)

    def test_regular_run_once_never_scans_or_writes_bands_json(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        bands_path = self.state_dir / "bands.json"
        doc = {
            "schema": PW.BAND_STATE_SCHEMA,
            "bundles": {
                str(self.bundle_a): {
                    "seen": ["a0", "a1"],
                    "bad": ["b1"],
                    "told": ["b1"],
                    "day": "2026-12-27",
                    "error_day": None,
                    "manual_day": "2026-12-27",
                }
            },
            "pending_error_day": {},
        }
        raw = json.dumps(doc, ensure_ascii=False)
        bands_path.write_text(raw, encoding="utf-8")
        fixed_mtime = self._tw(27, 7, 10).timestamp()
        os.utime(bands_path, (fixed_mtime, fixed_mtime))
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a), str(self.bundle_b)]}

        orig_save = PW._save_json_state

        def forbid_bands_write(path, state, indent=None):
            if Path(path).name == "bands.json":
                raise AssertionError("regular prod-watch must not write bands.json")
            return orig_save(path, state, indent=indent)

        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("regular prod-watch must not scan bands")), \
             mock.patch.object(PW, "_save_json_state", side_effect=forbid_bands_write):
            r_norm = self._run(self._tw(28, 8, 0))
            r_chk = self._run(self._tw(28, 8, 15), check_only=True)

        self.assertEqual(bands_path.read_text(encoding="utf-8"), raw)
        self.assertEqual(bands_path.stat().st_mtime, fixed_mtime)
        self.assertEqual(self.sent_messages, [])
        latest = json.loads((self.state_dir / "latest.json").read_text(encoding="utf-8"))
        for rep in (r_norm["band_check"], r_chk["band_check"], latest["band_check"]):
            self.assertNotIn("error", rep)
            self.assertEqual(
                rep["bundles"]["JCV-Projects"],
                {"seen_count": 2, "bad_count": 1, "natural_count": 0, "day": "2026-12-27", "error": None, "manual_day": "2026-12-27"},
            )
            self.assertEqual(
                rep["bundles"]["JCV-Archive"],
                {"seen_count": 0, "bad_count": 0, "natural_count": 0, "day": None, "error": None},
            )

    def test_regular_run_once_reads_missing_and_corrupt_bands_json_without_side_effects(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("must not scan")):
            r_missing = self._run(self._tw(27, 8, 0))
        self.assertFalse((self.state_dir / "bands.json").exists())
        self.assertNotIn("error", r_missing["band_check"])
        self.assertEqual(
            r_missing["band_check"]["bundles"]["JCV-Projects"],
            {"seen_count": 0, "bad_count": 0, "natural_count": 0, "day": None, "error": None},
        )
        self.assertEqual(self.sent_messages, [])

        bands_path = self.state_dir / "bands.json"
        bands_path.write_text("{corrupt", encoding="utf-8")
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("must not scan")):
            r_corrupt = self._run(self._tw(27, 8, 15))
        self.assertEqual(bands_path.read_text(encoding="utf-8"), "{corrupt")
        self.assertEqual(list(self.state_dir.glob("bands.*.bad")), [])
        self.assertIn("error", r_corrupt["band_check"])
        self.assertEqual(self.sent_messages, [])

    def test_bands_only_cli_lifecycle_and_side_effect_isolation(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_b, "b0", zero_tail=0, mtime=old_mtime)
        cfg_file = self.root / "bands-cli-config.json"
        cli_cfg = json.loads(json.dumps(self.cfg))
        cli_cfg["hygiene"] = {
            "auto_clean": {
                "enabled": True,
                "dry_run": True,
                "max_seconds": 5,
                "trigger": {"volume": "data", "free_below_gib": 99999.0, "stop_at_free_gib": 99999.0},
                "receipts": str(self.state_dir / "auto-clean.jsonl"),
                "rules": [],
            }
        }
        cli_cfg["produce_check"] = {"preflight_enabled": False}
        cli_cfg["worker_stuck"] = {"hc_bin": str(self.root / "missing-hc")}
        cfg_file.write_text(json.dumps(cli_cfg), encoding="utf-8")

        def run_cli(now):
            buf = io.StringIO()
            with mock.patch.object(PW, "_run_scan", _REAL_RUN_SCAN), \
                 mock.patch.object(PW, "utc_now", return_value=now), \
                 mock.patch.object(PW, "send_telegram", side_effect=self._fake_tg), \
                 redirect_stdout(buf):
                rc = PW.main(["--bands-only", "--config", str(cfg_file)])
            return rc, json.loads(buf.getvalue())

        # Day 1: baseline -> exit 0, no unrelated checks called, no unrelated files written
        with mock.patch.object(PW, "_clean_pass", side_effect=AssertionError("no auto_clean")), \
             mock.patch.object(PW, "_clean_extra_passes", side_effect=AssertionError("no extra auto_clean")), \
             mock.patch.object(PW, "check_disk", side_effect=AssertionError("no disk")), \
             mock.patch.object(PW, "check_launchd", side_effect=AssertionError("no launchd")), \
             mock.patch.object(PW, "check_http", side_effect=AssertionError("no http")), \
             mock.patch.object(PW, "check_imap", side_effect=AssertionError("no imap")), \
             mock.patch.object(PW, "detect_worker_stuck", side_effect=AssertionError("no worker_stuck")), \
             mock.patch.object(PW, "_produce_watch", side_effect=AssertionError("no produce_watch")):
            rc_base, out_base = run_cli(self._tw(27, 7, 10))
        self.assertEqual(rc_base, 0, out_base)
        self.assertTrue(out_base["ok"])
        self.assertEqual(len(self.sent_messages), 2)
        for forbidden in (
            "latest.json",
            "samples.jsonl",
            "prod-watch-state.json",
            "hygiene-state.json",
            "worker-stuck-state.json",
            "auto-clean.jsonl",
            "grid.json",
            "produce-state.json",
        ):
            self.assertFalse((self.state_dir / forbidden).exists(), forbidden)

        # Day 2: bad band -> exit 0, sends 1 bad message
        self._write_band(self.bundle_a, "a1", zero_tail=16384, mtime=old_mtime)
        rc_d2, out_d2 = run_cli(self._tw(28, 7, 10))
        self.assertEqual(rc_d2, 0, out_d2)
        self.assertEqual(len(self.sent_messages), 3)
        self.assertIn("a1", self.sent_messages[2])

        # Day 2 second run: no rescan, no resend, exit 0
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("must not rescan same day")):
            rc_d2b, out_d2b = run_cli(self._tw(28, 7, 40))
        self.assertEqual(rc_d2b, 0, out_d2b)
        self.assertEqual(len(self.sent_messages), 3)

        # Day 3: unreadable bundle -> exit 1; sends 1 noon error after 12:00 only once
        missing_bundle = self.root / "JCV-Missing.sparsebundle"
        cli_cfg["band_check"] = {"bundles": [str(self.bundle_a), str(missing_bundle)]}
        cfg_file.write_text(json.dumps(cli_cfg), encoding="utf-8")
        self.sent_messages.clear()
        rc_am, out_am = run_cli(self._tw(29, 7, 10))
        self.assertEqual(rc_am, 1, out_am)
        self.assertFalse(out_am["ok"])
        self.assertEqual(self.sent_messages, [])

        rc_noon, out_noon = run_cli(self._tw(29, 12, 10))
        self.assertEqual(rc_noon, 1, out_noon)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("外接碟檢查今天還沒查成：JCV-Missing", self.sent_messages[0])

        rc_noon2, _ = run_cli(self._tw(29, 12, 20))
        self.assertEqual(rc_noon2, 1)
        self.assertEqual(len(self.sent_messages), 1)

    def test_concurrent_shared_state_dir_isolation(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        r_b1 = self._run_bands(self._tw(27, 7, 10))
        self.assertTrue(r_b1["ok"])
        bands_path = self.state_dir / "bands.json"
        before_bands = bands_path.read_text(encoding="utf-8")

        orig_save = PW._save_json_state

        def forbid_bands_write(path, state, indent=None):
            if Path(path).name == "bands.json":
                raise AssertionError("run_once must not write bands.json")
            return orig_save(path, state, indent=indent)

        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("run_once must not scan")), \
             mock.patch.object(PW, "_save_json_state", side_effect=forbid_bands_write):
            self._run(self._tw(27, 7, 15))
        self.assertEqual(bands_path.read_text(encoding="utf-8"), before_bands)

        latest_before = (self.state_dir / "latest.json").read_text(encoding="utf-8")
        samples_before = (self.state_dir / "samples.jsonl").read_text(encoding="utf-8")
        pw_state_before = (self.state_dir / "prod-watch-state.json").read_text(encoding="utf-8")
        self._write_band(self.bundle_a, "a1", zero_tail=0, mtime=old_mtime)
        r_b2 = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r_b2["ok"])
        self.assertEqual((self.state_dir / "latest.json").read_text(encoding="utf-8"), latest_before)
        self.assertEqual((self.state_dir / "samples.jsonl").read_text(encoding="utf-8"), samples_before)
        self.assertEqual((self.state_dir / "prod-watch-state.json").read_text(encoding="utf-8"), pw_state_before)

    def test_manual_day_preserved_across_reads_and_writes(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        bands_path = self.state_dir / "bands.json"
        bands_path.write_text(
            json.dumps({
                "schema": PW.BAND_STATE_SCHEMA,
                "bundles": {
                    str(self.bundle_a): {
                        "seen": ["a0"],
                        "bad": [],
                        "told": [],
                        "day": "2026-12-27",
                        "error_day": None,
                        "manual_day": "2026-12-27",
                    }
                },
                "pending_error_day": {},
            }),
            encoding="utf-8",
        )

        # Regular run_once reads cleanly with manual_day present and never modifies it
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("should not scan")):
            r_watch = self._run(self._tw(27, 8, 0))
        self.assertEqual(r_watch["band_check"]["bundles"]["JCV-Projects"]["manual_day"], "2026-12-27")
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["manual_day"], "2026-12-27")

        # Next day: auto scan succeeds -> day/told updated, manual_day cleared
        self._write_band(self.bundle_a, "b1", zero_tail=16384, mtime=old_mtime)
        r_next = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r_next["ok"])
        saved = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(saved["day"], "2026-12-28")
        self.assertEqual(saved["told"], ["b1"])
        self.assertNotIn("manual_day", saved)

        # Day after: manual_day set and scan fails after 12:00 -> error_day updated, manual_day preserved
        saved["manual_day"] = "2026-12-29"
        bands_path.write_text(
            json.dumps({"schema": PW.BAND_STATE_SCHEMA, "bundles": {str(self.bundle_a): saved}, "pending_error_day": {}}),
            encoding="utf-8",
        )
        with mock.patch.object(PW, "_band_scan", side_effect=PW._ScanFailed("boom")):
            r_err = self._run_bands(self._tw(29, 12, 10))
        self.assertFalse(r_err["ok"])
        saved_err = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(saved_err["error_day"], "2026-12-29")
        self.assertEqual(saved_err["manual_day"], "2026-12-29")

    def test_manual_day_today_forces_auto_scan_and_clears_on_success(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "b1", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_b, "c0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a), str(self.bundle_b)]}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        bands_path = self.state_dir / "bands.json"
        initial_doc = {
            "schema": PW.BAND_STATE_SCHEMA,
            "bundles": {
                str(self.bundle_a): {
                    "seen": ["a0", "b1"],
                    "bad": ["b1"],
                    "told": ["b1"],
                    "day": "2026-12-27",
                    "error_day": None,
                    "manual_day": "2026-12-27",
                },
                str(self.bundle_b): {
                    "seen": ["c0"],
                    "bad": [],
                    "told": [],
                    "day": "2026-12-27",
                    "error_day": None,
                    "manual_day": "2026-12-27",
                },
            },
            "pending_error_day": {},
        }
        bands_path.write_text(json.dumps(initial_doc), encoding="utf-8")

        # Both bundles have manual_day == day == today -> scans twice, clears manual_day, returns ok, no resend of told bad band
        orig_scan = PW._band_scan
        scanned = []

        def spy_scan(bundle, seen, now, **kwargs):
            scanned.append(str(bundle))
            return orig_scan(bundle, seen, now, **kwargs)

        with mock.patch.object(PW, "_band_scan", side_effect=spy_scan):
            r_first = self._run_bands(self._tw(27, 7, 40))
        self.assertTrue(r_first["ok"], r_first)
        self.assertEqual(scanned, [str(self.bundle_a), str(self.bundle_b)])
        self.assertEqual(self.sent_messages, [])
        saved = self._read_bands()["bundles"]
        self.assertNotIn("manual_day", saved[str(self.bundle_a)])
        self.assertNotIn("manual_day", saved[str(self.bundle_b)])
        self.assertEqual(saved[str(self.bundle_a)]["day"], "2026-12-27")
        self.assertEqual(saved[str(self.bundle_b)]["day"], "2026-12-27")

        # Second run same day does not rescan
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("should not rescan")):
            r_second = self._run_bands(self._tw(27, 8, 10))
        self.assertTrue(r_second["ok"], r_second)
        self.assertEqual(self.sent_messages, [])

        # Timeout on one bundle keeps its manual_day and returns ok=False
        bands_path.write_text(json.dumps(initial_doc), encoding="utf-8")

        def timeout_b(bundle, seen, now, **kwargs):
            if str(bundle) == str(self.bundle_b):
                raise PW._ScanFailed("_band_scan: hard timeout", timed_out=True)
            return orig_scan(bundle, seen, now, **kwargs)

        with mock.patch.object(PW, "_band_scan", side_effect=timeout_b):
            r_partial = self._run_bands(self._tw(27, 8, 40))
        self.assertFalse(r_partial["ok"], r_partial)
        saved_partial = self._read_bands()["bundles"]
        self.assertNotIn("manual_day", saved_partial[str(self.bundle_a)])
        self.assertEqual(saved_partial[str(self.bundle_b)]["manual_day"], "2026-12-27")
        self.assertEqual(self.sent_messages, [])

    def test_bands_only_notify_failure_returns_not_ok(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self._run_bands(self._tw(27, 7, 10))
        self._write_band(self.bundle_a, "b1", zero_tail=16384, mtime=old_mtime)
        r = self._run_bands(
            self._tw(28, 7, 10),
            telegram_sender=lambda a, t, c, txt, timeout=10: {"ok": False, "error": "down"},
        )
        self.assertFalse(r["ok"])
        self.assertIn("notify_error", r["band_check"])

    def test_bands_only_baseline_notify_failure_returns_not_ok(self):
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        fail_tg = lambda a, t, c, txt, timeout=10: {"ok": False, "error": "down"}

        # Fresh baseline with failed notify -> ok=False, notify_error set, baseline still saved
        r_fresh = self._run_bands(self._tw(27, 7, 10), telegram_sender=fail_tg)
        self.assertFalse(r_fresh["ok"], r_fresh)
        self.assertIn("notify_error", r_fresh["band_check"])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["day"], "2026-12-27")

        # Next round same day does not re-baseline and returns ok=True
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("should not rescan")):
            r_next = self._run_bands(self._tw(27, 7, 40), telegram_sender=fail_tg)
        self.assertTrue(r_next["ok"], r_next)
        self.assertNotIn("notify_error", r_next["band_check"])

        # Corrupt state re-baseline with failed notify -> ok=False, notify_error set
        (self.state_dir / "bands.json").write_text("{bad json", encoding="utf-8")
        r_corrupt = self._run_bands(self._tw(28, 7, 10), telegram_sender=fail_tg)
        self.assertFalse(r_corrupt["ok"], r_corrupt)
        self.assertIn("notify_error", r_corrupt["band_check"])

        # no_notify=True on baseline -> ok=True, no notify_error
        (self.state_dir / "bands.json").unlink()
        r_suppressed = self._run_bands(self._tw(28, 7, 40), no_notify=True, telegram_sender=fail_tg)
        self.assertTrue(r_suppressed["ok"], r_suppressed)
        self.assertNotIn("notify_error", r_suppressed["band_check"])

    def test_bands_plist_template_contract(self):
        plist_path = HERE / "local.jcv.prod-watch-bands.plist"
        raw = plist_path.read_text(encoding="utf-8")
        self.assertNotIn("/Users/", raw)
        self.assertNotIn("/Volumes/JCV-Projects/app/", raw)
        self.assertNotIn(".worktrees", raw)
        doc = plistlib.loads(raw.encode("utf-8"))
        self.assertEqual(doc["Label"], "local.jcv.prod-watch-bands")
        self.assertEqual(
            doc["ProgramArguments"],
            [
                "/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14",
                "-I",
                "-B",
                "/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/prod_watch.py",
                "--bands-only",
                "--config",
                "/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json",
            ],
        )
        self.assertEqual(
            doc["StartCalendarInterval"],
            [
                {"Hour": 7, "Minute": 10},
                {"Hour": 7, "Minute": 40},
                {"Hour": 12, "Minute": 10},
            ],
        )
        self.assertIs(doc["RunAtLoad"], False)
        self.assertTrue(doc["StandardOutPath"].startswith("__HOME__/Library/Logs/jiucai-disk-watch/"))
        self.assertTrue(doc["StandardErrorPath"].startswith("__HOME__/Library/Logs/jiucai-disk-watch/"))

    def test_band_scan_seconds_is_90(self):
        self.assertEqual(PW.BAND_SCAN_SECONDS, 90)

    def test_modified_seen_band_alerts_once_and_never_repeats(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        d1 = self._tw(27, 7, 10)
        old_mtime = self._tw(26, 12, 0).timestamp()
        band = self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)

        r1 = self._run_bands(d1)
        self.assertTrue(r1["ok"], r1)
        self.sent_messages.clear()
        s1 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s1["zero"], [])
        self.assertEqual(s1["checked_at"], d1.timestamp() - PW.BAND_MIN_AGE_SECONDS)

        # Modify previously good seen band to zero tail (> checked_at, > 30m before d2)
        d2 = self._tw(28, 7, 10)
        self._write_band(self.bundle_a, "a0", zero_tail=16384, mtime=self._tw(27, 15, 0).timestamp())
        r2 = self._run_bands(d2)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("外接碟 JCV-Projects 有 1 段尾巴變成 0，可能有檔案寫壞：a0", self.sent_messages[0])
        s2 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s2["bad"], ["a0"])
        self.assertEqual(s2["told"], ["a0"])
        self.assertEqual(s2["checked_at"], d2.timestamp() - PW.BAND_MIN_AGE_SECONDS)

        # Day 3: rewritten again with zero tail -> must NOT re-alert
        d3 = self._tw(29, 7, 10)
        os.utime(band, (self._tw(28, 15, 0).timestamp(), self._tw(28, 15, 0).timestamp()))
        r3 = self._run_bands(d3)
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(len(self.sent_messages), 1)

    def test_zero_band_lifecycle_and_recent_edit_deferred(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        d1 = self._tw(27, 7, 10)
        self._write_band(self.bundle_a, "f0", zero_tail=16384, mtime=self._tw(26, 12, 0).timestamp())
        self._write_band(self.bundle_a, "e0", zero_tail=0, mtime=self._tw(26, 12, 0).timestamp())
        r1 = self._run_bands(d1)
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["zero"], ["f0"])
        self.sent_messages.clear()

        # Day 2: f0 rewritten still zero (silent, stays in zero);
        # e0 rewritten to zero only 10 min before d2 (skipped on d2).
        d2 = self._tw(28, 7, 10)
        self._write_band(self.bundle_a, "f0", zero_tail=16384, mtime=self._tw(27, 15, 0).timestamp())
        self._write_band(self.bundle_a, "e0", zero_tail=16384, mtime=(d2 - timedelta(minutes=10)).timestamp())
        r2 = self._run_bands(d2)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.sent_messages, [])
        s2 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s2["zero"], ["f0"])
        self.assertEqual(s2["bad"], [])
        self.assertEqual(s2["checked_at"], d2.timestamp() - PW.BAND_MIN_AGE_SECONDS)

        # Day 3: e0 (edited 10m before d2, so mtime > d2 - 30m) IS caught now;
        # f0 becomes non-zero -> removed from zero, no alert.
        d3 = self._tw(29, 7, 10)
        self._write_band(self.bundle_a, "f0", zero_tail=0, mtime=self._tw(28, 15, 0).timestamp())
        r3 = self._run_bands(d3)
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("e0", self.sent_messages[0])
        self.assertNotIn("f0", self.sent_messages[0])
        s3 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s3["zero"], [])
        self.assertEqual(s3["bad"], ["e0"])

        # Day 4: f0 (no longer in zero) becomes zero again -> MUST alert!
        d4 = self._tw(30, 7, 10)
        self._write_band(self.bundle_a, "f0", zero_tail=16384, mtime=self._tw(29, 15, 0).timestamp())
        r4 = self._run_bands(d4)
        self.assertTrue(r4["ok"], r4)
        self.assertEqual(len(self.sent_messages), 2)
        self.assertIn("f0", self.sent_messages[1])

    def test_upgrade_from_old_format_preserves_state_and_catches_new_bad(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "f0", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "b0", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "c0", zero_tail=16384, mtime=old_mtime)

        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "bands.json").write_text(
            json.dumps({
                "schema": PW.BAND_STATE_SCHEMA,
                "bundles": {
                    str(self.bundle_a): {
                        "seen": ["a0", "b0", "f0"],
                        "bad": ["b0"],
                        "told": ["b0"],
                        "day": "2026-12-27",
                        "error_day": None,
                    }
                },
                "pending_error_day": {},
            }),
            encoding="utf-8",
        )

        # Even though day == today, missing zero/checked_at triggers upgrade scan
        now = self._tw(27, 7, 10)
        res = self._run_bands(now)
        self.assertTrue(res["ok"], res)
        self.assertEqual(list(self.state_dir.glob("bands.*.bad")), [])
        # Silent for existing seen zero band f0 and b0; alerts for unseen c0
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("有 1 段尾巴變成 0", self.sent_messages[0])
        self.assertIn("c0", self.sent_messages[0])
        self.assertNotIn("f0", self.sent_messages[0])
        self.assertNotIn("b0", self.sent_messages[0])

        saved = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(saved["seen"], ["a0", "b0", "c0", "f0"])
        self.assertEqual(saved["bad"], ["b0", "c0"])
        self.assertEqual(saved["told"], ["b0", "c0"])
        self.assertEqual(saved["zero"], ["f0"])
        self.assertEqual(saved["checked_at"], now.timestamp() - PW.BAND_MIN_AGE_SECONDS)

    def test_upgrade_timeout_does_not_save_partial_zero_or_checked_at(self):
        import shutil
        rel = self.root / "rel-upg"
        rel.mkdir()
        shutil.copy2(HERE / "prod_watch.py", rel / "prod_watch.py")
        bc_src = (HERE / "band_check.py").read_text(encoding="utf-8")
        bc_hook = (
            "\n_real_read_tail_nocache = _read_tail_nocache\n"
            "_nocache_calls = 0\n"
            "def _read_tail_nocache(bands_fd, bname, start_ts):\n"
            "    global _nocache_calls\n"
            "    _nocache_calls += 1\n"
            "    if _nocache_calls >= 2:\n"
            "        time.sleep(10)\n"
            "    return _real_read_tail_nocache(bands_fd, bname, start_ts)\n"
        )
        (rel / "band_check.py").write_text(bc_src + bc_hook, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("rel_pw_upg_timeout", str(rel / "prod_watch.py"))
        rel_pw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rel_pw)
        rel_pw.BAND_SCAN_SECONDS = 0.5
        rel_pw.SCAN_GRACE_SECONDS = 0.5

        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "01", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "c0", zero_tail=16384, mtime=old_mtime)
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "bands.json").write_text(
            json.dumps({
                "schema": PW.BAND_STATE_SCHEMA,
                "bundles": {
                    str(self.bundle_a): {
                        "seen": ["00", "01"],
                        "bad": [],
                        "told": [],
                        "day": "2026-12-26",
                        "error_day": None,
                    }
                },
                "pending_error_day": {},
            }),
            encoding="utf-8",
        )

        sent = []
        dispatch = lambda text: (sent.append(text) or True, "sent")
        rep = rel_pw._band_watch(self.cfg, self.state_dir, self._tw(27, 7, 10), False, False, dispatch)
        self.assertEqual(rep["bundles"]["JCV-Projects"]["error"], "逾時")
        saved = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertNotIn("zero", saved)
        self.assertNotIn("checked_at", saved)
        self.assertEqual(saved["day"], "2026-12-26")
        # Unseen bad band discovered before timeout was still checkpointed and alerted
        self.assertEqual(saved["bad"], ["c0"])
        self.assertEqual(len(sent), 1)
        self.assertIn("c0", sent[0])

        # Next run retries upgrade and succeeds cleanly without re-alerting c0
        self.sent_messages.clear()
        d_retry = self._tw(27, 7, 40)
        r_retry = self._run_bands(d_retry)
        self.assertTrue(r_retry["ok"], r_retry)
        saved_after = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(saved_after["zero"], ["00", "01"])
        self.assertEqual(saved_after["checked_at"], d_retry.timestamp() - PW.BAND_MIN_AGE_SECONDS)
        self.assertEqual(saved_after["day"], "2026-12-27")
        self.assertEqual(self.sent_messages, [])

    def test_normal_scan_timeout_keeps_old_checked_at_and_rechecks(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        d1 = self._tw(27, 7, 10)
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=self._tw(26, 12, 0).timestamp())
        self._run_bands(d1)
        old_checked_at = self._read_bands()["bundles"][str(self.bundle_a)]["checked_at"]
        self.sent_messages.clear()

        self._write_band(self.bundle_a, "a0", zero_tail=16384, mtime=self._tw(27, 15, 0).timestamp())
        with mock.patch.object(PW, "_band_scan", side_effect=PW._ScanFailed("_band_scan: hard timeout", timed_out=True)):
            r_to = self._run_bands(self._tw(28, 7, 10))
        self.assertFalse(r_to["ok"])
        saved_to = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(saved_to["checked_at"], old_checked_at)
        self.assertEqual(saved_to["day"], "2026-12-27")

        # Next run still sees a0 mtime > old_checked_at and catches it
        r_ok = self._run_bands(self._tw(28, 7, 40))
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("a0", self.sent_messages[0])

    def test_unchecked_band_keeps_checked_at_and_retries(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        d1 = self._tw(27, 7, 10)
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=self._tw(26, 12, 0).timestamp())
        self._run_bands(d1)
        old_checked_at = self._read_bands()["bundles"][str(self.bundle_a)]["checked_at"]
        self.sent_messages.clear()

        self._write_band(self.bundle_a, "a0", zero_tail=16384, mtime=self._tw(27, 15, 0).timestamp())
        fake_unck = {"good": [], "bad": [], "unchecked": [{"band": "a0", "reason": "OSError: EIO"}], "total": 1}
        with mock.patch.object(PW, "_band_scan", return_value=fake_unck):
            r_unck = self._run_bands(self._tw(28, 7, 10))
        self.assertFalse(r_unck["ok"])
        saved_unck = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(saved_unck["checked_at"], old_checked_at)
        self.assertEqual(saved_unck["day"], "2026-12-27")

        # Next run retries a0 and catches the zero tail
        d2 = self._tw(28, 7, 40)
        r_ok = self._run_bands(d2)
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("a0", self.sent_messages[0])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["checked_at"], d2.timestamp() - PW.BAND_MIN_AGE_SECONDS)

    def test_invalid_zero_or_checked_at_types_rebuild_only_those_fields(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "f0", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "b0", zero_tail=16384, mtime=old_mtime)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        bands_path = self.state_dir / "bands.json"

        bad_meta_variants = [
            {"zero": "not-a-list", "checked_at": 100.0},
            {"zero": [123], "checked_at": 100.0},
            {"zero": [], "checked_at": "not-a-number"},
            {"zero": [], "checked_at": True},
            {"zero": [], "checked_at": None},
            {"zero": []},
            {"checked_at": 100.0},
        ]
        now = self._tw(27, 7, 10)
        for idx, extra in enumerate(bad_meta_variants):
            entry = {
                "seen": ["a0", "b0", "f0"],
                "bad": ["b0"],
                "told": ["b0"],
                "day": "2026-12-27",
                "error_day": None,
            }
            entry.update(extra)
            bands_path.write_text(
                json.dumps({"schema": PW.BAND_STATE_SCHEMA, "bundles": {str(self.bundle_a): entry}, "pending_error_day": {}}),
                encoding="utf-8",
            )
            self.sent_messages.clear()
            res = self._run_bands(now)
            self.assertTrue(res["ok"], (idx, extra, res))
            self.assertEqual(self.sent_messages, [], (idx, extra))
            self.assertEqual(list(self.state_dir.glob("bands.*.bad")), [], (idx, extra))
            saved = self._read_bands()["bundles"][str(self.bundle_a)]
            self.assertEqual(saved["seen"], ["a0", "b0", "f0"], (idx, extra))
            self.assertEqual(saved["bad"], ["b0"], (idx, extra))
            self.assertEqual(saved["told"], ["b0"], (idx, extra))
            self.assertEqual(saved["zero"], ["f0"], (idx, extra))
            self.assertEqual(saved["checked_at"], now.timestamp() - PW.BAND_MIN_AGE_SECONDS, (idx, extra))

    def test_noon_alert_fires_when_day_and_manual_day_are_today_and_auto_fails(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "bands.json").write_text(
            json.dumps({
                "schema": PW.BAND_STATE_SCHEMA,
                "bundles": {
                    str(self.bundle_a): {
                        "seen": ["a0"],
                        "zero": [],
                        "bad": [],
                        "told": [],
                        "day": "2026-12-27",
                        "checked_at": self._tw(27, 6, 40).timestamp(),
                        "error_day": None,
                        "manual_day": "2026-12-27",
                    }
                },
                "pending_error_day": {},
            }),
            encoding="utf-8",
        )
        with mock.patch.object(PW, "_band_scan", side_effect=PW._ScanFailed("boom", timed_out=True)):
            r_noon = self._run_bands(self._tw(27, 12, 10))
            self.assertFalse(r_noon["ok"])
            self.assertEqual(len(self.sent_messages), 1)
            self.assertIn("外接碟檢查今天還沒查成：JCV-Projects", self.sent_messages[0])
            saved = self._read_bands()["bundles"][str(self.bundle_a)]
            self.assertEqual(saved["error_day"], "2026-12-27")
            self.assertEqual(saved["manual_day"], "2026-12-27")

            # Same day later: does not resend
            r_noon2 = self._run_bands(self._tw(27, 12, 20))
            self.assertFalse(r_noon2["ok"])
            self.assertEqual(len(self.sent_messages), 1)

    def test_missing_band_check_config_scans_default_bundles(self):
        cfg_no_key = dict(self.cfg)
        cfg_no_key.pop("band_check", None)
        calls = []

        def fake_run_scan(fn, seconds, **kwargs):
            calls.append((fn, seconds, kwargs.get("bundle")))
            return {"full": [], "zero": [], "unchecked": []}

        with mock.patch.object(PW, "_run_scan", side_effect=fake_run_scan):
            rep = PW._band_watch(cfg_no_key, self.state_dir, self._tw(27, 7, 10), True, False, lambda t: (True, "sent"))

        self.assertNotIn("config_error", rep)
        self.assertEqual([c[2] for c in calls], list(PW.BAND_DEFAULT_BUNDLES))
        self.assertEqual([c[1] for c in calls], [90, 90])

    def test_r1_1_upgrade_incomplete_does_not_add_new_good_to_seen(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "aa", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "cc", zero_tail=0, mtime=old_mtime)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "bands.json").write_text(
            json.dumps({
                "schema": PW.BAND_STATE_SCHEMA,
                "bundles": {
                    str(self.bundle_a): {
                        "seen": ["aa"],
                        "bad": [],
                        "told": [],
                        "day": "2026-12-26",
                        "error_day": None,
                    }
                },
                "pending_error_day": {},
            }),
            encoding="utf-8",
        )

        # 07:10 upgrade: unseen cc is non-zero, seen aa hits EIO -> cc must NOT enter seen
        orig_open = os.open

        def fail_open_aa(path, flags, *args, **kwargs):
            if path == "aa":
                raise OSError(5, "EIO")
            return orig_open(path, flags, *args, **kwargs)

        with mock.patch.object(os, "open", side_effect=fail_open_aa):
            r1 = self._run_bands(self._tw(27, 7, 10))
        self.assertFalse(r1["ok"], r1)
        s1 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s1["seen"], ["aa"])
        self.assertNotIn("cc", s1["seen"])
        self.assertNotIn("zero", s1)
        self.assertNotIn("checked_at", s1)
        self.assertEqual(self.sent_messages, [])

        # 07:20 cc is rewritten to zero tail;
        # 07:40 retry upgrade succeeds for aa while cc (< 30m) is skipped
        self._write_band(self.bundle_a, "cc", zero_tail=16384, mtime=self._tw(27, 7, 20).timestamp())
        r2 = self._run_bands(self._tw(27, 7, 40))
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.sent_messages, [])
        s2 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s2["seen"], ["aa"])
        self.assertEqual(s2["zero"], [])
        self.assertEqual(s2["day"], "2026-12-27")

        # 12:10 does not rescan
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("should not rescan at 12:10")):
            r_noon = self._run_bands(self._tw(27, 12, 10))
        self.assertTrue(r_noon["ok"], r_noon)
        self.assertEqual(self.sent_messages, [])

        # Next day 07:10: cc is still unseen and aged -> caught and alerted once
        r3 = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("cc", self.sent_messages[0])
        s3 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s3["bad"], ["cc"])
        self.assertEqual(s3["told"], ["cc"])
        self.assertEqual(s3["zero"], [])

        # Day after next 07:10: no repeat alert
        r4 = self._run_bands(self._tw(29, 7, 10))
        self.assertTrue(r4["ok"], r4)
        self.assertEqual(len(self.sent_messages), 1)

    def test_r1_2a_mid_scan_corrupted_band_fails_round_and_not_added_to_zero(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        d1 = self._tw(27, 7, 10)
        self._write_band(self.bundle_a, "aa", zero_tail=16384, mtime=(d1 + timedelta(seconds=5)).timestamp())
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "bands.json").write_text(
            json.dumps({
                "schema": PW.BAND_STATE_SCHEMA,
                "bundles": {
                    str(self.bundle_a): {
                        "seen": ["aa"],
                        "bad": [],
                        "told": [],
                        "day": "2026-12-26",
                        "error_day": None,
                    }
                },
                "pending_error_day": {},
            }),
            encoding="utf-8",
        )

        r_upg = self._run_bands(d1)
        self.assertFalse(r_upg["ok"], r_upg)
        self.assertIn("掃描途中又被寫過", r_upg["band_check"]["bundles"]["JCV-Projects"]["error"])
        saved = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertNotIn("zero", saved)
        self.assertNotIn("checked_at", saved)
        self.assertEqual(saved["day"], "2026-12-26")

        # Also check fresh baseline rejects a zero-tail band written mid-scan
        (self.state_dir / "bands.json").unlink()
        r_base = self._run_bands(d1)
        self.assertFalse(r_base["ok"], r_base)
        self.assertIn("掃描途中又被寫過", r_base["band_check"]["bundles"]["JCV-Projects"]["error"])
        self.assertFalse((self.state_dir / "bands.json").exists())

    def test_r1_2b_normal_zero_band_written_mid_scan_retries_and_stays_silent(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        d1 = self._tw(27, 7, 10)
        self._write_band(self.bundle_a, "f0", zero_tail=16384, mtime=(d1 + timedelta(seconds=5)).timestamp())
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "bands.json").write_text(
            json.dumps({
                "schema": PW.BAND_STATE_SCHEMA,
                "bundles": {
                    str(self.bundle_a): {
                        "seen": ["f0"],
                        "bad": [],
                        "told": [],
                        "day": "2026-12-26",
                        "error_day": None,
                    }
                },
                "pending_error_day": {},
            }),
            encoding="utf-8",
        )

        # 07:10 fails because f0 was written mid-scan
        r1 = self._run_bands(d1)
        self.assertFalse(r1["ok"], r1)
        self.assertEqual(self.sent_messages, [])
        self.assertNotIn("zero", self._read_bands()["bundles"][str(self.bundle_a)])

        # 07:40 retries upgrade -> f0 recorded in zero, silent
        r2 = self._run_bands(self._tw(27, 7, 40))
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.sent_messages, [])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["zero"], ["f0"])

        # Next day f0 rewritten still zero -> still silent
        self._write_band(self.bundle_a, "f0", zero_tail=16384, mtime=self._tw(27, 15, 0).timestamp())
        r3 = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(self.sent_messages, [])

    def test_r1_3_real_subprocess_timeout_persists_cleared_zero_band(self):
        import shutil
        rel = self.root / "rel-clear-timeout"
        rel.mkdir()
        shutil.copy2(HERE / "prod_watch.py", rel / "prod_watch.py")
        bc_src = (HERE / "band_check.py").read_text(encoding="utf-8")
        bc_hook = (
            "\n_real_pread_exact = _pread_exact\n"
            "_reads = 0\n"
            "def _pread_exact(fd, length, offset):\n"
            "    global _reads\n"
            "    _reads += 1\n"
            "    if _reads >= 2:\n"
            "        time.sleep(10)\n"
            "    return _real_pread_exact(fd, length, offset)\n"
        )
        (rel / "band_check.py").write_text(bc_src + bc_hook, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("rel_pw_clear_timeout", str(rel / "prod_watch.py"))
        rel_pw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rel_pw)
        rel_pw.BAND_SCAN_SECONDS = 0.5
        rel_pw.SCAN_GRACE_SECONDS = 0.5

        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "aa", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "bb", zero_tail=0, mtime=old_mtime)
        d1 = self._tw(27, 7, 10)
        r1 = self._run_bands(d1)
        self.assertTrue(r1["ok"], r1)
        old_checked_at = self._read_bands()["bundles"][str(self.bundle_a)]["checked_at"]
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["zero"], ["aa"])
        self.sent_messages.clear()

        # Day 1 afternoon: aa becomes non-zero, bb rewritten non-zero
        self._write_band(self.bundle_a, "aa", zero_tail=0, mtime=self._tw(27, 15, 0).timestamp())
        self._write_band(self.bundle_a, "bb", zero_tail=0, mtime=self._tw(27, 15, 0).timestamp())

        # Day 2 07:10 (hooked subprocess): aa cleared then bb times out
        sent = []
        dispatch = lambda text: (sent.append(text) or True, "sent")
        rep = rel_pw._band_watch(self.cfg, self.state_dir, self._tw(28, 7, 10), False, False, dispatch)
        self.assertEqual(rep["bundles"]["JCV-Projects"]["error"], "逾時")
        s_to = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s_to["zero"], [])
        self.assertEqual(s_to["checked_at"], old_checked_at)
        self.assertEqual(s_to["day"], "2026-12-27")
        self.assertEqual(sent, [])

        # Day 2 07:20: aa rewritten back to zero tail
        self._write_band(self.bundle_a, "aa", zero_tail=16384, mtime=self._tw(28, 7, 20).timestamp())
        # Day 2 07:40 (normal unhooked): aa skipped (< 30m), bb finishes, day advances
        d2_ok = self._tw(28, 7, 40)
        r2 = self._run_bands(d2_ok)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.sent_messages, [])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["day"], "2026-12-28")

        # Day 3 07:10: aa is aged and no longer in zero -> MUST alert once
        r3 = self._run_bands(self._tw(29, 7, 10))
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("aa", self.sent_messages[0])

    def test_r1_4_day_today_with_yesterday_checked_at_rescans_and_catches_bad(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "aa", zero_tail=16384, mtime=old_mtime)
        d1 = self._tw(27, 7, 10)
        r1 = self._run_bands(d1)
        self.assertTrue(r1["ok"], r1)
        self.sent_messages.clear()

        # Day 1 afternoon: aa becomes non-zero
        self._write_band(self.bundle_a, "aa", zero_tail=0, mtime=self._tw(27, 15, 0).timestamp())
        # Day 2 07:10: simulate old version updating day to today while leaving zero & checked_at at D1
        doc = self._read_bands()
        doc["bundles"][str(self.bundle_a)]["day"] = "2026-12-28"
        (self.state_dir / "bands.json").write_text(json.dumps(doc), encoding="utf-8")

        # Day 2 07:40: new version MUST rescan because checked_at + 1800 is yesterday
        d2 = self._tw(28, 7, 40)
        r2 = self._run_bands(d2)
        self.assertTrue(r2["ok"], r2)
        s2 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s2["zero"], [])
        self.assertEqual(s2["checked_at"], d2.timestamp() - PW.BAND_MIN_AGE_SECONDS)

        # Day 2 08:10: both day and checked_at + 1800 are today -> must NOT scan
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("should not rescan")):
            r2b = self._run_bands(self._tw(28, 8, 10))
        self.assertTrue(r2b["ok"], r2b)

        # Day 2 afternoon: aa becomes zero again -> Day 3 MUST alert
        self._write_band(self.bundle_a, "aa", zero_tail=16384, mtime=self._tw(28, 15, 0).timestamp())
        r3 = self._run_bands(self._tw(29, 7, 10))
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("aa", self.sent_messages[0])

        # Also verify noon alert fires when day == today, checked_at is yesterday, and scan fails
        doc2 = self._read_bands()
        doc2["bundles"][str(self.bundle_a)]["day"] = "2026-12-30"
        doc2["bundles"][str(self.bundle_a)]["error_day"] = None
        (self.state_dir / "bands.json").write_text(json.dumps(doc2), encoding="utf-8")
        self.sent_messages.clear()
        with mock.patch.object(PW, "_band_scan", side_effect=PW._ScanFailed("boom", timed_out=True)):
            r_noon = self._run_bands(self._tw(30, 12, 10))
        self.assertFalse(r_noon["ok"])
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("外接碟檢查今天還沒查成", self.sent_messages[0])

    def test_jo76_table_samples_and_natural_count_summary(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        r1 = self._run_bands(self._tw(27, 7, 10))
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["band_check"]["bundles"]["JCV-Projects"]["natural_count"], 0)
        self.sent_messages.clear()

        # Day 2: add all 4 table samples
        # 112 KiB + next data -> bad
        self._write_band(self.bundle_a, "10", zero_tail=112 * 1024, mtime=old_mtime)
        self._write_band(self.bundle_a, "11", zero_tail=0, mtime=old_mtime)
        # 52 KiB + next head zero -> natural
        self._write_band(self.bundle_a, "20", zero_tail=52 * 1024, mtime=old_mtime)
        self._write_band(self.bundle_a, "21", zero_tail=0, mtime=old_mtime, head_zero=True)
        # 8 KiB + next data -> natural
        self._write_band(self.bundle_a, "30", zero_tail=8 * 1024, mtime=old_mtime)
        self._write_band(self.bundle_a, "31", zero_tail=0, mtime=old_mtime)
        # 256 KiB all zero + next data -> bad
        self._write_band(self.bundle_a, "40", zero_tail=256 * 1024, mtime=old_mtime)
        self._write_band(self.bundle_a, "41", zero_tail=0, mtime=old_mtime)

        r2 = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertEqual(
            self.sent_messages[0],
            "外接碟 JCV-Projects 有 2 段尾巴變成 0，可能有檔案寫壞：10、40。先不要刪原件，叫 t8 查是哪個檔。",
        )
        s2 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s2["bad"], ["10", "40"])
        self.assertEqual(s2["zero"], [])
        self.assertIn("20", s2["seen"])
        self.assertIn("30", s2["seen"])
        self.assertEqual(s2["natural_count"], 2)
        self.assertEqual(r2["band_check"]["bundles"]["JCV-Projects"]["natural_count"], 2)

        # Regular run_once reports natural_count too
        r_watch = self._run(self._tw(28, 8, 0))
        latest = json.loads((self.state_dir / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(r_watch["band_check"]["bundles"]["JCV-Projects"]["natural_count"], 2)
        self.assertEqual(latest["band_check"]["bundles"]["JCV-Projects"]["natural_count"], 2)

    def test_jo76_next_band_zero_head_is_natural(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        self._run_bands(self._tw(27, 7, 10))
        self.sent_messages.clear()

        # 64 KiB (multiple of 16 KiB) + next band head is all zero -> natural (silent, not in bad or zero)
        self._write_band(self.bundle_a, "ff", zero_tail=64 * 1024, mtime=old_mtime)
        self._write_band(self.bundle_a, "100", zero_tail=0, mtime=old_mtime, head_zero=True)
        r2 = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.sent_messages, [])
        s2 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s2["bad"], [])
        self.assertEqual(s2["zero"], [])
        self.assertIn("ff", s2["seen"])
        self.assertEqual(s2["natural_count"], 1)

    def test_jo76_natural_hole_later_corrupted_alerts(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        self._run_bands(self._tw(27, 7, 10))
        self.sent_messages.clear()

        # Day 2: natural hole 10 (8 KiB) + next 11 (data) -> silent, in seen, NOT in zero
        self._write_band(self.bundle_a, "10", zero_tail=8192, mtime=old_mtime)
        self._write_band(self.bundle_a, "11", zero_tail=0, mtime=old_mtime)
        r2 = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.sent_messages, [])
        s2 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertIn("10", s2["seen"])
        self.assertNotIn("10", s2["zero"])
        self.assertIn("10", s2["recheck"])
        self.assertEqual(s2["natural_count"], 1)

        # Day 3: untouched -> dropped from recheck, natural_count 0, still not in zero
        r3 = self._run_bands(self._tw(29, 7, 10))
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(self.sent_messages, [])
        s3 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s3["recheck"], [])
        self.assertEqual(s3["natural_count"], 0)
        self.assertNotIn("10", s3["zero"])

        # Day 4: natural hole 10 rewritten to genuine 16 KiB zero tail -> ALERTS!
        self._write_band(self.bundle_a, "10", zero_tail=16384, mtime=self._tw(29, 15, 0).timestamp())
        r4 = self._run_bands(self._tw(30, 7, 10))
        self.assertTrue(r4["ok"], r4)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("10", self.sent_messages[0])

        # Also: natural hole silently turns bad without mtime change before next day -> caught by recheck!
        self.sent_messages.clear()
        self._write_band(self.bundle_a, "20", zero_tail=8192, mtime=self._tw(30, 6, 0).timestamp())
        self._write_band(self.bundle_a, "21", zero_tail=0, mtime=self._tw(30, 6, 0).timestamp())
        r5 = self._run_bands(self._tw(31, 7, 10))
        self.assertTrue(r5["ok"], r5)
        self.assertEqual(self.sent_messages, [])
        self._write_band(self.bundle_a, "20", zero_tail=16384, mtime=self._tw(30, 6, 0).timestamp())
        r6 = self._run_bands(datetime(2027, 1, 1, 7, 10, tzinfo=self.TAIPEI))
        self.assertTrue(r6["ok"], r6)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("20", self.sent_messages[0])

    def test_jo76_delayed_corruption_recheck_survives_same_day_and_failures(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        self._run_bands(self._tw(27, 7, 10))
        self.sent_messages.clear()

        # Day 2 07:10: new good band b0 -> goes into recheck
        b0_mtime = self._tw(27, 15, 0).timestamp()
        self._write_band(self.bundle_a, "b0", zero_tail=0, mtime=b0_mtime)
        r_d2_am = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r_d2_am["ok"], r_d2_am)
        self.assertEqual(self.sent_messages, [])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["recheck"], ["b0"])

        # After 07:10: overwrite b0 tail to 16 KiB zeros WITHOUT changing mtime
        self._write_band(self.bundle_a, "b0", zero_tail=16384, mtime=b0_mtime)

        # Day 2 07:40 and 12:10: must NOT rescan, must NOT consume recheck, must NOT alert
        with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("must not rescan same day")):
            r_d2_740 = self._run_bands(self._tw(28, 7, 40))
            r_d2_noon = self._run_bands(self._tw(28, 12, 10))
        self.assertTrue(r_d2_740["ok"])
        self.assertTrue(r_d2_noon["ok"])
        self.assertEqual(self.sent_messages, [])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["recheck"], ["b0"])

        # Day 3 07:10 timeout: recheck MUST be preserved
        with mock.patch.object(PW, "_band_scan", side_effect=PW._ScanFailed("hard timeout", timed_out=True)):
            r_d3_to = self._run_bands(self._tw(29, 7, 10))
        self.assertFalse(r_d3_to["ok"])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["recheck"], ["b0"])

        # Day 3 07:40 unchecked error: recheck MUST be preserved
        fake_unck = {"good": [], "bad": [], "natural": [], "recheck": [], "unchecked": [{"band": "b0", "reason": "EIO"}], "total": 2}
        with mock.patch.object(PW, "_band_scan", return_value=fake_unck):
            r_d3_unck = self._run_bands(self._tw(29, 7, 40))
        self.assertFalse(r_d3_unck["ok"])
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["recheck"], ["b0"])

        # Day 3 12:10 succeeds -> b0 rechecked even though mtime unchanged -> ALERTS once, recheck cleared
        r_d3_ok = self._run_bands(self._tw(29, 12, 10))
        self.assertTrue(r_d3_ok["ok"], r_d3_ok)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("b0", self.sent_messages[0])
        s3 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s3["bad"], ["b0"])
        self.assertEqual(s3["recheck"], [])

    def test_jo76_recheck_kept_when_rewritten_and_dropped_when_untouched(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        self._run_bands(self._tw(27, 7, 10))

        # Day 2: new good b0 -> in recheck
        self._write_band(self.bundle_a, "b0", zero_tail=0, mtime=self._tw(27, 15, 0).timestamp())
        self._run_bands(self._tw(28, 7, 10))
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["recheck"], ["b0"])

        # Day 3: b0 rewritten good -> stays in recheck
        self._write_band(self.bundle_a, "b0", zero_tail=0, mtime=self._tw(28, 15, 0).timestamp())
        self._run_bands(self._tw(29, 7, 10))
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["recheck"], ["b0"])

        # Day 4: b0 untouched good -> dropped from recheck
        self._run_bands(self._tw(30, 7, 10))
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["recheck"], [])

        # Day 5: b0 untouched -> NOT scanned at all
        orig_scan = PW._band_scan
        seen_good = []

        def spy_scan(bundle, seen, now, **kwargs):
            res = orig_scan(bundle, seen, now, **kwargs)
            seen_good.extend(res["good"])
            return res

        with mock.patch.object(PW, "_band_scan", side_effect=spy_scan):
            self._run_bands(self._tw(31, 7, 10))
        self.assertEqual(seen_good, [])

    def test_jo76_same_day_manual_day_preserves_recheck(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "b0", zero_tail=0, mtime=old_mtime)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "bands.json").write_text(
            json.dumps({
                "schema": PW.BAND_STATE_SCHEMA,
                "bundles": {
                    str(self.bundle_a): {
                        "seen": ["00", "b0"],
                        "zero": [],
                        "bad": [],
                        "told": [],
                        "recheck": ["b0"],
                        "natural_count": 0,
                        "day": "2026-12-27",
                        "checked_at": self._tw(27, 6, 40).timestamp(),
                        "error_day": None,
                        "manual_day": "2026-12-27",
                    }
                },
                "pending_error_day": {},
            }),
            encoding="utf-8",
        )
        r = self._run_bands(self._tw(27, 7, 40))
        self.assertTrue(r["ok"], r)
        saved = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertNotIn("manual_day", saved)
        self.assertEqual(saved["recheck"], ["b0"])

    def test_jo76_old_state_missing_or_invalid_recheck_and_natural_count(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "a0", zero_tail=0, mtime=old_mtime)
        self._write_band(self.bundle_a, "b0", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "z0", zero_tail=16384, mtime=old_mtime)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        bands_path = self.state_dir / "bands.json"

        variants = [
            {},  # missing both
            {"recheck": "not-a-list", "natural_count": "3"},
            {"recheck": 123, "natural_count": True},
            {"recheck": [1, 2], "natural_count": -1},
            {"recheck": {"a": 1}, "natural_count": None},
            {"recheck": None},
        ]
        for idx, extra in enumerate(variants):
            entry = {
                "seen": ["a0", "b0", "z0"],
                "zero": ["z0"],
                "bad": ["b0"],
                "told": ["b0"],
                "day": "2026-12-27",
                "checked_at": self._tw(27, 6, 40).timestamp(),
                "error_day": None,
            }
            entry.update(extra)
            bands_path.write_text(
                json.dumps({"schema": PW.BAND_STATE_SCHEMA, "bundles": {str(self.bundle_a): entry}, "pending_error_day": {}}),
                encoding="utf-8",
            )
            self.sent_messages.clear()
            # Same day: must load cleanly, no rebuild, no scan, no alerts, natural_count 0
            with mock.patch.object(PW, "_band_scan", side_effect=AssertionError("must not rebuild or rescan")):
                r_same = self._run_bands(self._tw(27, 7, 40))
            self.assertTrue(r_same["ok"], (idx, extra, r_same))
            self.assertEqual(self.sent_messages, [], (idx, extra))
            self.assertEqual(list(self.state_dir.glob("bands.*.bad")), [], (idx, extra))
            self.assertEqual(r_same["band_check"]["bundles"]["JCV-Projects"]["natural_count"], 0, (idx, extra))
            # Next day: preserves bad, told, zero, schema, treats invalid recheck as []
            r_next = self._run_bands(self._tw(28, 7, 10))
            self.assertTrue(r_next["ok"], (idx, extra, r_next))
            self.assertEqual(self.sent_messages, [], (idx, extra))
            doc = self._read_bands()
            self.assertEqual(doc["schema"], PW.BAND_STATE_SCHEMA)
            saved = doc["bundles"][str(self.bundle_a)]
            self.assertEqual(saved["bad"], ["b0"])
            self.assertEqual(saved["told"], ["b0"])
            self.assertEqual(saved["zero"], ["z0"])
            self.assertEqual(saved["recheck"], [])
            self.assertEqual(saved["natural_count"], 0)

    def test_jo76_r1_cross_band_write_does_not_alert_or_enter_bad(self):
        import shutil
        rel = self.root / "rel-r1-cross"
        rel.mkdir()
        shutil.copy2(HERE / "prod_watch.py", rel / "prod_watch.py")
        bc_src = (HERE / "band_check.py").read_text(encoding="utf-8")
        bc_hook = (
            "\n_real_check_next_cold = _check_next_band_head_cold\n"
            "def _check_next_band_head_cold(bands_fd, bname):\n"
            "    if bname == '10':\n"
            "        for name in ('10', '11'):\n"
            "            fd = os.open(name, os.O_WRONLY, dir_fd=bands_fd)\n"
            "            try:\n"
            "                os.pwrite(fd, b'\\x5a', 0)\n"
            "                os.pwrite(fd, b'\\x5a', BAND_BYTES - 1)\n"
            "                os.fsync(fd)\n"
            "            finally:\n"
            "                os.close(fd)\n"
            "    return _real_check_next_cold(bands_fd, bname)\n"
        )
        (rel / "band_check.py").write_text(bc_src + bc_hook, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("rel_pw_r1_cross", str(rel / "prod_watch.py"))
        rel_pw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rel_pw)

        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        r1 = self._run_bands(self._tw(27, 7, 10))
        self.assertTrue(r1["ok"], r1)
        self.sent_messages.clear()

        self._write_band(self.bundle_a, "10", zero_tail=16384, mtime=old_mtime)
        self._write_band(self.bundle_a, "11", zero_tail=0, mtime=old_mtime, head_zero=True)

        sent = []
        dispatch = lambda text: (sent.append(text) or True, "sent")
        rep = rel_pw._band_watch(self.cfg, self.state_dir, self._tw(28, 7, 10), False, False, dispatch)
        self.assertIn("掃描途中又被寫過", rep["bundles"]["JCV-Projects"]["error"])
        self.assertEqual(sent, [])
        saved = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertNotIn("10", saved["bad"])
        self.assertNotIn("10", saved["told"])

    def test_jo76_r1_recheck_temporarily_missing_alerts_when_back(self):
        self.cfg["band_check"] = {"bundles": [str(self.bundle_a)]}
        old_mtime = self._tw(26, 12, 0).timestamp()
        self._write_band(self.bundle_a, "00", zero_tail=0, mtime=old_mtime)
        r1 = self._run_bands(self._tw(27, 7, 10))
        self.assertTrue(r1["ok"], r1)
        self.sent_messages.clear()

        # Day 2: new good band b0 -> in recheck
        b0_mtime = self._tw(27, 15, 0).timestamp()
        b0 = self._write_band(self.bundle_a, "b0", zero_tail=0, mtime=b0_mtime)
        r2 = self._run_bands(self._tw(28, 7, 10))
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self._read_bands()["bundles"][str(self.bundle_a)]["recheck"], ["b0"])

        # Day 3: b0 temporarily disappears during listing -> round succeeds, no alert, b0 stays in recheck
        backup = self.root / "b0.bak"
        os.replace(b0, backup)
        r3 = self._run_bands(self._tw(29, 7, 10))
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(self.sent_messages, [])
        s3 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s3["day"], "2026-12-29")
        self.assertEqual(s3["recheck"], ["b0"])

        # Day 4: b0 comes back with bad 16 KiB zero tail and SAME original mtime -> MUST alert once
        self._write_band(self.bundle_a, "b0", zero_tail=16384, mtime=b0_mtime)
        r4 = self._run_bands(self._tw(30, 7, 10))
        self.assertTrue(r4["ok"], r4)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertIn("b0", self.sent_messages[0])
        s4 = self._read_bands()["bundles"][str(self.bundle_a)]
        self.assertEqual(s4["bad"], ["b0"])
        self.assertEqual(s4["recheck"], [])


class TelegramSplitDispatchTests(unittest.TestCase):
    def _env_ok(self):
        return {
            "status": "ok",
            "enabled": True,
            "missing_keys": [],
            "token": "fake-token",
            "chat_id": "fake-chat",
        }

    def _cfg(self):
        return {"api_base": "https://example.invalid", "timeout_seconds": 5}

    def test_exact_limit_single_part_unchanged_and_cjk_emoji_safe(self):
        unit = "中文告警🚨"
        text = (unit * ((PW.MAX_TELEGRAM_TEXT // len(unit)) + 1))[:PW.MAX_TELEGRAM_TEXT]
        self.assertEqual(len(text), PW.MAX_TELEGRAM_TEXT)
        sent = []

        def fake_sender(api_base, token, chat_id, body, timeout=10):
            sent.append(body)
            return {"ok": True, "status": 200}

        ok, status = PW._dispatch_telegram(self._env_ok(), self._cfg(), text, fake_sender)
        self.assertEqual((ok, status), (True, "sent"))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0], text)

        # Single long line (> MAX_TELEGRAM_TEXT) containing CJK and emoji must split cleanly without bad UTF-8 chars
        long_unit = "中🚨文🔥"
        long_line = (long_unit * ((4500 // len(long_unit)) + 1))[:4500]
        self.assertNotIn("\n", long_line)
        sent.clear()
        ok2, status2 = PW._dispatch_telegram(self._env_ok(), self._cfg(), long_line, fake_sender)
        self.assertEqual((ok2, status2), (True, "sent"))
        self.assertEqual(len(sent), 2)
        for part in sent:
            self.assertLessEqual(len(part), PW.MAX_TELEGRAM_TEXT)
            decoded = part.encode("utf-8").decode("utf-8")
            self.assertEqual(decoded, part)
            self.assertNotIn("\ufffd", part)
        self.assertFalse(sent[0].startswith("（接上一則"))
        self.assertTrue(sent[1].startswith("（接上一則 2/2）\n"))
        rebuilt = sent[0] + sent[1].split("\n", 1)[1]
        self.assertEqual(rebuilt, long_line)

    def test_hundred_alerts_split_and_partial_failure_retries_all_next_round(self):
        issues = [
            PW.make_issue(
                f"svc:item-{i:03d}",
                "test",
                f"服務告警項目編號 {i:03d} 持續異常超過門檻需要巡檢人員確認處理狀態（重複告警紀錄與目前檢查狀態異常，請儘速檢查服務健康度與最近一次執行結果）",
                f"detail-{i:03d}",
            )
            for i in range(100)
        ]
        all_keys = [item["key"] for item in issues]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_base_config(root, api_base="https://example.invalid")
            (root / "runtime.env").write_text(
                "TELEGRAM_ALERT_ENABLED=true\nTELEGRAM_BOT_TOKEN=fake-token\nTELEGRAM_CHAT_ID=fake-chat\n",
                encoding="utf-8",
            )
            state_path = root / "state" / "prod-watch-state.json"
            now = datetime(2026, 12, 31, 1, 0, tzinfo=timezone.utc)
            calls = []
            fail_on_call = [2]

            def fake_sender(api_base, token, chat_id, body, timeout=10):
                calls.append(body)
                if fail_on_call[0] is not None and len(calls) == fail_on_call[0]:
                    return {"ok": False, "error": "NETWORK_ERROR"}
                return {"ok": True, "status": 200}

            def run(ts, current_issues):
                with mock.patch.object(PW, "check_disk", return_value=({"volumes": [], "sample": {}}, current_issues)), \
                     mock.patch.object(PW, "check_launchd", return_value=({}, [], {})), \
                     mock.patch.object(PW, "check_http", return_value=({}, [])), \
                     mock.patch.object(PW, "check_imap", return_value=({}, [])), \
                     mock.patch.object(PW, "_run_scan", side_effect=lambda fn, sec, **kw: fn(**kw)), \
                     mock.patch.object(PW, "check_hygiene", return_value=(None, [], None, [])), \
                     mock.patch.object(PW, "detect_worker_stuck", return_value=None):
                    return PW.run_once(
                        cfg,
                        now=ts,
                        telegram_sender=fake_sender,
                        osascript_sender=lambda t, b: True,
                    )

            # Round 1: second chunk fails -> stops immediately, marks nothing as notified
            r1 = run(now, issues)
            self.assertEqual(r1["telegram"]["alert_status"], "NETWORK_ERROR")
            self.assertEqual(len(calls), 2)
            s1 = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(s1["active_issues"]), 100)
            for k in all_keys:
                self.assertIsNone(s1["active_issues"][k]["last_notified_utc"])
                self.assertEqual(s1["active_issues"][k]["notified_count"], 0)

            # Round 2: all succeed -> resends all 100 items split across >= 3 parts
            calls.clear()
            fail_on_call[0] = None
            r2 = run(now + timedelta(minutes=15), issues)
            self.assertEqual(r2["telegram"]["alert_status"], "sent")
            n2 = len(calls)
            self.assertGreaterEqual(n2, 3)
            self.assertFalse(calls[0].startswith("（接上一則"))
            for idx, part in enumerate(calls, start=1):
                self.assertLessEqual(len(part), PW.MAX_TELEGRAM_TEXT)
                if idx >= 2:
                    self.assertTrue(part.startswith(f"（接上一則 {idx}/{n2}）\n"))
            joined2 = "\n".join(calls)
            for k in all_keys:
                self.assertIn(k, joined2)
            s2 = json.loads(state_path.read_text(encoding="utf-8"))
            for k in all_keys:
                self.assertIsNotNone(s2["active_issues"][k]["last_notified_utc"])
                self.assertEqual(s2["active_issues"][k]["notified_count"], 1)

            # Round 3: all 100 clear -> recovery fails on part 2 -> all 100 kept in pending_recoveries
            calls.clear()
            fail_on_call[0] = 2
            r3 = run(now + timedelta(minutes=30), [])
            self.assertEqual(r3["telegram"]["recovery_status"], "NETWORK_ERROR")
            self.assertEqual(len(calls), 2)
            s3 = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(set(s3["pending_recoveries"].keys()), set(all_keys))

            # Round 4: recovery succeeds -> all 100 recovery keys delivered and pending cleared
            calls.clear()
            fail_on_call[0] = None
            r4 = run(now + timedelta(minutes=45), [])
            self.assertEqual(r4["telegram"]["recovery_status"], "sent")
            self.assertGreaterEqual(len(calls), 3)
            joined4 = "\n".join(calls)
            for k in all_keys:
                self.assertIn(k, joined4)
            s4 = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(s4["pending_recoveries"], {})

    def test_over_five_parts_caps_at_five_with_remaining_line_count_and_counts_as_sent(self):
        lines = [f"- 告警行 {i:03d}：" + ("甲乙丙丁戊己庚辛壬癸" * 9) for i in range(300)]
        text = "\n".join(lines)
        self.assertGreater(len(text), PW.MAX_TELEGRAM_TEXT * 5)
        sent = []

        def fake_sender(api_base, token, chat_id, body, timeout=10):
            sent.append(body)
            return {"ok": True, "status": 200}

        ok, status = PW._dispatch_telegram(self._env_ok(), self._cfg(), text, fake_sender)
        self.assertEqual((ok, status), (True, "sent"))
        self.assertEqual(len(sent), 5)
        emitted_lines = []
        for idx, part in enumerate(sent, start=1):
            self.assertLessEqual(len(part), PW.MAX_TELEGRAM_TEXT)
            part_lines = part.split("\n")
            if idx >= 2:
                self.assertEqual(part_lines[0], f"（接上一則 {idx}/5）")
                part_lines = part_lines[1:]
            else:
                self.assertFalse(part_lines[0].startswith("（接上一則"))
            if idx == 5:
                footer = part_lines.pop()
                emitted_lines.extend(part_lines)
                remaining = len(lines) - len(emitted_lines)
                self.assertGreater(remaining, 0)
                self.assertEqual(footer, f"還有 {remaining} 行沒列出，叫 t8 看巡檢紀錄")
            else:
                emitted_lines.extend(part_lines)
        self.assertEqual(emitted_lines, lines[:len(emitted_lines)])

    def test_dispatch_env_guards_and_send_telegram_last_line_defense(self):
        import inspect
        long_text = "x" * (PW.MAX_TELEGRAM_TEXT + 500)
        called = []

        def fake_sender(api_base, token, chat_id, body, timeout=10):
            called.append(body)
            return {"ok": True, "status": 200}

        cases = [
            ({"status": "missing", "enabled": True, "missing_keys": []}, (False, "env_missing")),
            ({"status": "ok", "enabled": False, "missing_keys": []}, (True, "disabled")),
            ({"status": "ok", "enabled": True, "missing_keys": ["TELEGRAM_BOT_TOKEN"]}, (False, "missing_credentials")),
        ]
        for env, expected in cases:
            self.assertEqual(PW._dispatch_telegram(env, self._cfg(), long_text, fake_sender), expected)
        self.assertEqual(called, [])
        self.assertIn("text[:MAX_TELEGRAM_TEXT]", inspect.getsource(PW.send_telegram))


def _load_ha_pending_module():
    mod_name = "ha_pending_cross_test_mod"
    cached = sys.modules.get(mod_name)
    if cached is not None:
        return cached
    ha_path = HERE.parent / "ha-pending" / "ha_pending.py"
    spec = importlib.util.spec_from_file_location(mod_name, str(ha_path))
    mod = importlib.util.module_from_spec(spec)
    # Register before exec_module so Python 3.9 dataclasses with postponed annotations resolve properly.
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


class ProduceGridPreservationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pw-produce-grid-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.feed_root = self.root / "drive-feed"
        self.deadman_dir = self.root / "deadman-state"
        self.cfg = {
            "produce_check": {
                "enabled": True,
                "drive_feed_root": str(self.feed_root),
                "deadman_state_dir": str(self.deadman_dir),
            }
        }
        self.dispatch = mock.Mock(return_value=(True, "sent"))

    def _make_grid(self, checked_at, air_date="2027-01-03", missing_cell="16", errors=None):
        deadline = (checked_at - timedelta(hours=1)).isoformat()
        produced_at = (checked_at - timedelta(hours=2)).isoformat()
        cells = {}
        for i in range(1, 21):
            key = str(i)
            if key == missing_cell:
                cells[key] = {
                    "name": f"產出{i}",
                    "status": "missing",
                    "produced_at": None,
                    "deadline": deadline,
                    "path": "ep83/published-asr.srt",
                    "reason": "檔案缺漏",
                    "time_source": None,
                    "sha256": None,
                    "bytes": 0,
                }
            else:
                cells[key] = {
                    "name": f"產出{i}",
                    "status": "ok",
                    "produced_at": produced_at,
                    "deadline": deadline,
                    "path": f"ep83/item-{i}.json",
                    "reason": None,
                    "time_source": "content",
                    "sha256": f"{i:064x}",
                    "bytes": 128,
                }
                if key == "14":
                    cells[key]["draft_revision"] = "r1"
                    cells[key]["draft_sha256"] = f"{i:064x}"
        grid = {
            "schema": "jcv.podcast-grid/v1",
            "checked_at": checked_at.isoformat(),
            "episodes": {
                "ep83": {
                    "air_date": air_date,
                    "slot_type": "wed",
                    "cells": cells,
                }
            },
        }
        if errors is not None:
            grid["errors"] = dict(errors)
        return grid

    def _run_good(self, now, grid, state_dir=None, check_only=False, no_notify=False):
        target = self.state if state_dir is None else state_dir
        payload = json.loads(json.dumps(grid))
        with mock.patch.object(PW, "_run_scan", return_value=payload):
            return PW._produce_watch(self.cfg, target, now, check_only, no_notify, self.dispatch)

    def _run_timeout(self, now, state_dir=None, check_only=False, no_notify=False):
        target = self.state if state_dir is None else state_dir
        err = PW._ScanFailed("_produce_scan: hard timeout", timed_out=True)
        with mock.patch.object(PW, "_run_scan", side_effect=err):
            return PW._produce_watch(self.cfg, target, now, check_only, no_notify, self.dispatch)

    def test_produce_grid_preserved_on_timeout_within_45m(self):
        t0 = datetime(2027, 1, 3, 4, 0, tzinfo=PW.TAIPEI_TZ)
        t1 = t0 + timedelta(minutes=10)
        good_grid = self._make_grid(t0)
        self._run_good(t0, good_grid)

        report, _ = self._run_timeout(t1)
        saved = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["episodes"], good_grid["episodes"])
        self.assertEqual(saved["checked_at"], t0.isoformat())
        self.assertEqual(saved["last_attempt_at"], t1.isoformat())
        self.assertEqual(saved["errors"], {"timeout": "逾時"})
        self.assertEqual(report["error"], "逾時")

        # Previous round's errors must be replaced by this round's errors, not merged.
        good_with_err = self._make_grid(t0, errors={"receipt:ep83": "舊錯誤"})
        self._run_good(t0, good_with_err)
        storage_err = PW._ScanFailed("Podcast SSD 或檔案讀取失敗 (OSError)")
        with mock.patch.object(PW, "_run_scan", side_effect=storage_err):
            report2, _ = PW._produce_watch(self.cfg, self.state, t1, False, False, self.dispatch)
        saved2 = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))
        self.assertEqual(saved2["episodes"], good_with_err["episodes"])
        self.assertEqual(saved2["checked_at"], t0.isoformat())
        self.assertEqual(saved2["last_attempt_at"], t1.isoformat())
        self.assertEqual(saved2["errors"], {"storage": "SSD 或 registry 讀取失敗"})
        self.assertEqual(report2["error"], "SSD 或 registry 讀取失敗")

    def test_produce_grid_three_timeouts_kept_within_45m_then_cleared(self):
        t0 = datetime(2027, 1, 3, 4, 0, tzinfo=PW.TAIPEI_TZ)
        good_grid = self._make_grid(t0)
        self._run_good(t0, good_grid)

        for minutes in (15, 30, 45):
            t_curr = t0 + timedelta(minutes=minutes)
            self._run_timeout(t_curr)
            saved = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["episodes"], good_grid["episodes"])
            self.assertEqual(saved["checked_at"], t0.isoformat())
            self.assertEqual(saved["last_attempt_at"], t_curr.isoformat())
            self.assertEqual(saved["errors"], {"timeout": "逾時"})

        t4 = t0 + timedelta(minutes=45, seconds=1)
        self._run_timeout(t4)
        saved_expired = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_expired["episodes"], {})
        self.assertEqual(saved_expired["checked_at"], t4.isoformat())
        self.assertNotIn("last_attempt_at", saved_expired)
        self.assertEqual(saved_expired["errors"], {"timeout": "逾時"})

    def test_produce_grid_invalid_previous_writes_empty_without_crashing(self):
        t1 = datetime(2027, 1, 3, 4, 15, tzinfo=PW.TAIPEI_TZ)
        fresh = self._make_grid(t1 - timedelta(minutes=10))
        empty_ep = json.loads(json.dumps(fresh))
        empty_ep["episodes"] = {}
        future_grid = self._make_grid(t1 + timedelta(minutes=1))
        wrong_schema = json.loads(json.dumps(fresh))
        wrong_schema["schema"] = "other/v1"
        naive_checked = json.loads(json.dumps(fresh))
        naive_checked["checked_at"] = "2027-01-03T04:05:00"

        cases = [
            ("corrupt_json", "{bad json"),
            ("empty_episodes", json.dumps(empty_ep)),
            ("future_checked_at", json.dumps(future_grid)),
            ("wrong_schema", json.dumps(wrong_schema)),
            ("naive_checked_at", json.dumps(naive_checked)),
            ("non_dict_json", "[]"),
        ]
        for label, raw in cases:
            with self.subTest(case=label):
                case_state = self.root / f"state-{label}"
                case_state.mkdir(parents=True, exist_ok=True)
                (case_state / "grid.json").write_text(raw, encoding="utf-8")
                self._run_timeout(t1, state_dir=case_state)
                saved = json.loads((case_state / "grid.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["episodes"], {})
                self.assertEqual(saved["checked_at"], t1.isoformat())
                self.assertNotIn("last_attempt_at", saved)
                self.assertEqual(saved["errors"], {"timeout": "逾時"})

        with self.subTest(case="symlink"):
            sym_state = self.root / "state-symlink"
            sym_state.mkdir(parents=True, exist_ok=True)
            real_target = self.root / "real-grid.json"
            original_raw = json.dumps(fresh, ensure_ascii=False) + "\n"
            real_target.write_text(original_raw, encoding="utf-8")
            link_path = sym_state / "grid.json"
            link_path.symlink_to(real_target)

            self._run_timeout(t1, state_dir=sym_state)
            self.assertFalse(link_path.is_symlink())
            self.assertTrue(link_path.is_file())
            saved = json.loads(link_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["episodes"], {})
            self.assertEqual(saved["checked_at"], t1.isoformat())
            self.assertNotIn("last_attempt_at", saved)
            self.assertEqual(saved["errors"], {"timeout": "逾時"})
            self.assertEqual(real_target.read_text(encoding="utf-8"), original_raw)

    def test_produce_grid_timeout_events_streaks_and_recovery_unchanged(self):
        t0 = datetime(2027, 1, 3, 4, 0, tzinfo=PW.TAIPEI_TZ)
        t1 = t0 + timedelta(minutes=10)
        t_check = t0 + timedelta(minutes=12)
        t2 = t0 + timedelta(minutes=20)
        good_t0 = self._make_grid(t0, missing_cell="16")

        self._run_good(t0, good_t0)
        self.assertEqual(self.dispatch.call_count, 1)
        state_after_good = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state_after_good["sent"], {"ep83:16": "missing"})

        with mock.patch.object(PW, "_produce_events", wraps=PW._produce_events) as spy:
            _, issues = self._run_timeout(t1)
        self.assertEqual(
            spy.call_args.args[0],
            {
                "schema": "jcv.podcast-grid/v1",
                "checked_at": t1.isoformat(),
                "episodes": {},
                "errors": {"timeout": "逾時"},
            },
        )
        self.assertEqual([i["key"] for i in issues], ["produce:checker:timeout"])
        self.assertEqual(self.dispatch.call_count, 1)
        state_after_timeout = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state_after_timeout["checker_streaks"], {"checker:timeout": 1})
        self.assertEqual(state_after_timeout["sent"], {"ep83:16": "missing"})
        grid_after_timeout = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))
        self.assertEqual(grid_after_timeout["episodes"], good_t0["episodes"])

        grid_bytes_before = (self.state / "grid.json").read_bytes()
        state_bytes_before = (self.state / "produce-state.json").read_bytes()
        self._run_timeout(t_check, check_only=True)
        self.assertEqual((self.state / "grid.json").read_bytes(), grid_bytes_before)
        self.assertEqual((self.state / "produce-state.json").read_bytes(), state_bytes_before)

        good_t2 = self._make_grid(t2, missing_cell="16")
        self._run_good(t2, good_t2)
        self.assertEqual(self.dispatch.call_count, 1)
        state_after_recover = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state_after_recover["checker_streaks"], {})
        self.assertEqual(state_after_recover["sent"], {"ep83:16": "missing"})

    def test_produce_grid_success_output_identical_to_previous_behavior(self):
        t0 = datetime(2027, 1, 3, 4, 0, tzinfo=PW.TAIPEI_TZ)
        t1 = t0 + timedelta(minutes=10)
        t2 = t0 + timedelta(minutes=20)
        grid_t0 = self._make_grid(t0)
        grid_t2 = self._make_grid(t2)

        self._run_good(t0, grid_t0)
        self._run_timeout(t1)
        self._run_good(t2, grid_t2)

        baseline_state = self.root / "state-baseline"
        self._run_good(t0, grid_t0, state_dir=baseline_state)
        self._run_good(t2, grid_t2, state_dir=baseline_state)

        raw = (self.state / "grid.json").read_text(encoding="utf-8")
        baseline_raw = (baseline_state / "grid.json").read_text(encoding="utf-8")
        self.assertEqual(raw, baseline_raw)
        saved = json.loads(raw)
        self.assertEqual(saved["checked_at"], t2.isoformat())
        self.assertNotIn("errors", saved)
        self.assertNotIn("last_attempt_at", saved)

    def test_produce_grid_preserved_timeout_readable_by_ha_pending(self):
        hp = _load_ha_pending_module()
        now = datetime.now(PW.TAIPEI_TZ).replace(microsecond=0)
        t0 = now - timedelta(minutes=10)
        t1 = now
        good = self._make_grid(t0, air_date=now.date().isoformat(), missing_cell="16")
        self._run_good(t0, good)
        self._run_timeout(t1)

        with mock.patch.object(hp, "PODCAST_GRID", self.state / "grid.json"), \
             mock.patch.object(hp, "PODCAST_SHADOW_INDEX", self.root / "missing-shadow-index.json"):
            items = hp._podcast_items()

        by_id = {item["id"]: item for item in items}
        self.assertIn("grid-ep83-16", by_id)
        self.assertEqual(by_id["grid-ep83-16"]["status"], "missing")
        self.assertNotIn("suppressed_reason", by_id["grid-ep83-16"])
        self.assertIn("grid-error", by_id)
        self.assertEqual(by_id["grid-error"]["name"], "Podcast 產出驗收")
        self.assertEqual(by_id["grid-error"]["status"], "read_error")
        self.assertEqual(by_id["grid-error"]["detail"], "逾時")


class UnmeasuredAndImapReadTests(unittest.TestCase):
    """回歸測試：ops-watch-01、ops-watch-04、量不到整類矩陣與 AST 守門。"""

    def _setup_root(self, tmp):
        root = Path(tmp)
        state_dir = root / "state"
        state_dir.mkdir()
        env_file = root / "fake.env"
        env_file.write_text(
            "TELEGRAM_ALERT_ENABLED=true\n"
            "TELEGRAM_BOT_TOKEN=123456:FAKE_TOKEN_NOT_REAL_0000000000000000\n"
            "TELEGRAM_CHAT_ID=999999\n",
            encoding="utf-8",
        )
        imap_data = root / "imap-data"
        imap_logs = root / "imap-logs"
        (imap_data / "site").mkdir(parents=True)
        (imap_data / "runs" / "attempts").mkdir(parents=True)
        (imap_logs / "launches").mkdir(parents=True)
        (imap_data / "site" / "status.json").write_text(
            json.dumps({
                "status": "ok",
                "reasonCode": "LOCAL_PUBLISHED",
                "consecutiveFailures": 0,
                "lastAttemptAt": "2027-01-03T00:00:00Z",
            }),
            encoding="utf-8",
        )
        (imap_data / "runs" / "latest.json").write_text("{}", encoding="utf-8")
        (root / "vol-data").mkdir()
        (root / "vol-projects").mkdir()
        cfg = {
            "host_label": "mac-mini-test",
            "state_dir": str(state_dir),
            "alerting": {"throttle_seconds": 21600, "desktop_notify": False},
            "telegram": {"env_file": str(env_file), "api_base": "https://127.0.0.1", "timeout_seconds": 5},
            "disk": {
                "volumes": [
                    {"name": "data", "path": str(root / "vol-data"), "require_mounted": False, "warn_pct": 90.0, "low_gib": 20.0},
                    {"name": "jcv-projects", "path": str(root / "vol-projects"), "require_mounted": True, "warn_pct": 90.0},
                ],
                "track_caches": False,
                "codex_growth_gib": 1.0,
            },
            "http_checks": [
                {
                    "name": "gw",
                    "host": "127.0.0.1",
                    "port": 18201,
                    "timeout_seconds": 2,
                    "probes": [{"path": "/ok", "expected_status": 200}],
                }
            ],
            "imap": {"data_root": str(imap_data), "logs_dir": str(imap_logs), "max_receipt_age_hours": 60},
            "launchd": {
                "restart_delta_threshold": 2,
                "services": [
                    {"label": "local.jcv.pd-api", "kind": "keep_alive", "group": "pd", "allowed_restart_exit_codes": [0, -15, 15]}
                ],
            },
            "produce_check": {"enabled": False},
            "feed_offload": False,
        }
        return root, state_dir, imap_data, imap_logs, cfg

    def _fake_cache(self, now=None, primary_metrics=None):
        return {"at_utc": PW.format_iso_utc(now), "free_bytes": 50 * GIB}

    def _fake_statvfs(self, path):
        return types.SimpleNamespace(f_frsize=4096, f_blocks=100 * GIB // 4096, f_bfree=50 * GIB // 4096, f_bavail=50 * GIB // 4096)

    def _healthy_http(self):
        class Conn:
            def __init__(self, host, port, timeout=5):
                pass

            def request(self, method, path, headers=None):
                pass

            def getresponse(self):
                return types.SimpleNamespace(status=200, read=lambda n=4096: b"ok")

            def close(self):
                pass

        return Conn

    def test_launchd_command_failed_never_sends_false_recovery_or_resets_first_seen(self):
        for label, fail_cmd in (
            ("timeout", lambda argv, timeout: (_ for _ in ()).throw(subprocess.TimeoutExpired(argv, timeout))),
            ("nonzero", lambda argv, timeout: subprocess.CompletedProcess(argv, 1, "", "boom")),
        ):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                _, state_dir, _, _, cfg = self._setup_root(tmp)
                sent = []

                def fake_tg(api_base, token, chat_id, text, timeout=10):
                    sent.append(text)
                    return {"ok": True, "status": 200}

                def dead_cmd(argv, timeout):
                    if argv[:2] == ["/bin/launchctl", "list"]:
                        return subprocess.CompletedProcess(argv, 0, "PID\tStatus\tLabel\n-\t1\tlocal.jcv.pd-api\n", "")
                    return subprocess.CompletedProcess(argv, 0, "\tstate = not running\n\truns = 5\n\tlast exit code = 1\n", "")

                t1 = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
                t2 = datetime(2027, 1, 3, 0, 0, tzinfo=timezone.utc)
                t3 = datetime(2027, 1, 3, 0, 15, tzinfo=timezone.utc)
                common = dict(
                    uid=501,
                    telegram_sender=fake_tg,
                    sample_caches_fn=self._fake_cache,
                    statvfs_fn=self._fake_statvfs,
                    ismount_fn=lambda p: True,
                    connection_factory=self._healthy_http(),
                )
                r1 = PW.run_once(cfg, now=t1, run_cmd=dead_cmd, **common)
                watch_state_path = state_dir / "prod-watch-state.json"
                s1 = json.loads(watch_state_path.read_text(encoding="utf-8"))
                self.assertIn("launchd:local.jcv.pd-api:not_running", r1["alerts_due"])
                first_seen = s1["active_issues"]["launchd:local.jcv.pd-api:not_running"]["first_seen_utc"]
                self.assertEqual(first_seen, "2027-01-01T00:00:00+00:00")

                r2 = PW.run_once(cfg, now=t2, run_cmd=fail_cmd, **common)
                s2 = json.loads(watch_state_path.read_text(encoding="utf-8"))
                self.assertIn("launchd:command_failed", r2["issues"])
                self.assertNotIn("launchd:local.jcv.pd-api:not_running", r2["recoveries_due"])
                self.assertIn("launchd:local.jcv.pd-api:not_running", s2["active_issues"])
                self.assertEqual(s2["active_issues"]["launchd:local.jcv.pd-api:not_running"]["first_seen_utc"], first_seen)
                self.assertFalse(any("[恢復]" in m and "local.jcv.pd-api" in m for m in sent))
                latest2 = json.loads((state_dir / "latest.json").read_text(encoding="utf-8"))
                self.assertIn("launchd", latest2.get("unmeasured", []))

                r3 = PW.run_once(cfg, now=t3, run_cmd=dead_cmd, **common)
                s3 = json.loads(watch_state_path.read_text(encoding="utf-8"))
                self.assertEqual(s3["active_issues"]["launchd:local.jcv.pd-api:not_running"]["first_seen_utc"], first_seen)
                self.assertNotIn("launchd:local.jcv.pd-api:not_running", r3["recoveries_due"])

    def test_imap_latest_json_empty_or_corrupt_does_not_mask_stale_receipt(self):
        now = datetime(2027, 1, 3, 12, 0, tzinfo=timezone.utc)
        old_ts = (now - timedelta(hours=80)).isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_root = root / "data"
            logs_dir = root / "logs"
            (data_root / "runs" / "attempts").mkdir(parents=True)
            (logs_dir / "launches").mkdir(parents=True)
            aid = "11111111-1111-1111-1111-111111111111"
            (data_root / "runs" / "attempts" / f"{aid}-start.json").write_text(
                json.dumps({"scheduled": True, "historicalReplay": False, "startedAt": old_ts}),
                encoding="utf-8",
            )
            (data_root / "runs" / "attempts" / f"{aid}-finish.json").write_text(
                json.dumps({"finishedAt": old_ts, "report": {"status": "LOCAL_PUBLISHED", "reasonCode": "OK"}}),
                encoding="utf-8",
            )
            cfg = {"imap": {"data_root": str(data_root), "logs_dir": str(logs_dir), "max_receipt_age_hours": 60}}
            latest_json = data_root / "runs" / "latest.json"
            for label, payload in (("empty_0b", b""), ("corrupt_json", b"{truncated")):
                with self.subTest(case=label):
                    latest_json.write_bytes(payload)
                    os.utime(latest_json, (now.timestamp(), now.timestamp()))
                    rep, issues = PW.check_imap(cfg, {"services": {}}, now)
                    keys = {i["key"] for i in issues}
                    self.assertEqual(rep["receipt_age_hours"], 80.0)
                    self.assertIn("imap:producer:receipt_stale", keys)
                    self.assertIn("imap:producer:read_error", keys)
                    self.assertIn("latest.json", rep.get("unreadable", []))

    def test_unmeasured_matrix_preserves_alerts_and_surfaces_in_summary(self):
        ha_pending_dir = Path(__file__).resolve().parents[1] / "ha-pending"
        if str(ha_pending_dir) not in sys.path:
            sys.path.insert(0, str(ha_pending_dir))
        import ops_prod_check as opc  # noqa: E402

        now = datetime(2027, 1, 3, 12, 0, tzinfo=timezone.utc)
        first_seen = "2027-01-01T00:00:00+00:00"
        ok_cmd = lambda argv, timeout: (
            subprocess.CompletedProcess(argv, 0, "PID\tStatus\tLabel\n123\t0\tlocal.jcv.pd-api\n", "")
            if argv[:2] == ["/bin/launchctl", "list"]
            else subprocess.CompletedProcess(argv, 0, "\tstate = running\n\truns = 1\n\tpid = 123\n\tlast exit code = 0\n", "")
        )

        def run_case(kind, prev_key, setup_fn, run_kwargs=None, expect_source=None, expect_issue_in_tick=True):
            with tempfile.TemporaryDirectory() as tmp:
                root, state_dir, imap_data, imap_logs, cfg = self._setup_root(tmp)
                sent = []

                def fake_tg(api_base, token, chat_id, text, timeout=10):
                    sent.append(text)
                    return {"ok": True, "status": 200}

                watch_state_path = state_dir / "prod-watch-state.json"
                PW.save_watch_state(watch_state_path, {
                    "schema": "jcv.prod-watch-state/v1",
                    "active_issues": {
                        prev_key: {
                            "first_seen_utc": first_seen,
                            "last_seen_utc": first_seen,
                            "last_notified_utc": first_seen,
                            "last_summary": f"舊告警 {prev_key}",
                            "category": prev_key.split(":", 1)[0],
                        }
                    },
                    "keepalive_runs": {},
                })
                extra_kwargs = dict(
                    uid=501,
                    run_cmd=ok_cmd,
                    telegram_sender=fake_tg,
                    sample_caches_fn=self._fake_cache,
                    statvfs_fn=self._fake_statvfs,
                    ismount_fn=lambda p: True,
                    connection_factory=self._healthy_http(),
                )
                if run_kwargs:
                    extra_kwargs.update(run_kwargs)
                setup_fn(root, state_dir, imap_data, imap_logs, cfg, extra_kwargs)
                res = PW.run_once(cfg, now=now, **extra_kwargs)
                after = json.loads(watch_state_path.read_text(encoding="utf-8"))
                self.assertNotIn(prev_key, res["recoveries_due"], f"{kind} 發出了誤恢復")
                self.assertFalse(any("[恢復]" in m and prev_key in m for m in sent), f"{kind} 誤送恢復 TG")
                self.assertIn(prev_key, after["active_issues"], f"{kind} 清掉了舊告警")
                self.assertEqual(after["active_issues"][prev_key]["first_seen_utc"], first_seen, f"{kind} 重設了 first_seen")
                latest = json.loads((state_dir / "latest.json").read_text(encoding="utf-8"))
                self.assertTrue(latest.get("unmeasured"), f"{kind} latest.json 缺少 unmeasured")
                if expect_source:
                    self.assertTrue(
                        any(expect_source in src for src in latest["unmeasured"]),
                        f"{kind} expected source {expect_source!r} in {latest['unmeasured']!r}",
                    )
                err_log = root / "empty.err"
                err_log.write_text("", encoding="utf-8")
                pw_cell = opc.freshness(
                    "prod-watch", "內碟巡檢與告警通知", opc.parse_time(latest.get("at_utc")),
                    now - timedelta(minutes=45),
                    opc.recent_error(err_log, now - timedelta(days=7))
                    + opc.produce_check_errors(latest)
                    + opc.unmeasured_errors(latest),
                )
                self.assertNotEqual(pw_cell["status"], "ok", f"{kind} 總表仍是 ok")
                self.assertIn("量不到", pw_cell["detail"], f"{kind} 總表未顯示量不到")

        # 1. disk 外接碟沒掛
        run_case(
            "disk:unmounted",
            "disk:jcv-projects:low_space",
            lambda r, s, idata, ilogs, cfg, kw: kw.update(ismount_fn=lambda p: p != str(r / "vol-projects")),
            expect_source="disk:jcv-projects",
        )
        # 2. disk 權限不足 (statvfs PermissionError)
        def bad_stat(path):
            if path.endswith("vol-data"):
                raise PermissionError(13, "denied")
            return self._fake_statvfs(path)

        run_case(
            "disk:permission_denied",
            "disk:data:high_usage",
            lambda r, s, idata, ilogs, cfg, kw: kw.update(statvfs_fn=bad_stat),
            expect_source="disk:data",
        )
        # 3. launchd 逾時
        run_case(
            "launchd:timeout",
            "launchd:local.jcv.pd-api:not_running",
            lambda r, s, idata, ilogs, cfg, kw: kw.update(
                run_cmd=lambda argv, timeout: (_ for _ in ()).throw(subprocess.TimeoutExpired(argv, timeout))
            ),
            expect_source="launchd",
        )
        # 4. launchd 非零
        run_case(
            "launchd:nonzero",
            "launchd:local.jcv.pd-api:not_running",
            lambda r, s, idata, ilogs, cfg, kw: kw.update(
                run_cmd=lambda argv, timeout: subprocess.CompletedProcess(argv, 1, "", "err")
            ),
            expect_source="launchd",
        )
        # 5. http 逾時
        class TimeoutConn:
            def __init__(self, host, port, timeout=5):
                raise socket.timeout("timed out")

        run_case(
            "http:timeout",
            "http:gw",
            lambda r, s, idata, ilogs, cfg, kw: kw.update(connection_factory=TimeoutConn),
            expect_source="http:gw",
        )
        # 6. imap 空檔
        run_case(
            "imap:empty_file",
            "imap:producer:receipt_stale",
            lambda r, s, idata, ilogs, cfg, kw: (idata / "runs" / "latest.json").write_bytes(b""),
            expect_source="imap",
        )
        # 7. imap 半截 JSON
        run_case(
            "imap:corrupt_json",
            "imap:producer:stale",
            lambda r, s, idata, ilogs, cfg, kw: (idata / "site" / "status.json").write_bytes(b"{broken"),
            expect_source="imap",
        )
        # 8. hygiene 權限不足／不完整（以 mock check_hygiene 回傳 incomplete）
        def fake_hygiene(*args, **kwargs):
            return {"cached": False, "incomplete": True, "timed_out": True, "error_count": 1, "errors": ["PermissionError"]}, [], None, []

        with mock.patch.object(PW, "check_hygiene", side_effect=fake_hygiene):
            run_case(
                "hygiene:incomplete",
                "hygiene:unexpected_repo:/tmp/x",
                lambda r, s, idata, ilogs, cfg, kw: cfg.update(hygiene={"enabled": True}),
                expect_source="hygiene",
            )
        # 9. worker_stuck 逾時／非零
        with mock.patch.object(PW, "detect_worker_stuck", return_value={
            "skipped": [],
            "issues": [],
            "report": {"core_running": True, "incomplete": True, "consecutive_failures": 1, "candidates_checked": 0, "stuck_count": 0, "stuck": [], "error_count": 1, "errors": ["hc_ls_timeout"]},
        }):
            run_case(
                "worker_stuck:timeout",
                "worker_stuck:check_failed",
                lambda r, s, idata, ilogs, cfg, kw: cfg.update(worker_stuck={"enabled": True}),
                expect_source="worker_stuck",
            )
        # 10. produce_check 錯誤（獨立通道）
        with mock.patch.object(PW, "_produce_watch", return_value=({"path": "/x/grid.json", "error": "逾時"}, [])):
            run_case(
                "produce_check:timeout",
                "disk:data:high_usage",
                lambda r, s, idata, ilogs, cfg, kw: (kw.update(statvfs_fn=bad_stat)),
                expect_source="produce_check",
            )
        # 11. band_check 錯誤（獨立通道）
        with mock.patch.object(PW, "_read_band_report", return_value={"bundles": {}, "error": "bands.json 格式壞掉"}):
            run_case(
                "band_check:corrupt",
                "launchd:local.jcv.pd-api:not_running",
                lambda r, s, idata, ilogs, cfg, kw: kw.update(
                    run_cmd=lambda argv, timeout: subprocess.CompletedProcess(argv, 1, "", "err")
                ),
                expect_source="band_check",
            )

    def test_imap_skipped_paths_only_not_unmeasured_but_preserves_stale_alert(self):
        now = datetime(2027, 1, 3, 12, 0, tzinfo=timezone.utc)
        first_seen = "2027-01-01T00:00:00+00:00"
        prev_key = "imap:producer:stale"
        unmeasured, sources = PW._collect_measurement_failures(
            {prev_key: {"first_seen_utc": first_seen}},
            None,
            None,
            None,
            {"skipped_paths": ["/denied/status.json"]},
            None,
            None,
            None,
        )
        self.assertEqual(sources, [])
        self.assertIn(prev_key, unmeasured)

        ok_cmd = lambda argv, timeout: (
            subprocess.CompletedProcess(argv, 0, "PID\tStatus\tLabel\n123\t0\tlocal.jcv.pd-api\n", "")
            if argv[:2] == ["/bin/launchctl", "list"]
            else subprocess.CompletedProcess(argv, 0, "\tstate = running\n\truns = 1\n\tpid = 123\n\tlast exit code = 0\n", "")
        )
        with tempfile.TemporaryDirectory() as tmp:
            _, state_dir, imap_data, _, cfg = self._setup_root(tmp)
            denied_path = str(imap_data / "site" / "status.json")
            cfg["hygiene"] = {"enabled": False, "scan_deny": [denied_path]}
            sent = []

            def fake_tg(api_base, token, chat_id, text, timeout=10):
                sent.append(text)
                return {"ok": True, "status": 200}

            watch_state_path = state_dir / "prod-watch-state.json"
            PW.save_watch_state(watch_state_path, {
                "schema": "jcv.prod-watch-state/v1",
                "active_issues": {
                    prev_key: {
                        "first_seen_utc": first_seen,
                        "last_seen_utc": first_seen,
                        "last_notified_utc": first_seen,
                        "last_summary": f"舊告警 {prev_key}",
                        "category": "imap",
                    }
                },
                "keepalive_runs": {},
            })
            res = PW.run_once(
                cfg,
                now=now,
                uid=501,
                run_cmd=ok_cmd,
                telegram_sender=fake_tg,
                sample_caches_fn=self._fake_cache,
                statvfs_fn=self._fake_statvfs,
                ismount_fn=lambda p: True,
                connection_factory=self._healthy_http(),
            )
            latest = json.loads((state_dir / "latest.json").read_text(encoding="utf-8"))
            after = json.loads(watch_state_path.read_text(encoding="utf-8"))
            self.assertNotIn("unmeasured", res)
            self.assertEqual(res.get("imap_skipped_paths"), [denied_path])
            self.assertNotIn("unmeasured", latest)
            self.assertNotIn(prev_key, res["recoveries_due"])
            self.assertFalse(any("[恢復]" in m for m in sent))
            self.assertIn(prev_key, after["active_issues"])
            self.assertEqual(after["active_issues"][prev_key]["first_seen_utc"], first_seen)

    def test_imap_skipped_paths_with_error_still_unmeasured(self):
        now = datetime(2027, 1, 3, 12, 0, tzinfo=timezone.utc)
        first_seen = "2027-01-01T00:00:00+00:00"
        prev_key = "imap:producer:stale"
        unmeasured, sources = PW._collect_measurement_failures(
            {
                prev_key: {"first_seen_utc": first_seen},
                "imap:scan_error": {"first_seen_utc": first_seen},
            },
            None,
            None,
            None,
            {"skipped_paths": ["/denied/status.json"], "error": "timeout"},
            None,
            None,
            None,
        )
        self.assertEqual(sources, ["imap"])
        self.assertIn(prev_key, unmeasured)
        self.assertNotIn("imap:scan_error", unmeasured)

        ok_cmd = lambda argv, timeout: (
            subprocess.CompletedProcess(argv, 0, "PID\tStatus\tLabel\n123\t0\tlocal.jcv.pd-api\n", "")
            if argv[:2] == ["/bin/launchctl", "list"]
            else subprocess.CompletedProcess(argv, 0, "\tstate = running\n\truns = 1\n\tpid = 123\n\tlast exit code = 0\n", "")
        )
        real_run_scan = PW._run_scan
        with tempfile.TemporaryDirectory() as tmp:
            _, state_dir, imap_data, _, cfg = self._setup_root(tmp)
            denied_path = str(imap_data / "site" / "status.json")
            watch_state_path = state_dir / "prod-watch-state.json"
            PW.save_watch_state(watch_state_path, {
                "schema": "jcv.prod-watch-state/v1",
                "active_issues": {
                    prev_key: {
                        "first_seen_utc": first_seen,
                        "last_seen_utc": first_seen,
                        "last_notified_utc": first_seen,
                        "last_summary": f"舊告警 {prev_key}",
                        "category": "imap",
                    }
                },
                "keepalive_runs": {},
            })

            def fake_run_scan(fn, timeout, **kwargs):
                if fn is PW.check_imap:
                    return ({"skipped_paths": [denied_path], "error": "timeout", "backup": {}}, [])
                return real_run_scan(fn, timeout, **kwargs)

            with mock.patch.object(PW, "_run_scan", side_effect=fake_run_scan):
                res = PW.run_once(
                    cfg,
                    now=now,
                    uid=501,
                    run_cmd=ok_cmd,
                    telegram_sender=lambda *a, **kw: {"ok": True, "status": 200},
                    sample_caches_fn=self._fake_cache,
                    statvfs_fn=self._fake_statvfs,
                    ismount_fn=lambda p: True,
                    connection_factory=self._healthy_http(),
                )
            latest = json.loads((state_dir / "latest.json").read_text(encoding="utf-8"))
            after = json.loads(watch_state_path.read_text(encoding="utf-8"))
            self.assertEqual(res.get("unmeasured"), ["imap"])
            self.assertEqual(latest.get("unmeasured"), ["imap"])
            self.assertEqual(res.get("imap_skipped_paths"), [denied_path])
            self.assertNotIn(prev_key, res["recoveries_due"])
            self.assertIn(prev_key, after["active_issues"])
            self.assertEqual(after["active_issues"][prev_key]["first_seen_utc"], first_seen)

    def test_imap_skipped_paths_with_unreadable_still_unmeasured(self):
        now = datetime(2027, 1, 3, 12, 0, tzinfo=timezone.utc)
        first_seen = "2027-01-01T00:00:00+00:00"
        prev_key = "imap:producer:stale"
        unmeasured, sources = PW._collect_measurement_failures(
            {prev_key: {"first_seen_utc": first_seen}},
            None,
            None,
            None,
            {"skipped_paths": ["/denied/status.json"], "unreadable": ["latest.json"]},
            None,
            None,
            None,
        )
        self.assertEqual(sources, ["imap:latest.json"])
        self.assertIn(prev_key, unmeasured)

        ok_cmd = lambda argv, timeout: (
            subprocess.CompletedProcess(argv, 0, "PID\tStatus\tLabel\n123\t0\tlocal.jcv.pd-api\n", "")
            if argv[:2] == ["/bin/launchctl", "list"]
            else subprocess.CompletedProcess(argv, 0, "\tstate = running\n\truns = 1\n\tpid = 123\n\tlast exit code = 0\n", "")
        )
        real_run_scan = PW._run_scan
        with tempfile.TemporaryDirectory() as tmp:
            _, state_dir, imap_data, _, cfg = self._setup_root(tmp)
            denied_path = str(imap_data / "site" / "status.json")
            watch_state_path = state_dir / "prod-watch-state.json"
            PW.save_watch_state(watch_state_path, {
                "schema": "jcv.prod-watch-state/v1",
                "active_issues": {
                    prev_key: {
                        "first_seen_utc": first_seen,
                        "last_seen_utc": first_seen,
                        "last_notified_utc": first_seen,
                        "last_summary": f"舊告警 {prev_key}",
                        "category": "imap",
                    }
                },
                "keepalive_runs": {},
            })

            def fake_run_scan(fn, timeout, **kwargs):
                if fn is PW.check_imap:
                    return ({"skipped_paths": [denied_path], "unreadable": ["latest.json"], "backup": {}}, [])
                return real_run_scan(fn, timeout, **kwargs)

            with mock.patch.object(PW, "_run_scan", side_effect=fake_run_scan):
                res = PW.run_once(
                    cfg,
                    now=now,
                    uid=501,
                    run_cmd=ok_cmd,
                    telegram_sender=lambda *a, **kw: {"ok": True, "status": 200},
                    sample_caches_fn=self._fake_cache,
                    statvfs_fn=self._fake_statvfs,
                    ismount_fn=lambda p: True,
                    connection_factory=self._healthy_http(),
                )
            latest = json.loads((state_dir / "latest.json").read_text(encoding="utf-8"))
            after = json.loads(watch_state_path.read_text(encoding="utf-8"))
            self.assertEqual(res.get("unmeasured"), ["imap:latest.json"])
            self.assertEqual(latest.get("unmeasured"), ["imap:latest.json"])
            self.assertEqual(res.get("imap_skipped_paths"), [denied_path])
            self.assertNotIn(prev_key, res["recoveries_due"])
            self.assertIn(prev_key, after["active_issues"])
            self.assertEqual(after["active_issues"][prev_key]["first_seen_utc"], first_seen)

    def test_ast_guards_for_unmeasured_imap_and_rescheduled(self):
        import ast
        pw_path = Path(PW.__file__).resolve()
        src = pw_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(pw_path))
        funcs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}

        # (a) check_imap 讀 latest_path 禁止使用 st_mtime
        check_imap_node = funcs["check_imap"]
        for node in ast.walk(check_imap_node):
            if isinstance(node, ast.Attribute) and node.attr == "st_mtime":
                parent_line = src.splitlines()[node.lineno - 1]
                self.assertNotIn("latest", parent_line, f"{pw_path.name}:{node.lineno} check_imap 不可用 latest.json 的 st_mtime")

        # (b) run_once 必須呼叫 _collect_measurement_failures，且所有 check_*/detect_* 皆納管或列於允許名單
        run_once_node = funcs["run_once"]
        called = set()
        check_calls = []
        for node in ast.walk(run_once_node):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                called.add(node.func.id)
                if node.func.id.startswith(("check_", "detect_")):
                    check_calls.append((node.func.id, node.lineno))
        self.assertIn("_collect_measurement_failures", called, f"{pw_path.name}:{run_once_node.lineno} run_once 未呼叫 _collect_measurement_failures")
        # 允許名單（含理由）：獨立通道各自走 grid.json / bands.json / feed-offload.json，且在 run_once 已接 unmeasured_sources
        allowed_independent = {"_produce_watch", "_read_band_report", "_feed_offload_watch"}
        cmf_node = funcs["_collect_measurement_failures"]
        cmf_params = {arg.arg for arg in cmf_node.args.args}
        expected_param_by_check = {
            "check_disk": "disk_report",
            "check_launchd": "launchd_report",
            "check_http": "http_report",
            "check_imap": "imap_report",
            "check_hygiene": "hygiene_report",
            "detect_worker_stuck": "ws_plan",
        }
        for name, lineno in check_calls:
            if name in allowed_independent:
                continue
            self.assertIn(
                name,
                expected_param_by_check,
                f"{pw_path.name}:{lineno} run_once 呼叫未納管 _collect_measurement_failures 的巡檢函式 {name}",
            )
            self.assertIn(
                expected_param_by_check[name],
                cmf_params,
                f"{pw_path.name}:{cmf_node.lineno} _collect_measurement_failures 缺少參數 {expected_param_by_check[name]}",
            )

        # (c) _produce_events 的 rescheduled 必須同時涵蓋 missing 與 late
        pe_node = funcs["_produce_events"]
        found_rescheduled = False
        for node in ast.walk(pe_node):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "rescheduled" for t in node.targets):
                seg = ast.get_source_segment(src, node) or ""
                self.assertIn("missing", seg, f"{pw_path.name}:{node.lineno} rescheduled 漏掉 missing")
                self.assertIn("late", seg, f"{pw_path.name}:{node.lineno} rescheduled 漏掉 late")
                found_rescheduled = True
        self.assertTrue(found_rescheduled, f"{pw_path.name}:{pe_node.lineno} 找不到 rescheduled 判斷")


if __name__ == "__main__":
    unittest.main(verbosity=2)
