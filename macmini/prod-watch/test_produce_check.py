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
    if len(stamp) >= 10 and stamp[4] == "-":
        return datetime.fromisoformat(stamp + "+08:00")
    return datetime.fromisoformat("2026-12-" + stamp + "+08:00")


class GridTests(unittest.TestCase):
    def setUp(self):
        env_tmp = os.environ.get("TMPDIR")
        base = Path(env_tmp) if env_tmp else HERE.parents[1] / ".tmp"
        base.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "podcast"
        self.feed_root = Path(temp.name) / "drive-feed"
        self.deadman_state = Path(temp.name) / "deadman-state"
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
        return pc.build_grid(self.root, at(stamp), deadlines, feed_root=self.feed_root)["episodes"]

    def test_cutoff_slots_and_pending(self):
        g = self.grid("22T20:59")
        self.assertEqual(set(g), {"ep82", "ep83"})
        wed, fri = g["ep83"]["cells"], g["ep82"]["cells"]
        self.assertEqual(len(wed), 20)
        self.assertEqual(wed["1"]["status"], "not_due")
        self.assertEqual(wed["8"]["status"], "not_applicable")
        self.assertEqual(wed["19"]["deadline"], at("23T17:00").isoformat())
        self.assertEqual(wed["20"]["status"], "not_applicable")
        self.assertEqual(fri["4"]["status"], "not_applicable")
        self.assertEqual(fri["11"]["status"], "missing")
        self.assertEqual(fri["11"]["deadline"], at("18T19:15").isoformat())
        self.assertEqual(fri["19"]["deadline"], at("18T17:00").isoformat())
        self.assertEqual(fri["20"]["deadline"], at("18T19:45").isoformat())
        self.assertEqual(self.grid(deadlines={"11": pc.PENDING})["ep84"]["cells"]["11"]["status"], "undefined")
        self.assertEqual(fri["9"]["deadline"], at("18T18:35").isoformat())
        self.assertEqual(wed["3"]["deadline"], at("23T18:30").isoformat())
        self.assertEqual(fri["3"]["deadline"], at("18T18:30").isoformat())
        self.assertEqual(wed["18"]["deadline"], at("24T12:00").isoformat())
        self.assertEqual(self.grid("22T21:01")["ep83"]["cells"]["1"]["status"], "missing")
        for stamp, expected in (("23T18:45", "not_due"), ("23T20:59", "not_due"), ("23T21:00", "missing")):
            cells = self.grid(stamp)["ep83"]["cells"]
            for index in ("12", "13"):
                self.assertEqual(cells[index]["status"], expected)
        cells = self.grid("23T20:59", {"13": "0 20:55"})["ep83"]["cells"]
        self.assertEqual(cells["13"]["status"], "missing")

    def test_friday_scan_boundary(self):
        self.assertEqual(self.grid("25T20:59")["ep84"]["cells"]["8"]["status"], "not_due")
        for time, expected in (("20:59:59", "ok"), ("21:00:00", "ok"), ("21:00:01", "late")):
            self.write("ep84/biaotai-raw-scan.json", {
                "evidence": _syn_evidence_rows(), "metadata": {"generated_at_asia_taipei": at("25T" + time).isoformat()}})
            cell = self.grid()["ep84"]["cells"]["8"]
            self.assertEqual(cell["deadline"], at("25T21:00").isoformat())
            self.assertEqual(cell["status"], expected)

    def test_variants_and_time_sources(self):
        self.write("ep83/editorial-intake.late-start.json", {"episode": "EP83", "candidate_union": _syn_candidates(), "captured_at": "2026-12-23T08:00:00Z"})
        self.write("ep83/recording-market-pack.json", {"episode": 83, "rows": _syn_market_rows(), "fetched_at": "2026-12-23 16:01:00"})
        self.write("ep83/sector-board.json", {"rows": _syn_sector_rows(), "window": {"fetched_at": "2026-12-23 18:30:01"}})
        self.write("ep83/cowork/brief.research.json", {"episode_number": 83, "required_inputs": _syn_inputs(), "task": {"goal": "demo", "required_sections": ["one"]}})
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
            "episode": "ep84", "issued_at": at("25T17:16").isoformat(), "calls": [{"kind": "CASH", "reason": "觀望"}]})
        cells = self.grid()["ep84"]["cells"]
        self.assertEqual(cells["10"]["status"], "ok")
        self.assertEqual(cells["10"]["deadline"], at("25T22:05").isoformat())
        self.assertEqual(cells["10"]["final_deadline"], at("25T22:05").isoformat())
        cells = self.grid(deadlines={"10": "0 17:15", "10_final": "0 19:20", "11": "0 21:00"})["ep84"]["cells"]
        self.assertEqual(cells["10"]["status"], "late")
        self.assertEqual(cells["10"]["final_deadline"], at("25T19:20").isoformat())
        self.assertEqual(cells["11"]["status"], "missing")
        cells = self.grid(deadlines={"10_final": pc.PENDING})["ep84"]["cells"]
        self.assertIsNone(cells["10"]["final_deadline"])
        self.assertEqual(cells["10"]["status"], "ok")

    def receive(self, revision, raw, stamp="23T17:00"):
        if len(raw) < 1000:
            raw = raw + b"\n" + ("正" * 1000).encode("utf-8")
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

    def test_preflight_survives_receipt_rewrites_but_not_a_new_script(self):
        # drive-receive re-verifies every delivery each round and rewrites receipt.json (EP83, 2026-12-23).
        path = "data/recording-preflight/ep83/latest.json"
        self.write(path, {"checked_draft": self.receive(0, b"script")})
        receipt = json.loads((self.root / "data/drive-received/ep83/r0/receipt.json").read_text())
        self.write("data/drive-received/ep83/r0/receipt.json", dict(receipt, revision_listing={"files": []}))
        self.assertEqual(self.grid()["ep83"]["cells"]["14"]["status"], "ok")
        self.receive(0, b"another script")
        self.assertIn("稿件 SHA", self.grid()["ep83"]["cells"]["14"]["reason"])

    def cycle(self, **options):
        cfg = options.get("config", {})
        if isinstance(cfg, dict):
            cfg = dict(cfg)
            if "produce_check" not in cfg or isinstance(cfg["produce_check"], dict):
                pc_cfg = dict(cfg.get("produce_check") or {})
                pc_cfg.setdefault("drive_feed_root", str(self.feed_root))
                pc_cfg.setdefault("deadman_state_dir", str(self.deadman_state))
                cfg["produce_check"] = pc_cfg
        with mock.patch.object(watch, "PODCAST_ROOT", str(self.root)):
            return watch._produce_watch(cfg, self.state, at(options.get("stamp", "23T19:00")),
                                        options.get("check_only", False), options.get("no_notify", False), self.dispatch)

    def test_checked_draft_revision_accepts_folder_or_integer_only(self):
        path = "data/recording-preflight/ep83/latest.json"
        for revision in (0, 3, 10):
            record = self.receive(revision, b"valid")
            for value in (revision, f"r{revision}"):
                self.write(path, {"checked_draft": dict(record, revision=value)})
                cell = self.grid()["ep83"]["cells"]["14"]
                self.assertEqual((cell["status"], cell["draft_revision"]), ("ok", revision))
        for value in (True, False, None, 10.0, -1, "10", "r010", "r-1", "r10 ", "R10", [], {}):
            self.write(path, {"checked_draft": dict(record, revision=value)})
            cell = self.grid()["ep83"]["cells"]["14"]
            self.assertEqual(cell["status"], "missing", value)
            self.assertIn("revision 欄位格式不對", cell["reason"])
        self.write(path, {"checked_draft": dict(record, revision="r9")})
        self.assertIn("未檢查最新", self.grid()["ep83"]["cells"]["14"]["reason"])

    def test_preflight_alerts_require_explicit_enablement_but_grid_is_checked(self):
        self.receive(3, b"valid")
        self.cycle()
        self.assertNotIn("錄音前檢查", self.dispatch.call_args.args[0])
        cell = json.loads((self.state / "grid.json").read_text())["episodes"]["ep83"]["cells"]["14"]
        self.assertEqual((cell["status"], cell["deadline"]), ("missing", at("23T17:15").isoformat()))
        self.cycle(config={"produce_check": {"preflight_enabled": "false"}})
        self.assertEqual(self.dispatch.call_count, 1)
        enabled = {"produce_check": {"preflight_enabled": True}}
        self.cycle(config=enabled)
        self.cycle(config=enabled)
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertIn("EP83 第 14 項 錄音前檢查 缺件", self.dispatch.call_args.args[0])

    def test_invalid_settings_still_report_checker_failure(self):
        _, issues = self.cycle(config={"produce_check": None})
        self.assertEqual(issues[0]["key"], "produce:checker:worker")
        self.dispatch.assert_not_called()
        self.cycle(config={"produce_check": None})
        self.dispatch.assert_called_once()

    def test_alternative_replacement_reports_current_path_with_first_proof(self):
        path = "ep83/market-pack.json"
        alternate = "ep83/recording-market-pack.json"
        first = self.write(path, {"rows": _syn_market_rows(), "fetched_at": at("23T17:30").isoformat()})
        state = {"sent": {"ep83:4": "missing"}, "baseline": 82}
        watch._record_first_outputs({"episodes": self.grid()}, state)
        (self.root / path).unlink()
        self.write(alternate, {"rows": _syn_market_rows(2, "2026-12-23") + [{"date": "2026-12-23", "market": "mkt2", "index_close": 200}], "fetched_at": at("23T19:00").isoformat()})
        grid = {"episodes": self.grid()}
        watch._record_first_outputs(grid, state)
        cell = grid["episodes"]["ep83"]["cells"]["4"]
        self.assertEqual((cell["status"], cell["sha256"], cell["current"]["path"]), ("ok", first, alternate))
        self.assertIn(alternate, watch._produce_events(grid, state)[1]["ep83:4"][1])

    def test_history_distinguishes_unknown_mtime_from_proven_late(self):
        self.registry["episodes"]["ep81"] = {"air_date": "2026-12-16", "slot_type": "wed"}
        self.write("episode-registry.json", self.registry)
        self.write("data/industry-map-series-state.json", {"episodes": [{"episode": 81}]})
        self.write("ep82/biaotai-raw-scan.json", {
            "evidence": _syn_evidence_rows(), "metadata": {"generated_at_asia_taipei": at("18T21:01").isoformat()}})
        grid = self.grid()
        cell = grid["ep81"]["cells"]["6"]
        self.assertEqual((cell["status"], cell["reason"]), ("undefined", "有檔案，時間無法確認"))
        self.assertEqual(grid["ep82"]["cells"]["8"]["status"], "late")
        self.cycle()
        self.assertNotIn("EP81", self.dispatch.call_args.args[0])
        self.assertNotIn("EP82", self.dispatch.call_args.args[0])
        state = json.loads((self.state / "produce-state.json").read_text())
        self.assertNotIn("ep81:6", state["first_outputs"])
        # An on-time observation made before a later shared-file rewrite wins.
        state["first_outputs"]["ep81:6"] = dict(path=cell["path"], produced_at=at("16T17:00").isoformat(),
                                                  sha256="a" * 64, bytes=128, time_source="mtime")
        watch._record_first_outputs(grid={"episodes": grid}, previous=state)
        self.assertEqual(cell["status"], "ok")
        self.assertEqual(cell["current"]["produced_at"], at("23T15:00").isoformat())

    def test_upgrade_ignores_jo43_overwritten_timestamps_in_both_state_copies(self):
        self.registry["episodes"].update({
            f"ep{ep}": {"air_date": "2026-12-" + day, "slot_type": "wed"}
            for ep, day in ((77, "02"), (79, "09"), (81, "16"))})
        self.write("episode-registry.json", self.registry)
        path = "data/industry-map-series-state.json"
        digest = self.write(path, {"episodes": [{"episode": ep} for ep in (77, 79, 81)]})
        old = dict(path=path, produced_at=at("16T17:00").isoformat(), bytes=(self.root / path).stat().st_size,
                   time_source="mtime", sha256=digest)
        state = {"sent": {}, "baseline": 82, "generation": 1,
                 "first_outputs": {f"ep{ep}:6": old for ep in (77, 79, 81)}}
        self.state.mkdir()
        for name in ("produce-state.json", "produce-state-backup.json"):
            (self.state / name).write_text(json.dumps(state))
        for time in ("16T17:00", "23T17:00"):
            stamp = at(time).timestamp()
            os.utime(self.root / path, (stamp, stamp))
            self.cycle(stamp="21T07:10")
            grid = json.loads((self.state / "grid.json").read_text())["episodes"]
            for ep in ("ep77", "ep79"):
                cell = grid[ep]["cells"]["6"]
                self.assertEqual((cell["status"], cell["reason"]), ("undefined", "有檔案，時間無法確認"))
            self.assertEqual(grid["ep81"]["cells"]["6"]["status"], "ok")
            self.assertEqual(grid["ep81"]["cells"]["6"]["produced_at"], old["produced_at"])
        self.dispatch.assert_not_called()

    def test_card_mtime_and_first_sha_survive_receipt_and_file_rewrites(self):
        folder = "data/drive-received/ep83/cards/r0/"

        def card(raw, time):
            digest = self.write(folder + pc.CARDS, raw)
            stamp = at(time).timestamp()
            os.utime(self.root / folder / pc.CARDS, (stamp, stamp))
            self.write(folder + "receipt.json", dict(episode=83, revision=0, complete=True,
                       at=at("23T22:30").isoformat(), files=[dict(name=pc.CARDS, sha256=digest, bytes=len(raw))]))
            return digest

        first = card(b'{"cards":[1]}', "23T20:15")
        grid = self.grid("23T20:30")
        cell = grid["ep83"]["cells"]["13"]
        self.assertEqual((cell["status"], cell["time_source"]), ("not_due", "mtime"))
        self.assertEqual(cell["produced_at"], at("23T20:15").isoformat())
        state = {}
        watch._record_first_outputs({"episodes": grid}, state)
        for time in ("23T20:15", "23T20:00", "23T22:00"):
            current = card(b'{"cards":[2]}', time)
            grid = self.grid()
            watch._record_first_outputs({"episodes": grid}, state)
            cell = grid["ep83"]["cells"]["13"]
            self.assertEqual((cell["status"], cell["sha256"], cell["current"]["sha256"]), ("ok", first, current))
            self.assertEqual(cell["produced_at"], at("23T20:15").isoformat())
        self.write(folder + pc.CARDS, b'{"cards":[3]}')
        grid = self.grid()
        watch._record_first_outputs({"episodes": grid}, state)
        self.assertEqual(grid["ep83"]["cells"]["13"]["status"], "missing")

    def test_final_list_and_lexicon_still_require_valid_current_files(self):
        issuance = "ep84/research-mainline-shadow-issuance.json"
        lexicon = "data/voice-lexicon-candidates/ep84.json"
        first = self.write(issuance, {"calls": [{"kind": "CASH", "reason": "觀望"}], "issued_at": at("25T22:05").isoformat()})
        original = self.write(lexicon, {"candidates": [{"word": "名詞甲"}]})
        self.cycle(stamp="25T22:06", no_notify=True)
        self.write(issuance, {"calls": [{"kind": "STOCK", "stock_id": "SYN001"}], "issued_at": at("25T22:45").isoformat()})
        self.write(lexicon, {"candidates": [{"word": "名詞乙"}]})
        stamp = at("26T12:30").timestamp()
        os.utime(self.root / lexicon, (stamp, stamp))
        self.assertEqual(self.grid()["ep84"]["cells"]["10"]["status"], "late")
        self.cycle(stamp="26T13:00", no_notify=True)
        cells = json.loads((self.state / "grid.json").read_text())["episodes"]["ep84"]["cells"]
        for index, digest in (("10", first), ("18", original)):
            self.assertEqual((cells[index]["status"], cells[index]["sha256"]), ("ok", digest))
            self.assertNotEqual(cells[index]["current"]["sha256"], digest)
        (self.root / issuance).unlink()
        self.write(lexicon, b"")
        self.cycle(stamp="26T13:00", no_notify=True)
        cells = json.loads((self.state / "grid.json").read_text())["episodes"]["ep84"]["cells"]
        for index in ("10", "18"):
            self.assertEqual(cells[index]["status"], "missing")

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
        self.write(path, {"rows": _syn_sector_rows(100), "window": {"fetched_at": at("23T16:00").isoformat()}})
        self.cycle(no_notify=True)
        self.write(path, {"rows": _syn_sector_rows(101), "window": {"fetched_at": at("23T18:50").isoformat()}})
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
        self.write("ep83/sector-board.json", {"rows": _syn_sector_rows(), "window": {"fetched_at": at("23T18:50").isoformat()}})
        self.cycle()
        self.cycle()
        self.assertEqual(self.dispatch.call_count, 3)
        self.assertIn("族群榜 已補上（逾期）", self.dispatch.call_args.args[0])
        self.assertIn("晚 20 分鐘，檔案已經有了", self.dispatch.call_args.args[0])

    def test_missing_and_late_messages_deduplicate_by_episode_and_kind(self):
        path = "ep83/sector-board.json"
        self.write(path, {"rows": _syn_sector_rows(), "window": {"fetched_at": at("23T18:31:01").isoformat()}})
        self.cycle(stamp="26T13:00")
        lines = self.dispatch.call_args.args[0].splitlines()
        late = next(line for line in lines if "EP83 第 5 項 族群榜" in line)
        for word in ("晚 2 分鐘", "檔案已經有了", path, "2026-12-23 18:31:01", "期限 2026-12-23 18:30"):
            self.assertIn(word, late)
        self.assertNotIn("缺", late)
        settlement = next(line for line in lines if "第 11 項" in line)
        self.assertIn("EP84 第 11 項 開獎自動入帳 缺件 ep82/research-mainline-shadow-settlement.json", settlement)
        for ep in ("EP83", "EP84"):
            for index in range(15, 19):
                missing = next(line for line in lines if f"{ep} 第 {index} 項" in line)
                self.assertIn("缺件 " + pc.ITEMS[index].paths[0].format(ep=ep.lower()), missing)
                self.assertIn("先確認 MacBook 的 auto-transcript 有沒有在跑", missing)
                self.assertNotIn("分鐘", missing)
        self.cycle(stamp="26T13:00")
        self.assertEqual(self.dispatch.call_count, 1)
        (self.root / path).unlink()
        self.cycle(stamp="26T13:00")
        self.cycle(stamp="26T13:00")
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertIn("EP83 第 5 項 族群榜 缺件 " + path, self.dispatch.call_args.args[0])

    def test_checker_failure_dedup_and_recovery_preserves_cell_history(self):
        self.cycle()
        self.write("episode-registry.json", b"{")
        self.cycle()
        self.assertEqual(self.dispatch.call_count, 1)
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
        self.write("ep83/market-pack.json", {"rows": _syn_market_rows(2), "fetched_at": at("23T19:00").isoformat()})
        self.write("ep83/recording-market-pack.json", {"rows": _syn_market_rows(3), "fetched_at": "2026-12-23T17:00:00.5+0800"})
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
        self.assertNotIn("EP84 registry", msg)
        self.assertIn("EP83", msg)
        state = self.state / "produce-state.json"
        state.write_text("{")
        self.cycle()
        self.assertIn("EP84 registry", self.dispatch.call_args.args[0])
        self.assertNotIn("通知紀錄讀取失敗", self.dispatch.call_args.args[0])
        self.assertNotIn("EP83", self.dispatch.call_args.args[0])
        self.cycle()
        self.assertIn("通知紀錄讀取失敗", self.dispatch.call_args.args[0])
        self.assertNotIn("EP83", self.dispatch.call_args.args[0])
        self.cycle()
        self.assertEqual(self.dispatch.call_count, 3)
        self.assertEqual(state.read_text(), "{")
        self.assertEqual(len(json.loads((self.state / "grid.json").read_text())["episodes"]["ep83"]["cells"]), 20)


    def test_empty_nested_payload_is_not_an_output(self):
        for delta in ({"rows": []}, {"status": "ready"}, {"twse": None}, {"rows": [{"status": "ok"}]}):
            self.write("ep83/editorial-intake.postclose-delta.json", {"market_delta": delta})
            self.assertEqual(self.grid()["ep83"]["cells"]["2"]["status"], "missing")
        self.write("ep83/editorial-intake.postclose-delta.json", {
            "market_delta": {"rows": [{"market": "demo", "date": "2026-12-23", "index_close": 1}]}})
        self.assertEqual(self.grid()["ep83"]["cells"]["2"]["status"], "ok")

    def test_friday_settlement_belongs_to_the_previous_friday(self):
        good = {"contract_version": "research-mainline-shadow-settlement-v1", "episode": "ep82",
                "status": "CLOSED_CASH", "settled_at": "2026-12-25T08:31:00.123Z"}
        path = "ep82/research-mainline-shadow-settlement.json"

        def cell(stamp="26T12:01"):
            return self.grid(stamp)["ep84"]["cells"]["11"]

        self.assertEqual((cell("25T19:14")["status"], cell()["status"]), ("not_due", "missing"))
        self.assertEqual(cell()["path"], path)
        # Another episode, the retired daily file and a list without a result do not count.
        self.write("ep84/reveal-daily.json", {"series": {"demo": [{"date": "2026-12-25", "open": 1, "close": 1}]}})
        for change in ({"episode": "ep84"}, {"status": ""}, {"status": "RUNNING"}, {"settled_at": None}, {"contract_version": "issuance-v1"}):
            self.write(path, {**good, **change})
            self.assertEqual(cell()["status"], "missing", change)
        self.write(path, good)
        self.assertEqual((cell()["status"], cell()["produced_at"]), ("ok", "2026-12-25T16:31:00.123000+08:00"))
        self.write(path, {**good, "settled_at": "2026-12-25T11:15:01Z"})
        self.assertEqual(cell()["status"], "late")
        self.assertEqual(self.grid()["ep83"]["cells"]["11"]["status"], "not_applicable")
        # A week without a list was recorded on Saturday. It must not make Friday look settled.
        self.write(path, {**good, "status": "MISSED_ISSUANCE", "settled_at": "2026-12-20T04:42:00Z"})
        for stamp in ("25T10:00", "26T12:01"):
            missed = cell(stamp)
            self.assertEqual((missed["status"], missed["produced_at"], missed["deadline"]), ("not_applicable", None, None))
            self.assertIn("沒有名單", missed["reason"])
        # Order in the registry and a cancelled Friday do not matter.
        self.registry["episodes"]["ep183"] = {"air_date": "2026-12-18", "slot_type": "fri", "status": "cancelled"}
        for _ in range(2):
            self.write("episode-registry.json", self.registry)
            self.assertEqual(cell()["path"], path)
            self.registry["episodes"] = dict(reversed(self.registry["episodes"].items()))
        self.write("episode-registry.json", self.registry)
        self.assertEqual(cell()["path"], path)

    def test_first_friday_of_the_registry_has_no_settlement(self):
        self.assertEqual(self.grid()["ep82"]["cells"]["11"]["status"], "missing")

    def test_checker_alert_keys_distinguish_causes_episodes_and_baseline(self):
        state = {"sent": {}, "baseline": 82}
        grid = {"episodes": {"ep83": {"cells": {}}}, "errors": {
            "receipt:ep82": "historical", "receipt:ep83": "current"}}
        issues, changes, _ = watch._produce_events(grid, state)
        self.assertEqual([issue["key"] for issue in issues], ["produce:checker:receipt:ep83"])
        self.assertFalse(changes)
        self.assertEqual(watch._produce_events(grid, state)[1], {})
        _, changes, _ = watch._produce_events(grid, state, preflight_enabled=True)
        self.assertEqual(set(changes), {"checker:receipt:ep83"})
        state["sent"]["checker:receipt:ep83"] = "error"
        grid["errors"]["receipt:ep84"] = "new"
        self.assertEqual(watch._produce_events(grid, state, preflight_enabled=True)[1], {})
        _, changes, _ = watch._produce_events(grid, state, preflight_enabled=True)
        self.assertEqual(set(changes), {"checker:receipt:ep84"})
        for error in ("timeout", "storage", "worker", "timeout"):
            _, changes, _ = watch._produce_events({"errors": {error: "failed"}}, state)
            self.assertFalse(changes)
            _, changes, _ = watch._produce_events({"errors": {error: "failed"}}, state)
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

    def timeout_cycle(self, **options):
        with mock.patch.object(watch, "PRODUCE_SCAN_SECONDS", 0), mock.patch.object(watch, "SCAN_GRACE_SECONDS", 0):
            return self.cycle(**options)

    def saved_state(self):
        return json.loads((self.state / "produce-state.json").read_text())

    def quiet_registry(self):
        # A valid scan below the notification baseline isolates checker messages.
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep83": {"air_date": "2026-12-23", "slot_type": "wed", "status": "cancelled"},
        }})

    def test_single_timeout_visible_then_silently_clears(self):
        self.quiet_registry()
        report, issues = self.timeout_cycle()
        self.assertEqual(issues[0]["key"], "produce:checker:timeout")
        self.assertEqual(report["error"], "逾時")
        self.assertEqual(json.loads(Path(report["path"]).read_text())["errors"], {"timeout": "逾時"})
        self.dispatch.assert_not_called()
        self.assertEqual(self.saved_state()["checker_streaks"], {"checker:timeout": 1})
        self.assertEqual(self.saved_state()["sent"], {})
        self.cycle()
        self.assertEqual(self.saved_state()["checker_streaks"], {})
        self.timeout_cycle()
        self.dispatch.assert_not_called()

    def test_check_only_skips_count_and_no_notify_counts_without_delivery(self):
        self.timeout_cycle(check_only=True)
        self.assertFalse(self.state.exists())
        self.timeout_cycle()
        self.dispatch.assert_not_called()
        self.assertEqual(self.saved_state()["checker_streaks"], {"checker:timeout": 1})
        self.timeout_cycle(no_notify=True)
        self.dispatch.assert_not_called()
        self.assertEqual(self.saved_state()["checker_streaks"], {"checker:timeout": 2})
        self.assertEqual(self.saved_state()["sent"], {})
        self.timeout_cycle()
        self.dispatch.assert_called_once()

    def test_second_timeout_alerts_once_then_recovers_once(self):
        self.quiet_registry()
        self.timeout_cycle()
        self.dispatch.assert_not_called()
        self.timeout_cycle()
        self.dispatch.assert_called_once()
        self.assertIn("逾時", self.dispatch.call_args.args[0])
        self.assertEqual(self.saved_state()["sent"], {"checker:timeout": "error"})
        self.timeout_cycle()
        self.dispatch.assert_called_once()
        self.cycle()
        self.assertIn("驗收器已恢復（timeout）", self.dispatch.call_args.args[0])
        self.cycle()
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertEqual(self.saved_state()["sent"], {})

    def test_failed_checker_delivery_does_not_trigger_recovery(self):
        self.quiet_registry()
        self.dispatch.return_value = (False, "failed")
        self.timeout_cycle()
        self.timeout_cycle()
        self.dispatch.assert_called_once()
        self.assertEqual(self.saved_state()["sent"], {})
        self.dispatch.return_value = (True, "sent")
        self.cycle()
        self.dispatch.assert_called_once()

    def test_legacy_sent_timeout_recovers_on_first_scan(self):
        self.quiet_registry()
        self.state.mkdir()
        (self.state / "produce-state.json").write_text(json.dumps(
            {"baseline": 82, "sent": {"checker:timeout": "error"}}))
        self.cycle()
        self.assertIn("驗收器已恢復（timeout）", self.dispatch.call_args.args[0])
        self.assertEqual(self.saved_state()["sent"], {})
        self.cycle()
        self.dispatch.assert_called_once()

    def test_run_once_report_uses_existing_dispatch(self):
        with mock.patch.object(watch, "PODCAST_ROOT", str(self.root)), \
             mock.patch.object(watch, "check_disk", return_value=({"volumes": [], "sample": {}}, [])), \
             mock.patch.object(watch, "check_launchd", return_value=({}, [], {})), \
             mock.patch.object(watch, "check_http", return_value=({}, [])), \
             mock.patch.object(watch, "check_imap", return_value=({}, [])), \
             mock.patch.object(watch, "_run_scan", side_effect=lambda fn, seconds, **args: fn(**args)), \
             mock.patch.object(watch, "read_telegram_env", return_value={"enabled": True}), \
             mock.patch.object(watch, "_dispatch_telegram", return_value=(True, "sent")) as send:
            report = watch.run_once(
                {
                    "state_dir": str(self.state),
                    "produce_check": {
                        "drive_feed_root": str(self.feed_root),
                        "deadman_state_dir": str(self.deadman_state),
                    },
                    "band_check": {"bundles": []},
                    "feed_offload": False,
                },
                now=at("23T19:00"),
            )
        send.assert_called_once()
        self.assertIn("EP83", send.call_args.args[2])
        self.assertFalse(report["ok"])
        self.assertEqual(report["produce_check"]["path"], str(self.state / "grid.json"))

    def holiday_postclose(self):
        return {
            "episode": "EP84",
            "air_date": "2026-12-25(Fri)",
            "built_at": "2026-12-25T13:17:04+08:00",
            "market_delta": {
                "before_as_of": "2026-12-24(Thu)",
                "after_as_of": "2026-12-24(Thu)",
                "new_sessions": [],
                "rows": [],
            },
            "required_rechecks": [
                "2026-12-25 上市與上櫃行憲紀念日休市；行情截至 2026-12-24，不存在 2026-12-25 收盤或當日法人資料。"
            ],
        }

    def test_postclose_delta_accepts_regular_day_and_valid_holiday(self):
        self.write("ep83/editorial-intake.postclose-delta.json", {
            "episode": "EP83",
            "air_date": "2026-12-23(Wed)",
            "built_at": "2026-12-23T16:01:04+08:00",
            "market_delta": {
                "before_as_of": "2026-12-22(Tue)",
                "after_as_of": "2026-12-23(Wed)",
                "new_sessions": ["2026-12-23(Wed)"],
                "rows": [
                    {"date": "2026-12-23(Wed)", "market": "twse", "index_close": 37271.13},
                    {"date": "2026-12-23(Wed)", "market": "tpex", "index_close": 289.94},
                ],
            },
        })
        self.write("ep84/editorial-intake.postclose-delta.json", self.holiday_postclose())
        episodes = self.grid("25T18:31")
        self.assertEqual(episodes["ep83"]["cells"]["2"]["status"], "ok")
        holiday = episodes["ep84"]["cells"]["2"]
        self.assertEqual(holiday["status"], "ok")
        self.assertEqual(holiday["produced_at"], "2026-12-25T13:17:04+08:00")

    def test_postclose_delta_rejects_incomplete_holiday_without_raising(self):
        missing_rows = "缺盤後行情 market_delta.rows"
        bad_holiday = "休市日行情沒有到最後交易日"
        cases = []
        for label, rechecks in (
            ("omitted", None),
            ("empty", []),
            ("unrelated", ["其他待確認"]),
            ("non_string", [None, 123]),
            ("other_day", ["2026-09-25 上市與上櫃中秋節休市；行情截至 2026-09-24，不存在 2026-09-25 收盤或當日法人資料。"]),
        ):
            doc = self.holiday_postclose()
            if label == "omitted":
                doc.pop("required_rechecks")
            else:
                doc["required_rechecks"] = rechecks
            cases.append((f"rechecks_{label}", doc, missing_rows))
        doc = self.holiday_postclose()
        doc["required_rechecks"] = None
        cases.append(("rechecks_null", doc, missing_rows))

        for label, before, after in (
            ("stale_after", "2026-12-23(Wed)", "2026-12-23(Wed)"),
            ("mismatch_before_after", "2026-12-23(Wed)", "2026-12-24(Thu)"),
            ("equal_air_date", "2026-12-25(Fri)", "2026-12-25(Fri)"),
            ("invalid_date", "2026-02-30(Mon)", "2026-02-30(Mon)"),
            ("null_date", None, None),
        ):
            doc = self.holiday_postclose()
            doc["market_delta"]["before_as_of"] = before
            doc["market_delta"]["after_as_of"] = after
            if label == "equal_air_date":
                doc["required_rechecks"] = [doc["required_rechecks"][0].replace("截至 2026-12-24，", "截至 2026-12-25，")]
            cases.append((label, doc, bad_holiday))

        for label, sessions in (("non_empty_sessions", ["2026-12-25(Fri)"]), ("null_sessions", None)):
            doc = self.holiday_postclose()
            doc["market_delta"]["new_sessions"] = sessions
            cases.append((label, doc, bad_holiday))

        for label, air_date in (("other_air_date", "2026-12-24(Thu)"), ("null_air_date", None), ("missing_air_date", "")):
            doc = self.holiday_postclose()
            if label == "missing_air_date":
                doc.pop("air_date")
            else:
                doc["air_date"] = air_date
            cases.append((label, doc, bad_holiday))

        for label, rows in (("rows_null", None), ("rows_missing", None), ("rows_dict", {})):
            doc = self.holiday_postclose()
            if label == "rows_missing":
                doc["market_delta"].pop("rows")
            else:
                doc["market_delta"]["rows"] = rows
            cases.append((label, doc, missing_rows))

        for label, doc, expected_reason in cases:
            self.write("ep84/editorial-intake.postclose-delta.json", doc)
            cell = self.grid("25T18:31")["ep84"]["cells"]["2"]
            self.assertEqual(cell["status"], "missing", label)
            self.assertEqual(cell["reason"], expected_reason, label)

    def test_postclose_delta_rejects_empty_or_stale_regular_day(self):
        cases = (
            ("empty_rows", {"rows": []}, "缺盤後行情 market_delta.rows"),
            ("prev_day_with_weekday", {"rows": [{"date": "2026-12-22(Tue)", "market": "twse", "index_close": 1}]},
             "盤後行情不是播出日的"),
            ("prev_day_plain", {"rows": [{"date": "2026-12-22", "market": "twse", "index_close": 1}]},
             "盤後行情不是播出日的"),
            ("incomplete_air_plus_stale", {"rows": [
                {"date": "2026-12-23(Wed)", "market": "twse"},
                {"date": "2026-12-22(Tue)", "market": "twse", "index_close": 1},
            ]}, "盤後行情不是播出日的"),
        )
        for label, delta, expected_reason in cases:
            self.write("ep83/editorial-intake.postclose-delta.json", {"market_delta": delta})
            cell = self.grid("25T18:31")["ep83"]["cells"]["2"]
            self.assertEqual(cell["status"], "missing", label)
            self.assertEqual(cell["reason"], expected_reason, label)

    def test_holiday_postclose_watch_suppresses_false_alert_and_still_alerts_when_absent(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep84": self.registry["episodes"]["ep84"],
        }})
        self.write("ep84/editorial-intake.preclose.json", {
            "episode": "EP84", "candidate_union": _syn_candidates(), "captured_at": at("24T20:00").isoformat()})
        self.write("ep84/cowork/brief.research.json", {
            "episode": "EP84", "required_inputs": _syn_inputs(), "task": {"goal": "g", "required_sections": ["s"]}})
        self.write("ep84/research-mainline-shadow-issuance.json", {
            "episode": "EP84", "issued_at": at("25T17:15").isoformat(), "calls": [{"kind": "CASH", "reason": "休市"}]})
        (self.feed_root / "runs").mkdir(parents=True, exist_ok=True)
        (self.feed_root / "runs/fri-1.json").write_text(json.dumps({"checked_at": "2026-12-25T08:15:00Z"}))
        (self.feed_root / "state").mkdir(parents=True, exist_ok=True)
        (self.feed_root / "state/2026-12-25-fri-1.json").write_text(json.dumps({
            "status": "DONE", "preparation": {"episode": "ep84", "status": "READY_PARTIAL"},
            "upload": {"status": "DONE", "verified_files": ["x"], "readback_path": "runs/fri-1.json"},
        }))
        postclose = "ep84/editorial-intake.postclose-delta.json"
        self.write(postclose, self.holiday_postclose())

        _, issues = self.cycle(stamp="25T18:31")
        self.assertEqual(issues, [])
        self.dispatch.assert_not_called()

        (self.root / postclose).unlink()
        _, issues = self.cycle(stamp="25T18:31")
        self.assertEqual([issue["key"] for issue in issues], ["produce:ep84:2"])
        self.dispatch.assert_called_once()
        self.assertIn("EP84 第 2 項 盤後補料 缺件", self.dispatch.call_args.args[0])


