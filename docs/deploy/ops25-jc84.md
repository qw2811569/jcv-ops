# OPS-25：部署 JC-84 主線包

新包已於 11/19 11:14 裝上，政策與 bindings 不變，回退可用性已驗，持久交接 12:01 已保存並核過。地圖 15:10 早版已自然發布（網站換成 11/19 版）；18:30 full 改停在另一個原因 G-DATA-03／C05（1589 官方清單移除缺生效公告），不是上次的 X 符號或官方 body；它和新包有沒有關係交 P4 判讀。部署後第一份帳本日報沒有 adoption-retry ledger_failed。本人不用操作；正式命令由 Assistant 外層執行。舊包已在 11/18 22:40 自然 full 發布，地圖那次恢復發生在 JC-84 部署前，不能算成新包的成果。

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

正式寫入只在每小時 :14–:26／:44–:56 開始，避開 publisher 前後十分鐘；timer 至少留六分鐘，遠端單步上限三分鐘。Assistant 23:14 續令指定 11/19 白天，因此部署入口限定 11/19 09:14 至 18:20，rollback 不受部署日期截止但仍受安全窗。五個服務須閒置、無 queued job／auto-restart，既有 deployment/run lock 只能鎖原 inode，不能建立／刪除；不動 .writer。

1. 外層先跑 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`。Assistant 23:14 回報 exit0／PASS／revision139；同次 transport 保存完整 PASS、state SHA `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`，不是 worker 親跑。
2. 固定初次 inspect 已凍結在 `.tmp/ops25-inspect-source/`，control SHA `cc330bba8a7c35ea59b719f3fddea33d9ba1ff271dee06941502a745256000d8`。它只讀正式機並匯出 helper bytes／SHA、政策 metadata、approved 清單；正式不落檔。本機 dry-run 已為 PREPARED_NOT_DISPATCHED，不能當正式 preflight 通過。
3. 已收回 23:14 inspect，worker 核 stdout／stderr／helper hash 一致，expectedBaseline=true。實際 approved-bundles.json 為 1249 bytes、SHA `10b68f5bf55d5d7f1237da13d085ebc1130a3382d1e5d655ae857bc32b9c8e3e`，已釘入 profile；其餘已讀 controls 與既有 baseline 一致。離線接收已通過，control manifest 為 `ed84ed52f5b70ef9c62d96f5f899a909d0dceb6f515f22fb2e6fdfd81b21002a`；正式變更仍須完整 checks 與 fresh-eyes 審查通過。
4. `seal.py --profile jc84` 產生新 `imap.ops25-control/v1`，綁八份共用來源與 jc84.py。舊 OPS-23 manifest 不能用於本票。每一步由 outer-operate 核來源、shared-context 與三項正式 metadata。
5. 外層 backup 成功後，`commands-jc84.py --backup-receipt-directory <真收據> --control-manifest <新manifest> --expected-control-sha <新SHA>` 只印出帶真 point 的固定命令；逐條執行、核收據才往下。預期依序為 RESTORE_POINT_SAVED_RUNTIME_UNCHANGED、STAGED_PINNED_NOT_ACTIVATED、ACTIVATED_POLICY_PRESERVED、DEPLOYMENT_VERIFIED_PUBLICATION_NOT_INFERRED、ROLLBACK_READY_NOT_EXECUTED。
6. 自然排程後執行 readbackFull 與 ledger-readback；等待不是失敗，保留 WAIT 收據。STOP 與 ledger_failed 仍是本票結果，不等同部署未執行。
7. `commands-jc84.py` 加 `--publish-handoff` 及逐項 `--receipt stage=<dir>`、activate、verify、rollback-check、readback、readbackFull、ledger-readback，會把真 restore point、control manifest、收據及固定命令保存至 `~/.local/share/jcv-imap-candidates-20261116/ops25-handoff/`，檔案0400／目錄0500，既存目的地即停。這是開發機持久寫入，由 Assistant 執行。命令指向 jcv-ops 主線；合併後先執行 verify-mainline.py，來源漂移即停。

## 帳本驗收的已知風險

OPS-24 查到舊 pending 保存 `/opt/jcv-imap/releases/07ae…`。P4 操作卡明說本包不修改舊 pending 的 repositoryRoot；daily 也仍使用 pending 儲存的 root。新包的完整祖先鏈因此不能直接證明舊重試恢復。若自然日報仍 ledger_failed，就記 reasonCode／exceptionClass，交外層與 P4 決定下一票；本票不改 pending、不補舊 release、不手動補登。

## 目前證據與尚未證明

本票 7 項邊界測試、既有 control 24 項與 transport 7 項在本機通過。這些都是隔離測試。完整 checks 首次在沙箱通過語法後，Node 子程序 exit1，原件 `.tmp/ops25-checks-initial.log`；在宿主重跑同一入口為 exit0、`jcv-ops checks PASS`，原件 `.tmp/ops25-checks-host-initial.log`。本輪實機釘值與白天時段修正後又跑完整檢查，exit0／`jcv-ops checks PASS`，原件 `.tmp/ops25-checks-pinned.log`。沒有把沙箱失敗改成通過；後續程式變動仍須重驗。

23:14 正式 inspect 收據：`.tmp/ops25-inspect-source/.tmp/ops25-operation-receipts/20261118T151401Z-b296c635/`，stdout SHA `48deba98eb609b612465ba462e7c63c3ba58c9163e883d3af99b006549b212a6`。政策仍為1593 bytes／998:998／0600／指定 SHA；目前 release 是22c2821，Node v24.13.1，四 timer active/enabled，五服務閒置；可用48,060,473,344 bytes，高於2 GiB門檻。這是23:14快照，每次正式命令仍重新核驗。

實際匯出 helper 的離線驗收：`.tmp/ops25-offline-20261118T151516445142Z.json`，SHA `db98be3d0e6967ef25248a0a8e6e39dbf078520d19b1d028797a0eb4139d91da`。檢查1418個檔案／link路徑，原 helper 拒收三個新增件，修後拒收0；原生 verify_manifest 通過，27個例外逐條改bytes並重算manifest仍全數拒收，bindings與表中完全相同。helper前後SHA為 `b4d52b693172049d36587c26f4cae0b10de7eb0fbc1795e5851ad97a6e6a9df9`／`d1e7cd0b85c3223a18e23cf7c7ace27349958d8f97f95d7b0c23976925242859`。九個操作 dry-run 全為 PREPARED_NOT_DISPATCHED，原件 `.tmp/ops25-predeploy-dry-runs.json`。

同次 inspect 只讀到舊包22:40 latest=LOCAL_PUBLISHED／scope=full、releaseId `20261118-2240-2b567d91`，siteStatus activeReleaseId相同、status=normal、consecutiveFailures=0。這證明讀回時網站已改版，尚未核該場次不可變start／finish、fullAcceptance及瀏覽器畫面；不冒充新包驗收。

11/19 09:14 backup、10:44 stage、11:14 activate／verify／rollback-check 均由外層成功執行。worker已逐份核transport／stdout／stderr／source SHA、control pin及point：`/opt/jcv-imap/backups/ops25-20261119T091404+0800-0fea66e7`。20份控制檔與政策保存一致，stage候選／manifest／差集／27例外完全相符，activate及verify確認current為c6095094包、bindings不變、政策fdcff679仍在。rollback-check target與previousTar均51b3d69e，removePolicySha256=null、preservePolicySha256=fdcff679；未實際回退。

部署原件在 `.tmp/ops25-operation-receipts/`：backup `20261119T011402Z-e4f7b741`、stage `20261119T024408Z-c37161b3`、activate `20261119T031400Z-bb43f247`、verify `20261119T031405Z-4e5b4f3d`、rollback-check `20261119T031407Z-f8a1b7a2`。獨立核對摘要是 `.tmp/ops25-{backup,stage,deployment}-verified.json`。R1在4b0a2ce記錄1/2，無findings；後續只更新進度文件，已審部署來源與control pin不變。

持久交接的固定入口：外層執行 `sh .tmp/ops25-save-handoff.sh`，預期PERSISTENT_HANDOFF_SAVED_READ_ONLY，既存目的地即停；不SSH、不寫正式機。尚未產生的自然驗收收據不放進此次封存。11/19 12:01 外層已執行，交接目錄 `~/.local/share/jcv-imap-candidates-20261116/ops25-handoff/` 建立；12:0x worker 親跑 `.tmp/ops25-verify-handoff.py` 得 PERSISTENT_HANDOFF_HASH_MODE_COMMANDS_PASS：檔案集合與 manifest 相同、逐檔 SHA 吻合、檔案0400／目錄0500、無 symlink、control 檔 SHA 等於 pin，五個讀回／回退命令都指向主線 outer-operate 與同一 pin。合併更新主線後才跑交接目錄verify-mainline.py，預期CONTROL_SOURCES_SHA_PASS。合併前的自然讀回仍用本工作樹 `.tmp/ops25-readback.sh`（15:44後）與 `.tmp/ops25-readback-full.sh`（18:44後），逐條執行，不手動跑producer。帳本 daily timer 是每天 00:05 Asia/Taipei（套件 unit SHA b64441fd 與 jc84 pin 相同；OPS-11 部署文件也記正式 00:05），但 publisher 每次執行也會寫日報（見下方 18:44 讀回），所以首份日報不必等 11/20 00:05；`.tmp/ops25-ledger-readback.sh` 固定選部署後第一份。readback 類命令只讀，不受部署時段截止限制。

11/19 15:44 外層讀早版：收據 `.tmp/ops25-operation-receipts/20261119T074415Z-62a882ff`，stdout/stderr SHA 與 transport 相符，control pin 同上。新包下第一個自然場次 15:10（attempt 006d642b）LOCAL_PUBLISHED／critical-early，release `20261119-1510-e9fb9747`，site current 指向它；G-CAL-01、G-DATA-05 等 17 關全過；6781／2327 用 2026Q3，2883 標「財報：上季（新季尚未公布）」沿用 2026Q2 至 12/3、policy fdcff679。這只是早版，full 待 18:30。同次讀到 ledger.service 仍是 11/19 00:05（部署前、舊包）的 failed／exit1，ledger.timer 下次 16:05 UTC＝11/20 00:05。摘要 `.tmp/ops25-early-verified.json`。

11/19 18:44 外層讀 full 與日報，兩份收據 stdout/stderr SHA 與 transport 相符、control pin 同上、mutationStarted=false。

- full：`.tmp/ops25-operation-receipts/20261119T104421Z-dbc22c0a`，NATURAL_ATTEMPT_STOP_RECORDED、fullAcceptance=false。18:30 attempt e4320f77 STOP，reasonCode G-DATA-03，code C05，step S3，affectedStockCodes [1589]，subcase／message「official universe removal lacks effective announcement」；gates=null，所以不推論 G-CAL-01 在這場通過。網站 current 仍是 15:10 早版 `20261119-1510-e9fb9747`，15:40～16:40 三場為 EARLY_ALREADY_PUBLISHED。這是首敗照錄，不改選 20:00／22:40；1589 的宇宙移除判讀屬 P4／下一票，本票不改政策、不手動補發布。摘要 `.tmp/ops25-full-verified.json`。
- 帳本：`.tmp/ops25-operation-receipts/20261119T104423Z-dc59ca8b`，LEDGER_DAILY_RECORDED。部署後第一份日報 `7767b01a…`，generatedAt 07:10:54Z（依時間推定是 15:10 publisher 的 sidecar，不是 00:05 timer），asOfDate 11/19，reportStatus=interrupted，adoptionRetryFailed=false；issues 為 expired_evidence 118、missing_snapshot、early_only、unregistered_claims 各 1，沒有任何帶 stage 的 ledger_failed。部署的 daily.mjs 只在 adoption-retry 失敗時同時推 ledger_failed 與計數型 unregistered_claims，所以這筆 unregistered_claims 是「adoption 尚未登記 coverage」型。前面 12:0x 推測首份日報要等 00:05 是錯的：publisher 每次也寫日報。摘要 `.tmp/ops25-ledger-verified.json`。

尚未證明：自然 full 發布（被 1589 擋下）與網站畫面、1589 STOP 是否與新包有關（交 P4 判讀）、readback 工具沿用 OPS-23 的固定附註「Expiry after 11/19 can restore whole-map STOP.」（11/19 之後到期可能讓整張地圖重新 STOP，本票未重驗）、舊 pending 是否真的採用完成（只證明沒有重試失敗）、11/20 00:05 daily 服務是否 exit0、合併後 verify-mainline、最終提交的獨立審查與 proof、真正回退。沒有手動執行任何producer，尚未ready。
