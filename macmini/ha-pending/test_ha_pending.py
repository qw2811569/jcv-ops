#!/usr/bin/env python3
"""Isolated unit and contract tests for macmini/ha-pending.

All temporary files are created inside `<repo>/.tmp/` and cleaned up automatically.
Never reads `/Volumes/JCV-Projects/tools/handoff/HA-inbox.md` or touches runtime/launchd.
"""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
CD_PULLER_DIR = REPO_ROOT / "macmini" / "cd-puller"
TEMP_BASE = REPO_ROOT / ".tmp"
for p in (str(HERE), str(CD_PULLER_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import ha_pending as hp  # noqa: E402
import release  # noqa: E402
import validate_contract as vc  # noqa: E402

TZ_TAIPEI = timezone(timedelta(hours=8))


def _ensure_temp_base() -> Path:
    if TEMP_BASE.is_symlink():
        raise RuntimeError(".tmp must not be a symlink")
    TEMP_BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    return TEMP_BASE


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class HaPendingUnitTests(unittest.TestCase):
    def _analyze_text(self, text: str, now_dt: datetime, since_dt: datetime | None = None) -> dict[str, object]:
        with tempfile.TemporaryDirectory(prefix="ha-pending-unit-", dir=_ensure_temp_base()) as tmp:
            inbox = Path(tmp) / "HA-inbox.md"
            inbox.write_text(text, encoding="utf-8")
            before_sha = _file_sha256(inbox)
            res = hp.analyze_inbox(inbox, now_dt=now_dt, since_dt=since_dt)
            after_sha = _file_sha256(inbox)
            self.assertEqual(before_sha, after_sha)
            return res

    def test_replied_by_path_normalization_and_markdown_link(self):
        text = "\n".join(
            [
                "- 2026-12-12 01:00｜asst-ops｜prod-requests/alpha.md（草稿）｜是否啟動？｜請裁",
                "- 2026-12-12 01:15｜HA｜/Volumes/JCV-Projects/tools/prod-requests/alpha.md｜已准｜不用回",
                "- 2026-12-12 01:20｜asst-courses｜[卡](https://github.com/org/repo/pull/10?foo=bar)｜合不合？｜請回",
                "2026-12-12 01:30｜HA｜https://github.com/org/repo/pull/10｜准合｜不用回",
                "- 2026-12-12 01:40｜t8｜../briefs/beta/SPEC.md｜看規格｜請准",
                "- 2026-12-12 01:50｜HA｜tools/briefs/beta/SPEC.md｜准了｜不用回",
                "- 2026-12-12 02:00｜t8｜~/a.md｜查 A｜請裁",
                "- 2026-12-12 02:05｜t8｜~/b.md｜查 B｜請裁",
                "- 2026-12-12 02:10｜HA｜~/a.md｜已查 A｜不用回",
                "- 2026-12-12 02:15｜t10｜jcv-courses/docs/README.md｜改文件｜請裁",
                "- 2026-12-12 02:20｜t8｜jcv-ops/docs/README.md｜改維運文件｜請裁",
                "- 2026-12-12 02:25｜HA｜jcv-ops/docs/README.md｜已核維運｜不用回",
                "- 2026-12-12 02:30｜t8｜見 ../../tools/briefs/x.md（補件）｜多層相對路徑｜請裁",
                "- 2026-12-12 02:35｜HA｜/Volumes/JCV-Projects/tools/briefs/x.md｜收到補件｜不用回",
            ]
        )
        now = datetime(2026, 12, 12, 12, 0, tzinfo=TZ_TAIPEI)
        res = self._analyze_text(text, now)
        cl = res["classified"]
        self.assertEqual(
            [it.entry.raw_path for it in cl["pending"]],
            ["~/b.md", "jcv-courses/docs/README.md"],
        )
        self.assertEqual(len(cl["waiting_owner"]), 0)
        self.assertEqual(len(cl["replied"]), 6)

    def test_replied_by_author_and_time_variants(self):
        text = "\n".join(
            [
                "- 2026-12-12 00:01｜asst-pd｜（無）｜門檻 A｜A（建議）改 10",
                "- 2026-12-12 00:46｜jcv-self-media（t9）｜cards/r1.md｜送第 5 輪｜請准",
                "- 2026-12-12 00:40｜jcv-courses t10｜cards/c1.md｜選 A 或 B｜請選",
                "- 2026-12-12 00:55｜t9｜cards/r2.md｜補一句｜請回",
                "- 2026-12-12 01:20｜t9｜cards/r3.md｜第一則｜請裁",
                "- 2026-12-12 01:45｜t9｜cards/r4.md｜第二則｜請裁",
                "- 2026-12-12 02:05｜jcv-courses t10｜https://github.com/org/repo/pull/162｜請放行｜請 HA 回一句放行 #162",
                "- 2026-12-12 07:57｜asst-pd｜（無）｜門檻 B｜A（建議）改 10",
                "- 2026-12-12 08:0x｜HA｜（無）｜回 asst-pd 00:01、07:57：裁 A｜不用回",
                "2026-12-12 00:5x｜HA｜（無）｜回 t9 00:46、t10 00:40、t9 00:55：都准｜不用回",
                "- 2026-12-12 02:0x｜HA｜（無）｜回 t9 01:20、01:45–01:46：收到｜不用回",
                "- 2026-12-12 11:37｜jcv-courses t10｜https://github.com/org/repo/pull/162｜12/14 晚上前沒放行會延｜請回「准合 #162」",
                "- 2026-12-12 12:0x｜HA｜（無）｜回 t10 02:05、11:37：准合 #162｜不用回",
            ]
        )
        now = datetime(2026, 12, 12, 12, 30, tzinfo=TZ_TAIPEI)
        res = self._analyze_text(text, now)
        cl = res["classified"]
        self.assertEqual(len(cl["pending"]), 0)
        self.assertEqual(len(cl["waiting_owner"]), 0)
        self.assertEqual(len(cl["replied"]), 9)

    def test_reply_by_line_number_and_inline_legacy(self):
        text = "\n".join(
            [
                "- 2026-12-11 10:00｜t8｜cards/x.md｜問一件事｜請裁",
                "2026-12-11 10:30｜HA｜（無）｜回 1 行：照做｜不用回",
                "- 2026-12-04 11:10｜asst-podcast｜cards/ep78.md｜EP78｜請告知收據路徑 → HA 已處理 12:0x（在這裡）",
            ]
        )
        now = datetime(2026, 12, 12, 12, 0, tzinfo=TZ_TAIPEI)
        res = self._analyze_text(text, now)
        cl = res["classified"]
        self.assertEqual(len(cl["pending"]), 0)
        self.assertEqual(len(cl["replied"]), 2)

    def test_closed_jsm45_reply_no_longer_waits_for_owner(self):
        request = (
            "2026-12-17 16:xx｜t9｜PR #158（JSM-45）｜回歸組小卡 Ready：head f192e0f，私有掃描 0，"
            "紅綠對（基準 3 失敗、head 8/8），relay 整包 3 個失敗與基準相同，PR CI 和 dispatch CI 同 head 都綠，"
            "Claude 審 0B/0M（2 minor）。證據已存 tools/briefs/strategy-brain-20261213/jsm-45-evidence/。"
            "合併後 t9 用同一份輸入重跑 record/verify 回計數｜要 HA 做：請本人在面板 Accept JSM-45（12/18 12:00 前）"
        )
        reply = (
            "- 2026-12-18 03:0x｜HA｜PR #158（JSM-45）｜已結：本人 12/17 22:0x 授權 HA 代為 Accept，"
            "PR #158 已於 12/17 22:04 合併，不用再等本人。t9 照原排：重跑 record/verify 回報筆數。｜不用回"
        )
        now = datetime(2026, 12, 18, 4, 0, tzinfo=TZ_TAIPEI)
        cl = self._analyze_text(f"{request}\n{reply}", now)["classified"]
        self.assertEqual([it.entry.line_no for it in cl["waiting_owner"]], [])
        self.assertEqual([it.entry.raw_line for it in cl["replied"]], [request])

    def test_forwarding_depends_on_closure_prefix_and_negation(self):
        cases = [
            ("已結：先前已轉本人，等本人確認", "replied"),
            ("已結案：先前已轉本人", "replied"),
            ("已結束初審，已轉本人", "waiting_owner"),
            ("已轉本人", "waiting_owner"),
            ("前案已結，本案已轉本人", "waiting_owner"),
            ("不用再等本人", "replied"),
            ("不需再等本人", "replied"),
            ("不要再等本人", "replied"),
            ("毋須再轉本人", "replied"),
            ("毋需再轉本人", "replied"),
            ("不必再等待本人", "replied"),
            ("不必再轉本人", "replied"),
            ("無須再轉問本人", "replied"),
            ("無需再待本人裁示", "replied"),
            ("不用再等本人，另一案已轉本人", "waiting_owner"),
        ]
        for content, expected in cases:
            with self.subTest(content=content):
                entries, skipped = hp.parse_inbox_lines([
                    "2026-12-18 02:00｜t9｜cards/a.md｜請確認｜請裁",
                    f"- 2026-12-18 03:00｜HA｜cards/a.md｜{content}｜不用回",
                ])
                self.assertEqual(skipped, 0)
                cl = hp.classify_entries(entries)
                self.assertEqual([it.entry.line_no for it in cl[expected]], [1])

    def test_forwarded_to_owner_vs_negation_vs_owner_resolved(self):
        conditional_phrases = [
            ("briefs/c01.md", "已轉本人，等本人同意了再合"),
            ("briefs/c02.md", "已轉本人，若本人同意了就合"),
            ("briefs/c03.md", "已轉本人，本人同意了嗎"),
            ("briefs/c04.md", "已轉本人，如本人已同意就合"),
            ("briefs/c05.md", "已轉本人，確認本人已同意？"),
            ("briefs/c06.md", "已轉本人，如果本人同意就合"),
            ("briefs/c07.md", "已轉本人，徵求本人同意"),
            ("briefs/c08.md", "已轉本人，一旦本人同意"),
            ("briefs/c09.md", "已轉本人，等候本人同意"),
            ("briefs/c10.md", "已轉本人，請示本人同意"),
            ("briefs/c11.md", "已轉本人，本人同意與否"),
            ("briefs/c12.md", "待轉本人同意後再合"),
            ("briefs/c13.md", "已轉本人；本人回了 HA 再寫一行"),
        ]
        lines = [
            "- 2026-12-12 02:05｜P3 主控（t11）｜briefs/jp37.md｜4 個 major｜請回 A 或 B，最好 12/13 前",
            "- 2026-12-12 05:0x｜HA｜briefs/jp37.md｜回 t11 02:05：HA 已轉本人並建議 A｜不用回",
        ]
        for idx, (path, phrase) in enumerate(conditional_phrases, 1):
            req_t = f"05:{idx * 2:02d}"
            ha_t = f"05:{idx * 2 + 1:02d}"
            lines.append(f"- 2026-12-12 {req_t}｜t10｜{path}｜問案 {idx}｜請轉本人")
            lines.append(f"- 2026-12-12 {ha_t}｜HA｜{path}｜回 t10 {req_t}：{phrase}｜不用回")

        lines.extend(
            [
                "- 2026-12-12 06:00｜t8｜briefs/jo12.md｜清理磁碟｜請裁 A 或 B",
                "- 2026-12-12 06:1x｜HA｜briefs/jo12.md｜回 t8 06:00：裁 A，不用等本人｜不用回",
                "- 2026-12-12 07:00｜t9｜briefs/jsm.md｜要本人簽嗎？｜請轉本人",
                "2026-12-12 07:30｜HA 轉本人同意｜briefs/jsm.md｜本人原話「同意」｜（告知）",
                "- 2026-12-12 07:40｜t12｜briefs/pd22.md｜要換嗎？｜請轉本人",
                "- 2026-12-12 07:50｜HA｜briefs/pd22.md｜回 t12 07:40：本人已同意｜不用回",
                "- 2026-12-12 07:52｜t12｜briefs/pd23.md｜也問一下｜請轉本人",
                "- 2026-12-12 07:55｜HA｜briefs/pd23.md｜回 t12 07:52：本人同意了｜不用回",
                "- 2026-12-12 07:56｜t12｜briefs/pd24.md｜再問一下｜請轉本人",
                "- 2026-12-12 07:58｜HA｜briefs/pd24.md｜回 t12 07:56：本人已回「同意」｜不用回",
            ]
        )
        now = datetime(2026, 12, 12, 12, 0, tzinfo=TZ_TAIPEI)
        res = self._analyze_text("\n".join(lines), now)
        cl = res["classified"]
        self.assertEqual(len(cl["pending"]), 0)
        expected_waiting = ["briefs/jp37.md"] + [p for p, _ in conditional_phrases]
        self.assertEqual(
            [it.entry.raw_path for it in cl["waiting_owner"]],
            expected_waiting,
        )
        self.assertEqual(len(cl["replied"]), 5)

    def test_ignored_authors_and_non_request_lines(self):
        text = "\n".join(
            [
                "- 2026-12-12 08:00｜agy-watcher｜cards/w.md｜告警｜請裁",
                "- 2026-12-12 08:10｜HA｜cards/h.md｜公告｜請回",
                "- 2026-12-12 08:20｜HAMMER｜cards/m.md｜需要審查｜請裁",
                "- 2026-12-12 08:30｜t8｜cards/a.md｜進度回報｜不用回",
                "- 2026-12-12 08:40｜t9｜cards/b.md｜目前不需要｜現在不用裁；有問題再說",
                "- 2026-12-12 08:50｜t10｜cards/c.md｜進度正常｜先知會，無須回覆",
                "- 2026-12-12 09:00｜t11｜cards/d.md｜報告｜（告知，無需裁示）",
            ]
        )
        now = datetime(2026, 12, 12, 12, 0, tzinfo=TZ_TAIPEI)
        res = self._analyze_text(text, now)
        cl = res["classified"]
        self.assertEqual(len(cl["pending"]), 1)
        self.assertEqual(cl["pending"][0].entry.author, "HAMMER")

    def test_prod_watch_only_ignored_at_start_of_author(self):
        alert = "- 2026-12-13 16:45｜prod-watch（自動）｜jcv-courses.bak-private-20261209#3 t1qp｜施工終端卡在確認狀態約 26 分鐘（kind=permission）｜已通知主控 t10，請以 hc read t1qp 查看畫面並確認是否需處理"
        request = "2026-12-18 09:00｜t8（jcv-ops）｜監控｜prod-watch 異常｜請裁"
        other = "2026-12-18 09:01｜t8（prod-watch）｜監控｜異常｜請裁"
        now = datetime(2026, 12, 18, 22, 30, tzinfo=TZ_TAIPEI)
        cl = self._analyze_text("\n".join([alert, request, other]), now)["classified"]
        self.assertEqual([it.entry.raw_line for it in cl["pending"]], [request, other])
        self.assertEqual(cl["format_errors"], [])

    def test_inbox_line_956_missing_request_column(self):
        line = "- 2026-12-14 10:1x｜t11（jcv-podcast）｜/Volumes/JCV-Projects/tools/prod-requests/jcv-podcast-release-swap-dfa5e9a4/README.md｜**Podcast 正式機已整版換成 dfa5e9a4，驗證通過。**"
        now = datetime(2026, 12, 18, 22, 30, tzinfo=TZ_TAIPEI)
        cl = self._analyze_text(line, now)["classified"]
        self.assertEqual(cl["pending"], [])
        self.assertEqual([it.entry.raw_line for it in cl["format_errors"]], [line])
        self.assertFalse(hp.is_waiting_for_ha(cl["format_errors"][0].entry))
        report = hp.format_report(cl, now_dt=now, skipped_count=0, inbox_path=Path("sample.md"))
        self.assertIn("格式不符 1", report.splitlines()[0])
        self.assertEqual(report.splitlines()[-2:], [
            "## 格式不符（缺要求欄）",
            f"- 第 1 行｜2026-12-14 10:1x｜t11（jcv-podcast）｜{line.split('｜')[-1]}",
        ])

    def test_four_columns_use_existing_ha_replies(self):
        lines = [
            "2026-12-18 09:00｜t8｜cards/a.md｜進度",
            "2026-12-18 09:01｜t9｜cards/b.md｜進度",
            "2026-12-18 09:02｜t10｜cards/c.md｜進度 → HA 已處理 09:3x",
            "2026-12-18 09:30｜HA｜cards/a.md｜已結：先前已轉本人｜不用回",
            "2026-12-18 09:31｜HA｜（無）｜回 2 行：已轉本人｜不用回",
        ]
        cl = hp.classify_entries(hp.parse_inbox_lines(lines)[0])
        self.assertEqual(cl["pending"], [])
        self.assertEqual(cl["format_errors"], [])
        self.assertEqual([it.entry.line_no for it in cl["replied"]], [1, 3])
        self.assertEqual([it.entry.line_no for it in cl["waiting_owner"]], [2])

    def test_format_errors_since_authors_and_preview(self):
        since = datetime(2026, 12, 18, tzinfo=TZ_TAIPEI)
        lines = [
            "2026-12-17 23:59｜t8｜舊｜進度",
            "2026-12-18 00:00｜HA｜公告｜進度",
            "2026-12-18 00:00｜agy-watcher｜監控｜告警",
            "2026-12-18 00:00｜prod-watch（自動）｜監控｜告警",
            "2026-12-18 00:00｜t8｜新｜不用回" + "字" * 38,
            "2026-12-18 00:00 token=example456｜t9｜新｜token=example123",
            "2026-12-18 00:00｜t10｜新｜進度｜",
        ]
        cl = hp.classify_entries(hp.parse_inbox_lines(lines)[0], since_dt=since)
        self.assertEqual([it.entry.line_no for it in cl["format_errors"]], [5, 6])
        report = hp.format_report(cl, now_dt=since, skipped_count=0, inbox_path=Path("sample.md"))
        self.assertIn("格式不符 2", report.splitlines()[0])
        self.assertEqual(report.splitlines()[-2], "- 第 5 行｜2026-12-18 00:00｜t8｜不用回" + "字" * 37)
        self.assertNotIn("example123", report)
        self.assertNotIn("example456", report)

    def test_inbox_line_1299_unparsed_request(self):
        line = "- 12/18 23:4x asst-pd：**PD 補資料第二步停在 warm-institutional 11/30，daily-snapshot 12/18 沒補成，需要 HA 決定一件事。** (1) warm-price 11/28–12/17 rc=0，PD-43 有效。warm-institutional 11/30 exit 3：PD-43 只在 price 判「已無交易」，法人／股權／估值／融資遇到同一檔到期代碼仍判未知。照 HA 07:0x 選 B 的同一裁定，已開 PD-45（Herdr PD-44）把同一套證據延伸到四個資料集；合併換版後 t8 從 institutional 接著跑，t8 先不重跑。(2) daily-snapshot 22:10 exit 4：我在三份 SSD 副本上重跑（新版、舊版 d9ee7b3、模擬 22:10 當時資料狀態），全部成功，重現不出原因；持倉讀取正常（owner 20 筆）。正式補跑被我這邊權限檢查擋下，沒有繞過。日快照的 benchmark lane 只能在當天（牆上時鐘）寫：00:00 前補跑可完整寫入；過了 00:00 用 run-cron.mjs daily-snapshot --date 2026-12-18 只能補日快照本身，lane 不寫，job 會照設計回報失敗。**請 HA 定：12/18 日快照就記缺（下一個交易日 12/21 22:10 排程照跑、看是否再失敗），或另授權補跑方式。** 我傾向記缺，週一看自然跑結果，若再失敗再開除錯卡。(3) PD-44（collect-chips 符號連結）第 2 輪已交，明天審。｜要回：12/18 日快照記缺或補跑"
        now = datetime(2026, 12, 19, 0, 30, tzinfo=TZ_TAIPEI)
        res = self._analyze_text(line, now)
        self.assertEqual((res["entries_count"], res["skipped_count"]), (0, 1))
        cl = res["classified"]
        self.assertEqual(cl["pending"], [])
        self.assertEqual(len(cl["format_errors"]), 1)
        item = hp._serialize_item(cl["format_errors"][0], now)
        self.assertEqual(item["kind"], "unparsed")
        self.assertEqual((item["time_raw"], item["author"]), ("12/18 23:4x", "asst-pd"))
        self.assertEqual(item["summary"], line.split("：", 1)[1][:40])
        self.assertIn(f"- 第 1 行｜12/18 23:4x｜asst-pd｜{item['summary']}",
                      hp.format_report(cl, now_dt=now, skipped_count=1, inbox_path=Path("sample.md")))
        for author in ("HA", "HA（代回）", "agy-watcher", "prod-watch（自動）"):
            with self.subTest(author=author):
                filtered = self._analyze_text(line.replace("asst-pd", author, 1), now)
                self.assertEqual(filtered["classified"]["format_errors"], [])
                self.assertEqual(filtered["skipped_count"], 1)

    def test_unparsed_since_uses_position_only_without_time(self):
        now = datetime(2026, 12, 19, 0, 30, tzinfo=TZ_TAIPEI)
        since = datetime(2026, 12, 12, tzinfo=TZ_TAIPEI)
        lines = [
            "# 請 HA｜標頭", "1. 請 HA｜規則", "請 HA 看標題", "",
            "- 請 HA 舊段", "12/11 23:59｜t8｜舊｜進度｜不用回",
            "- 12/12 00:0xt8：要回", "12/12 00:01｜HA｜公告｜內容｜不用回",
            "- 12/11 23:5x t8：請 HA 看舊案", "- 2026-12-11 23:59｜t8｜請回",
            "- 12/18 09:00 t8：進度", "- 請 HA 看新段",
            "2026-12-18 09:xx｜t8｜不用回，但要 HA 看", "- 12/18 10:00 t9 等 Accept",
        ]
        res = self._analyze_text("\n".join(lines), now, since)
        self.assertEqual((res["entries_count"], res["skipped_count"]), (2, 8))
        cl = res["classified"]
        self.assertEqual([it.entry.line_no for it in cl["format_errors"]], [7, 12, 13, 14])
        report = hp.format_report(cl, now_dt=now, skipped_count=8, inbox_path=Path("sample.md"))
        self.assertIn("格式不符 4 | 跳過 8", report)
        self.assertIn("第 12 行｜—｜—｜請 HA 看新段", report)
        self.assertIn("第 13 行｜2026-12-18 09:xx｜t8｜不用回，但要 HA 看", report)
        self.assertEqual(self._analyze_text("- 請 HA", now, since)["classified"]["format_errors"], [])

    def test_unparsed_reply_requires_author_and_time(self):
        lines = [
            "12/18 08:00｜HA｜公告｜回 7 行｜不用回",
            "- 12/18 09:4x asst-pd：要回", "- 12/18 10:00 t8：請回",
            "- 12/18 10:01 t8：請回 → HA 已讀", "- 12/18 10:02｜｜請回",
            "- 請裁 → HA 已讀", "- 12/18 10:04 t9：請回",
            "12/18 11:00｜HA｜回 t12 12/18 09:43｜回 3–6 行｜不用回",
        ]
        now = datetime(2026, 12, 19, tzinfo=TZ_TAIPEI)
        cl = self._analyze_text("\n".join(lines), now)["classified"]
        self.assertEqual([it.entry.line_no for it in cl["format_errors"]], [5, 6, 7])
        self.assertEqual(cl["pending"] + cl["waiting_owner"] + cl["replied"], [])

    def test_unparsed_json_and_report_mask_before_truncating(self):
        lines = [
            "- 12/18 10:00 t9：請確認 " + "字" * 24 + " token=example1234567890",
            "12/18 10:01｜t8｜案｜進度",
            "- 請 HA 看 https://example.org/a?value=example999",
        ]
        with tempfile.TemporaryDirectory(dir=_ensure_temp_base()) as tmp:
            inbox = Path(tmp) / "sample.md"
            inbox.write_text("\n".join(lines), encoding="utf-8")
            args = ["--inbox", str(inbox), "--now", "2026-12-19T00:30+08:00", "--no-prod-checks"]
            for option in ([], ["--json"]):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(hp.main(args + option), 0)
                text = output.getvalue()
                self.assertNotIn("example1", text)
                self.assertNotIn("example999", text)
                if option:
                    errors = json.loads(text)["format_errors"]
                    self.assertEqual([e["kind"] for e in errors], ["unparsed", "missing_request_col", "unparsed"])
                    self.assertEqual((errors[2]["time_raw"], errors[2]["author"]), ("—", "—"))
                    self.assertEqual(errors[0]["summary"], ("請確認 " + "字" * 24 + " token=[REDACTED]")[:40])
                else:
                    self.assertIn("格式不符 3", text.splitlines()[0])

    def test_inbox_line_1262_waits_for_accept(self):
        line = "2026-12-18 21:xx｜t9｜PR #162（JSM-49 B9c）｜產業分類回用之後快照卡 Ready，t9 核過：head 57d2274，只改施工單允許的檔＋HA 同意的 schema 一欄例外；私掃 0；紅綠對（base 13 失敗→head 55 全過）；隔離環境 relay 整包 456 項只有同樣 3 個舊失敗、brain 全過；PR CI 和 dispatch CI 50295004641 同 head 綠；Claude 兩輪審，第二輪 0B/0M/4 minor；MERGEABLE CLEAN。中途 t9 抓到一個計數錯（來源錯誤時會誤算成 as_of），已改成「沒用到產業指數就算 none」並補測試。合併後 t9 用新名字跑 20 張真資料回歸只回計數。證據在 jsm-49-evidence｜等 Accept"
        now = datetime(2026, 12, 18, 21, 30, tzinfo=TZ_TAIPEI)
        pending = self._analyze_text(line, now)["classified"]["pending"]
        self.assertEqual([item.entry.raw_line for item in pending], [line])

    def test_default_waiting_and_explicit_exclusions(self):
        for author, action, expected in (
            ("t8", "要回：二選一", True),
            ("t8", "待命", True),
            ("t8", "知悉後回一行", True),
            ("t8", "是否不需處理？", True),
            ("HA", "要回：二選一", False),
            ("agy-watcher", "要回：二選一", False),
            ("t8", "不用回", False),
            ("t8", "知悉", False),
            ("t8", "不需處理", False),
            ("t8", "—", False),
            ("t8", "-", False),
            ("t8", "", False),
        ):
            with self.subTest(author=author, action=action):
                line = f"2026-12-18 10:00｜{author}｜主題｜內容｜{action}"
                entries, _ = hp.parse_inbox_lines([line])
                self.assertEqual(hp.is_waiting_for_ha(entries[0]), expected)

    def test_month_day_timestamp_precision_and_year(self):
        dec = datetime(2026, 12, 18, 21, 30, tzinfo=TZ_TAIPEI)
        jan = datetime(2027, 1, 1, 9, 0, tzinfo=TZ_TAIPEI)
        for stamp, now, expected, precision in (
            ("12/18 21:05", dec, (2026, 12, 18, 21, 5), "exact"),
            ("12/18 07:1x", dec, (2026, 12, 18, 7, 10), "10min"),
            ("1/2 09:xx", jan, (2027, 1, 2, 9, 0), "hour"),
            ("1/2 09:01", jan, (2026, 1, 2, 9, 1), "exact"),
            ("12/31 23:00", jan, (2026, 12, 31, 23, 0), "exact"),
            ("2027-12-31 23:00", jan, (2027, 12, 31, 23, 0), "exact"),
        ):
            with self.subTest(stamp=stamp):
                res = self._analyze_text(f"- {stamp}｜t8｜主題｜內容｜請裁", now)
                self.assertEqual(res["skipped_count"], 0)
                entry = res["classified"]["pending"][0].entry
                self.assertEqual(entry.dt, datetime(*expected, tzinfo=TZ_TAIPEI))
                self.assertEqual(entry.ts_precision, precision)

    def test_month_day_request_in_pending_list(self):
        line = "- 12/18 10:4x｜t8（jcv-ops）｜主題｜內容｜請 HA 選 A／B"
        now = datetime(2026, 12, 18, 21, 30, tzinfo=TZ_TAIPEI)
        pending = self._analyze_text(line, now)["classified"]["pending"]
        self.assertEqual([item.entry.raw_line for item in pending], [line])

    def test_action_and_reply_prefixes_in_last_column(self):
        text = "\n".join(
            [
                "2026-05-06 08:00｜alpha｜cards/a.md｜樣式｜要 HA 做：是否改成藍色？",
                "- 2026-05-06 08:10｜beta｜cards/b.md｜活動｜場地｜要回（15:30 哪一間）",
                "- 2026-05-06 08:20｜alpha｜cards/c.md｜配色｜要 HA 做：不用回",
                "- 2026-05-06 08:30｜beta｜cards/d.md｜茶點｜要回（16:00 幾份）",
                "- 2026-05-06 08:40｜HA｜cards/d.md｜三份｜不用回",
                "2026-05-06 08:50｜alpha｜cards/e.md｜燈光｜要 HA 做：是否開燈？",
                "2026-05-06 08:55｜HA｜—｜回 alpha 08:50：開燈｜不用回",
            ]
        )
        now = datetime(2026, 5, 6, 9, 0, tzinfo=TZ_TAIPEI)
        cl = self._analyze_text(text, now)["classified"]
        self.assertCountEqual([it.entry.line_no for it in cl["pending"]], [1, 2])
        self.assertEqual([it.entry.line_no for it in cl["replied"]], [4, 6])
        self.assertEqual(cl["waiting_owner"], [])

    def test_action_prefix_without_an_action(self):
        for action in ("", "無", "（無）", "(無)", "—", "-"):
            with self.subTest(action=action):
                line = f"2026-05-06 08:00｜alpha｜cards/a.md｜配色｜要 HA 做：{action}"
                entries, _ = hp.parse_inbox_lines([line])
                self.assertFalse(hp.is_waiting_for_ha(entries[0]))

    def test_deadline_extraction_sorting_and_backref_exclusion(self):
        text = "\n".join(
            [
                "- 2026-12-12 01:00｜t8｜cards/no-dl.md｜沒寫期限｜請裁",
                "- 2026-12-12 02:00｜t9｜cards/later.md｜12/14 晚上前沒裁會延｜請回",
                "- 2026-12-12 03:00｜t10｜cards/soon.md｜08:30 再檢查一次；02:00 那行已處理，11:15 後不用｜請裁",
                "- 2026-12-12 04:00｜t11｜cards/mid.md｜一般問題｜請回 A 或 B，最好 12/13 前",
                "- 2026-12-12 05:00｜t12｜cards/bare-last.md｜05:00 現況說明，08:08 換版不做｜請裁 10:30",
                "- 2026-12-12 06:00｜t8｜cards/ratio-last.md｜進度回報｜第 1/3 輪請裁",
            ]
        )
        now = datetime(2026, 12, 12, 12, 0, tzinfo=TZ_TAIPEI)
        res = self._analyze_text(text, now)
        pending = res["classified"]["pending"]
        self.assertEqual(
            [it.entry.raw_path for it in pending],
            [
                "cards/soon.md",       # 08:30
                "cards/bare-last.md",  # 10:30 (not 08:08 which says 不做)
                "cards/mid.md",        # 12/13
                "cards/later.md",      # 12/14 晚上
                "cards/no-dl.md",      # no deadline (01:00)
                "cards/ratio-last.md", # no deadline (06:00; 1/3 is a ratio)
            ],
        )
        self.assertEqual(pending[0].deadline.label, "08:30")
        self.assertEqual(pending[1].deadline.label, "10:30")
        self.assertEqual(pending[2].deadline.label, "12/13")
        self.assertEqual(pending[3].deadline.label, "12/14 晚上")
        self.assertIsNone(pending[4].deadline)
        self.assertIsNone(pending[5].deadline)

    def test_fuzzy_timestamps_halfwidth_pipe_and_malformed_lines(self):
        text = "\n".join(
            [
                "# Header",
                "1. Numbered doc line",
                "random plain text without bars",
                "- bad-missing-bars",
                "- 2026-12-12｜t8｜only-3-cols",
                "- 12/12 09:00｜t8｜cards/nodate.md｜缺年分｜請裁",
                "- 2/30 09:00｜t8｜cards/bad-day.md｜無效月日｜請裁",
                "- 2026-02-30 09:00｜t8｜cards/invalid.md｜無效日期｜請裁",
                "- 2026-12-12 08:0x｜t8｜cards/f1.md｜內容有 | 半形管線｜請裁",
                "- 2026-12-12（六）02:5x｜t9｜cards/f2.md｜星號與管線 | 測試｜請回",
                "- 2026-12-12 12:xx｜t10｜cards/f3.md｜整點模糊｜要你選 A 或 B",
            ]
        )
        now = datetime(2026, 12, 12, 12, 30, tzinfo=TZ_TAIPEI)
        res = self._analyze_text(text, now)
        self.assertEqual(res["skipped_count"], 4)
        pending = res["classified"]["pending"]
        self.assertEqual(len(pending), 4)
        by_path = {it.entry.raw_path: it.entry for it in pending}
        self.assertEqual(by_path["cards/nodate.md"].dt, now.replace(hour=9, minute=0))
        self.assertEqual((by_path["cards/f1.md"].dt.hour, by_path["cards/f1.md"].dt.minute), (8, 0))
        self.assertIn("|", by_path["cards/f1.md"].content)
        self.assertEqual((by_path["cards/f2.md"].dt.hour, by_path["cards/f2.md"].dt.minute), (2, 50))
        self.assertEqual((by_path["cards/f3.md"].dt.hour, by_path["cards/f3.md"].dt.minute), (12, 0))

    def test_redaction_strips_query_params_and_secrets_preserves_sha(self):
        sha = "5d767db75e61b7d5ca5b057bbee30ccff477062a417c45a36e54a0ecb16f998c"
        text = "\n".join(
            [
                f"- 2026-12-12 09:00｜t8 https://x.test/a?k=auth_val token：auth_pw｜https://example.com/view?token=SECRET_Q&id=1｜SHA {sha} token=mysecret password＝fwsecret sk-1234567890abcdef1234 ghp_abcdefghij1234567890｜請裁 https://ex.com/cb?code=xyz",
            ]
        )
        now = datetime(2026, 12, 12, 12, 0, tzinfo=TZ_TAIPEI)
        res = self._analyze_text(text, now)
        item = res["classified"]["pending"][0]
        red_path = hp.redact_path(item.entry.raw_path)
        self.assertEqual(red_path, "https://example.com/view")
        self.assertNotIn("SECRET_Q", red_path)

        summary = hp.make_summary(item.entry, max_chars=220)
        self.assertIn(sha, summary)
        self.assertIn("https://ex.com/cb｜SHA", summary)
        self.assertNotIn("code=xyz", summary)
        self.assertNotIn("mysecret", summary)
        self.assertNotIn("fwsecret", summary)
        self.assertNotIn("sk-1234567890abcdef1234", summary)
        self.assertNotIn("ghp_abcdefghij1234567890", summary)

        report = hp.format_report(
            res["classified"],
            now_dt=now,
            skipped_count=0,
            inbox_path=Path("sample.md"),
        )
        self.assertNotIn("auth_val", report)
        self.assertNotIn("auth_pw", report)
        self.assertIn("https://x.test/a", report)

    def test_cli_self_test_and_cli_json_under_python_isolated_mode(self):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(HERE / "ha_pending.py"), "--self-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["self_test"], "PASS")

        with tempfile.TemporaryDirectory(prefix="ha-pending-cli-", dir=_ensure_temp_base()) as tmp:
            inbox = Path(tmp) / "HA-inbox.md"
            inbox.write_text(
                "- 2026-12-12 08:0x｜t8｜cards/cli.md｜請裁這個 | 項目｜請裁\n"
                "- 2026-12-12 09:00 token=example456｜t9｜cards/info.md｜回報進度\n",
                encoding="utf-8",
            )
            before = _file_sha256(inbox)
            proc2 = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(HERE / "ha_pending.py"),
                    "--inbox",
                    str(inbox),
                    "--now",
                    "2026-12-12T10:00:00+08:00",
                    "--no-prod-checks",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stderr)
            self.assertEqual(before, _file_sha256(inbox))
            out = json.loads(proc2.stdout)
            self.assertTrue(out["ok"])
            self.assertNotIn("prod_checks", out)
            self.assertEqual(len(out["pending"]), 1)
            self.assertEqual(out["pending"][0]["time"], "2026-12-12 08:00")
            self.assertEqual([item["line_no"] for item in out["format_errors"]], [2])
            self.assertEqual(out["format_errors"][0]["summary"], "回報進度")
            self.assertNotIn("example456", proc2.stdout)


class ProdCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ha-prod-", dir=_ensure_temp_base())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "checks.json"
        self.inbox = self.root / "inbox.md"
        self.inbox.write_text("", encoding="utf-8")
        self.watch_state = self.root / "prod-watch-state.json"
        self.watch_state.write_text(json.dumps({
            "schema": "jcv.prod-watch-state/v1",
            "updated_at_utc": "2026-12-23T00:00:00+00:00",
            "active_issues": {},
        }), encoding="utf-8")

    def _script(self, body):
        path = self.root / f"check {len(list(self.root.glob('*.py')))}.py"
        path.write_text("import json, os, sys, time\n" + body, encoding="utf-8")
        return [sys.executable, "-I", "-B", str(path)]

    def _configure(self, **repos):
        self.config.write_text(json.dumps({
            "schema": "jcv.ha-pending.prod-checks/v1",
            "repos": [{"repo": repo, "argv": argv} for repo, argv in repos.items()],
        }), encoding="utf-8")

    def _configure_repos(self, repos):
        self.config.write_text(json.dumps({
            "schema": "jcv.ha-pending.prod-checks/v1",
            "repos": repos,
        }, ensure_ascii=False), encoding="utf-8")

    def _cli(self, *flags):
        argv = ["--inbox", str(self.inbox), "--prod-checks", str(self.config)]
        if (
            "--prod-watch-state" not in flags
            and "--self-test" not in flags
            and "--no-prod-checks" not in flags
        ):
            argv.extend(["--prod-watch-state", str(self.watch_state)])
        argv.extend(flags)
        out = io.StringIO()
        with redirect_stdout(out):
            code = hp.main(argv)
        self.assertEqual(code, 0)
        return out.getvalue()

    def _report(self):
        return json.loads(self._cli("--json"))["prod_checks"]

    def _payload(self, *statuses):
        return {
            "schema": "jcv.prod-check/v1", "repo": "demo", "checked_at": "2026-01-02T00:00:00Z",
            "items": [
                {"id": f"item-{i}", "name": f"範例{i}", "status": status,
                 "latest": None if status == "empty" else "2026-01-01",
                 "expected": "2026-01-02", "detail": "範例說明"}
                for i, status in enumerate(statuses)
            ],
        }

    def test_all_ok_and_command_isolation(self):
        argv = self._script(
            "assert os.getcwd() == '/' and sys.stdin.read() == ''\n"
            "assert os.getpgrp() == os.getpid()\n"
            "assert sys.argv[1:] == ['a b', '$HOME']\n"
            "assert 'HA_TEST_ENV' not in os.environ\n"
            "assert os.environ['PATH'] == '/usr/bin:/bin:/usr/sbin:/sbin'\n"
            "assert os.environ['TZ'] == 'Asia/Taipei' and os.environ['LANG'] == 'en_US.UTF-8'\n"
            f"print(json.dumps({self._payload('ok', 'ok')!r}))"
        )
        self._configure(demo=argv + ["a b", "$HOME"])
        with mock.patch.dict(os.environ, HA_TEST_ENV="parent"):
            text = self._cli()
        self.assertTrue(text.startswith("正式機 2 項全部正常\n\nHA-inbox"), text)
        result = self._report()["repos"][0]
        self.assertEqual((result["status"], result["total"], result["abnormal"]), ("ok", 2, 0))
        self.assertEqual(len(result["items"]), 2)

    def test_read_error_keeps_other_items(self):
        payload = self._payload("ok", "read_error", "stale")
        payload["items"][1].update(latest=None, expected=None, detail="無法開啟檔案")
        self._configure(demo=self._script(f"print(json.dumps({payload!r}))"))
        report = self._report()
        result = report["repos"][0]
        self.assertEqual(result["status"], "abnormal")
        self.assertEqual((result["total"], result["abnormal"]), (3, 2))
        self.assertEqual(result["items"], payload["items"])
        text = hp.format_prod_checks(report)
        self.assertIn("demo｜範例1｜讀不到｜最新 —／應為 —｜無法開啟檔案", text)
        self.assertIn("demo｜範例2｜過期", text)
        self.assertIn("正式機 3 項：異常 2、正常 1；檢查失敗 0 個 repo", text)

    def test_optional_reads_are_ignored(self):
        payload = self._payload("ok")
        payload["items"][0]["reads"] = [{"name": "範例資料"}]
        self._configure(demo=self._script(f"print(json.dumps({payload!r}))"))
        result = self._report()["repos"][0]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["items"], self._payload("ok")["items"])

    def test_combined_report_redacts_before_truncating(self):
        payload = self._payload("ok", "stale", "empty", "log_error")
        payload["items"][3]["detail"] = "token=" + "private" * 60 + "\nhttps://a.test/p?q=hidden " + "字" * 300
        payload["items"][3]["extra"] = "hidden"
        self._configure(
            absent=None, bad=["relative"], demo=self._script(f"print(json.dumps({payload!r}))")
        )
        text = self._cli()
        self.assertTrue(text.startswith("## 正式機異常\n"))
        self.assertNotIn("範例0", text)
        self.assertIn("demo｜範例1｜過期｜最新 2026-01-01／應為 2026-01-02｜範例說明", text)
        self.assertIn("demo｜範例2｜空白｜最新 —／應為 2026-01-02｜範例說明", text)
        self.assertIn("demo｜範例3｜log 有錯", text)
        self.assertLess(text.index("log 有錯"), text.index("bad 檢查失敗"))
        self.assertIn("absent 尚未提供檢查", text)
        self.assertIn("正式機 4 項：異常 3、正常 1；檢查失敗 1 個 repo、尚未提供 1 個 repo", text)
        report = self._report()
        self.assertEqual([r["status"] for r in report["repos"]], ["not_provided", "failed", "abnormal"])
        result = report["repos"][2]
        self.assertEqual((result["total"], result["abnormal"]), (4, 3))
        detail = result["items"][3]["detail"]
        self.assertEqual(len(detail), 200)
        self.assertIn("[REDACTED] https://a.test/p ", detail)
        self.assertNotRegex(text + str(report), "private|hidden")

    def test_nonzero_and_stderr_tail(self):
        self._configure(demo=self._script(
            "sys.stderr.write('discard\\n' * 20000 + 'Bearer hidden ' + json.dumps({'password': 'hidden'})"
            " + ' token=' + 'hidden' * 100 + ' 末尾')\n"
            "sys.exit(7)"
        ))
        result = self._report()["repos"][0]
        self.assertEqual(result["status"], "failed")
        self.assertIn("結束碼 7", result["reason"])
        self.assertTrue(result["reason"].endswith("token=[REDACTED] 末尾"))
        self.assertNotIn("hidden", result["reason"])
        self.assertLessEqual(len(result["reason"]), 200)

    def test_prefixed_keys_are_masked_in_both_reports(self):
        for diagnostic in (
            'access_token=synthetic_marker DB_PASSWORD=synthetic_marker '
            + json.dumps({"client_secret": 'quoted "value" synthetic_marker'}),
            '{"accessToken": "synthetic_marker"} clientSecret=synthetic_marker dbPassword: synthetic_marker',
            'APITOKEN=synthetic_marker\nAuthorization: Basic synthetic_marker\nCookie: session=synthetic_marker',
        ):
            with self.subTest(diagnostic=diagnostic):
                payload = self._payload("stale")
                payload["items"][0]["detail"] = diagnostic
                self._configure(
                    demo=self._script(f"print(json.dumps({payload!r}))"),
                    broken=self._script(f"sys.stderr.write({diagnostic!r})\nsys.exit(1)"),
                )
                for output in (self._cli(), self._cli("--json")):
                    self.assertNotIn("synthetic_marker", output)
                    self.assertEqual(output.count("[REDACTED]"), 6)

    def test_large_stderr_does_not_expose_partial_header(self):
        self._configure(demo=self._script(
            "sys.stderr.write('Cookie: ' + 'x ' * 40000 + 'synthetic_marker\\n末尾')\nsys.exit(1)"
        ))
        reason = self._report()["repos"][0]["reason"]
        self.assertNotIn("synthetic_marker", reason)
        self.assertTrue(reason.endswith("末尾"))

    def test_iso_fraction_precision_is_preserved(self):
        payload = self._payload("ok")
        payload["checked_at"] = "2026-01-01T00:00:00.5+08:00"
        timestamp = "2026-01-01T00:00:00.123456789Z"
        payload["items"][0]["latest"] = timestamp
        self._configure(demo=self._script(f"print(json.dumps({payload!r}))"))
        self.assertEqual(self._report()["repos"][0]["items"][0]["latest"], timestamp)

    def test_malformed_outputs_fail_whole_repo(self):
        good = self._payload("ok")
        incomplete = self._payload("ok", "stale")
        del incomplete["items"][1]["expected"]
        missing_status = self._payload("ok", "stale")
        del missing_status["items"][1]["status"]
        for payload, expected in [
            ([], "JSON"), (dict(good, schema="wrong"), "schema"),
            (dict(good, repo="other"), "repo"), (dict(good, items={}), "items"),
            (dict(good, items=[]), "items"),
            (incomplete, "欄位"), (missing_status, "item 缺少必要欄位"),
            (self._payload("ok", "weird"), "item status 不符"),
            (self._payload([]), "型別"), (dict(good, items=good["items"] * 2), "id"),
        ]:
            with self.subTest(expected=expected):
                self._configure(demo=self._script(f"print(json.dumps({payload!r}))"))
                result = self._report()["repos"][0]
                self.assertEqual(result["status"], "failed")
                self.assertIn(expected, result["reason"])
                self.assertEqual(result["items"], [])
        self._configure(demo=self._script("print('not json')"), missing=[str(self.root / "missing")])
        text = self._cli()
        self.assertIn("demo 檢查失敗", text)
        self.assertIn("missing 檢查失敗", text)
        self.assertIn("檢查失敗 2 個 repo", text)

    def test_stdout_limit_in_bytes(self):
        for size in (65536, 65537):
            with self.subTest(size=size):
                self._configure(demo=self._script(
                    f"data = json.dumps({self._payload('ok')!r}, ensure_ascii=False).encode()\n"
                    f"sys.stdout.buffer.write(data.ljust({size}))"
                ))
                result = self._report()["repos"][0]
                if size == 65536:
                    self.assertEqual(result["status"], "ok")
                else:
                    self.assertIn("64 KiB", result["reason"])

    def test_timeout_kills_descendant_holding_pipe_after_parent_exit(self):
        pid_file = self.root / "child.pid"
        self._configure(demo=self._script(
            "if os.fork() == 0:\n"
            f"    with open({str(pid_file)!r}, 'w') as f: f.write(str(os.getpid()))\n"
            "    time.sleep(15)\n"
            "else:\n"
            "    os._exit(0)\n"
        ))
        with mock.patch.object(hp, "PROD_TIMEOUT", 2):
            result = self._report()["repos"][0]
        self.assertEqual(result["reason"], "逾時")
        child = int(pid_file.read_text())
        for _ in range(100):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            # Minimal Linux containers may not promptly reap an orphaned zombie.
            stat = Path(f"/proc/{child}/stat")
            try:
                if stat.is_file() and stat.read_text().rsplit(")", 1)[1].startswith(" Z "):
                    return
            except (FileNotFoundError, ProcessLookupError):
                # The child was reaped between the procfs lookup and read.
                return
            time.sleep(0.02)
        self.fail("逾時後子程序仍在執行")

    def test_total_timeout_skips_later_checks(self):
        marker = self.root / "unexpected"
        self._configure(first=self._script("time.sleep(10)"),
                        second=self._script(f"open({str(marker)!r}, 'w').close()"))
        with mock.patch.object(hp, "PROD_TOTAL_TIMEOUT", 0.3):
            report = self._report()
        self.assertEqual([r["status"] for r in report["repos"]], ["failed", "skipped"])
        self.assertIn("second 檢查失敗：未執行（總時間用完）", hp.format_prod_checks(report))
        self.assertFalse(marker.exists())

    def test_missing_or_invalid_configuration(self):
        for content in (None, "{", "[]", '{"schema":"wrong","repos":[]}',
                        '{"schema":"jcv.ha-pending.prod-checks/v1","repos":[{"repo":"demo"}]}'):
            with self.subTest(content=content):
                if content is not None:
                    self.config.write_text(content, encoding="utf-8")
                self.assertIn("正式機檢查設定讀不到", self._cli())
                self.assertEqual(self._report()["abnormal"], 1)

    def test_podcast_outputs_override_old_checks_and_keep_pending_separate(self):
        payload = self._payload("ok", "ok")
        payload["repo"] = "jcv-podcast"
        payload["items"][0]["id"] = "postclose"
        payload["items"][1]["id"] = "research-brief"
        self._configure(**{"jcv-podcast": self._script(f"print(json.dumps({payload!r}))")})
        path = self.root / "grid.json"
        cells = {str(i): dict(name=f"產出{i}", status="not_due", path=f"ep83/{i}.json",
                              produced_at=None, deadline="2026-12-23T18:30:00+08:00", reason=None)
                 for i in range(1, 19)}
        cells["6"].update(status="undefined", reason="有檔案，時間無法確認")
        cells["11"].update(status="undefined", deadline=None, reason="還沒有自動產出")
        cells["13"].update(status="not_applicable")
        grid = {"schema": "jcv.podcast-grid/v1", "checked_at": datetime.now(TZ_TAIPEI).isoformat(),
                "episodes": {"ep83": {"cells": cells}}}
        with mock.patch.object(hp, "PODCAST_GRID", path):
            path.write_text(json.dumps(grid))
            result = self._report()["repos"][0]
            self.assertEqual(result["status"], "pending")
            self.assertEqual(result["total"], 18)
            self.assertTrue(result["items"][0]["name"].startswith("排程有沒有跑"))
            self.assertNotIn("research-brief", [item["id"] for item in result["items"]])
            text = self._cli()
            self.assertIn("正常 1；待判定 17", text)
            self.assertIn("未到期", text)
            self.assertIn("有檔案，時間無法確認", text)
            self.assertIn("還沒有自動產出", text)
            self.assertNotIn("期限待 t11 確認", text)
            self.assertNotIn("全部正常", text)
            cells["3"].update(status="missing", reason="檔案缺漏")
            path.write_text(json.dumps(grid))
            self.assertIn("EP83 產出3｜缺產出", self._cli())
            self.assertEqual(self._report()["abnormal"], 1)
            grid["checked_at"] = (datetime.now(TZ_TAIPEI) - timedelta(minutes=46)).isoformat()
            path.write_text(json.dumps(grid))
            self.assertIn("45 分鐘", self._cli())

    def test_bad_grid_and_failed_schedule_are_visible_together(self):
        self._configure(**{"jcv-podcast": self._script("print('bad')")})
        with mock.patch.object(hp, "PODCAST_GRID", self.root / "grid.json"):
            text = self._cli()
            self.assertIn("grid.json 讀不到", text)
            self.assertIn("jcv-podcast 檢查失敗", text)

    def test_podcast_grid_accepts_extra_numeric_cells_and_rejects_missing_or_non_numeric(self):
        payload = self._payload("ok", "ok")
        payload["repo"] = "jcv-podcast"
        payload["items"][0]["id"] = "postclose"
        payload["items"][1]["id"] = "research-brief"
        self._configure(**{"jcv-podcast": self._script(f"print(json.dumps({payload!r}))")})
        path = self.root / "grid.json"

        def make_grid(cells):
            return {
                "schema": "jcv.podcast-grid/v1",
                "checked_at": datetime.now(TZ_TAIPEI).isoformat(),
                "episodes": {
                    "ep84": {
                        "air_date": datetime.now(TZ_TAIPEI).date().isoformat(),
                        "slot_type": "fri",
                        "cells": cells,
                    }
                },
            }

        cells = {
            str(i): {
                "name": f"產出{i}",
                "path": f"ep84/item-{i}.json",
                "status": "ok",
                "bytes": 1234,
                "sha256": "a" * 64,
                "produced_at": "2026-12-25T16:00:00+08:00",
                "time_source": "content",
                "deadline": "2026-12-25T18:30:00+08:00",
                "reason": None,
            }
            for i in range(1, 19)
        }
        cells["14"]["draft_revision"] = 0
        cells["14"]["draft_sha256"] = "b" * 64
        cells["19"] = {
            "name": "放料",
            "path": "state/2026-12-25-fri-1.json",
            "status": "missing",
            "bytes": None,
            "sha256": None,
            "produced_at": None,
            "time_source": None,
            "deadline": "2026-12-25T17:00:00+08:00",
            "reason": "找不到檔案",
        }
        cells["20"] = {
            "name": "放料第二包",
            "path": "state/2026-12-25-fri-2.json",
            "status": "ok",
            "bytes": 512,
            "sha256": "c" * 64,
            "produced_at": "2026-12-25T19:22:00+08:00",
            "time_source": "content",
            "deadline": "2026-12-25T19:45:00+08:00",
            "reason": None,
        }

        with mock.patch.object(hp, "PODCAST_GRID", path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", self.root / "no-shadow-index.json"):
            # Case 1: 20 cells with #19 missing and #20 ok.
            path.write_text(json.dumps(make_grid(cells), ensure_ascii=False), encoding="utf-8")
            text = self._cli()
            self.assertNotIn("grid.json 讀不到", text)
            self.assertIn("EP84 放料｜缺產出", text)
            self.assertIn("state/2026-12-25-fri-1.json", text)
            result = self._report()["repos"][0]
            self.assertEqual(result["status"], "abnormal")
            self.assertEqual(result["abnormal"], 1)
            self.assertEqual(result["total"], 21)
            by_id = {item["id"]: item for item in result["items"]}
            self.assertIn("grid-ep84-19", by_id)
            self.assertIn("grid-ep84-20", by_id)
            self.assertEqual(by_id["grid-ep84-20"]["status"], "ok")

            # Case 2: missing cell #7 -> read_error.
            missing_7 = dict(cells)
            missing_7.pop("7")
            path.write_text(json.dumps(make_grid(missing_7), ensure_ascii=False), encoding="utf-8")
            self.assertIn("grid.json 讀不到", self._cli())

            # Case 3: extra non-numeric cell key "x" -> read_error.
            non_numeric = dict(cells)
            non_numeric["x"] = dict(cells["20"])
            path.write_text(json.dumps(make_grid(non_numeric), ensure_ascii=False), encoding="utf-8")
            self.assertIn("grid.json 讀不到", self._cli())

            # Case 4: extra numeric cell still validated (ok without produced_at / invalid status).
            bad_extra_ok = dict(cells)
            bad_extra_ok["20"] = dict(cells["20"], produced_at=None)
            path.write_text(json.dumps(make_grid(bad_extra_ok), ensure_ascii=False), encoding="utf-8")
            self.assertIn("grid.json 讀不到", self._cli())

            bad_extra_status = dict(cells)
            bad_extra_status["20"] = dict(cells["20"], status="bogus")
            path.write_text(json.dumps(make_grid(bad_extra_status), ensure_ascii=False), encoding="utf-8")
            self.assertIn("grid.json 讀不到", self._cli())

    def _setup_podcast_repo(self):
        payload = self._payload("ok")
        payload["repo"] = "jcv-podcast"
        payload["items"][0]["id"] = "postclose"
        self._configure(**{"jcv-podcast": self._script(f"print(json.dumps({payload!r}))")})

    def _synthetic_cell(self, index, status="ok", **extra):
        names = {10: "自動選股名單", 15: "逐字稿", 16: "字幕"}
        base = {
            "name": names.get(index, f"產出{index}"),
            "path": f"synthetic/item-{index}.json",
            "status": status,
            "bytes": 123 if status in ("ok", "late") else None,
            "sha256": "a" * 64 if status in ("ok", "late") else None,
            "produced_at": "2027-01-01T16:00:00+08:00" if status in ("ok", "late", "undefined") else None,
            "time_source": "content" if status in ("ok", "late") else None,
            "deadline": "2027-01-01T18:30:00+08:00",
            "reason": None if status == "ok" else "範例狀態",
        }
        base.update(extra)
        return base

    def _synthetic_episode(self, air_date, overrides=None, max_cell=20):
        cells = {str(i): self._synthetic_cell(i, "ok") for i in range(1, max_cell + 1)}
        if overrides:
            for key, cell_patch in overrides.items():
                cells[str(key)].update(cell_patch)
        return {"air_date": air_date, "slot_type": "fri", "cells": cells}

    def _synthetic_shadow_index(self, *, entries=None, reviews=None, owner_corrections=None):
        return {
            "contract_version": "research-mainline-shadow-index-v1",
            "strategy_id": "synthetic-shadow-v1",
            "entries": [] if entries is None else entries,
            "reviews": [] if reviews is None else reviews,
            "owner_corrections": [] if owner_corrections is None else owner_corrections,
        }

    def _write_grid(self, path, checked_at, episodes):
        grid = {
            "schema": "jcv.podcast-grid/v1",
            "checked_at": checked_at,
            "episodes": episodes,
        }
        path.write_text(json.dumps(grid, ensure_ascii=False), encoding="utf-8")

    def test_podcast_aired_pre_broadcast_suppressed_and_json_fields(self):
        self._setup_podcast_repo()
        now_dt = datetime.now(TZ_TAIPEI)
        checked_at = now_dt.isoformat()
        past_1 = (now_dt.date() - timedelta(days=2)).isoformat()
        past_2 = (now_dt.date() - timedelta(days=1)).isoformat()
        grid_path = self.root / "grid.json"
        index_path = self.root / "no-shadow-index.json"

        pre_cells = (*range(1, 10), 12, 13, 14, 19, 20)
        statuses = ("missing", "late", "undefined", "not_due")
        ep90_overrides = {
            str(cell_no): self._synthetic_cell(cell_no, statuses[idx % len(statuses)])
            for idx, cell_no in enumerate(pre_cells)
        }
        self._write_grid(grid_path, checked_at, {"ep90": self._synthetic_episode(past_1, ep90_overrides)})

        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", index_path):
            text = self._cli()
            self.assertNotIn("## 正式機異常", text)
            self.assertTrue(
                text.startswith("正式機 7 項全部正常\n已播完、當時有缺，不用補：EP90 14 項\n"),
                text,
            )
            data = self._report()
            repo_res = data["repos"][0]
            for existing_key in ("repo", "status", "total", "abnormal", "items", "paused", "reason"):
                self.assertIn(existing_key, repo_res)
            self.assertEqual((repo_res["status"], repo_res["total"], repo_res["abnormal"]), ("ok", 21, 0))
            self.assertEqual(data["abnormal"], 0)
            self.assertEqual(len(repo_res["suppressed"]), 14)
            sup_by_cell = {entry["cell"]: entry for entry in repo_res["suppressed"]}
            for cell_no in pre_cells:
                self.assertEqual(sup_by_cell[str(cell_no)]["episode"], "ep90")
                self.assertEqual(sup_by_cell[str(cell_no)]["reason"], "aired_pre_broadcast")
            item_by_id = {item["id"]: item for item in repo_res["items"]}
            for cell_no in pre_cells:
                self.assertEqual(item_by_id[f"grid-ep90-{cell_no}"]["suppressed_reason"], "aired_pre_broadcast")
            self.assertNotIn("suppressed_reason", item_by_id["grid-ep90-15"])

            # Add second aired episode with an abnormal post-broadcast cell -> summary line is last.
            ep91_overrides = {
                "2": self._synthetic_cell(2, "missing"),
                "19": self._synthetic_cell(19, "late"),
                "16": self._synthetic_cell(16, "missing"),
            }
            self._write_grid(grid_path, checked_at, {
                "ep91": self._synthetic_episode(past_2, ep91_overrides),
                "ep90": self._synthetic_episode(past_1, ep90_overrides),
            })
            mixed_text = self._cli()
            prod_block = mixed_text.split("\n\n", 1)[0]
            prod_lines = prod_block.splitlines()
            self.assertEqual(prod_lines[0], "## 正式機異常")
            self.assertIn("jcv-podcast｜EP91 字幕｜缺產出", prod_block)
            self.assertIn("不用補 16；", prod_lines[-2])
            self.assertEqual(prod_lines[-1], "已播完、當時有缺，不用補：EP90 14 項、EP91 2 項")

            # No suppressed items -> line omitted.
            self._write_grid(grid_path, checked_at, {"ep90": self._synthetic_episode(past_1)})
            clean_text = self._cli()
            self.assertNotIn("已播完、當時有缺，不用補", clean_text)
            self.assertTrue(clean_text.startswith("正式機 21 項全部正常\n"))

    def test_podcast_grid_updated_after_run_starts_is_not_read_error(self):
        slow_payload = self._payload("ok")
        slow_payload["repo"] = "slow"
        pod_payload = self._payload("ok")
        pod_payload["repo"] = "jcv-podcast"
        pod_payload["items"][0]["id"] = "postclose"
        grid_path = self.root / "grid.json"
        index_path = self.root / "no-shadow-index.json"
        past_1 = (datetime.now(TZ_TAIPEI).date() - timedelta(days=2)).isoformat()
        ep90 = self._synthetic_episode(past_1)
        slow_script = self._script(
            "import datetime as _dt, pathlib\n"
            "time.sleep(0.05)\n"
            f"p = pathlib.Path({str(grid_path)!r})\n"
            "tz = _dt.timezone(_dt.timedelta(hours=8))\n"
            "grid = {\n"
            "  'schema': 'jcv.podcast-grid/v1',\n"
            "  'checked_at': _dt.datetime.now(tz).isoformat(),\n"
            f"  'episodes': {{'ep90': {ep90!r}}},\n"
            "}\n"
            "p.write_text(json.dumps(grid, ensure_ascii=False), encoding='utf-8')\n"
            f"print(json.dumps({slow_payload!r}))\n"
        )
        pod_script = self._script(f"print(json.dumps({pod_payload!r}))")
        self._configure(slow=slow_script, **{"jcv-podcast": pod_script})

        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", index_path):
            text = self._cli()
            self.assertNotIn("grid.json 讀不到", text)
            repo_res = self._report()["repos"][1]
            self.assertEqual(repo_res["repo"], "jcv-podcast")
            self.assertEqual((repo_res["status"], repo_res["abnormal"]), ("ok", 0))
            self.assertNotIn("grid-error", [item["id"] for item in repo_res["items"]])

    def test_podcast_aired_requires_past_air_date_and_ok_transcript(self):
        self._setup_podcast_repo()
        now_dt = datetime.now(TZ_TAIPEI)
        checked_at = now_dt.isoformat()
        today = now_dt.date().isoformat()
        past_1 = (now_dt.date() - timedelta(days=2)).isoformat()
        grid_path = self.root / "grid.json"
        index_path = self.root / "no-shadow-index.json"
        pre_missing = {str(i): self._synthetic_cell(i, "missing") for i in (1, 2, 12, 19, 20)}

        cases = (
            ("transcript_missing", past_1, {**pre_missing, "15": self._synthetic_cell(15, "missing")}, 6),
            ("transcript_late", past_1, {**pre_missing, "15": self._synthetic_cell(15, "late")}, 6),
            ("transcript_not_due", past_1, {**pre_missing, "15": self._synthetic_cell(15, "not_due")}, 5),
            ("air_date_is_today", today, pre_missing, 5),
            ("air_date_missing", None, pre_missing, 5),
            ("air_date_invalid", "bad-date", pre_missing, 5),
        )
        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", index_path):
            for label, air_date, overrides, expected_abnormal in cases:
                with self.subTest(case=label):
                    ep = self._synthetic_episode(air_date, overrides)
                    if air_date is None:
                        del ep["air_date"]
                    self._write_grid(grid_path, checked_at, {"ep90": ep})
                    text = self._cli()
                    self.assertNotIn("grid.json 讀不到", text)
                    self.assertNotIn("已播完、當時有缺，不用補", text)
                    repo_res = self._report()["repos"][0]
                    self.assertEqual(repo_res["suppressed"], [])
                    self.assertEqual(repo_res["abnormal"], expected_abnormal)

    def test_podcast_cell10_shadow_index_rules_and_fail_closed(self):
        self._setup_podcast_repo()
        now_dt = datetime.now(TZ_TAIPEI)
        checked_at = now_dt.isoformat()
        today = now_dt.date().isoformat()
        past_1 = (now_dt.date() - timedelta(days=2)).isoformat()
        grid_path = self.root / "grid.json"
        index_path = self.root / "shadow-index.json"
        valid_ref = {"path": "data/strategy-evaluation/review-0001-0002.json", "sha256": "b" * 64}
        valid_index = self._synthetic_shadow_index(
            entries=[
                {"episode": "ep90", "sequence": 1},
                {"episode": "ep91", "sequence": 2},
                {"episode": "ep92", "sequence": 3},
                {"episode": "ep93", "sequence": 5},
                {"episode": "ep94", "sequence": 4},
                {"episode": "ep96", "sequence": 7},
            ],
            reviews=[
                {"start_sequence": 1, "end_sequence": 2, "review_ref": valid_ref},
                {"start_sequence": 4, "end_sequence": 4, "review_ref": None},
                {"start_sequence": 7, "end_sequence": 7, "review_ref": valid_ref},
            ],
            owner_corrections=[
                {"episode": "ep91", "sequence": 2},
                {"episode": "ep93", "sequence": 5},
                {"episode": "ep95", "sequence": 6},
                {"episode": "ep96", "sequence": 99},
            ],
        )
        episodes = {
            "ep90": self._synthetic_episode(past_1, {"10": self._synthetic_cell(10, "missing")}),
            "ep91": self._synthetic_episode(past_1, {"10": self._synthetic_cell(10, "missing")}),
            "ep92": self._synthetic_episode(past_1, {"10": self._synthetic_cell(10, "missing")}),
            "ep93": self._synthetic_episode(today, {"10": self._synthetic_cell(10, "missing")}),
            "ep94": self._synthetic_episode(past_1, {"10": self._synthetic_cell(10, "missing")}),
            "ep95": self._synthetic_episode(past_1, {"10": self._synthetic_cell(10, "missing")}),
            "ep96": self._synthetic_episode(past_1, {"10": self._synthetic_cell(10, "missing")}),
        }
        self._write_grid(grid_path, checked_at, episodes)
        index_path.write_text(json.dumps(valid_index, ensure_ascii=False), encoding="utf-8")

        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", index_path):
            repo_res = self._report()["repos"][0]
            sup = {entry["id"]: entry["reason"] for entry in repo_res["suppressed"]}
            self.assertEqual(sup, {
                "grid-ep90-10": "shadow_review",
                "grid-ep91-10": "shadow_owner_correction",
                "grid-ep93-10": "shadow_owner_correction",
            })
            self.assertEqual(repo_res["abnormal"], 4)
            text = self._cli()
            self.assertIn("EP92 自動選股名單｜缺產出", text)
            self.assertIn("EP94 自動選股名單｜缺產出", text)
            self.assertIn("EP95 自動選股名單｜缺產出", text)
            self.assertIn("EP96 自動選股名單｜缺產出", text)

        # Single aired episode with cell 2 & cell 10 missing to test fail-closed index cases.
        self._write_grid(grid_path, checked_at, {
            "ep90": self._synthetic_episode(past_1, {
                "2": self._synthetic_cell(2, "missing"),
                "10": self._synthetic_cell(10, "missing"),
            }),
        })
        symlink_target = self.root / "shadow-target.json"
        symlink_target.write_text(json.dumps(valid_index, ensure_ascii=False), encoding="utf-8")
        symlink_path = self.root / "shadow-link.json"
        symlink_path.symlink_to(symlink_target)

        missing_path = self.root / "shadow-missing.json"
        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", missing_path):
            repo_res = self._report()["repos"][0]
            self.assertEqual([s["id"] for s in repo_res["suppressed"]], ["grid-ep90-2"])
            self.assertEqual(repo_res["abnormal"], 1)

        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", symlink_path):
            repo_res = self._report()["repos"][0]
            self.assertEqual([s["id"] for s in repo_res["suppressed"]], ["grid-ep90-2"])
            self.assertEqual(repo_res["abnormal"], 1)

        bad_json_path = self.root / "shadow-bad.json"
        bad_contents = [
            "{not json",
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                reviews="not-a-list",
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                reviews=[{"start_sequence": 1, "end_sequence": 2}],
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                reviews=[{"start_sequence": 1, "end_sequence": 2, "review_ref": {"path": "x.json"}}],
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                reviews=[{"start_sequence": 3, "end_sequence": 1, "review_ref": valid_ref}],
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                reviews=[{"start_sequence": True, "end_sequence": 2, "review_ref": valid_ref}],
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                reviews=[{"start_sequence": "1", "end_sequence": 2, "review_ref": valid_ref}],
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                reviews=[{"start_sequence": 1, "end_sequence": 2, "review_ref": {"path": "", "sha256": "b" * 64}}],
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                reviews=[{"start_sequence": 1, "end_sequence": 2, "review_ref": "bad-ref"}],
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                owner_corrections=[{"episode": "ep90"}],
            )),
            json.dumps(self._synthetic_shadow_index(
                entries=[{"episode": "ep90", "sequence": 1}],
                owner_corrections=[{"episode": "ep90", "sequence": None}],
            )),
        ]
        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", bad_json_path):
            for idx, content in enumerate(bad_contents):
                with self.subTest(bad_index=idx):
                    bad_json_path.write_text(content, encoding="utf-8")
                    repo_res = self._report()["repos"][0]
                    self.assertEqual([s["id"] for s in repo_res["suppressed"]], ["grid-ep90-2"])
                    self.assertEqual(repo_res["abnormal"], 1)

    def test_podcast_post_broadcast_and_error_flags_never_suppressed(self):
        self._setup_podcast_repo()
        now_dt = datetime.now(TZ_TAIPEI)
        checked_at = now_dt.isoformat()
        past_1 = (now_dt.date() - timedelta(days=2)).isoformat()
        grid_path = self.root / "grid.json"
        index_path = self.root / "shadow-index.json"
        index_path.write_text(json.dumps(self._synthetic_shadow_index(
            entries=[{"episode": "ep90", "sequence": 1}],
            owner_corrections=[{"episode": "ep90", "sequence": 1}],
        )), encoding="utf-8")
        self._write_grid(grid_path, checked_at, {
            "ep90": self._synthetic_episode(past_1, {
                "2": self._synthetic_cell(2, "missing", read_error=True),
                "3": self._synthetic_cell(3, "missing"),
                "10": self._synthetic_cell(10, "missing", read_error=True),
                "11": self._synthetic_cell(11, "missing"),
                "14": self._synthetic_cell(14, "missing", check_error=True),
                "16": self._synthetic_cell(16, "missing"),
                "17": self._synthetic_cell(17, "missing"),
                "18": self._synthetic_cell(18, "missing"),
            }),
        })
        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", index_path):
            repo_res = self._report()["repos"][0]
            self.assertEqual([s["id"] for s in repo_res["suppressed"]], ["grid-ep90-3"])
            self.assertEqual(repo_res["abnormal"], 7)

            # Cell 15 missing on past air_date keeps both cell 15 and pre-broadcast cell 3 lit.
            self._write_grid(grid_path, checked_at, {
                "ep90": self._synthetic_episode(past_1, {
                    "3": self._synthetic_cell(3, "missing"),
                    "15": self._synthetic_cell(15, "missing"),
                }),
            })
            repo_res_15 = self._report()["repos"][0]
            self.assertEqual(repo_res_15["suppressed"], [])
            self.assertEqual(repo_res_15["abnormal"], 2)

    def test_podcast_stale_or_corrupt_grid_still_reports_read_error(self):
        self._setup_podcast_repo()
        now_dt = datetime.now(TZ_TAIPEI)
        stale_at = (now_dt - timedelta(minutes=46)).isoformat()
        past_1 = (now_dt.date() - timedelta(days=2)).isoformat()
        grid_path = self.root / "grid.json"
        index_path = self.root / "shadow-index.json"
        index_path.write_text(json.dumps(self._synthetic_shadow_index(
            entries=[{"episode": "ep90", "sequence": 1}],
            owner_corrections=[{"episode": "ep90", "sequence": 1}],
        )), encoding="utf-8")

        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", index_path):
            self._write_grid(grid_path, stale_at, {"ep90": self._synthetic_episode(past_1)})
            stale_text = self._cli()
            self.assertIn("Podcast 產出驗收｜讀不到", stale_text)

            grid_path.write_text("{corrupt", encoding="utf-8")
            corrupt_text = self._cli()
            self.assertIn("Podcast 產出驗收｜讀不到", corrupt_text)

    def test_podcast_canary_breaking_latest_cell16_adds_one_abnormal(self):
        self._setup_podcast_repo()
        now_dt = datetime.now(TZ_TAIPEI)
        checked_at = now_dt.isoformat()
        past_1 = (now_dt.date() - timedelta(days=2)).isoformat()
        past_2 = (now_dt.date() - timedelta(days=1)).isoformat()
        grid_path = self.root / "grid.json"
        index_path = self.root / "shadow-index.json"
        valid_ref = {"path": "data/strategy-evaluation/review-0001-0001.json", "sha256": "c" * 64}
        index_path.write_text(json.dumps(self._synthetic_shadow_index(
            entries=[{"episode": "ep90", "sequence": 1}],
            reviews=[{"start_sequence": 1, "end_sequence": 1, "review_ref": valid_ref}],
        )), encoding="utf-8")
        episodes = {
            "ep90": self._synthetic_episode(past_1, {
                "2": self._synthetic_cell(2, "missing"),
                "10": self._synthetic_cell(10, "missing"),
                "19": self._synthetic_cell(19, "missing"),
            }),
            "ep91": self._synthetic_episode(past_2, {
                "10": self._synthetic_cell(10, "missing"),
            }),
        }
        with mock.patch.object(hp, "PODCAST_GRID", grid_path), \
                mock.patch.object(hp, "PODCAST_SHADOW_INDEX", index_path):
            self._write_grid(grid_path, checked_at, episodes)
            baseline = self._report()["abnormal"]
            self.assertEqual(baseline, 1)

            episodes["ep91"]["cells"]["16"] = self._synthetic_cell(16, "missing")
            self._write_grid(grid_path, checked_at, episodes)
            after_json = self._report()
            self.assertEqual(after_json["abnormal"], baseline + 1)
            self.assertIn("EP91 字幕｜缺產出", self._cli())

    def test_example_lists_five_inactive_repos(self):
        self.config = HERE / "prod-checks.example.json"
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError):
            results = self._report()["repos"]
        self.assertEqual(len(results), 5)
        self.assertTrue(all(r["status"] == "not_provided" for r in results))

    def test_skip_and_self_test_never_start_checks(self):
        with mock.patch.object(hp, "_read_prod_config", side_effect=AssertionError), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError):
            self.assertTrue(self._cli("--no-prod-checks").startswith("HA-inbox"))
            self.inbox.unlink()
            self.assertEqual(json.loads(self._cli("--self-test"))["self_test"], "PASS")

    def _write_watch_state(self, active_issues):
        self.watch_state.write_text(json.dumps({
            "schema": "jcv.prod-watch-state/v1",
            "updated_at_utc": "2026-12-23T04:00:00+00:00",
            "active_issues": active_issues,
        }, ensure_ascii=False), encoding="utf-8")

    def test_prod_watch_active_issues_24h_boundary_and_ordering(self):
        now = datetime.fromisoformat("2026-12-23T12:00:00+08:00")
        now_flag = now.isoformat()

        # Exact 24h boundary: not listed
        self._configure(demo=self._script(f"print(json.dumps({self._payload('ok')!r}))"))
        self._write_watch_state({
            "disk:vol:boundary": {
                "first_seen_utc": (now - timedelta(hours=24)).astimezone(timezone.utc).isoformat(),
                "last_summary": "剛好 24 小時",
            }
        })
        text_boundary = self._cli("--now", now_flag)
        self.assertTrue(text_boundary.startswith("正式機 1 項全部正常\n\nHA-inbox"), text_boundary)

        # > 24h: listed at very top of ## 正式機異常 before repo abnormal items, oldest first, redacted
        self._configure(demo=self._script(f"print(json.dumps({self._payload('stale')!r}))"))
        self._write_watch_state({
            "disk:vol:high_usage": {
                "first_seen_utc": (now - timedelta(hours=24, seconds=1)).astimezone(timezone.utc).isoformat(),
                "last_summary": "範例摘要 token=secret999",
            },
            "launchd:sample:exit": {
                "first_seen_utc": (now - timedelta(hours=99)).astimezone(timezone.utc).isoformat(),
                "last_summary": "較舊告警摘要",
            },
        })
        text = self._cli("--now", now_flag)
        self.assertTrue(text.startswith("## 正式機異常\n"), text)
        self.assertNotIn("secret999", text)
        idx_old = text.index("launchd:sample:exit")
        idx_new = text.index("disk:vol:high_usage")
        idx_repo = text.index("demo｜範例0｜過期")
        self.assertLess(idx_old, idx_new)
        self.assertLess(idx_new, idx_repo)
        self.assertIn("第 5 天", text)
        self.assertIn("第 2 天", text)
        self.assertIn("[REDACTED]", text)
        report = json.loads(self._cli("--now", now_flag, "--json"))["prod_checks"]
        self.assertEqual(report["total"], 3)
        self.assertEqual(report["abnormal"], 3)

    def test_prod_watch_inbox_fix_date_scheduled_overdue_and_boundaries(self):
        now = datetime.fromisoformat("2026-12-23T12:00:00+08:00")
        now_flag = now.isoformat()
        first_seen = (now - timedelta(days=4)).astimezone(timezone.utc).isoformat()
        self._configure(demo=self._script(f"print(json.dumps({self._payload('ok')!r}))"))
        self._write_watch_state({
            "disk:vol:high_usage": {
                "first_seen_utc": first_seen,
                "last_summary": "磁碟偏高範例",
            }
        })

        # Exact 7-day boundary matches and moves to ### 已排期; all-ok repo does not claim 全部正常
        exact_7d = (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
        self.inbox.write_text(
            f"- {exact_7d}｜t8｜cards/fix.md｜disk:vol:high_usage 預計 12/25 修好｜不用回\n",
            encoding="utf-8",
        )
        text = self._cli("--now", now_flag)
        self.assertNotIn("全部正常", text)
        self.assertIn("### 已排期", text)
        self.assertIn("disk:vol:high_usage", text)
        self.assertIn("12/25", text)

        # Older than 7 days by 1 second does not match -> stays at top
        older_7d = (now - timedelta(days=7, seconds=1)).strftime("%Y-%m-%d %H:%M")
        self.inbox.write_text(
            f"- {older_7d}｜t8｜cards/fix.md｜disk:vol:high_usage 預計 12/25 修好｜不用回\n",
            encoding="utf-8",
        )
        text_old = self._cli("--now", now_flag)
        self.assertNotIn("### 已排期", text_old)
        self.assertIn("disk:vol:high_usage｜第 4 天", text_old)

        # Fix date == today at 23:59 -> still 已排期
        self.inbox.write_text(
            "- 2026-12-22 10:00｜t8｜cards/fix.md｜disk:vol:high_usage 12/23 修好｜不用回\n",
            encoding="utf-8",
        )
        text_today = self._cli("--now", "2026-12-23T23:59:00+08:00")
        self.assertIn("### 已排期", text_today)
        self.assertIn("12/23", text_today)

        # Fix date == yesterday (2026-12-24 00:00) -> back at very top as 過期未修 before repo abnormal
        self._configure(demo=self._script(f"print(json.dumps({self._payload('stale')!r}))"))
        text_overdue = self._cli("--now", "2026-12-24T00:00:00+08:00")
        self.assertIn("過期未修", text_overdue)
        self.assertIn("12/23", text_overdue)
        self.assertLess(text_overdue.index("disk:vol:high_usage"), text_overdue.index("demo｜範例0｜過期"))
        self.assertNotIn("### 已排期", text_overdue)

        # Cross-year fix date (inbox line within 7 days of both check times)
        self._configure(demo=self._script(f"print(json.dumps({self._payload('ok')!r}))"))
        self.inbox.write_text(
            "- 2026-12-30 10:00｜t8｜cards/fix.md｜disk:vol:high_usage 1/5 修好｜不用回\n",
            encoding="utf-8",
        )
        self._write_watch_state({
            "disk:vol:high_usage": {
                "first_seen_utc": "2026-12-20T00:00:00+00:00",
                "last_summary": "跨年範例",
            }
        })
        text_xyear_ok = self._cli("--now", "2026-12-31T10:00:00+08:00")
        self.assertIn("### 已排期", text_xyear_ok)
        self.assertIn("1/5", text_xyear_ok)
        text_xyear_late = self._cli("--now", "2027-01-06T00:00:00+08:00")
        self.assertIn("過期未修", text_xyear_late)
        self.assertIn("1/5", text_xyear_late)

        # Timestamp column alone must NOT be treated as a fix date
        self._write_watch_state({"disk:vol:high_usage": {"first_seen_utc": first_seen, "last_summary": "磁碟"}})
        self.inbox.write_text(
            "- 12/20 01:3x｜t8｜說明｜新增 disk:vol:high_usage｜不用回\n",
            encoding="utf-8",
        )
        text_ts_only = self._cli("--now", now_flag)
        self.assertNotIn("### 已排期", text_ts_only)
        self.assertNotIn("過期未修", text_ts_only)

        # Prefix non-collision
        self.inbox.write_text(
            "- 2026-12-22 10:00｜t8｜cards/fix.md｜disk:vol:high_usage_other 12/26 修好｜不用回\n",
            encoding="utf-8",
        )
        text_prefix = self._cli("--now", now_flag)
        self.assertNotIn("### 已排期", text_prefix)

        # Rescheduling picks latest inbox line within 7 days
        self.inbox.write_text(
            "- 2026-12-20 10:00｜t8｜cards/fix.md｜disk:vol:high_usage 修好日 12/22｜不用回\n"
            "- 2026-12-22 10:00｜t8｜cards/fix.md｜disk:vol:high_usage 修好日 12/26｜不用回\n",
            encoding="utf-8",
        )
        text_resched = self._cli("--now", now_flag)
        self.assertIn("### 已排期", text_resched)
        self.assertIn("12/26", text_resched)
        self.assertNotIn("過期未修", text_resched)

        # Ignored author (prod-watch) must not schedule
        self.inbox.write_text(
            "- 2026-12-22 10:00｜prod-watch｜cards/auto.md｜disk:vol:high_usage 12/26 修好｜不用回\n",
            encoding="utf-8",
        )
        text_ignored = self._cli("--now", now_flag)
        self.assertNotIn("### 已排期", text_ignored)

        # --since must not blind 7-day fix date lookup
        self.inbox.write_text(
            "- 2026-12-20 10:00｜t8｜cards/fix.md｜disk:vol:high_usage 修好日 12/26｜不用回\n",
            encoding="utf-8",
        )
        text_since = self._cli("--now", now_flag, "--since", "2026-12-23")
        self.assertIn("### 已排期", text_since)
        self.assertIn("12/26", text_since)

        # HA 05:18 supplement: exact "key 修好日 12/26" format
        self.inbox.write_text(
            "- 2026-12-23 05:18｜HA｜說明｜disk:vol:high_usage 修好日 12/26：已排處理｜不用回\n",
            encoding="utf-8",
        )
        text_ha_fmt = self._cli("--now", now_flag)
        self.assertIn("### 已排期", text_ha_fmt)
        self.assertIn("12/26", text_ha_fmt)

        # Bare future date with NO fix cue must NOT hide the alert
        for line in (
            "- 2026-12-23 05:18｜HA｜說明｜12/26 disk:vol:high_usage｜不用回\n",
            "- 2026-12-23 05:18｜HA｜說明｜disk:vol:high_usage 先觀察，12/28 A/B 後再看｜不用回\n",
        ):
            with self.subTest(bare_line=line.strip()):
                self.inbox.write_text(line, encoding="utf-8")
                text_bare = self._cli("--now", now_flag)
                self.assertNotIn("### 已排期", text_bare)
                self.assertIn("disk:vol:high_usage｜第 4 天", text_bare)

        # Two keys with two different dates on one line (both ； and ， separated)
        self._write_watch_state({
            "disk:vol:key_a": {"first_seen_utc": first_seen, "last_summary": "A"},
            "disk:vol:key_b": {"first_seen_utc": first_seen, "last_summary": "B"},
        })
        for sep in ("；", "，"):
            with self.subTest(sep=sep):
                self.inbox.write_text(
                    f"- 2026-12-23 05:18｜HA｜說明｜disk:vol:key_a 修好日 12/24{sep}disk:vol:key_b 修好日 12/28｜不用回\n",
                    encoding="utf-8",
                )
                text_two = self._cli("--now", "2026-12-25T00:00:00+08:00")
                self.assertIn("disk:vol:key_a｜過期未修（原訂 12/24）", text_two)
                self.assertIn("disk:vol:key_b｜已排期（12/28）", text_two)

        # Key with no date in its clause must not borrow another key's date
        self.inbox.write_text(
            "- 2026-12-23 05:18｜HA｜說明｜disk:vol:key_a 先觀察，disk:vol:key_b 修好日 12/28｜不用回\n",
            encoding="utf-8",
        )
        text_no_borrow = self._cli("--now", now_flag)
        self.assertNotIn("disk:vol:key_a｜已排期", text_no_borrow)
        self.assertIn("disk:vol:key_a｜第 4 天", text_no_borrow)
        self.assertIn("disk:vol:key_b｜已排期（12/28）", text_no_borrow)

        # Multiple keys on one line sharing one fix date via 、
        self._write_watch_state({
            "disk:vol:high_usage": {"first_seen_utc": first_seen, "last_summary": "空間偏高"},
            "disk:vol:low_space": {"first_seen_utc": first_seen, "last_summary": "空間不足"},
        })
        self.inbox.write_text(
            "- 2026-12-23 05:18｜HA｜說明｜disk:vol:high_usage、disk:vol:low_space 修好日 12/26：清理中｜不用回\n",
            encoding="utf-8",
        )
        text_multi = self._cli("--now", now_flag)
        self.assertIn("### 已排期", text_multi)
        self.assertIn("disk:vol:high_usage｜已排期（12/26）", text_multi)
        self.assertIn("disk:vol:low_space｜已排期（12/26）", text_multi)

        # Explicit "修好日 12/26" beats an older date like "原訂 12/14 搬" on the same line
        self._write_watch_state({
            "disk:vol:high_usage": {"first_seen_utc": first_seen, "last_summary": "空間偏高"},
        })
        self.inbox.write_text(
            "- 2026-12-23 05:18｜HA｜說明｜給 t8：disk:vol:high_usage 修好日 12/26。原訂 12/14 搬，還沒搬。｜不用回\n",
            encoding="utf-8",
        )
        text_priority = self._cli("--now", now_flag)
        self.assertIn("### 已排期", text_priority)
        self.assertIn("12/26", text_priority)
        self.assertNotIn("過期未修", text_priority)
        self.assertNotIn("12/14", text_priority)

        # Future inbox line (>1h after --now) must not schedule historical queries
        self.inbox.write_text(
            "- 2026-12-23 13:01｜HA｜說明｜disk:vol:high_usage 修好日 12/26｜不用回\n",
            encoding="utf-8",
        )
        text_future_line = self._cli("--now", now_flag)
        self.assertNotIn("### 已排期", text_future_line)
        self.assertIn("disk:vol:high_usage｜第 4 天", text_future_line)

    def test_prod_watch_state_missing_and_corrupt(self):
        now = datetime.fromisoformat("2026-12-23T12:00:00+08:00")
        now_flag = now.isoformat()
        self._configure(demo=self._script(f"print(json.dumps({self._payload('ok')!r}))"))

        # Missing file
        self.watch_state.unlink()
        text_missing = self._cli("--now", now_flag)
        self.assertTrue(text_missing.startswith("## 正式機異常\n"))
        self.assertIn("prod-watch｜告警狀態檔｜讀不到", text_missing)
        rep_missing = json.loads(self._cli("--now", now_flag, "--json"))["prod_checks"]
        self.assertGreaterEqual(rep_missing["abnormal"], 1)
        self.assertTrue(rep_missing["prod_watch_alerts"]["error"])

        # Corrupt JSON, wrong schema, missing active_issues, non-dict active_issues
        for bad in (
            "{broken",
            json.dumps({"schema": "wrong/v1", "active_issues": {}}),
            json.dumps({"schema": "jcv.prod-watch-state/v1"}),
            json.dumps({"schema": "jcv.prod-watch-state/v1", "active_issues": []}),
        ):
            with self.subTest(bad=bad):
                self.watch_state.write_text(bad, encoding="utf-8")
                text_bad = self._cli("--now", now_flag)
                self.assertIn("prod-watch｜告警狀態檔｜讀不到", text_bad)
                rep_bad = json.loads(self._cli("--now", now_flag, "--json"))["prod_checks"]
                self.assertGreaterEqual(rep_bad["abnormal"], 1)
                self.assertTrue(rep_bad["prod_watch_alerts"]["error"])

        # Symlink rejected
        target = self.root / "real-watch-state.json"
        target.write_text(json.dumps({"schema": "jcv.prod-watch-state/v1", "active_issues": {}}), encoding="utf-8")
        self.watch_state.unlink()
        self.watch_state.symlink_to(target)
        rep_link = json.loads(self._cli("--now", now_flag, "--json"))["prod_checks"]
        self.assertGreaterEqual(rep_link["abnormal"], 1)
        self.assertTrue(rep_link["prod_watch_alerts"]["error"])
        self.watch_state.unlink()

        # Malformed entry alongside valid >24h issue and future timestamp: ALL appear at top
        self._write_watch_state({
            "bad:non_dict": "oops",
            "bad:time": {"first_seen_utc": "not-a-date", "last_summary": "壞時間"},
            "bad:future": {
                "first_seen_utc": (now + timedelta(minutes=10)).astimezone(timezone.utc).isoformat(),
                "last_summary": "未來時間",
            },
            "disk:vol:valid_old": {
                "first_seen_utc": (now - timedelta(hours=50)).astimezone(timezone.utc).isoformat(),
                "last_summary": "正常逾時告警",
            },
        })
        text_mixed = self._cli("--now", now_flag)
        self.assertIn("bad:non_dict", text_mixed)
        self.assertIn("bad:time", text_mixed)
        self.assertIn("bad:future", text_mixed)
        self.assertIn("first_seen_utc 位於未來時間", text_mixed)
        self.assertIn("disk:vol:valid_old", text_mixed)
        self.assertIn("格式錯誤", text_mixed)
        self.assertIn("第 3 天", text_mixed)

        # --no-prod-checks and --self-test never read watch state
        self.watch_state.unlink()
        with mock.patch.object(hp, "load_prod_watch_alerts", side_effect=AssertionError):
            self.assertTrue(self._cli("--no-prod-checks").startswith("HA-inbox"))
            self.inbox.unlink()
            self.assertEqual(json.loads(self._cli("--self-test"))["self_test"], "PASS")

    def test_prod_watch_round2_strict_fix_date_cancel_and_overflow(self):
        now = datetime.fromisoformat("2026-12-23T12:00:00+08:00")
        now_flag = now.isoformat()
        first_seen = (now - timedelta(days=4)).astimezone(timezone.utc).isoformat()
        self._configure(demo=self._script(f"print(json.dumps({self._payload('ok')!r}))"))

        # Allowed strict formats: 修好日 <date>, <date> 修好 (M/D or YYYY-MM-DD, spaces & half/full colons)
        self._write_watch_state({"disk:vol:key_a": {"first_seen_utc": first_seen, "last_summary": "A"}})
        for text_line, expected_label in (
            ("disk:vol:key_a 修好日 12/26", "12/26"),
            ("disk:vol:key_a 修好日：12/26", "12/26"),
            ("disk:vol:key_a 修好日: 2026-12-26", "2026-12-26"),
            ("disk:vol:key_a 12/26 修好", "12/26"),
            ("disk:vol:key_a 2026-12-26：修好", "2026-12-26"),
        ):
            with self.subTest(allowed=text_line):
                self.inbox.write_text(f"- 2026-12-22 10:00｜HA｜說明｜{text_line}｜不用回\n", encoding="utf-8")
                out = self._cli("--now", now_flag)
                self.assertIn(f"disk:vol:key_a｜已排期（{expected_label}）", out)

        # Case 1: Expired alert + follow-up line with reply deadline in 5th col stays 過期未修
        self.inbox.write_text(
            "- 2026-12-21 10:00｜HA｜說明｜disk:vol:key_a 修好日 12/22｜不用回\n"
            "- 2026-12-23 09:00｜HA｜disk:vol:key_a｜為什麼還紅？｜12/27 18:00 前回\n",
            encoding="utf-8",
        )
        out_reply_dl = self._cli("--now", now_flag)
        self.assertIn("disk:vol:key_a｜過期未修（原訂 12/22）", out_reply_dl)
        self.assertNotIn("12/27", out_reply_dl)

        # Case 2 & 3: Negative / unrelated dates must NOT schedule
        for bad_line in (
            "disk:vol:key_a 12/26 前修不好",
            "disk:vol:key_a 12/26 修不好",
            "disk:vol:key_a 還沒查。課程 12/28 改版",
        ):
            with self.subTest(forbidden=bad_line):
                self.inbox.write_text(f"- 2026-12-22 10:00｜HA｜說明｜{bad_line}｜不用回\n", encoding="utf-8")
                out_bad = self._cli("--now", now_flag)
                self.assertNotIn("### 已排期", out_bad)
                self.assertIn("disk:vol:key_a｜第 4 天", out_bad)

        # Case 4: "A 修好日 12/25、B 還沒人看" -> B must NOT get 12/25
        self._write_watch_state({
            "disk:vol:key_a": {"first_seen_utc": first_seen, "last_summary": "A"},
            "disk:vol:key_b": {"first_seen_utc": first_seen, "last_summary": "B"},
        })
        self.inbox.write_text(
            "- 2026-12-22 10:00｜HA｜說明｜disk:vol:key_a 修好日 12/25、disk:vol:key_b 還沒人看｜不用回\n",
            encoding="utf-8",
        )
        out_no_leak = self._cli("--now", now_flag)
        self.assertIn("disk:vol:key_a｜已排期（12/25）", out_no_leak)
        self.assertIn("disk:vol:key_b｜第 4 天", out_no_leak)
        self.assertNotIn("disk:vol:key_b｜已排期", out_no_leak)

        # Space-only separation: "A 修好日 12/25 B 修好日 12/27"
        self.inbox.write_text(
            "- 2026-12-22 10:00｜HA｜說明｜disk:vol:key_a 修好日 12/25 disk:vol:key_b 修好日 12/27｜不用回\n",
            encoding="utf-8",
        )
        out_space = self._cli("--now", "2026-12-26T00:00:00+08:00")
        self.assertIn("disk:vol:key_a｜過期未修（原訂 12/25）", out_space)
        self.assertIn("disk:vol:key_b｜已排期（12/27）", out_space)

        # Shared 、 chain still works (HA 05:18 & 05:42 style)
        self.inbox.write_text(
            "- 2026-12-23 05:42｜HA｜說明｜disk:vol:key_a、disk:vol:key_b 修好日 12/26：處理中｜不用回\n",
            encoding="utf-8",
        )
        out_chain = self._cli("--now", now_flag)
        self.assertIn("disk:vol:key_a｜已排期（12/26）", out_chain)
        self.assertIn("disk:vol:key_b｜已排期（12/26）", out_chain)

        # 取消排期 reverts to unscheduled; newer 修好日 re-schedules; per-key scoped
        self._write_watch_state({"disk:vol:key_a": {"first_seen_utc": first_seen, "last_summary": "A"}})
        self.inbox.write_text(
            "- 2026-12-21 10:00｜HA｜說明｜disk:vol:key_a 修好日 12/26｜不用回\n"
            "- 2026-12-22 10:00｜HA｜說明｜disk:vol:key_a 取消排期｜不用回\n"
            "- 2026-12-23 09:00｜HA｜說明｜disk:vol:key_a 還在查｜不用回\n",
            encoding="utf-8",
        )
        out_cancel = self._cli("--now", now_flag)
        self.assertNotIn("### 已排期", out_cancel)
        self.assertIn("disk:vol:key_a｜第 4 天", out_cancel)

        self.inbox.write_text(
            "- 2026-12-21 10:00｜HA｜說明｜disk:vol:key_a 取消排期｜不用回\n"
            "- 2026-12-22 10:00｜HA｜說明｜disk:vol:key_a 修好日 12/28｜不用回\n",
            encoding="utf-8",
        )
        out_resched = self._cli("--now", now_flag)
        self.assertIn("disk:vol:key_a｜已排期（12/28）", out_resched)

        self._write_watch_state({
            "disk:vol:key_a": {"first_seen_utc": first_seen, "last_summary": "A"},
            "disk:vol:key_b": {"first_seen_utc": first_seen, "last_summary": "B"},
        })
        self.inbox.write_text(
            "- 2026-12-21 10:00｜HA｜說明｜disk:vol:key_a 修好日 12/26｜不用回\n"
            "- 2026-12-22 10:00｜HA｜說明｜disk:vol:key_a 取消排期；disk:vol:key_b 修好日 12/28｜不用回\n",
            encoding="utf-8",
        )
        out_scoped_cancel = self._cli("--now", now_flag)
        self.assertIn("disk:vol:key_a｜第 4 天", out_scoped_cancel)
        self.assertNotIn("disk:vol:key_a｜已排期", out_scoped_cancel)
        self.assertIn("disk:vol:key_b｜已排期（12/28）", out_scoped_cancel)

        # Item 2: 9999-12-31T23:59:59Z timezone overflow must NOT crash or hide pending rulings
        self.inbox.write_text(
            "- 2026-12-23 09:00｜t8｜cards/pending.md｜重要待裁項目｜請裁\n",
            encoding="utf-8",
        )
        self._write_watch_state({
            "bad:overflow": {
                "first_seen_utc": "9999-12-31T23:59:59Z",
                "last_summary": "溢位時間",
            }
        })
        out_overflow = self._cli("--now", now_flag)
        self.assertIn("bad:overflow｜格式錯誤", out_overflow)
        self.assertIn("重要待裁項目", out_overflow)
        self.assertIn("未回 1", out_overflow)

        # Unexpected exception inside load_prod_watch_alerts still preserves pending list
        with mock.patch.object(hp, "_parse_utc_iso", side_effect=RuntimeError("boom")):
            out_exc = self._cli("--now", now_flag)
        self.assertIn("prod-watch｜告警狀態檔｜讀不到", out_exc)
        self.assertIn("重要待裁項目", out_exc)

    def test_paused_items_excluded_from_abnormal_and_counted_in_summary(self):
        payload = self._payload("ok", "stale", "log_error", "empty")
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload!r}))"),
            "paused": {
                "items": ["item-2", "item-1"],
                "reason": "續期中，1/1 起不產新的",
                "until": "2027-04-01",
            },
        }])
        text = self._cli()
        lines = text.splitlines()
        expected_paused_line = "已暫停 2 項（續期中，1/1 起不產新的；到 2027-04-01）：demo｜範例1、範例2"
        expected_summary_line = "正式機 4 項：異常 1、正常 1；已暫停 2；檢查失敗 0 個 repo、尚未提供 0 個 repo"
        self.assertIn("demo｜範例3｜空白", text)
        self.assertNotIn("範例1｜過期", text)
        self.assertNotIn("範例2｜log 有錯", text)
        self.assertIn(expected_paused_line, lines)
        self.assertIn(expected_summary_line, lines)
        self.assertLess(lines.index(expected_paused_line), lines.index(expected_summary_line))

        report = self._report()
        result = report["repos"][0]
        self.assertEqual(result["status"], "abnormal")
        self.assertEqual((result["total"], result["abnormal"]), (4, 1))
        self.assertEqual(result["paused"], ["item-1", "item-2"])
        self.assertEqual([item["status"] for item in result["items"]], ["ok", "stale", "log_error", "empty"])
        rendered = hp.format_prod_checks(report).splitlines()
        self.assertIn(expected_paused_line, rendered)
        self.assertIn(expected_summary_line, rendered)
        self.assertLess(rendered.index(expected_paused_line), rendered.index(expected_summary_line))

        # Reason must pass through _prod_text (redact secrets/URL query params, collapse newlines).
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload!r}))"),
            "paused": {
                "items": ["item-1"],
                "reason": "token=secret123 https://example.com/a?k=hidden\n換行",
                "until": "2027-04-01",
            },
        }])
        for output in (self._cli(), self._cli("--json")):
            self.assertNotIn("secret123", output)
            self.assertNotIn("k=hidden", output)
            self.assertIn("[REDACTED]", output)
            self.assertIn("https://example.com/a", output)
        paused_line = [ln for ln in self._cli().splitlines() if ln.startswith("已暫停 ")][0]
        self.assertEqual(
            paused_line,
            "已暫停 1 項（token=[REDACTED] https://example.com/a 換行；到 2027-04-01）：demo｜範例1",
        )

    def test_paused_covers_all_prod_statuses_including_ok_and_grid_waiting(self):
        statuses = list(hp.PROD_STATUS)
        paused_ids = [f"item-{i}" for i in range(len(statuses))]
        expected_names = "、".join(f"範例{i}" for i in range(len(statuses)))

        # All PROD_STATUS paused + 1 active ok.
        payload_ok = self._payload(*(statuses + ["ok"]))
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload_ok!r}))"),
            "paused": {"items": paused_ids, "reason": "全部狀態暫停", "until": "2027-04-01"},
        }])
        result = self._report()["repos"][0]
        self.assertEqual(result["status"], "ok")
        self.assertEqual((result["total"], result["abnormal"]), (len(statuses) + 1, 0))
        self.assertEqual(result["paused"], paused_ids)
        self.assertEqual([item["status"] for item in result["items"]], statuses + ["ok"])
        text = self._cli()
        self.assertTrue(
            text.startswith(
                f"正式機 1 項全部正常\n已暫停 {len(statuses)} 項（全部狀態暫停；到 2027-04-01）：demo｜{expected_names}\n"
            ),
            text,
        )

        # All PROD_STATUS paused + 1 active stale.
        payload_stale = self._payload(*(statuses + ["stale"]))
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload_stale!r}))"),
            "paused": {"items": paused_ids, "reason": "全部狀態暫停", "until": "2027-04-01"},
        }])
        text_stale = self._cli()
        self.assertIn(f"demo｜範例{len(statuses)}｜過期", text_stale)
        self.assertIn(
            f"正式機 {len(statuses) + 1} 項：異常 1、正常 0；已暫停 {len(statuses)}；檢查失敗 0 個 repo、尚未提供 0 個 repo",
            text_stale,
        )

        # Pausing GRID_WAITING (not_due / undefined) items excludes them from 待判定 and detail lines.
        pod_payload = self._payload("ok")
        pod_payload["repo"] = "jcv-podcast"
        pod_payload["items"][0]["id"] = "postclose"
        self._configure_repos([{
            "repo": "jcv-podcast",
            "argv": self._script(f"print(json.dumps({pod_payload!r}))"),
            "paused": {
                "items": ["grid-ep83-1", "grid-ep83-6"],
                "reason": "停產中",
                "until": "2027-04-01",
            },
        }])
        path = self.root / "grid-paused.json"
        cells = {
            str(i): dict(
                name=f"產出{i}",
                status="not_due",
                path=f"ep83/{i}.json",
                produced_at=None,
                deadline="2026-12-23T18:30:00+08:00",
                reason=None,
            )
            for i in range(1, 19)
        }
        cells["6"].update(status="undefined", reason="有檔案，時間無法確認")
        grid = {
            "schema": "jcv.podcast-grid/v1",
            "checked_at": datetime.now(TZ_TAIPEI).isoformat(),
            "episodes": {"ep83": {"cells": cells}},
        }
        path.write_text(json.dumps(grid), encoding="utf-8")
        with mock.patch.object(hp, "PODCAST_GRID", path):
            pod_text = self._cli()
            self.assertNotIn("EP83 產出1｜未到期", pod_text)
            self.assertNotIn("EP83 產出6｜待判定", pod_text)
            self.assertIn("已暫停 2 項（停產中；到 2027-04-01）：jcv-podcast｜EP83 產出1、EP83 產出6", pod_text)
            self.assertIn("正式機 19 項：異常 0、正常 1；待判定 16；已暫停 2；檢查失敗 0 個 repo、尚未提供 0 個 repo", pod_text)
            pod_res = self._report()["repos"][0]
            self.assertEqual(pod_res["paused"], ["grid-ep83-1", "grid-ep83-6"])
            self.assertEqual((pod_res["status"], pod_res["total"], pod_res["abnormal"]), ("pending", 19, 0))

    def test_paused_with_all_other_items_ok(self):
        payload = self._payload("ok", "ok", "stale", "empty")
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload!r}))"),
            "paused": {
                "items": ["item-2", "item-3"],
                "reason": "續期中，1/1 起不產新的",
                "until": "2027-04-01",
            },
        }])
        text = self._cli()
        self.assertNotIn("## 正式機異常", text)
        self.assertEqual(
            text.splitlines()[:2],
            [
                "正式機 2 項全部正常",
                "已暫停 2 項（續期中，1/1 起不產新的；到 2027-04-01）：demo｜範例2、範例3",
            ],
        )

        # Two repos each with paused items and all remaining items normal.
        payload_a = self._payload("ok", "stale")
        payload_a["repo"] = "alpha"
        payload_b = self._payload("ok", "empty")
        payload_b["repo"] = "beta"
        self._configure_repos([
            {
                "repo": "alpha",
                "argv": self._script(f"print(json.dumps({payload_a!r}))"),
                "paused": {"items": ["item-1"], "reason": "甲暫停", "until": "2027-04-01"},
            },
            {
                "repo": "beta",
                "argv": self._script(f"print(json.dumps({payload_b!r}))"),
                "paused": {"items": ["item-1"], "reason": "乙暫停", "until": "2027-05-01"},
            },
        ])
        text_two = self._cli()
        self.assertNotIn("## 正式機異常", text_two)
        self.assertEqual(
            text_two.splitlines()[:3],
            [
                "正式機 2 項全部正常",
                "已暫停 1 項（甲暫停；到 2027-04-01）：alpha｜範例1",
                "已暫停 1 項（乙暫停；到 2027-05-01）：beta｜範例1",
            ],
        )

    def test_paused_is_scoped_per_repo_with_same_item_id(self):
        payload_a = self._payload("stale")
        payload_a["repo"] = "alpha"
        payload_b = self._payload("stale")
        payload_b["repo"] = "beta"
        self._configure_repos([
            {
                "repo": "alpha",
                "argv": self._script(f"print(json.dumps({payload_a!r}))"),
                "paused": {"items": ["item-0"], "reason": "只停 alpha", "until": "2027-04-01"},
            },
            {
                "repo": "beta",
                "argv": self._script(f"print(json.dumps({payload_b!r}))"),
            },
        ])
        report = self._report()
        alpha, beta = report["repos"]
        self.assertEqual((alpha["status"], alpha["abnormal"], alpha["paused"]), ("ok", 0, ["item-0"]))
        self.assertEqual((beta["status"], beta["abnormal"], beta["paused"]), ("abnormal", 1, []))
        text = self._cli()
        self.assertIn("beta｜範例0｜過期", text)
        self.assertNotIn("alpha｜範例0｜過期", text)
        self.assertIn("已暫停 1 項（只停 alpha；到 2027-04-01）：alpha｜範例0", text)
        self.assertIn("正式機 2 項：異常 1、正常 0；已暫停 1；檢查失敗 0 個 repo、尚未提供 0 個 repo", text)

    def test_paused_does_not_hide_check_failure(self):
        payload = self._payload("stale")
        cases = [
            ("timeout", "time.sleep(10)", "逾時"),
            ("bad_json", "print('not json')", "JSON"),
            ("nonzero", f"print(json.dumps({payload!r}))\nsys.exit(3)", "結束碼 3"),
        ]
        for label, body, expected_reason in cases:
            with self.subTest(case=label):
                self._configure_repos([{
                    "repo": "demo",
                    "argv": self._script(body),
                    "paused": {"items": ["item-0"], "reason": "暫停測試", "until": "2027-04-01"},
                }])
                timeout_patch = mock.patch.object(hp, "PROD_TIMEOUT", 0.3) if label == "timeout" else mock.patch.dict(os.environ)
                with timeout_patch:
                    text = self._cli()
                    result = self._report()["repos"][0]
                self.assertIn("demo 檢查失敗", text)
                self.assertNotIn("已暫停", text)
                self.assertEqual(result["status"], "failed")
                self.assertIn(expected_reason, result["reason"])
                self.assertEqual(result["paused"], [])

    def test_paused_duplicate_id_with_podcast_grid_fails_repo(self):
        pod_payload = self._payload("ok", "ok")
        pod_payload["repo"] = "jcv-podcast"
        pod_payload["items"][0]["id"] = "grid-error"
        pod_payload["items"][1]["id"] = "postclose"
        self._configure_repos([{
            "repo": "jcv-podcast",
            "argv": self._script(f"print(json.dumps({pod_payload!r}))"),
            "paused": {"items": ["grid-error"], "reason": "暫停測試", "until": "2027-04-01"},
        }])
        missing_grid = self.root / "missing-grid.json"
        with mock.patch.object(hp, "PODCAST_GRID", missing_grid):
            text = self._cli()
            result = self._report()["repos"][0]
        self.assertIn("jcv-podcast 檢查失敗：暫停的項目 id 重複：grid-error", text)
        self.assertIn("Podcast 產出驗收｜讀不到", text)
        self.assertNotIn("已暫停", text)
        self.assertNotIn("全部正常", text)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "暫停的項目 id 重複：grid-error")
        self.assertEqual(result["paused"], [])
        self.assertEqual((result["total"], result["abnormal"]), (3, 1))
        self.assertNotIn("paused_reason", result)
        self.assertNotIn("paused_until", result)

    def test_paused_typo_only_counts_matched_items(self):
        payload = self._payload("stale", "log_error", "ok")
        # Partial match
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload!r}))"),
            "paused": {"items": ["item-0", "item-typo"], "reason": "部分對到", "until": "2027-04-01"},
        }])
        text_partial = self._cli()
        self.assertIn("demo｜範例1｜log 有錯", text_partial)
        self.assertNotIn("demo｜範例0｜過期", text_partial)
        self.assertIn("已暫停 1 項（部分對到；到 2027-04-01）：demo｜範例0", text_partial)
        self.assertIn("正式機 3 項：異常 1、正常 1；已暫停 1；檢查失敗 0 個 repo、尚未提供 0 個 repo", text_partial)
        self.assertEqual(self._report()["repos"][0]["paused"], ["item-0"])

        # Zero match
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload!r}))"),
            "paused": {"items": ["item-typo"], "reason": "完全沒對到", "until": "2027-04-01"},
        }])
        text_none = self._cli()
        self.assertIn("demo｜範例0｜過期", text_none)
        self.assertIn("demo｜範例1｜log 有錯", text_none)
        self.assertNotIn("已暫停", text_none)
        self.assertIn("正式機 3 項：異常 2、正常 1；檢查失敗 0 個 repo、尚未提供 0 個 repo", text_none)
        self.assertEqual(self._report()["repos"][0]["paused"], [])

    def test_paused_invalid_config_raises_config_error(self):
        valid = {"items": ["item-0"], "reason": "理由", "until": "2027-04-01"}
        bad_cases = [
            # Not a dict
            None, [], "item-0", 123, True,
            # Wrong keys
            {"reason": "理由", "until": "2027-04-01"},
            {"items": ["item-0"], "until": "2027-04-01"},
            {"items": ["item-0"], "reason": "理由"},
            dict(valid, extra=1),
            # Bad items
            dict(valid, items="item-0"),
            dict(valid, items={}),
            dict(valid, items=[]),
            dict(valid, items=[1]),
            dict(valid, items=["item-0", None]),
            dict(valid, items=[True]),
            dict(valid, items=[""]),
            dict(valid, items=["   "]),
            # Bad reason
            dict(valid, reason=None),
            dict(valid, reason=123),
            dict(valid, reason=[]),
            dict(valid, reason=""),
            dict(valid, reason="   "),
            dict(valid, reason="\t\n"),
            # Bad until
            dict(valid, until=""),
            dict(valid, until="   "),
            dict(valid, until=True),
            dict(valid, until=False),
            dict(valid, until=0),
            dict(valid, until=20270401),
            dict(valid, until="20270401"),
            dict(valid, until="2027-W01-1"),
            dict(valid, until="2027-4-1"),
            dict(valid, until="2027/04/01"),
            dict(valid, until="2027-04-01T00:00:00"),
            dict(valid, until="2027-04-01 "),
            dict(valid, until="2027-02-29"),
            dict(valid, until="2027-04-31"),
            dict(valid, until="2027-13-01"),
            dict(valid, until="2027-00-10"),
        ]
        for bad in bad_cases:
            with self.subTest(paused=bad):
                self._configure_repos([{"repo": "demo", "argv": None, "paused": bad}])
                self.assertIn("正式機檢查設定讀不到", self._cli())
                report = self._report()
                self.assertEqual(report["abnormal"], 1)
                self.assertEqual(report["error"], "正式機檢查設定讀不到")

    def test_paused_until_null_and_mixed_repos(self):
        # Config acceptance with argv=None and until=None.
        self._configure_repos([{
            "repo": "demo",
            "argv": None,
            "paused": {"items": ["item-0"], "reason": "不再恢復", "until": None},
        }])
        cfg_report = self._report()
        self.assertNotIn("error", cfg_report)
        self.assertEqual(cfg_report["abnormal"], 0)
        self.assertEqual(cfg_report["repos"][0]["status"], "not_provided")

        # until=None with abnormal + ok items in the same repo.
        payload = self._payload("ok", "stale", "log_error", "empty")
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload!r}))"),
            "paused": {
                "items": ["item-1", "item-2"],
                "reason": "不再每日產出",
                "until": None,
            },
        }])
        text = self._cli()
        lines = text.splitlines()
        expected_paused_line = "已暫停 2 項（不再每日產出）：demo｜範例1、範例2"
        expected_summary_line = "正式機 4 項：異常 1、正常 1；已暫停 2；檢查失敗 0 個 repo、尚未提供 0 個 repo"
        self.assertIn("demo｜範例3｜空白", text)
        self.assertNotIn("範例1｜過期", text)
        self.assertNotIn("範例2｜log 有錯", text)
        self.assertIn(expected_paused_line, lines)
        self.assertNotIn("到", expected_paused_line)
        self.assertNotIn("None", expected_paused_line)
        self.assertIn(expected_summary_line, lines)
        self.assertLess(lines.index(expected_paused_line), lines.index(expected_summary_line))

        raw_json = self._cli("--json")
        self.assertIn('"paused_until": null', raw_json)
        result = json.loads(raw_json)["prod_checks"]["repos"][0]
        self.assertEqual((result["status"], result["total"], result["abnormal"]), ("abnormal", 4, 1))
        self.assertEqual(result["paused"], ["item-1", "item-2"])
        self.assertEqual(result["paused_reason"], "不再每日產出")
        self.assertIn("paused_until", result)
        self.assertIsNone(result["paused_until"])

        # until=None when all remaining items are ok.
        payload_ok_rem = self._payload("ok", "ok", "stale", "empty")
        self._configure_repos([{
            "repo": "demo",
            "argv": self._script(f"print(json.dumps({payload_ok_rem!r}))"),
            "paused": {
                "items": ["item-2", "item-3"],
                "reason": "不再每日產出",
                "until": None,
            },
        }])
        text_all_ok = self._cli()
        self.assertNotIn("## 正式機異常", text_all_ok)
        self.assertEqual(
            text_all_ok.splitlines()[:2],
            [
                "正式機 2 項全部正常",
                "已暫停 2 項（不再每日產出）：demo｜範例2、範例3",
            ],
        )

        # Mixed repos in one config: alpha has a date, beta has null (all remaining ok).
        payload_a = self._payload("ok", "stale")
        payload_a["repo"] = "alpha"
        payload_b = self._payload("ok", "empty")
        payload_b["repo"] = "beta"
        self._configure_repos([
            {
                "repo": "alpha",
                "argv": self._script(f"print(json.dumps({payload_a!r}))"),
                "paused": {"items": ["item-1"], "reason": "甲暫停", "until": "2027-04-01"},
            },
            {
                "repo": "beta",
                "argv": self._script(f"print(json.dumps({payload_b!r}))"),
                "paused": {"items": ["item-1"], "reason": "乙永久停用", "until": None},
            },
        ])
        text_mixed_ok = self._cli()
        self.assertNotIn("## 正式機異常", text_mixed_ok)
        self.assertEqual(
            text_mixed_ok.splitlines()[:3],
            [
                "正式機 2 項全部正常",
                "已暫停 1 項（甲暫停；到 2027-04-01）：alpha｜範例1",
                "已暫停 1 項（乙永久停用）：beta｜範例1",
            ],
        )
        mixed_repos = self._report()["repos"]
        self.assertEqual(mixed_repos[0]["paused_until"], "2027-04-01")
        self.assertIn("paused_until", mixed_repos[1])
        self.assertIsNone(mixed_repos[1]["paused_until"])

        # Mixed repos when one repo has an abnormal item (## 正式機異常 branch).
        payload_b_abn = self._payload("stale", "empty")
        payload_b_abn["repo"] = "beta"
        self._configure_repos([
            {
                "repo": "alpha",
                "argv": self._script(f"print(json.dumps({payload_a!r}))"),
                "paused": {"items": ["item-1"], "reason": "甲暫停", "until": "2027-04-01"},
            },
            {
                "repo": "beta",
                "argv": self._script(f"print(json.dumps({payload_b_abn!r}))"),
                "paused": {"items": ["item-1"], "reason": "乙永久停用", "until": None},
            },
        ])
        text_mixed_abn = self._cli()
        mixed_abn_lines = text_mixed_abn.splitlines()
        self.assertIn("## 正式機異常", mixed_abn_lines)
        self.assertIn("beta｜範例0｜過期", text_mixed_abn)
        self.assertIn("已暫停 1 項（甲暫停；到 2027-04-01）：alpha｜範例1", mixed_abn_lines)
        self.assertIn("已暫停 1 項（乙永久停用）：beta｜範例1", mixed_abn_lines)
        self.assertNotIn("None", text_mixed_abn)

    def test_without_paused_text_output_unchanged(self):
        # Case A: all ok
        self._configure(demo=self._script(f"print(json.dumps({self._payload('ok', 'ok')!r}))"))
        report_ok = self._report()
        self.assertEqual(hp.format_prod_checks(report_ok), "正式機 2 項全部正常")
        self.assertEqual(report_ok["repos"][0]["paused"], [])

        # Case B: mixed abnormal + failure + not_provided
        payload = self._payload("ok", "stale", "empty")
        self._configure(
            absent=None,
            bad=["relative"],
            demo=self._script(f"print(json.dumps({payload!r}))"),
        )
        report_mixed = self._report()
        expected = "\n".join([
            "## 正式機異常",
            "demo｜範例1｜過期｜最新 2026-01-01／應為 2026-01-02｜範例說明",
            "demo｜範例2｜空白｜最新 —／應為 2026-01-02｜範例說明",
            "bad 檢查失敗：執行檔須為絕對路徑",
            "absent 尚未提供檢查",
            "正式機 3 項：異常 2、正常 1；檢查失敗 1 個 repo、尚未提供 1 個 repo",
        ])
        self.assertEqual(hp.format_prod_checks(report_mixed), expected)
        self.assertEqual([r["paused"] for r in report_mixed["repos"]], [[], [], []])