def _syn_candidates(n=10):
    return [{"stock_id": f"SYN{i:03d}", "name": f"樣本{i}"} for i in range(n)]


def _syn_inputs(n=10):
    return [{"path": f"ep83/in-{i}.json", "sha256": f"{i:064x}"} for i in range(n)]


def _syn_market_rows(n=2, day="2026-12-23"):
    return [{"date": day, "market": f"mkt{i}", "index_close": 100 + i} for i in range(n)]


def _syn_sector_rows(n=100):
    return [{"security": {"stock_id": f"SYN{i:03d}"}, "measures": {"return_pct": i * 0.1}} for i in range(n)]


def _syn_evidence_rows(n=100):
    return [{"stock_id": f"SYN{i:03d}", "metrics": {"score": i}} for i in range(n)]


def _syn_short_candidates(n=1, from_cue=0):
    return [{"from_cue": from_cue + i, "hook_text": f"鉤子{i}"} for i in range(n)]


def _syn_lexicon_candidates(n=1):
    return [{"word": f"名詞{i}"} for i in range(n)]


def _syn_md(ep, body_chars=1200, heading=None):
    head = heading if heading is not None else f"# EP{ep} 合成測試標題\n"
    return (head + "\n" + ("測" * body_chars) + "\n").encode("utf-8")


