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
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout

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
        self.assertEqual(len(services), 26)
        keep_alive = [s["label"] for s in services if s["kind"] == "keep_alive"]
        scheduled = [s["label"] for s in services if s["kind"] == "scheduled"]
        self.assertEqual(len(keep_alive), 9)
        self.assertEqual(len(scheduled), 17)
        self.assertIn("tw.jcv.course-site.gateway", keep_alive)
        self.assertIn("tw.jcv.imap-backup", scheduled)
        self.assertIn("com.jiucai.mac-disk-watch", scheduled)
        self.assertIn("local.jcv.cd-puller", scheduled)
        self.assertEqual(cfg["http_checks"][0]["port"], 18201)
        self.assertEqual(cfg["disk"]["volumes"][0]["warn_pct"], 90.0)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