class HaPendingCdContractAndReleaseTests(unittest.TestCase):
    def test_deploy_cd_contract_includes_valid_ha_pending_component(self):
        contract_path = REPO_ROOT / "deploy" / "cd.json"
        registry_path = CD_PULLER_DIR / "registry.example.json"
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
        registry = json.loads(registry_path.read_text(encoding="utf-8"))

        errors = vc.validate_contract(
            contract,
            registry=registry,
            expected_repo="qw2811569/jcv-ops",
            expected_branch="main",
        )
        self.assertEqual(errors, [])

        by_id = {c["id"]: c for c in contract["components"]}
        self.assertIn("ha-pending", by_id)
        comp = by_id["ha-pending"]
        self.assertEqual(comp["runtime_root"], "/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending")
        self.assertEqual(comp["path_filters"], ["macmini/ha-pending/**"])
        self.assertEqual(
            comp["healthcheck"],
            [["/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14", "-I", "-B", "{current_link}/ha_pending.py", "--self-test"]],
        )

    def _make_fake_source(self, src_dir: Path) -> None:
        hp_dir = src_dir / "macmini" / "ha-pending"
        hp_dir.mkdir(parents=True, exist_ok=True)
        for name in ("ha_pending.py", "ops_prod_check.py", "ops_prod_versions.py",
                     "ops_heartbeat.py", "monitor_summary.py", "release.py"):
            shutil.copy2(HERE / name, hp_dir / name)

    def test_release_lifecycle_under_python_isolated_mode(self):
        with tempfile.TemporaryDirectory(prefix="ha-pending-rel-", dir=_ensure_temp_base()) as tmp:
            root = Path(tmp)
            src = root / "src"
            runtime_root = root / "runtime" / "ha-pending"
            runtime_root.mkdir(parents=True)
            self._make_fake_source(src)

            sha1 = "a" * 40
            rel1 = runtime_root / "releases" / sha1
            cur = runtime_root / "current"

            for cmd in (
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(HERE / "release.py"),
                    "preflight",
                    "--source-dir",
                    str(src),
                    "--runtime-root",
                    str(runtime_root),
                ],
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(HERE / "release.py"),
                    "prepare",
                    "--source-dir",
                    str(src),
                    "--release-dir",
                    str(rel1),
                    "--sha",
                    sha1,
                ],
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(HERE / "release.py"),
                    "verify",
                    "--release-dir",
                    str(rel1),
                ],
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(HERE / "release.py"),
                    "activate",
                    "--target",
                    str(rel1),
                    "--link",
                    str(cur),
                ],
            ):
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertTrue(json.loads(proc.stdout)["ok"])

            self.assertTrue(cur.is_symlink())
            self.assertEqual(cur.resolve(), rel1.resolve())

            for name in ("ops_prod_check.py", "ops_prod_versions.py", "ops_heartbeat.py", "monitor_summary.py"):
                self.assertEqual((cur / name).read_bytes(), (HERE / name).read_bytes())
                self.assertIn(f"  {name}\n", (cur / "SHA256SUMS").read_text(encoding="utf-8"))

            # Healthcheck on activated current symlink passes
            hc_proc = subprocess.run(
                [sys.executable, "-I", "-B", str(cur / "ha_pending.py"), "--self-test"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(hc_proc.returncode, 0, hc_proc.stderr)
            self.assertTrue(json.loads(hc_proc.stdout)["ok"])

            # Immutability: re-prepare same sha fails
            with self.assertRaises(release.ReleaseError):
                release.cmd_prepare(src, rel1, sha1)

            # Tampering fails verify and blocks activate
            sha2 = "b" * 40
            rel2 = runtime_root / "releases" / sha2
            release.cmd_prepare(src, rel2, sha2)
            (rel2 / "ha_pending.py").write_text("# tampered\n", encoding="utf-8")
            ok2, err2, _ = release.verify_release_dir(rel2)
            self.assertFalse(ok2)
            self.assertIn("checksum mismatch", err2)
            with self.assertRaises(release.ReleaseError):
                release.cmd_activate(rel2, cur)

            # Unexpected file fails verify
            sha3 = "c" * 40
            rel3 = runtime_root / "releases" / sha3
            release.cmd_prepare(src, rel3, sha3)
            (rel3 / "extra.txt").write_text("oops\n", encoding="utf-8")
            ok3, err3, _ = release.verify_release_dir(rel3)
            self.assertFalse(ok3)
            self.assertIn("unexpected release file", err3)


class HaFixRegressionTests(unittest.TestCase):
    """回歸測試：ops-watch-02、ops-pending-01、ops-pending-02、OTHER_ALERT_KEY_RE。"""

    def _analyze_text(self, text: str, now_dt: datetime) -> dict[str, object]:
        with tempfile.TemporaryDirectory(prefix="ha-fix-unit-", dir=_ensure_temp_base()) as tmp:
            inbox = Path(tmp) / "HA-inbox.md"
            inbox.write_text(text, encoding="utf-8")
            return hp.analyze_inbox(inbox, now_dt=now_dt)

    def test_ops_watch_02_podcast_grid_unregistered_today_and_holiday_cancelled(self):
        pw_dir = REPO_ROOT / "macmini" / "prod-watch"
        if str(pw_dir) not in sys.path:
            sys.path.insert(0, str(pw_dir))
        import produce_check as pc  # noqa: E402

        with tempfile.TemporaryDirectory(prefix="ha-fix-grid-", dir=_ensure_temp_base()) as tmp:
            root = Path(tmp)
            podcast_root = root / "podcast"
            feed_root = root / "feed"
            podcast_root.mkdir()
            (feed_root / "state").mkdir(parents=True)
            fake_checker = root / "fake_podcast_check.py"
            fake_checker.write_text(
                "import json\n"
                "print(json.dumps({'schema':'jcv.prod-check/v1','repo':'jcv-podcast','checked_at':'2027-01-06T14:01:00+08:00',"
                "'items':[{'id':'postclose','name':'postclose','status':'ok','latest':'2027-01-06T14:00:00+08:00','expected':'2027-01-06T14:00:00+08:00','detail':'ok'}]}))\n",
                encoding="utf-8",
            )
            cfg = root / "prod-checks.json"
            cfg.write_text(json.dumps({
                "schema": "jcv.ha-pending.prod-checks/v1",
                "repos": [{"repo": "jcv-podcast", "argv": [sys.executable, "-I", "-B", str(fake_checker)]}],
            }), encoding="utf-8")
            watch_state = root / "prod-watch-state.json"
            watch_state.write_text(json.dumps({"schema": "jcv.prod-watch-state/v1", "active_issues": {}}), encoding="utf-8")
            grid_path = root / "grid.json"

            class FixedDT(datetime):
                @classmethod
                def now(cls, tz=None):
                    fixed = datetime(2027, 1, 6, 14, 1, tzinfo=TZ_TAIPEI)
                    return fixed.astimezone(tz) if tz is not None else fixed.replace(tzinfo=None)

            def make_all_ok(grid):
                for cell in grid["episodes"]["ep82"]["cells"].values():
                    if cell["status"] != "not_applicable":
                        cell["status"] = "ok"
                        cell["produced_at"] = cell["deadline"] or "2026-12-30T15:00:00+08:00"
                        cell["deadline"] = cell["deadline"] or "2026-12-30T15:15:00+08:00"
                        cell["reason"] = None
                return grid

            # (1) 漏登：總表必須亮異常
            (podcast_root / "episode-registry.json").write_text(json.dumps({
                "episodes": {"ep82": {"episode": 82, "air_date": "2026-12-30", "slot_type": "wed"}}
            }), encoding="utf-8")
            g1 = make_all_ok(pc.build_grid(podcast_root, datetime(2027, 1, 6, 14, 0, tzinfo=TZ_TAIPEI), feed_root=feed_root))
            grid_path.write_text(json.dumps(g1, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(hp, "PODCAST_GRID", grid_path), mock.patch.object(hp, "datetime", FixedDT):
                rep1 = hp.run_prod_checks(cfg, watch_state_path=watch_state, now_dt=FixedDT.now(TZ_TAIPEI))
                txt1 = hp.format_prod_checks(rep1)
            self.assertGreater(rep1["repos"][0]["abnormal"], 0)
            self.assertIn("Podcast 登記表漏登", txt1)
            self.assertIn("2027-01-06", txt1)

            # (2) 休市日：不亮
            (podcast_root / "episode-registry.json").write_text(json.dumps({
                "holidays": ["2027-01-06"],
                "episodes": {"ep82": {"episode": 82, "air_date": "2026-12-30", "slot_type": "wed"}},
            }), encoding="utf-8")
            g2 = make_all_ok(pc.build_grid(podcast_root, datetime(2027, 1, 6, 14, 0, tzinfo=TZ_TAIPEI), feed_root=feed_root))
            grid_path.write_text(json.dumps(g2, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(hp, "PODCAST_GRID", grid_path), mock.patch.object(hp, "datetime", FixedDT):
                rep2 = hp.run_prod_checks(cfg, watch_state_path=watch_state, now_dt=FixedDT.now(TZ_TAIPEI))
            self.assertEqual(rep2["repos"][0]["abnormal"], 0)

            # (3) 登記停播 cancelled：不亮
            (podcast_root / "episode-registry.json").write_text(json.dumps({
                "episodes": {
                    "ep82": {"episode": 82, "air_date": "2026-12-30", "slot_type": "wed"},
                    "ep85": {"episode": 85, "air_date": "2027-01-06", "slot_type": "wed", "status": "cancelled"},
                },
            }), encoding="utf-8")
            g3 = make_all_ok(pc.build_grid(podcast_root, datetime(2027, 1, 6, 14, 0, tzinfo=TZ_TAIPEI), feed_root=feed_root))
            grid_path.write_text(json.dumps(g3, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(hp, "PODCAST_GRID", grid_path), mock.patch.object(hp, "datetime", FixedDT):
                rep3 = hp.run_prod_checks(cfg, watch_state_path=watch_state, now_dt=FixedDT.now(TZ_TAIPEI))
            self.assertEqual(rep3["repos"][0]["abnormal"], 0)

    def test_ops_pending_01_shared_path_strict_matching_and_cutoff(self):
        # (a) 2027-01-03 起：同路徑兩則，HA 只明確回 07:57 -> 00:01 須留 pending
        text_a = "\n".join([
            "- 2027-01-04 00:01｜asst-pd｜/Volumes/JCV-Projects/tools/briefs/pd/RUN.md｜問題一：門檻是否改 10｜請裁 A 或 B",
            "- 2027-01-04 07:57｜asst-pd｜/Volumes/JCV-Projects/tools/briefs/pd/RUN.md｜問題二：排程是否延後｜請裁 C 或 D",
            "- 2027-01-04 08:05｜HA｜/Volumes/JCV-Projects/tools/briefs/pd/RUN.md｜回 asst-pd 07:57：裁 C｜不用回",
        ])
        cl_a = self._analyze_text(text_a, datetime(2027, 1, 4, 9, 0, tzinfo=TZ_TAIPEI))["classified"]
        self.assertEqual([it.entry.dt.strftime("%H:%M") for it in cl_a["pending"]], ["00:01"])
        self.assertEqual([it.entry.dt.strftime("%H:%M") for it in cl_a["replied"]], ["07:57"])

        # (b) 2027-01-03 起：欄位三有區分（如括號註記），HA 明確對到其中一則
        text_b = "\n".join([
            "- 2027-01-04 00:01｜asst-pd｜briefs/pd/RUN.md（問題一）｜門檻｜請裁 A 或 B",
            "- 2027-01-04 07:57｜asst-pd｜briefs/pd/RUN.md（問題二）｜排程｜請裁 C 或 D",
            "- 2027-01-04 08:05｜HA｜briefs/pd/RUN.md（問題二）｜裁 C｜不用回",
        ])
        cl_b = self._analyze_text(text_b, datetime(2027, 1, 4, 9, 0, tzinfo=TZ_TAIPEI))["classified"]
        self.assertEqual([it.entry.dt.strftime("%H:%M") for it in cl_b["pending"]], ["00:01"])
        self.assertEqual([it.entry.dt.strftime("%H:%M") for it in cl_b["replied"]], ["07:57"])

        # (c) 2027-01-03 起：同檔案同欄位三、HA 無時間參照 -> 全部未回，並印出「回覆對不到是哪一則」
        text_c = "\n".join([
            "- 2027-01-04 00:01｜asst-pd｜briefs/pd/RUN.md｜問題一｜請裁 A 或 B",
            "- 2027-01-04 07:57｜asst-pd｜briefs/pd/RUN.md｜問題二｜請裁 C 或 D",
            "- 2027-01-04 08:05｜HA｜briefs/pd/RUN.md｜裁 C｜不用回",
        ])
        now_c = datetime(2027, 1, 4, 9, 0, tzinfo=TZ_TAIPEI)
        cl_c = self._analyze_text(text_c, now_c)["classified"]
        self.assertEqual([it.entry.dt.strftime("%H:%M") for it in cl_c["pending"]], ["00:01", "07:57"])
        self.assertEqual(cl_c["replied"], [])
        self.assertIn("回覆對不到是哪一則", hp.format_report(cl_c, now_dt=now_c, skipped_count=0, inbox_path=Path("x")))

        # (d) 2027-01-03 起：同路徑兩則、HA 寫了對不到的時間 -> 全部未回，並印出「回覆對不到是哪一則」
        text_d = "\n".join([
            "- 2027-01-04 00:01｜asst-pd｜briefs/pd/RUN.md｜問題一｜請裁 A 或 B",
            "- 2027-01-04 07:57｜asst-pd｜briefs/pd/RUN.md｜問題二｜請裁 C 或 D",
            "- 2027-01-04 09:40｜HA｜briefs/pd/RUN.md｜回 asst-pd 09:30：裁 C｜不用回",
        ])
        now_d = datetime(2027, 1, 4, 10, 0, tzinfo=TZ_TAIPEI)
        cl_d = self._analyze_text(text_d, now_d)["classified"]
        self.assertEqual([it.entry.dt.strftime("%H:%M") for it in cl_d["pending"]], ["00:01", "07:57"])
        self.assertEqual(cl_d["replied"], [])
        self.assertIn("回覆對不到是哪一則", hp.format_report(cl_d, now_dt=now_d, skipped_count=0, inbox_path=Path("x")))

        # (e) 2026-12-31 以前舊行：維持舊規則，不讓歷史已回行全部變未回
        text_old = "\n".join([
            "- 2026-12-31 00:01｜asst-pd｜briefs/pd/RUN.md｜問題一｜請裁 A 或 B",
            "- 2026-12-31 07:57｜asst-pd｜briefs/pd/RUN.md｜問題二｜請裁 C 或 D",
            "- 2026-12-31 08:05｜HA｜briefs/pd/RUN.md｜裁 C｜不用回",
        ])
        cl_old = self._analyze_text(text_old, datetime(2027, 1, 4, 9, 0, tzinfo=TZ_TAIPEI))["classified"]
        self.assertEqual(cl_old["pending"], [])
        self.assertEqual([it.entry.dt.strftime("%H:%M") for it in cl_old["replied"]], ["00:01", "07:57"])

    def test_ops_pending_02_leap_year_feb29_deadline(self):
        text = "\n".join([
            "- 2027-12-20 10:00｜t8｜briefs/a.md｜閏年測試｜請裁，最晚 2/29 前",
            "- 2027-12-20 10:05｜t8｜briefs/b.md｜對照測試｜請裁，最晚 3/1 前",
        ])
        cl = self._analyze_text(text, datetime(2027, 12, 20, 12, 0, tzinfo=TZ_TAIPEI))["classified"]
        pending = cl["pending"]
        self.assertEqual([it.entry.content for it in pending], ["閏年測試", "對照測試"])
        self.assertEqual(pending[0].deadline.dt.isoformat(), "2028-02-29T23:59:00+08:00")
        self.assertEqual(pending[0].deadline.label, "2/29")
        # 距離下個 2/29 超過 185 天時不誤跳隔年
        self.assertIsNone(hp._infer_md_datetime(datetime(2027, 3, 5, 10, 0, tzinfo=TZ_TAIPEI), 2, 29, 23, 59))
        # 非閏年前一年（2026 -> 2027 也不是閏年）回 None
        self.assertIsNone(hp._infer_md_datetime(datetime(2026, 12, 20, 10, 0, tzinfo=TZ_TAIPEI), 2, 29, 23, 59))

    def test_other_alert_key_regex_does_not_truncate_chinese_colon_phrases(self):
        with tempfile.TemporaryDirectory(prefix="ha-fix-sched-", dir=_ensure_temp_base()) as tmp:
            state = Path(tmp) / "prod-watch-state.json"
            first_seen = "2026-12-20T00:00:00+08:00"
            state.write_text(json.dumps({
                "schema": "jcv.prod-watch-state/v1",
                "active_issues": {
                    "disk:vol:key_a": {"first_seen_utc": first_seen, "last_summary": "A"},
                    "launchd:svc:not_running": {"first_seen_utc": first_seen, "last_summary": "B"},
                },
            }), encoding="utf-8")
            now = datetime(2026, 12, 23, 12, 0, tzinfo=TZ_TAIPEI)
            # err:timeout / exit:1 不是告警鍵，不可截斷修好日
            res1 = hp.load_prod_watch_alerts(
                state,
                [(datetime(2026, 12, 23, 10, 0, tzinfo=TZ_TAIPEI), 1, "disk:vol:key_a 原因 err:timeout（exit:1）修好日 12/26")],
                now,
            )
            self.assertEqual([a["key"] for a in res1["scheduled"]], ["disk:vol:key_a"])
            self.assertEqual(res1["scheduled"][0]["scheduled_label"], "12/26")
            # 真正的另一個告警鍵仍必須擋住跨鍵借用日期
            res2 = hp.load_prod_watch_alerts(
                state,
                [(datetime(2026, 12, 23, 10, 0, tzinfo=TZ_TAIPEI), 1, "disk:vol:key_a 先觀察，launchd:svc:not_running 修好日 12/28")],
                now,
            )
            self.assertEqual([a["key"] for a in res2["urgent"]], ["disk:vol:key_a"])
            self.assertEqual([a["key"] for a in res2["scheduled"]], ["launchd:svc:not_running"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