def _syn_srt(body_chars=1200):
    chunks = []
    pos = 0
    idx = 1
    while pos < body_chars:
        take = min(40, body_chars - pos)
        chunks.append(f"{idx}\n00:00:{idx % 60:02d},000 --> 00:00:{(idx + 1) % 60:02d},000\n{'字' * take}\n")
        pos += take
        idx += 1
    return "\n".join(chunks).encode("utf-8")


class Jo60Tests(unittest.TestCase):
    def setUp(self):
        env_tmp = os.environ.get("TMPDIR")
        base = Path(env_tmp) if env_tmp else HERE.parents[1] / ".tmp"
        base.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "podcast"
        self.feed_root = Path(temp.name) / "drive-feed"
        self.state = Path(temp.name) / "state"
        self.deadman_state = Path(temp.name) / "deadman-state"
        self.registry = {"episodes": {
            "ep82": {"air_date": "2026-12-18", "slot_type": "fri"},
            "ep83": {"air_date": "2026-12-23", "slot_type": "wed"},
            "ep84": {"air_date": "2026-12-25", "slot_type": "fri"},
        }}
        self.write("episode-registry.json", self.registry)
        self.dispatch = mock.Mock(return_value=(True, "sent"))

    def write(self, rel, obj, root=None, mtime="23T15:00"):
        base = root or self.root
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        path.write_bytes(raw)
        stamp = at(mtime).timestamp()
        os.utime(path, (stamp, stamp))
        return hashlib.sha256(raw).hexdigest()

    def grid(self, stamp="26T12:01", deadlines=None):
        return pc.build_grid(self.root, at(stamp), deadlines, feed_root=self.feed_root)

    def cycle(self, **options):
        cfg = dict(options.get("config", {}))
        pc_cfg = dict(cfg.get("produce_check", {}))
        pc_cfg.setdefault("drive_feed_root", str(self.feed_root))
        pc_cfg.setdefault("deadman_state_dir", str(self.deadman_state))
        cfg["produce_check"] = pc_cfg
        with mock.patch.object(watch, "PODCAST_ROOT", str(self.root)):
            return watch._produce_watch(cfg, self.state, at(options.get("stamp", "23T19:00")),
                                        options.get("check_only", False), options.get("no_notify", False), self.dispatch)

    def test_q01_relost_after_restored_requires_two_rounds(self):
        path = "ep83/sector-board.json"
        self.write(path, {"rows": _syn_sector_rows(), "window": {"fetched_at": at("23T16:00").isoformat()}})
        (self.root / path).unlink()
        self.cycle(stamp="23T19:00")
        self.assertEqual(self.dispatch.call_count, 1)
        self.write(path, {"rows": _syn_sector_rows(), "window": {"fetched_at": at("23T16:00").isoformat()}})
        self.cycle(stamp="23T19:15")
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertIn("已補上", self.dispatch.call_args.args[0])

        (self.root / path).unlink()
        self.cycle(stamp="23T19:30")
        self.assertEqual(self.dispatch.call_count, 2)  # round 1 silent
        self.write(path, {"rows": _syn_sector_rows(), "window": {"fetched_at": at("23T16:00").isoformat()}})
        self.cycle(stamp="23T19:45")  # recovered -> streak reset
        self.assertEqual(self.dispatch.call_count, 2)
        (self.root / path).unlink()
        self.cycle(stamp="23T20:00")  # round 1 again
        self.assertEqual(self.dispatch.call_count, 2)
        self.cycle(stamp="23T20:15")  # round 2 -> alert again
        self.assertEqual(self.dispatch.call_count, 3)
        self.assertIn("EP83 第 5 項 族群榜 缺件", self.dispatch.call_args.args[0])

    def test_q01_relost_after_late_restored_requires_two_rounds(self):
        path = "ep83/sector-board.json"
        self.write(path, {"rows": _syn_sector_rows(), "window": {"fetched_at": at("23T18:35").isoformat()}})
        self.cycle(stamp="23T19:00")  # sent as late
        self.assertEqual(self.dispatch.call_count, 1)
        self.write(path, {"rows": _syn_sector_rows(), "window": {"fetched_at": at("23T16:00").isoformat()}})
        self.cycle(stamp="23T19:15")  # late -> ok -> late_restored
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertIn("已補上", self.dispatch.call_args.args[0])
        (self.root / path).unlink()
        self.cycle(stamp="23T19:30")  # round 1 silent
        self.assertEqual(self.dispatch.call_count, 2)
        self.cycle(stamp="23T19:45")  # round 2 -> alert
        self.assertEqual(self.dispatch.call_count, 3)
        self.assertIn("EP83 第 5 項 族群榜 缺件", self.dispatch.call_args.args[0])

    def test_review_round1_minor_fixes(self):
        # m2: cancelled with air_date=None is skipped cleanly (no registry error).
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep83": self.registry["episodes"]["ep83"],
            "ep84": {"slot_type": "fri", "status": "cancelled", "air_date": None},
        }})
        g = self.grid("26T12:01")
        self.assertNotIn("ep84", g["episodes"])
        self.assertNotIn("registry:ep84", g.get("errors", {}))

        # m3: both state files damaged -> backup is renamed once, not renamed again on second save.
        self.state.mkdir(parents=True, exist_ok=True)
        for name in ("produce-state.json", "produce-state-backup.json"):
            (self.state / name).write_text("{corrupt", encoding="utf-8")
        self.cycle(stamp="23T19:00")
        self.assertTrue((self.state / "produce-state-backup.json").is_file())
        self.assertEqual(len(list(self.state.glob("*.bad"))), 1)
        saved = json.loads((self.state / "produce-state-backup.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["generation"], 1)

        # m4: unreadable older receipt falls back to later complete revision.
        if os.geteuid() != 0:
            r0 = self.root / "data/drive-received/ep83/r0/receipt.json"
            self.write("data/drive-received/ep83/r0/receipt.json", b"{}")
            r0.chmod(0o000)
            self.addCleanup(r0.chmod, 0o644)
            raw = _syn_md(83, 1200)
            d = self.write("data/drive-received/ep83/r1/" + pc.SCRIPT, raw)
            self.write("data/drive-received/ep83/r1/receipt.json", {
                "episode": "ep83", "revision": 1, "complete": True, "at": at("23T19:00").isoformat(),
                "files": [{"name": pc.SCRIPT, "sha256": d, "bytes": len(raw)}],
            })
            self.assertEqual(self.grid("23T21:01")["episodes"]["ep83"]["cells"]["12"]["status"], "ok")

        # m5: naive checked_at in drive-feed readback is treated as UTC.
        self.write("runs/naive-rb.json", {"checked_at": "2026-12-23T08:40:00"}, root=self.feed_root)
        self.write("state/2026-12-23-wed.json", {
            "status": "DONE",
            "preparation": {"episode": "ep83"},
            "upload": {"status": "DONE", "verified_files": ["x"], "readback_path": "runs/naive-rb.json"},
        }, root=self.feed_root)
        cell19 = self.grid("25T20:00")["episodes"]["ep83"]["cells"]["19"]
        self.assertEqual(cell19["produced_at"], "2026-12-23T16:40:00+08:00")

        # m6: STOPPED without preparation reports STOPPED, not episode mismatch.
        self.write("state/2026-12-23-wed.json", {"status": "STOPPED"}, root=self.feed_root)
        cell19 = self.grid("25T20:00")["episodes"]["ep83"]["cells"]["19"]
        self.assertEqual(cell19["status"], "missing")
        self.assertIn("STOPPED", cell19["reason"])
        self.assertNotIn("集號不符", cell19["reason"])

        # m7: huge integer does not raise OverflowError in _has_value.
        self.write("ep83/market-pack.json", {
            "rows": [
                {"date": "2026-12-23", "market": "mkt0", "index_close": 10**400},
                {"date": "2026-12-23", "market": "mkt1", "index_close": 200},
            ],
            "fetched_at": at("23T17:00").isoformat(),
        })
        self.assertEqual(self.grid("25T20:00")["episodes"]["ep83"]["cells"]["4"]["status"], "ok")

    def test_q02_rescheduled_deadline_realerts_and_legacy_state_does_not_spam(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep83": {"air_date": "2026-12-23", "slot_type": "wed"},
        }})
        self.cycle(stamp="23T19:00")
        self.assertEqual(self.dispatch.call_count, 1)
        self.assertIn("EP83 第 5 項", self.dispatch.call_args.args[0])
        # Legacy state without sent_deadlines must not re-alert on same deadline.
        saved = json.loads((self.state / "produce-state.json").read_text())
        saved.pop("sent_deadlines", None)
        for name in ("produce-state.json", "produce-state-backup.json"):
            (self.state / name).write_text(json.dumps(saved))
        self.cycle(stamp="23T19:15")
        self.assertEqual(self.dispatch.call_count, 1)
        # Reschedule ep83 to 12/30: before new deadline no alert; after new deadline re-alert.
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep83": {"air_date": "2026-12-30", "slot_type": "wed"},
        }})
        self.cycle(stamp="30T18:00")
        before_msg = self.dispatch.call_args.args[0]
        self.assertNotIn("EP83 第 5 項", before_msg)
        before_count = self.dispatch.call_count
        self.cycle(stamp="30T18:31")
        self.assertEqual(self.dispatch.call_count, before_count + 1)
        self.assertIn("EP83 第 5 項 族群榜 缺件", self.dispatch.call_args.args[0])
        self.assertIn("2026-12-30 18:30", self.dispatch.call_args.args[0])
        self.cycle(stamp="30T18:45")
        self.assertEqual(self.dispatch.call_count, before_count + 1)

    def test_q03_unregistered_wed_or_fri_after_noon_alerts_once(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
        }})
        self.assertIsNone(self.grid("23T11:59").get("unregistered_today"))
        self.assertEqual(self.grid("23T12:00").get("unregistered_today"), "2026-12-23")
        self.assertIsNone(self.grid("24T13:00").get("unregistered_today"))  # Thu
        self.assertEqual(self.grid("25T12:00").get("unregistered_today"), "2026-12-25")
        self.cycle(stamp="23T12:00")
        self.assertIn("今天沒有登記集數；停播請登記成 cancelled，並保留 air_date", self.dispatch.call_args.args[0])
        self.cycle(stamp="23T12:15")
        self.assertEqual(self.dispatch.call_count, 1)
        # Cancelled entry counts as registered.
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep83": {"air_date": "2026-12-23", "slot_type": "wed", "status": "cancelled"},
        }})
        self.assertIsNone(self.grid("23T12:00").get("unregistered_today"))

    def test_q04_cancelled_episode_is_skipped_entirely(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep84": {"air_date": "2026-12-25", "slot_type": "fri", "status": "cancelled"},
        }})
        g = self.grid("26T12:01")
        self.assertNotIn("ep84", g["episodes"])
        self.assertIsNone(g.get("unregistered_today"))
        _, issues = self.cycle(stamp="26T12:01")
        self.assertEqual([i for i in issues if "ep84" in i["key"]], [])

    def test_q05_future_content_timestamp_over_5m_is_missing_not_late(self):
        self.write("ep83/sector-board.json", {
            "rows": _syn_sector_rows(),
            "window": {"fetched_at": (at("23T18:30") + timedelta(days=30)).isoformat()},
        })
        cell = self.grid("23T18:31")["episodes"]["ep83"]["cells"]["5"]
        self.assertEqual(cell["status"], "missing")
        self.assertIn("內容寫的時間在未來，不能當證據", cell["reason"])
        msg = watch._produce_detail("5", cell)
        self.assertNotIn("43200", msg)
        self.assertNotIn("檔案已經有了", msg)

        self.write("ep83/sector-board.json", {
            "rows": _syn_sector_rows(),
            "window": {"fetched_at": (at("23T18:31") + timedelta(minutes=4)).isoformat()},
        })
        self.assertEqual(self.grid("23T18:31")["episodes"]["ep83"]["cells"]["5"]["status"], "late")

    def test_q06_q07_unreadable_file_waits_two_rounds_and_says_open_error(self):
        if os.geteuid() == 0:
            self.skipTest("chmod 000 does not deny root")
        path = self.root / "ep83/ep83-逐字稿.md"
        self.write("ep83/ep83-逐字稿.md", _syn_md(83, 2200))
        path.chmod(0o000)
        self.addCleanup(path.chmod, 0o644)
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep83": self.registry["episodes"]["ep83"],
        }})
        self.cycle(stamp="24T12:01")
        self.assertNotIn("逐字稿", self.dispatch.call_args.args[0])
        path.chmod(0o644)
        self.cycle(stamp="24T12:16")  # recovered after 1 round -> silent
        self.assertEqual(self.dispatch.call_count, 1)

        path.chmod(0o000)
        self.cycle(stamp="24T12:31")
        self.assertEqual(self.dispatch.call_count, 1)
        self.cycle(stamp="24T12:46")
        self.assertEqual(self.dispatch.call_count, 2)
        msg = self.dispatch.call_args.args[0]
        self.assertIn("檔案打不開，先查權限或外接碟", msg)
        self.assertNotIn("缺件", msg)
        self.assertNotIn("auto-transcript", msg)

    def test_q08_q09_content_thresholds(self):
        # #1 candidate_union >= 10 with stock_id and name
        self.write("ep83/editorial-intake.preclose.json", {"candidate_union": _syn_candidates(9), "captured_at": at("22T20:00").isoformat()})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["1"]["status"], "missing")
        self.write("ep83/editorial-intake.preclose.json", {"candidate_union": _syn_candidates(10), "captured_at": at("22T20:00").isoformat()})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["1"]["status"], "ok")
        # #3 required_inputs >= 10 with path and sha256
        task = {"goal": "g", "required_sections": ["s"]}
        self.write("ep83/cowork/brief.research.json", {"required_inputs": _syn_inputs(9), "task": task})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["3"]["status"], "missing")
        self.write("ep83/cowork/brief.research.json", {"required_inputs": _syn_inputs(10), "task": task})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["3"]["status"], "ok")
        # #4 rows >= 2 with date, market, index_close
        self.write("ep83/market-pack.json", {"rows": _syn_market_rows(1), "fetched_at": at("23T17:00").isoformat()})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["4"]["status"], "missing")
        self.write("ep83/market-pack.json", {"rows": _syn_market_rows(2), "fetched_at": at("23T17:00").isoformat()})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["4"]["status"], "ok")
        # #5 rows >= 100 with security and measures
        self.write("ep83/sector-board.json", {"rows": _syn_sector_rows(99), "window": {"fetched_at": at("23T17:00").isoformat()}})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["5"]["status"], "missing")
        self.write("ep83/sector-board.json", {"rows": _syn_sector_rows(100), "window": {"fetched_at": at("23T17:00").isoformat()}})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["5"]["status"], "ok")
        # #8 evidence >= 100 with stock_id and metrics
        self.write("ep84/biaotai-raw-scan.json", {"evidence": _syn_evidence_rows(99), "metadata": {"generated_at_asia_taipei": at("25T20:00").isoformat()}})
        self.assertEqual(self.grid()["episodes"]["ep84"]["cells"]["8"]["status"], "missing")
        self.write("ep84/biaotai-raw-scan.json", {"evidence": _syn_evidence_rows(100), "metadata": {"generated_at_asia_taipei": at("25T20:00").isoformat()}})
        self.assertEqual(self.grid()["episodes"]["ep84"]["cells"]["8"]["status"], "ok")
        # #10 STOCK requires stock_id; CASH requires reason
        for bad_calls in ([{"kind": "STOCK"}], [{"kind": "STOCK", "stock_id": ""}], [{"kind": "CASH"}], [{"kind": "CASH", "reason": " "}]):
            self.write("ep84/research-mainline-shadow-issuance.json", {"episode": "ep84", "issued_at": at("25T17:10").isoformat(), "calls": bad_calls})
            self.assertEqual(self.grid()["episodes"]["ep84"]["cells"]["10"]["status"], "missing", bad_calls)
        for good_calls in ([{"kind": "STOCK", "stock_id": "SYN001"}], [{"kind": "CASH", "reason": "等待訊號"}]):
            self.write("ep84/research-mainline-shadow-issuance.json", {"episode": "ep84", "issued_at": at("25T17:10").isoformat(), "calls": good_calls})
            self.assertEqual(self.grid()["episodes"]["ep84"]["cells"]["10"]["status"], "ok", good_calls)
        # #12 script >= 1000 chars excluding # lines and blank lines
        folder = "data/drive-received/ep83/r0/"
        for raw, ok in ((b"# EP83 title\n\n", False), (_syn_md(83, 999), False), (_syn_md(83, 1000), True)):
            d = self.write(folder + pc.SCRIPT, raw)
            self.write(folder + "receipt.json", {"episode": "ep83", "revision": 0, "complete": True, "at": at("23T19:00").isoformat(), "files": [{"name": pc.SCRIPT, "sha256": d, "bytes": len(raw)}]})
            self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["12"]["status"], "ok" if ok else "missing")
        # #13 requires top-level dict with at least one non-empty dict or list value.
        cfolder = "data/drive-received/ep83/cards/r0/"
        for raw, ok in (
            (b'{"episode":"ep83"}', False),
            (b'{"episode":"ep83","cards":[]}', False),
            (b'{"episode":"ep83","sets":[{"id":"s1"}]}', True),
            (b'{"episode":"ep83","px":{"SYN001":100}}', True),
            (b'{"episode":"ep83","series":[{"date":"2026-12-23"}]}', True),
            (b'{"episode":"ep83","cards":{"main":{"title":"demo"}}}', True),
        ):
            d = self.write(cfolder + pc.CARDS, raw, mtime="23T19:00")
            self.write(cfolder + "receipt.json", {"episode": "ep83", "revision": 0, "complete": True, "at": at("23T19:00").isoformat(), "files": [{"name": pc.CARDS, "sha256": d, "bytes": len(raw)}]})
            cell = self.grid()["episodes"]["ep83"]["cells"]["13"]
            self.assertEqual(cell["status"], "ok" if ok else "missing", raw)
            if not ok:
                self.assertIn("圖卡資料是空的", cell["reason"], raw)
        # #15 transcript >= 2000 chars
        self.write("ep83/ep83-逐字稿.md", _syn_md(83, 1999))
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["15"]["status"], "missing")
        self.write("ep83/ep83-逐字稿.md", _syn_md(83, 2000))
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["15"]["status"], "ok")
        # #16 srt >= 1000 chars excluding index and timecode
        self.write("ep83/published-asr.srt", _syn_srt(999))
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["16"]["status"], "missing")
        self.write("ep83/published-asr.srt", _syn_srt(1000))
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["16"]["status"], "ok")
        # #17 candidates >= 1 with from_cue and hook_text (0 allowed)
        self.write("ep83/shorts-candidates.json", {"candidates": [{"from_cue": 0, "hook_text": ""}]})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["17"]["status"], "missing")
        self.write("ep83/shorts-candidates.json", {"candidates": _syn_short_candidates(1, from_cue=0)})
        self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["17"]["status"], "ok")
        # #18 every candidate must have word; empty fails
        for payload, ok in (({"candidates": []}, False), ({"candidates": [{"word": "甲"}, {"word": ""}]}, False), ({"candidates": _syn_lexicon_candidates(2)}, True)):
            self.write("data/voice-lexicon-candidates/ep83.json", payload)
            self.assertEqual(self.grid()["episodes"]["ep83"]["cells"]["18"]["status"], "ok" if ok else "missing")

    def test_q10_copied_old_sha_and_wrong_md_heading(self):
        self.write("episode-registry.json", {"episodes": {
            "ep81": {"air_date": "2026-12-16", "slot_type": "wed"},
            "ep82": self.registry["episodes"]["ep82"],
            "ep83": self.registry["episodes"]["ep83"],
        }})
        payload = {"rows": _syn_sector_rows(), "window": {"fetched_at": at("16T17:00").isoformat()}}
        self.write("ep81/sector-board.json", payload)
        self.write("ep83/sector-board.json", payload)
        g = self.grid("26T12:01")["episodes"]
        self.assertEqual(g["ep81"]["cells"]["5"]["status"], "ok")
        self.assertEqual(g["ep83"]["cells"]["5"]["status"], "missing")
        self.assertIn("跟 EP81 一模一樣", g["ep83"]["cells"]["5"]["reason"])

        self.write("ep83/ep83-逐字稿.md", _syn_md(83, 2200, heading="# EP81 舊標題\n"))
        cell = self.grid("26T12:01")["episodes"]["ep83"]["cells"]["15"]
        self.assertEqual(cell["status"], "missing")
        self.assertIn("寫的是 EP81", cell["reason"])

        self.write("ep83/ep83-逐字稿.md", _syn_md(83, 2200, heading="# EP83 回顧 EP81\n"))
        self.assertEqual(self.grid("26T12:01")["episodes"]["ep83"]["cells"]["15"]["status"], "ok")

    def test_q14_item2_late_start_must_be_after_1330(self):
        for clock, expected in (("08:00:00", "missing"), ("13:30:00", "missing"), ("13:31:00", "ok")):
            self.write("ep83/editorial-intake.late-start.json", {
                "episode": "ep83", "candidate_union": _syn_candidates(10),
                "captured_at": f"2026-12-23T{clock}+08:00",
            })
            self.assertEqual(self.grid("23T18:31")["episodes"]["ep83"]["cells"]["2"]["status"], expected, clock)
        # Item 1 still accepts 08:00 (late relative to -1 21:00).
        self.write("ep83/editorial-intake.late-start.json", {
            "episode": "ep83", "candidate_union": _syn_candidates(10),
            "captured_at": "2026-12-23T08:00:00+08:00",
        })
        self.assertEqual(self.grid("23T18:31")["episodes"]["ep83"]["cells"]["1"]["status"], "late")

    def test_q15_preview_complete_verifies_files_and_containment(self):
        j_raw = b'{"ok":true}'
        m_raw = b"# preview\n"
        j_sha = self.write("ep84/biaotai-preview/generations/g1/biaotai-scan.json", j_raw, mtime="25T18:00")
        m_sha = self.write("ep84/biaotai-preview/generations/g1/biaotai-scan.md", m_raw, mtime="25T18:00")
        marker = {
            "episode": "ep84",
            "json": {"path": "ep84/biaotai-preview/generations/g1/biaotai-scan.json", "bytes": len(j_raw), "sha256": j_sha},
            "md": {"path": "ep84/biaotai-preview/generations/g1/biaotai-scan.md", "bytes": len(m_raw), "sha256": m_sha},
        }
        self.write("ep84/biaotai-preview/preview-complete.json", marker, mtime="25T18:00")
        self.assertEqual(self.grid("25T18:40")["episodes"]["ep84"]["cells"]["9"]["status"], "ok")

        (self.root / marker["md"]["path"]).unlink()
        self.assertEqual(self.grid("25T18:40")["episodes"]["ep84"]["cells"]["9"]["status"], "missing")

        self.write(marker["md"]["path"], m_raw + b"x", mtime="25T18:00")
        self.assertEqual(self.grid("25T18:40")["episodes"]["ep84"]["cells"]["9"]["status"], "missing")

        self.write("ep82/leak.md", m_raw, mtime="25T18:00")
        bad_marker = dict(marker, md=dict(marker["md"], path="ep82/leak.md"))
        self.write("ep84/biaotai-preview/preview-complete.json", bad_marker, mtime="25T18:00")
        self.assertEqual(self.grid("25T18:40")["episodes"]["ep84"]["cells"]["9"]["status"], "missing")

    def test_q16_item11_checks_all_episodes_on_previous_friday(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": {"air_date": "2026-12-18", "slot_type": "fri"},
            "ep83": {"air_date": "2026-12-18", "slot_type": "fri"},
            "ep84": {"air_date": "2026-12-25", "slot_type": "fri"},
        }})
        for ep in ("ep82", "ep83"):
            self.write(f"{ep}/research-mainline-shadow-settlement.json", {
                "contract_version": "research-mainline-shadow-settlement-v1",
                "episode": ep, "status": "CLOSED_CASH", "settled_at": "2026-12-25T10:00:00Z",
            })
        self.assertEqual(self.grid("25T19:20")["episodes"]["ep84"]["cells"]["11"]["status"], "ok")
        (self.root / "ep82/research-mainline-shadow-settlement.json").unlink()
        cell = self.grid("25T19:20")["episodes"]["ep84"]["cells"]["11"]
        self.assertEqual(cell["status"], "missing")
        self.assertIn("EP82", cell["reason"])

    def test_q17_bad_older_receipt_falls_back_to_later_complete_revision(self):
        self.write("data/drive-received/ep83/r0/receipt.json", b"")
        raw = _syn_md(83, 1200)
        d = self.write("data/drive-received/ep83/r1/" + pc.SCRIPT, raw)
        self.write("data/drive-received/ep83/r1/receipt.json", {
            "episode": "ep83", "revision": 1, "complete": True, "at": at("23T19:00").isoformat(),
            "files": [{"name": pc.SCRIPT, "sha256": d, "bytes": len(raw)}],
        })
        self.assertEqual(self.grid("23T21:01")["episodes"]["ep83"]["cells"]["12"]["status"], "ok")

        self.write("data/drive-received/ep83/cards/r0/receipt.json", b"{broken")
        craw = b'{"episode":"ep83","cards":[{"id":1}]}'
        cd = self.write("data/drive-received/ep83/cards/r1/" + pc.CARDS, craw, mtime="23T19:00")
        self.write("data/drive-received/ep83/cards/r1/receipt.json", {
            "episode": "ep83", "revision": 1, "complete": True, "at": at("23T19:00").isoformat(),
            "files": [{"name": pc.CARDS, "sha256": cd, "bytes": len(craw)}],
        })
        self.assertEqual(self.grid("23T21:01")["episodes"]["ep83"]["cells"]["13"]["status"], "ok")

    def test_q23_readonly_state_dir_sends_once_via_external_marker_or_silent_if_both_ro(self):
        if os.geteuid() == 0:
            self.skipTest("chmod 0555 does not deny root")
        self.state.mkdir(parents=True, exist_ok=True)
        self.state.chmod(0o555)
        self.addCleanup(self.state.chmod, 0o755)
        report, _ = self.cycle(stamp="23T19:00")
        self.assertIn("state_error", report)
        self.assertEqual(self.dispatch.call_count, 1)
        self.assertIn("通知紀錄存不進去，今天先不逐項通知", self.dispatch.call_args.args[0])
        self.cycle(stamp="23T19:15")
        self.assertEqual(self.dispatch.call_count, 1)

        # Both state dirs unwritable -> 0 alerts, still report state_error.
        self.dispatch.reset_mock()
        other_dm = self.state.parent / "dm-ro"
        other_dm.mkdir()
        other_dm.chmod(0o555)
        self.addCleanup(other_dm.chmod, 0o755)
        report2, _ = self.cycle(stamp="23T19:30", config={"produce_check": {"deadman_state_dir": str(other_dm)}})
        self.assertIn("state_error", report2)
        self.dispatch.assert_not_called()

    def test_d_drive_feed_items_19_and_20(self):
        outside = self.root.parent / "outside-readback.json"
        outside.write_text(json.dumps({"checked_at": "2026-12-23T08:30:00Z"}), encoding="utf-8")
        self.write("runs/wed-rb.json", {"checked_at": "2026-12-23T08:40:00Z"}, root=self.feed_root)
        self.write("state/2026-12-23-wed.json", {
            "status": "DONE",
            "preparation": {"episode": "ep83", "status": "READY_PARTIAL"},
            "upload": {"status": "DONE", "verified_files": ["item"], "readback_path": str(self.feed_root / "runs/wed-rb.json")},
        }, root=self.feed_root)
        self.write("state/2026-12-25-fri-1.json", {
            "status": "DONE",
            "preparation": {"episode": "ep84", "status": "READY_PARTIAL"},
            "upload": {"status": "DONE", "verified_files": ["item"], "readback_path": str(outside)},
        }, root=self.feed_root, mtime="25T16:50")
        self.write("state/2026-12-25-fri-2.json", {
            "status": "DONE",
            "preparation": {"episode": "ep84", "status": "READY_PARTIAL"},
            "upload": {"status": "DONE", "verified_files": ["item"], "readback_path": "runs/missing.json"},
        }, root=self.feed_root, mtime="25T19:46")

        g = self.grid("25T20:00")["episodes"]
        self.assertEqual(g["ep83"]["cells"]["19"]["status"], "ok")
        self.assertEqual(g["ep83"]["cells"]["19"]["produced_at"], "2026-12-23T16:40:00+08:00")
        self.assertEqual(g["ep83"]["cells"]["20"]["status"], "not_applicable")
        # Outside readback must not be used -> falls back to mtime.
        self.assertEqual(g["ep84"]["cells"]["19"]["status"], "ok")
        self.assertEqual(g["ep84"]["cells"]["19"]["time_source"], "mtime")
        self.assertEqual(g["ep84"]["cells"]["20"]["status"], "late")

        for label, doc, word in (
            ("stopped_empty_upload", {"status": "STOPPED", "preparation": {"episode": "ep83"}, "upload": {}}, "STOPPED"),
            ("stopped_both", {"status": "STOPPED", "preparation": {"episode": "ep83"}, "upload": {"status": "STOPPED"}}, "STOPPED"),
            ("empty_verified", {"status": "DONE", "preparation": {"episode": "ep83"}, "upload": {"status": "DONE", "verified_files": []}}, "讀回核對"),
            ("wrong_episode", {"status": "DONE", "preparation": {"episode": "ep82"}, "upload": {"status": "DONE", "verified_files": ["x"]}}, "集號不符"),
        ):
            self.write("state/2026-12-23-wed.json", doc, root=self.feed_root)
            c = self.grid("25T20:00")["episodes"]["ep83"]["cells"]["19"]
            self.assertEqual(c["status"], "missing", label)
            self.assertIn(word, c["reason"], label)

        # Configurable deadlines.
        self.assertEqual(
            self.grid("25T20:00", deadlines={"19_wed": "0 16:30"})["episodes"]["ep83"]["cells"]["19"]["status"],
            "missing",
        )
        self.write("state/2026-12-23-wed.json", {
            "status": "DONE", "preparation": {"episode": "ep83"},
            "upload": {"status": "DONE", "verified_files": ["x"], "readback_path": "runs/wed-rb.json"},
        }, root=self.feed_root)
        self.assertEqual(
            self.grid("25T20:00", deadlines={"19_wed": "0 16:30"})["episodes"]["ep83"]["cells"]["19"]["status"],
            "late",
        )

    def test_jo61_fri_pack2_1922_delivery_no_false_alert_and_ok_after_1945(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep84": self.registry["episodes"]["ep84"],
        }})
        self.cycle(stamp="25T19:16")
        for call in self.dispatch.call_args_list:
            self.assertNotIn("放料第二包", call.args[0])
            self.assertNotIn("EP84 第 20 項", call.args[0])

        self.write("runs/fri-2-rb.json", {"checked_at": "2026-12-25T11:22:00+00:00"}, root=self.feed_root, mtime="25T19:22")
        self.write("state/2026-12-25-fri-2.json", {
            "status": "DONE",
            "preparation": {"episode": "ep84", "status": "READY_PARTIAL"},
            "upload": {"status": "DONE", "verified_files": ["item"], "readback_path": "runs/fri-2-rb.json"},
        }, root=self.feed_root, mtime="25T19:22")

        self.cycle(stamp="25T19:31")
        for call in self.dispatch.call_args_list:
            self.assertNotIn("放料第二包", call.args[0])
            self.assertNotIn("EP84 第 20 項", call.args[0])

        self.cycle(stamp="25T19:46")
        for call in self.dispatch.call_args_list:
            self.assertNotIn("放料第二包", call.args[0])
            self.assertNotIn("EP84 第 20 項", call.args[0])

        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep84"]["cells"]["20"]
        self.assertEqual(cell["status"], "ok")
        self.assertEqual(cell["produced_at"], "2026-12-25T19:22:00+08:00")
        self.assertEqual(cell["time_source"], "content")
        self.assertEqual(cell["deadline"], at("25T19:45").isoformat())

    def test_jo61_fri_pack2_missing_silent_before_1945_alerts_from_1946(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep84": self.registry["episodes"]["ep84"],
        }})
        self.cycle(stamp="25T19:44")
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep84"]["cells"]["20"]
        self.assertEqual(cell["status"], "not_due")
        self.assertEqual(cell["deadline"], at("25T19:45").isoformat())
        for call in self.dispatch.call_args_list:
            self.assertNotIn("放料第二包", call.args[0])
            self.assertNotIn("EP84 第 20 項", call.args[0])

        before_calls = self.dispatch.call_count
        _, issues = self.cycle(stamp="25T19:46")
        self.assertEqual(self.dispatch.call_count, before_calls + 1)
        self.assertIn("produce:ep84:20", [i["key"] for i in issues])
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep84"]["cells"]["20"]
        self.assertEqual(cell["status"], "missing")
        msg = self.dispatch.call_args.args[0]
        self.assertIn("EP84 第 20 項 放料第二包 缺件", msg)
        self.assertIn("state/2026-12-25-fri-2.json", msg)
        self.assertIn("2026-12-25 19:45", msg)

    def test_jo62_item10_2110_and_retry_2155_no_false_alert(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep86": {"air_date": "2027-01-01", "slot_type": "fri"},
        }})
        for stamp in ("2027-01-01T17:21", "2027-01-01T19:16", "2027-01-01T21:05"):
            self.cycle(stamp=stamp)
            for call in self.dispatch.call_args_list:
                self.assertNotIn("自動選股名單", call.args[0])
                self.assertNotIn("EP86 第 10 項", call.args[0])

        issuance = "ep86/research-mainline-shadow-issuance.json"
        self.write(issuance, {
            "episode": "ep86",
            "issued_at": "2027-01-01T13:10:00+00:00",
            "calls": [{"kind": "STOCK", "stock_id": "SYN001"}],
        }, mtime="2027-01-01T21:10")
        self.cycle(stamp="2027-01-01T21:21")
        for call in self.dispatch.call_args_list:
            self.assertNotIn("自動選股名單", call.args[0])
            self.assertNotIn("EP86 第 10 項", call.args[0])
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep86"]["cells"]["10"]
        self.assertEqual(cell["produced_at"], "2027-01-01T21:10:00+08:00")
        self.assertEqual(cell["time_source"], "content")
        self.assertIsNone(cell["reason"])
        self.assertEqual(cell["status"], "not_due")
        self.assertEqual(cell["deadline"], "2027-01-01T22:05:00+08:00")
        self.assertEqual(cell["final_deadline"], "2027-01-01T22:05:00+08:00")

        self.cycle(stamp="2027-01-01T22:06")
        for call in self.dispatch.call_args_list:
            self.assertNotIn("自動選股名單", call.args[0])
            self.assertNotIn("EP86 第 10 項", call.args[0])
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep86"]["cells"]["10"]
        self.assertEqual(cell["status"], "ok")
        self.assertEqual(cell["produced_at"], "2027-01-01T21:10:00+08:00")
        self.assertEqual(cell["deadline"], "2027-01-01T22:05:00+08:00")

        # Variant B: retried run finishes at 21:55.
        (self.root / issuance).unlink()
        self.state = self.state.parent / "state-retry"
        self.dispatch.reset_mock()
        for stamp in ("2027-01-01T21:21", "2027-01-01T21:50"):
            self.cycle(stamp=stamp)
            for call in self.dispatch.call_args_list:
                self.assertNotIn("自動選股名單", call.args[0])
                self.assertNotIn("EP86 第 10 項", call.args[0])
        self.write(issuance, {
            "episode": "ep86",
            "issued_at": "2027-01-01T13:55:00+00:00",
            "calls": [{"kind": "STOCK", "stock_id": "SYN001"}],
        }, mtime="2027-01-01T21:55")
        self.cycle(stamp="2027-01-01T22:06")
        for call in self.dispatch.call_args_list:
            self.assertNotIn("自動選股名單", call.args[0])
            self.assertNotIn("EP86 第 10 項", call.args[0])
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep86"]["cells"]["10"]
        self.assertEqual(cell["status"], "ok")
        self.assertEqual(cell["produced_at"], "2027-01-01T21:55:00+08:00")
        self.assertEqual(cell["time_source"], "content")
        self.assertEqual(cell["deadline"], "2027-01-01T22:05:00+08:00")

    def test_jo62_item10_cash_issuance_counts_as_delivered(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep86": {"air_date": "2027-01-01", "slot_type": "fri"},
        }})
        self.write("ep86/research-mainline-shadow-issuance.json", {
            "episode": "ep86",
            "issued_at": "2027-01-01T13:10:00+00:00",
            "calls": [{"kind": "CASH", "reason": "觀望"}],
        }, mtime="2027-01-01T21:10")
        _, issues = self.cycle(stamp="2027-01-01T22:06")
        self.assertNotIn("produce:ep86:10", [i["key"] for i in issues])
        for call in self.dispatch.call_args_list:
            self.assertNotIn("自動選股名單", call.args[0])
            self.assertNotIn("EP86 第 10 項", call.args[0])
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep86"]["cells"]["10"]
        self.assertEqual(cell["status"], "ok")
        self.assertEqual(cell["produced_at"], "2027-01-01T21:10:00+08:00")
        self.assertEqual(cell["deadline"], "2027-01-01T22:05:00+08:00")
        self.assertEqual(cell["final_deadline"], "2027-01-01T22:05:00+08:00")

    def test_jo62_item10_missing_silent_before_2205_alerts_from_2206(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep86": {"air_date": "2027-01-01", "slot_type": "fri"},
        }})
        self.cycle(stamp="2027-01-01T22:04")
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep86"]["cells"]["10"]
        self.assertEqual(cell["status"], "not_due")
        self.assertEqual(cell["deadline"], "2027-01-01T22:05:00+08:00")
        for call in self.dispatch.call_args_list:
            self.assertNotIn("自動選股名單", call.args[0])
            self.assertNotIn("EP86 第 10 項", call.args[0])

        before_calls = self.dispatch.call_count
        _, issues = self.cycle(stamp="2027-01-01T22:06")
        self.assertEqual(self.dispatch.call_count, before_calls + 1)
        self.assertIn("produce:ep86:10", [i["key"] for i in issues])
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep86"]["cells"]["10"]
        self.assertEqual(cell["status"], "missing")
        msg = self.dispatch.call_args.args[0]
        self.assertIn("EP86 第 10 項 自動選股名單 缺件", msg)
        self.assertIn("ep86/research-mainline-shadow-issuance.json", msg)
        self.assertIn("2027-01-01 22:05", msg)

        self.cycle(stamp="2027-01-01T22:21")
        self.assertEqual(self.dispatch.call_count, before_calls + 1)

    def test_jo62_upgrade_does_not_realert_or_restore_ep84_item10_missing(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep84": self.registry["episodes"]["ep84"],
        }})
        fri_items = (1, 2, 3, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 19, 20)
        saved = {
            "baseline": 82,
            "generation": 1,
            "sent": {f"ep84:{i}": "missing" for i in fri_items},
            "sent_deadlines": {"ep84:10": "2026-12-25T17:20:00+08:00"},
        }
        self.state.mkdir(parents=True, exist_ok=True)
        for name in ("produce-state.json", "produce-state-backup.json"):
            (self.state / name).write_text(json.dumps(saved), encoding="utf-8")

        self.cycle(stamp="27T10:00")
        self.cycle(stamp="27T10:15")
        self.dispatch.assert_not_called()
        cell = json.loads((self.state / "grid.json").read_text(encoding="utf-8"))["episodes"]["ep84"]["cells"]["10"]
        self.assertEqual(cell["status"], "missing")
        self.assertEqual(cell["deadline"], "2026-12-25T22:05:00+08:00")
        after = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(after["sent"]["ep84:10"], "missing")

    def test_jo62_item10_rescheduled_to_another_day_realerts_once(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep84": {"air_date": "2027-01-01", "slot_type": "fri"},
        }})
        fri_items = (1, 2, 3, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 19, 20)
        saved = {
            "baseline": 82,
            "generation": 1,
            "sent": {f"ep84:{i}": "missing" for i in fri_items},
            "sent_deadlines": {"ep84:10": "2026-12-25T17:20:00+08:00"},
        }
        self.state.mkdir(parents=True, exist_ok=True)
        for name in ("produce-state.json", "produce-state-backup.json"):
            (self.state / name).write_text(json.dumps(saved), encoding="utf-8")

        self.cycle(stamp="2027-01-01T22:04")
        for call in self.dispatch.call_args_list:
            self.assertNotIn("EP84 第 10 項", call.args[0])
            self.assertNotIn("自動選股名單", call.args[0])

        before_calls = self.dispatch.call_count
        self.cycle(stamp="2027-01-01T22:06")
        self.assertEqual(self.dispatch.call_count, before_calls + 1)
        msg = self.dispatch.call_args.args[0]
        self.assertIn("EP84 第 10 項 自動選股名單 缺件", msg)
        self.assertIn("2027-01-01 22:05", msg)

        self.cycle(stamp="2027-01-01T22:21")
        self.assertEqual(self.dispatch.call_count, before_calls + 1)

    def test_jo62_overflow_sent_deadline_falls_back_to_realert_once_via_cycle(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep84": self.registry["episodes"]["ep84"],
        }})
        fri_items = (1, 2, 3, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 19, 20)
        saved = {
            "baseline": 82,
            "generation": 1,
            "sent": {f"ep84:{i}": "missing" for i in fri_items},
            "sent_deadlines": {"ep84:10": "0001-01-01T00:00:00+14:00"},
        }
        self.state.mkdir(parents=True, exist_ok=True)
        for name in ("produce-state.json", "produce-state-backup.json"):
            (self.state / name).write_text(json.dumps(saved), encoding="utf-8")

        self.cycle(stamp="27T10:00")
        self.assertEqual(self.dispatch.call_count, 1)
        msg = self.dispatch.call_args.args[0]
        self.assertIn("EP84 第 10 項 自動選股名單 缺件", msg)
        self.assertIn("2026-12-25 22:05", msg)
        after = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(after["sent_deadlines"]["ep84:10"], "2026-12-25T22:05:00+08:00")

        self.cycle(stamp="27T10:15")
        self.assertEqual(self.dispatch.call_count, 1)

    def test_jo62_item14_same_day_new_draft_realerts_once(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep83": self.registry["episodes"]["ep83"],
        }})

        def deliver(rev, stamp):
            folder = f"data/drive-received/ep83/r{rev}/"
            raw = _syn_md(83, 1200 + rev * 50)
            digest = self.write(folder + pc.SCRIPT, raw, mtime=stamp)
            self.write(folder + "receipt.json", {
                "episode": "ep83",
                "revision": rev,
                "complete": True,
                "at": at(stamp).isoformat(),
                "files": [{"name": pc.SCRIPT, "sha256": digest, "bytes": len(raw)}],
            }, mtime=stamp)

        enabled = {"produce_check": {"preflight_enabled": True}}
        deliver(0, "23T17:00")
        self.cycle(stamp="23T17:16", config=enabled)
        self.assertEqual(self.dispatch.call_count, 1)
        msg = self.dispatch.call_args.args[0]
        self.assertIn("EP83 第 14 項 錄音前檢查 缺件", msg)
        self.assertIn("2026-12-23 17:15", msg)
        after = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(after["sent"]["ep83:14"], "missing")
        self.assertEqual(after["sent_deadlines"]["ep83:14"], "2026-12-23T17:15:00+08:00")

        deliver(1, "23T18:00")
        self.cycle(stamp="23T18:10", config=enabled)
        self.assertEqual(self.dispatch.call_count, 1)

        self.cycle(stamp="23T18:16", config=enabled)
        self.assertEqual(self.dispatch.call_count, 2)
        msg = self.dispatch.call_args.args[0]
        self.assertIn("EP83 第 14 項 錄音前檢查 缺件", msg)
        self.assertIn("2026-12-23 18:15", msg)
        after = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(after["sent_deadlines"]["ep83:14"], "2026-12-23T18:15:00+08:00")

        self.cycle(stamp="23T18:20", config=enabled)
        self.assertEqual(self.dispatch.call_count, 2)

    def test_ops_watch_03_item14_r1_late_then_r2_late_realerts_once(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep85": {"air_date": "2027-01-06", "slot_type": "wed"},
        }})

        def deliver_and_preflight(rev, draft_stamp, preflight_stamp):
            folder = f"data/drive-received/ep85/r{rev}/"
            raw = _syn_md(85, 1200 + rev * 50)
            digest = self.write(folder + pc.SCRIPT, raw, mtime=draft_stamp)
            self.write(folder + "receipt.json", {
                "episode": 85,
                "revision": rev,
                "complete": True,
                "at": at(draft_stamp).isoformat(),
                "files": [{"name": pc.SCRIPT, "sha256": digest, "bytes": len(raw)}],
            }, mtime=draft_stamp)
            self.write("data/recording-preflight/ep85/latest.json", {
                "episode": 85,
                "checked_draft": {
                    "episode": 85,
                    "revision": f"r{rev}",
                    "script_sha256": digest,
                    "checked_at": at(preflight_stamp).isoformat(),
                },
            }, mtime=preflight_stamp)

        enabled = {"produce_check": {"preflight_enabled": True}}
        deliver_and_preflight(1, "2027-01-06T15:00", "2027-01-06T15:20")
        self.cycle(stamp="2027-01-06T15:25", config=enabled)
        self.assertEqual(self.dispatch.call_count, 1)
        self.assertIn("EP85 第 14 項", self.dispatch.call_args.args[0])
        after1 = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(after1["sent_deadlines"]["ep85:14"], "2027-01-06T15:15:00+08:00")

        deliver_and_preflight(2, "2027-01-06T16:00", "2027-01-06T16:20")
        self.cycle(stamp="2027-01-06T16:25", config=enabled)
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertIn("EP85 第 14 項", self.dispatch.call_args.args[0])
        after2 = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(after2["sent_deadlines"]["ep85:14"], "2027-01-06T16:15:00+08:00")

        # 同一新期限下一輪不重複通知
        self.cycle(stamp="2027-01-06T16:40", config=enabled)
        self.assertEqual(self.dispatch.call_count, 2)

    def test_ops_watch_03_rescheduled_air_date_late_realerts_once(self):
        self.write("episode-registry.json", {"episodes": {
            "ep82": self.registry["episodes"]["ep82"],
            "ep85": {"air_date": "2027-01-13", "slot_type": "wed"},
        }})
        self.write("ep85/sector-board.json", {
            "episode": 85,
            "window": {"fetched_at": at("2027-01-13T18:40").isoformat()},
            "rows": _syn_sector_rows(),
        }, mtime="2027-01-13T18:40")
        saved = {
            "baseline": 82,
            "generation": 1,
            "sent": {"ep85:5": "restored"},
            "sent_deadlines": {"ep85:5": "2027-01-06T18:30:00+08:00"},
        }
        self.state.mkdir(parents=True, exist_ok=True)
        for name in ("produce-state.json", "produce-state-backup.json"):
            (self.state / name).write_text(json.dumps(saved), encoding="utf-8")

        self.cycle(stamp="2027-01-13T18:45")
        self.assertTrue(any("EP85 第 5 項" in c.args[0] for c in self.dispatch.call_args_list))
        after = json.loads((self.state / "produce-state.json").read_text(encoding="utf-8"))
        self.assertEqual(after["sent_deadlines"]["ep85:5"], "2027-01-13T18:30:00+08:00")
        count_after = self.dispatch.call_count
        self.cycle(stamp="2027-01-13T19:00")
        self.assertEqual(self.dispatch.call_count, count_after)

    def test_ops_watch_02_holiday_and_cancelled_suppress_unregistered_today(self):
        # 休市日（registry.holidays）不標漏登
        self.write("episode-registry.json", {
            "holidays": ["2027-01-06"],
            "episodes": {"ep82": self.registry["episodes"]["ep82"]},
        })
        self.assertIsNone(self.grid("2027-01-06T12:00").get("unregistered_today"))
        # 透過 holidays 參數傳入也不標漏登
        self.write("episode-registry.json", {
            "episodes": {"ep82": self.registry["episodes"]["ep82"]},
        })
        g_param = pc.build_grid(self.root, at("2027-01-08T12:00"), feed_root=self.feed_root, holidays=["2027-01-08"])
        self.assertIsNone(g_param.get("unregistered_today"))
        # 一般未登記週三 12:00 仍標漏登
        self.assertEqual(self.grid("2027-01-06T12:00").get("unregistered_today"), "2027-01-06")
        # 登記停播 cancelled 也不標漏登
        self.write("episode-registry.json", {
            "episodes": {
                "ep82": self.registry["episodes"]["ep82"],
                "ep85": {"air_date": "2027-01-06", "slot_type": "wed", "status": "cancelled"},
            },
        })
        self.assertIsNone(self.grid("2027-01-06T12:00").get("unregistered_today"))


if __name__ == "__main__":
    unittest.main()
