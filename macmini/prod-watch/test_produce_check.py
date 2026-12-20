"""Small offline fixtures for the Podcast grid and prod-watch integration."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import produce_check as pc
import prod_watch as watch


def at(stamp):
    return datetime.fromisoformat("2026-12-" + stamp + "+08:00")


class GridTests(unittest.TestCase):
    def setUp(self):
        base = HERE.parents[1] / ".tmp"
        base.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "podcast"
        self.state = Path(temp.name) / "state"
        self.registry = {"episodes": {
            "ep76": {}, "ep82": {"air_date": "2026-12-18", "slot_type": "fri"},
            "ep83": {"air_date": "2026-12-23", "slot_type": "wed"},
            "ep84": {"air_date": "2026-12-25", "slot_type": "fri"},
        }}
        self.write("episode-registry.json", self.registry)
        self.dispatch = mock.Mock(return_value=(True, "sent"))

    def write(self, rel, obj):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        path.write_bytes(raw)
        stamp = at("23T15:00").timestamp()
        os.utime(path, (stamp, stamp))
        return hashlib.sha256(raw).hexdigest()

    def grid(self, stamp="26T12:01", deadlines=None):
        return pc.build_grid(self.root, at(stamp), deadlines)["episodes"]

    def test_cutoff_slots_and_pending(self):
        g = self.grid("22T20:59")
        self.assertEqual(set(g), {"ep82", "ep83"})
        wed, fri = g["ep83"]["cells"], g["ep82"]["cells"]
        self.assertEqual(len(wed), 18)
        self.assertEqual(wed["1"]["status"], "not_due")
        self.assertEqual(wed["8"]["status"], "not_applicable")
        self.assertEqual(fri["4"]["status"], "not_applicable")
        self.assertEqual(fri["11"]["status"], "undefined")
        self.assertEqual(wed["13"]["status"], "undefined")
        self.assertEqual(wed["3"]["deadline"], at("23T16:30").isoformat())
        self.assertEqual(fri["3"]["deadline"], at("18T18:30").isoformat())
        self.assertEqual(wed["18"]["deadline"], at("24T12:00").isoformat())
        self.assertEqual(self.grid("22T21:01")["ep83"]["cells"]["1"]["status"], "missing")

    def test_variants_and_time_sources(self):
        self.write("ep83/editorial-intake.late-start.json", {"episode": "EP83", "candidate_union": [1], "captured_at": "2026-12-23T08:00:00Z"})
        self.write("ep83/recording-market-pack.json", {"episode": 83, "rows": [1], "fetched_at": "2026-12-23 16:01:00"})
        self.write("ep83/sector-board.json", {"rows": [1], "window": {"fetched_at": "2026-12-23 18:30:01"}})
        self.write("ep83/cowork/brief.research.json", {"episode_number": 83, "required_inputs": ["source"], "task": {"goal": "demo", "required_sections": ["one"]}})
        self.write("data/industry-map-series-state.json", {"episodes": [{"episode": "ep81"}]})
        cells = self.grid()["ep83"]["cells"]
        self.assertEqual(cells["1"]["status"], "late")
        self.assertEqual(cells["2"]["status"], "ok")
        self.assertEqual(cells["2"]["produced_at"], at("23T16:00").isoformat())
        self.assertEqual(cells["3"]["time_source"], "mtime")
        self.assertEqual(cells["4"]["time_source"], "content")
        self.assertEqual(cells["5"]["status"], "late")
        self.assertEqual(cells["6"]["status"], "missing")

    def test_empty_invalid_foreign_and_image(self):
        for raw in (b"", b"{}", b"[]", b"{", b'{"a":NaN}', {"episode": "ep84"}, {"captured_at": "bad"}):
            self.write("ep83/editorial-intake.preclose.json", raw)
            self.assertEqual(self.grid()["ep83"]["cells"]["1"]["status"], "missing", raw)
        self.write("ep83/每週對帳單/x.jpg", b"bad")
        self.write("ep83/ep83-逐字稿.md", b"  ")
        self.write("ep83/published-asr.srt", b"\xff")
        for index in ("7", "15", "16"):
            self.assertEqual(self.grid()["ep83"]["cells"][index]["status"], "missing")
        self.write("ep83/每週對帳單/y.jpg", b"\xff\xd8\xff" + bytes(pc.MIN_JPEG_BYTES) + b"\xff\xd9")
        self.assertEqual(self.grid()["ep83"]["cells"]["7"]["status"], "late")

    def test_cash_and_configurable_deadlines(self):
        self.write("ep84/research-mainline-shadow-issuance.json", {
            "episode": "ep84", "issued_at": at("25T17:16").isoformat(), "calls": [{"kind": "CASH"}]})
        self.write("ep84/biaotai-raw-scan.json", {"evidence": [1], "metadata": {"generated_at_asia_taipei": at("25T18:31").isoformat()}})
        cells = self.grid()["ep84"]["cells"]
        self.assertEqual(cells["8"]["status"], "late")
        self.assertEqual(cells["10"]["status"], "late")
        self.assertEqual(cells["10"]["final_deadline"], at("25T19:15").isoformat())
        cells = self.grid(deadlines={"10": "0 17:16", "10_final": "0 19:20", "11": "0 21:00"})["ep84"]["cells"]
        self.assertEqual(cells["10"]["status"], "ok")
        self.assertEqual(cells["10"]["final_deadline"], at("25T19:20").isoformat())
        self.assertEqual(cells["11"]["status"], "missing")

    def receive(self, revision, raw, stamp="23T17:00"):
        folder = f"data/drive-received/ep83/r{revision}/"
        digest = self.write(folder + pc.SCRIPT, raw)
        receipt = self.write(folder + "receipt.json", dict(
            episode="ep83", revision=revision, at=at(stamp).isoformat(), complete=True,
            files=[dict(name=pc.SCRIPT, sha256=digest, bytes=len(raw))]))
        return dict(episode=83, revision=revision, script_sha256=digest, receipt_sha256=receipt,
                    checked_at=at("23T17:15").isoformat())

    def test_latest_numeric_revision_sha_and_actual_check_window(self):
        old = self.receive(9, b"old", "23T16:00")
        latest = self.receive(10, b"new")
        path = "data/recording-preflight/ep83/latest.json"
        self.write(path, {"episode": 83, "script_sha256": latest["script_sha256"]})
        self.assertIn("缺版本紀錄", self.grid()["ep83"]["cells"]["14"]["reason"])
        for record in (old, dict(latest, script_sha256=old["script_sha256"]), dict(latest, revision=9),
                       dict(latest, checked_at=at("23T16:59").isoformat()), dict(latest, episode=84)):
            self.write(path, {"checked_draft": record})
            self.assertEqual(self.grid()["ep83"]["cells"]["14"]["status"], "missing")
        self.write(path, {"checked_draft": latest})
        cells = self.grid()["ep83"]["cells"]
        self.assertEqual(cells["12"]["sha256"], old["script_sha256"])
        self.assertEqual(cells["14"]["draft_revision"], 10)
        self.assertEqual(cells["14"]["status"], "ok")
        self.assertEqual(cells["14"]["deadline"], at("23T17:15").isoformat())
        self.write(path, {"checked_draft": dict(latest, checked_at=at("23T17:16").isoformat())})
        self.assertEqual(self.grid()["ep83"]["cells"]["14"]["status"], "late")
        self.write(path, {"checked_draft": latest})
        self.write("data/drive-received/ep83/r11/receipt.json", {"complete": False})
        self.write("data/drive-received/ep83/r12/broadcast-script.md", b"partial")
        self.assertEqual(self.grid()["ep83"]["cells"]["14"]["status"], "ok")
        self.receive(12, b"complete")
        self.assertEqual(self.grid()["ep83"]["cells"]["14"]["status"], "missing")

    def cycle(self, **options):
        with mock.patch.object(watch, "PODCAST_ROOT", str(self.root)):
            return watch._produce_watch({}, self.state, at("23T19:00"), options.get("check_only", False),
                                        options.get("no_notify", False), self.dispatch)

    def test_same_draft_recheck_preserves_first_check_but_new_revision_or_sha_resets(self):
        path = "data/recording-preflight/ep83/latest.json"
        record = self.receive(0, b"original")
        self.write(path, {"checked_draft": record})
        self.cycle(no_notify=True)
        self.write(path, {"checked_draft": dict(record, checked_at=at("23T18:30").isoformat())})
        self.cycle()
        self.assertNotIn("錄音前檢查", self.dispatch.call_args.args[0])
        cell = json.loads((self.state / "grid.json").read_text())["episodes"]["ep83"]["cells"]["14"]
        self.assertEqual(cell["status"], "ok")
        self.assertEqual(cell["produced_at"], at("23T17:15").isoformat())
        self.assertEqual(cell["current"]["produced_at"], at("23T18:30").isoformat())

        for rev, script in ((1, b"original"), (0, b"changed")):
            if rev == 0:
                self.write("data/drive-received/ep83/r1/receipt.json", {"complete": False})
            latest = self.receive(rev, script)
            self.write(path, {"checked_draft": dict(latest, checked_at=at("23T18:30").isoformat())})
            _, issues = self.cycle()
            self.assertIn("produce:ep83:14", [issue["key"] for issue in issues])
        self.write(path, {"checked_draft": record})
        self.cycle()
        cell = json.loads((self.state / "grid.json").read_text())["episodes"]["ep83"]["cells"]["14"]
        self.assertEqual(cell["status"], "missing")

    def test_earlier_verified_content_survives_later_regeneration(self):
        path = "ep83/sector-board.json"
        self.write(path, {"rows": [1], "window": {"fetched_at": at("23T16:00").isoformat()}})
        self.cycle(no_notify=True)
        self.write(path, {"rows": [2], "window": {"fetched_at": at("23T18:50").isoformat()}})
        self.cycle()
        self.assertNotIn("族群榜", self.dispatch.call_args.args[0])
        cell = json.loads((self.state / "grid.json").read_text())["episodes"]["ep83"]["cells"]["5"]
        self.assertEqual((cell["status"], cell["time_source"]), ("ok", "content"))

    def test_batch_baseline_delivery_retry_and_late_recovery(self):
        self.cycle(check_only=True)
        self.assertFalse(self.state.exists())
        self.cycle(no_notify=True)
        self.dispatch.assert_not_called()
        self.dispatch.return_value = (False, "failed")
        self.cycle()
        self.dispatch.return_value = (True, "sent")
        report, issues = self.cycle()
        self.assertGreater(len(issues), 1)
        self.assertEqual(self.dispatch.call_count, 2)
        msg = self.dispatch.call_args.args[0]
        self.assertNotIn("EP82", msg)
        for word in ("EP83", "盤後補料", "18:30", "sector-board.json"):
            self.assertIn(word, msg)
        self.assertTrue(Path(report["path"]).is_file())
        self.assertEqual(json.loads((self.state / "produce-state.json").read_text())["baseline"], 82)
        self.cycle()
        self.assertEqual(self.dispatch.call_count, 2)
        self.write("ep83/sector-board.json", {"rows": [1], "window": {"fetched_at": at("23T18:50").isoformat()}})
        self.cycle()
        self.cycle()
        self.assertEqual(self.dispatch.call_count, 3)
        self.assertIn("族群榜 已補上（逾期）", self.dispatch.call_args.args[0])

    def test_checker_failure_dedup_and_recovery_preserves_cell_history(self):
        self.cycle()
        self.write("episode-registry.json", b"{")
        self.cycle()
        self.cycle()
        self.assertIn("驗收器錯誤", self.dispatch.call_args.args[0])
        self.assertEqual(self.dispatch.call_count, 2)
        self.write("episode-registry.json", self.registry)
        self.cycle()
        self.assertIn("已恢復", self.dispatch.call_args.args[0])
        self.assertNotIn("EP83", self.dispatch.call_args.args[0])

    def test_payload_not_just_header_and_earliest_alternative(self):
        self.write("ep83/sector-board.json", {"window": {"fetched_at": at("23T16:00").isoformat()}, "rows": []})
        self.write("ep84/biaotai-raw-scan.json", {"metadata": {"episode": 84}})
        self.write("ep83/shorts-candidates.json", {"episode": 83, "candidates": []})
        self.write("ep83/market-pack.json", {"rows": [1], "fetched_at": at("23T19:00").isoformat()})
        self.write("ep83/recording-market-pack.json", {"rows": [1], "fetched_at": "2026-12-23T17:00:00.5+0800"})
        grid = self.grid()
        for ep, index in (("ep83", "5"), ("ep83", "17"), ("ep84", "8")):
            self.assertEqual(grid[ep]["cells"][index]["status"], "missing")
        self.assertEqual(grid["ep83"]["cells"]["4"]["status"], "ok")

    def test_preserve_first_observation_but_require_current_output(self):
        path = "data/industry-map-series-state.json"
        original = self.write(path, {"episodes": [{"episode": "ep83"}]})
        self.cycle(no_notify=True)
        current = self.write(path, {"episodes": [{"episode": "ep83"}, {"episode": "ep85"}]})
        ts = at("30T17:00").timestamp()
        os.utime(self.root / path, (ts, ts))
        self.cycle()
        grid = json.loads((self.state / "grid.json").read_text())
        cell = grid["episodes"]["ep83"]["cells"]["6"]
        self.assertEqual((cell["status"], cell["sha256"], cell["current"]["sha256"]), ("ok", original, current))
        self.assertNotIn("產業地圖", self.dispatch.call_args.args[0])
        self.write(path, {"episodes": [{"episode": "ep85"}]})
        self.cycle()
        self.assertIn("進度表缺本集", self.dispatch.call_args.args[0])

    def test_partial_registry_and_unreadable_state(self):
        self.registry["episodes"]["ep84"].pop("air_date")
        self.write("episode-registry.json", self.registry)
        self.cycle()
        msg = self.dispatch.call_args.args[0]
        self.assertIn("EP84 registry", msg)
        self.assertIn("EP83", msg)
        state = self.state / "produce-state.json"
        state.write_text("{")
        self.cycle()
        self.assertIn("通知紀錄讀取失敗", self.dispatch.call_args.args[0])
        self.assertNotIn("EP83", self.dispatch.call_args.args[0])
        self.cycle()
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertEqual(state.read_text(), "{")
        self.assertEqual(len(json.loads((self.state / "grid.json").read_text())["episodes"]["ep83"]["cells"]), 18)


    def test_empty_nested_payload_is_not_an_output(self):
        for delta in ({"rows": []}, {"status": "ready"}, {"twse": None}, {"rows": [{"status": "ok"}]}):
            self.write("ep83/editorial-intake.postclose-delta.json", {"market_delta": delta})
            self.assertEqual(self.grid()["ep83"]["cells"]["2"]["status"], "missing")
        self.write("ep83/editorial-intake.postclose-delta.json", {
            "market_delta": {"rows": [{"market": "demo", "date": "2026-12-23", "index_close": 1}]}})
        self.write("ep84/reveal-daily.json", {"series": {"demo": [], "status": "ok"}})
        cells = self.grid(deadlines={"11": "0 16:30"})
        self.assertEqual(cells["ep83"]["cells"]["2"]["status"], "ok")
        self.assertEqual(cells["ep84"]["cells"]["11"]["status"], "missing")

    def test_checker_alert_keys_distinguish_causes_episodes_and_baseline(self):
        state = {"sent": {}, "baseline": 82}
        grid = {"episodes": {"ep83": {"cells": {}}}, "errors": {
            "receipt:ep82": "historical", "receipt:ep83": "current"}}
        _, changes = watch._produce_events(grid, state)
        self.assertEqual(set(changes), {"checker:receipt:ep83"})
        state["sent"]["checker:receipt:ep83"] = "error"
        grid["errors"]["receipt:ep84"] = "new"
        _, changes = watch._produce_events(grid, state)
        self.assertEqual(set(changes), {"checker:receipt:ep84"})
        for error in ("timeout", "storage", "worker"):
            _, changes = watch._produce_events({"errors": {error: "failed"}}, state)
            self.assertEqual(set(changes), {"checker:" + error})

    def test_delivery_limit_only_records_complete_lines(self):
        with mock.patch.object(watch, "MAX_TELEGRAM_TEXT", 150):
            self.cycle()
            first = self.dispatch.call_args.args[0]
            self.assertLessEqual(len(first), 150)
            saved = json.loads((self.state / "produce-state.json").read_text())
            self.assertEqual(len(saved["sent"]), len(first.splitlines()) - 1)
            self.cycle()
            self.assertNotEqual(self.dispatch.call_args.args[0], first)

    def test_worker_hard_timeout_alerts(self):
        with mock.patch.object(watch, "PRODUCE_SCAN_SECONDS", 0), mock.patch.object(watch, "SCAN_GRACE_SECONDS", 0):
            report, issues = self.cycle()
        self.assertEqual(issues[0]["key"], "produce:checker:timeout")
        self.assertEqual(report["error"], "逾時")
        self.assertIn("逾時", self.dispatch.call_args.args[0])

    def test_run_once_report_uses_existing_dispatch(self):
        with mock.patch.object(watch, "PODCAST_ROOT", str(self.root)), \
             mock.patch.object(watch, "check_disk", return_value=({"volumes": [], "sample": {}}, [])), \
             mock.patch.object(watch, "check_launchd", return_value=({}, [], {})), \
             mock.patch.object(watch, "check_http", return_value=({}, [])), \
             mock.patch.object(watch, "check_imap", return_value=({}, [])), \
             mock.patch.object(watch, "_run_scan", side_effect=lambda fn, seconds, **args: fn(**args)), \
             mock.patch.object(watch, "read_telegram_env", return_value={"enabled": True}), \
             mock.patch.object(watch, "_dispatch_telegram", return_value=(True, "sent")) as send:
            report = watch.run_once({"state_dir": str(self.state)}, now=at("23T19:00"))
        send.assert_called_once()
        self.assertIn("EP83", send.call_args.args[2])
        self.assertFalse(report["ok"])
        self.assertEqual(report["produce_check"]["path"], str(self.state / "grid.json"))


if __name__ == "__main__":
    unittest.main()
