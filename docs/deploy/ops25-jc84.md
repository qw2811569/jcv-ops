# OPS-25：部署 JC-84 主線包

新包尚未裝上，地圖與帳本尚未證明恢復。本人不用操作；正式命令由 Assistant 外層執行，worker 在本票工作樹準備與核收據。

## 授權與原件

本人 2026-11-18 選「部署，你挑時段」。只部署保全區 `jc84-33a720c/mainline-ledger`，不使用舊 4fab4336、不改政策、不手動執行 publisher／daily／capture、不刪正式資料。

| 項目 | 固定值 |
| --- | --- |
| tar | `c6095094c303c293b3cbd0862ac691198bba1b1aa6b257c6a9dbcc85dbff801f` |
| manifest | `304313f4da31e4115cc6204e36fff2178c18aa2a96bd4a7ebc8ed627544771ee`；1415 檔 |
| source | `33a720c6124cfe6d0f8cf52d2e3b2c4e169e5366` |
| 回退 tar | `51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2`；22c2821 |
| 回退 manifest | `9c11f4812ead35d90a5835af96ec9fb3a0c5cf2572fee087a5fcbd8bef708d8b`；1406 檔 |
| implementation | `c7c194e712be5064bf7dc94eb8babcce4165d7e92ee822fe0e60ed4af72beaae` |
| proposal | `bb2177828c688bb9cc9b2a941121201f92e60b1fe86f56c21b3753f921b0f165` |
| 保留政策 | `fdcff67986f2cb9cfe1f2d78e894b20421af586628cf7fc2f1be0fd47e662d64` |
| payload 差集 | `a7bb348a240fdb51f24d3f71a28f5626eaae4eb134dd93dfbf2a3c1344543468` |

P4 權威是 `/home/chenkuichen/app/jcv-courses/docs/specs/imap/2026-11-19-next-deploy-candidate.md`「正式接收例外：完整盤點」。本輪重算 tar／manifest 一致；payload 新增 9、修改 8、刪除 0，另外 manifest 本身更新，所以整包比較是新增 9、修改 9、刪除 0。

本工作樹與 `/home/chenkuichen/app/jcv-ops` 都沒有 CLAUDE.md／AGENTS.md，已確認；沿本輪全域規則與 brief。AI_CONTEXT revision139 已讀，physical cwd 為本票、host 為 jcv-code-dev。codebase-memory 沒有 jcv-ops 索引；P4 三個相關路徑 freshness=not_tracked，改讀實際來源，不建索引。舊狀態不當本輪正式證明。

## 單位、前提與驗收

沿用 PLAN.md 與 OPS-23 流程，不另建權威。

| 單位 | 檔案／責任 | 正件 | 負件與復原 |
| --- | --- | --- | --- |
| U1 | imap-carry 的 JC-84 profile、offline-jc84、測試 | 真 inspect 匯出 helper；實際 helper 只拒收新增三件，patched helper 全收、逐檔 manifest 通過；bindings 完全相同 | 錯 SHA、相鄰／改名路徑、來源漂移皆拒收；未釘實機 approved 清單時禁止變更 |
| U2 | 沿用 outer-operate／control，新增 OPS-25 manifest | inspect → 新 backup → stage → activate → verify → rollback-check；政策 SHA／owner／mode 不變 | 任何未知 control／pointer／busy／timer／鎖拒收；回退只還原前包與本票控制檔，保留政策及所有歷史 |
| U3 | readback、commands-jc84、文件、proof | 部署後第一個平日自然 18:30 full；同 attempt、LOCAL_PUBLISHED、fullAcceptance、2883 上季至 12/3、6781／2327 2026Q3；第一份自然日報；持久 handoff | STOP 照錄 reasonCode／code／subcase／message；不得改選後面的成功場次來掩蓋首敗；未驗到即列尚未證明 |

完整專案檢查：`python3 -B scripts/check.py`。本票測試：`python3 -B imap-carry/test_jc84.py`。測試 fixture 明標 synthetic，不當作正式狀態證明。

## 接收例外與政策界線

`jc84.py` 保存 P4 27 條完整 path→SHA。現役 OPS-23 helper 已放行其中 24 條（含四條 OPS-23 例外與既有 20 條 ledger）；本輪只新增 adoption-retry-errors、legacy score-rubric 與 legacy assembled fixture 的三條路徑。再把 27 件的固定 SHA 接入實際 helper 的 receive 與 verify_manifest；不是放行 ledger／research／test 整個目錄。daily／intake-contracts／store／rules／accepted-snapshot 使用本包清單，不能沿用異 SHA。

只有 native 匯出 helper、原始收據 hash 與現役 helper pin 吻合，offline-jc84 才使用它。離線會重現原 helper 拒收同一包，再驗 patched helper 拒收集合為空；逐條改 bytes 並重新計算 manifest，原生 verify_manifest 仍須拒收。

政策已存在，所以本票禁止 assemble／install；backup 保存政策原 bytes，部署與回退前後核 SHA、UID/GID998、0600、bindings。rollback-check 的 removePolicySha256 必須是 null，preservePolicySha256 必須是上表政策。不能執行 OPS-23 舊 rollback，它會退到 07ae 並撤政策。

## 時段與固定操作

正式寫入只在每小時 :14–:26／:44–:56 開始，避開 publisher 前後十分鐘；timer 至少留六分鐘，遠端單步上限三分鐘。部署入口預定可用期間為 11/18 22:44 至 11/19 18:20，rollback 不受部署日期截止但仍受安全窗。五個服務須閒置、無 queued job／auto-restart，既有 deployment/run lock 只能鎖原 inode，不能建立／刪除；不動 .writer。

1. 外層先跑 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`，預期 PASS／revision139。本輪收據仍待回。
2. 固定初次 inspect 已凍結在 `.tmp/ops25-inspect-source/`，control SHA `cc330bba8a7c35ea59b719f3fddea33d9ba1ff271dee06941502a745256000d8`。它只讀正式機並匯出 helper bytes／SHA、政策 metadata、approved 清單；正式不落檔。本機 dry-run 已為 PREPARED_NOT_DISPATCHED，不能當正式 preflight 通過。
3. 收回 inspect 後，把實際 approved-bundles.json 的 bytes／SHA 釘入 profile；若 helper、政策、baseline 不符就停。先跑 offline-jc84，再 seal 新 control manifest，完整 checks 與 fresh-eyes 審查後才允許變更。
4. `seal.py --profile jc84` 產生新 `imap.ops25-control/v1`，綁八份共用來源與 jc84.py。舊 OPS-23 manifest 不能用於本票。每一步由 outer-operate 核來源、shared-context 與三項正式 metadata。
5. 外層 backup 成功後，`commands-jc84.py --backup-receipt-directory <真收據> --control-manifest <新manifest> --expected-control-sha <新SHA>` 只印出帶真 point 的固定命令；逐條執行、核收據才往下。預期依序為 RESTORE_POINT_SAVED_RUNTIME_UNCHANGED、STAGED_PINNED_NOT_ACTIVATED、ACTIVATED_POLICY_PRESERVED、DEPLOYMENT_VERIFIED_PUBLICATION_NOT_INFERRED、ROLLBACK_READY_NOT_EXECUTED。
6. 自然排程後執行 readbackFull 與 ledger-readback；等待不是失敗，保留 WAIT 收據。STOP 與 ledger_failed 仍是本票結果，不等同部署未執行。
7. `commands-jc84.py` 加 `--publish-handoff` 及逐項 `--receipt stage=<dir>`、activate、verify、rollback-check、readback、readbackFull、ledger-readback，會把真 restore point、control manifest、收據及固定命令保存至 `~/.local/share/jcv-imap-candidates-20261116/ops25-handoff/`，檔案0400／目錄0500，既存目的地即停。這是開發機持久寫入，由 Assistant 執行。命令指向 jcv-ops 主線；合併後先執行 verify-mainline.py，來源漂移即停。

## 帳本驗收的已知風險

OPS-24 查到舊 pending 保存 `/opt/jcv-imap/releases/07ae…`。P4 操作卡明說本包不修改舊 pending 的 repositoryRoot；daily 也仍使用 pending 儲存的 root。新包的完整祖先鏈因此不能直接證明舊重試恢復。若自然日報仍 ledger_failed，就記 reasonCode／exceptionClass，交外層與 P4 決定下一票；本票不改 pending、不補舊 release、不手動補登。

## 目前證據與尚未證明

本票 7 項邊界測試、既有 control 24 項與 transport 7 項在本機通過。這些都是隔離測試。完整 checks 首次在沙箱通過語法後，Node 子程序 exit1，原件 `.tmp/ops25-checks-initial.log`；在宿主重跑同一入口為 exit0、`jcv-ops checks PASS`，原件 `.tmp/ops25-checks-host-initial.log`。沒有把沙箱失敗改成通過；後續實機釘值與程式變動仍須重驗最後提交。

尚未證明：本輪 shared-context PASS、實際 helper 匯出與離線接收、正式 baseline 精確釘值、新 restore point、stage／activate／verify、政策在新 runtime 有效、rollback ready、自然地圖恢復、網站畫面、自然日報不再 adoption-retry ledger_failed、持久交接、最終獨立審查與 proof。沒有正式寫入或手動 producer 執行。
