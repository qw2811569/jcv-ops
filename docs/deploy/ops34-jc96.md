# OPS-34 部署 JC-96

Assistant 轉達本人在 11/21 核准「部署，你挑時段」。Herdr 合併且 Assistant 更新 jcv-ops 主線後，由 Assistant 執行下列固定命令。正式部署與自然排程各自留原始收據。

## 候選與回退

| 項目 | JC-96 候選 | JC-93 回退 |
| --- | --- | --- |
| 來源 commit | `bc52a60090878faab23e60632e8a429f38e628d4` | `a08f985ecc0e6804f4fd360342c4299da32de6f1` |
| tar SHA256 | `a4e37f46602fff233f9ceae7db9175cb7179c275119b8eefeecf883b3b8acb4b` | `1185d3fdcc27581c97f7ac44b45ba51314a2a899f102d158137ef5d1fec61afa` |
| manifest SHA256 | `9160071283636671b78c2807c12986011c4f9ac8a8832d3ad5289abfa3b51bc9`（1,416 檔） | `985e99192c4ef0e360d4f66f9f31f44feb0fa2ff1380926ba9011ae2bfd9fbf0`（1,415 檔） |

P4 交接在 jcv-courses 主線 `928d718` 的 `docs/specs/imap/2026-11-21-next-deploy-candidate.md`。SHA256 是檔案內容的指紋。新包加了 `ex-rights.mjs`，更新 `early-market.mjs`、`market-ingest.mjs`、`run-lock.mjs`、`stop-checks.mjs` 與封包的 manifest。離線檢查重新掃出 JC-93 已有的 27 條接收例外，新增 0 條。以 OPS-28 留存的正式 `imap-admin` 驗兩個包均通過。逐一改動例外檔案且同步更新 manifest，27 次都被 helper 拒收。操作前的 `inspect` 另核正式機當下的 helper 與現役指紋。

## Assistant 外層代跑

全部時間為台北時間。可排在週六 11/21 11:14 起，例如有足夠空檔時走同一窗。也可排週日 11/22 11:14 起，由 Assistant 挑當下可用窗。避開週六 07:00–09:30 P3 JP-58 及當天 10:00 的 publisher。正式寫入只在每小時 `:14–:26` 或 `:44–:56` 開始，避開 watchdog 的 `:05`、`:35` 前後八分鐘，與自然 publisher 的 15:10、15:40、16:10、16:40、18:30、20:00、22:40。正式端也會拒絕 JP-58 保留窗內的寫入，並沿用 timer 間隔、服務閒置及鎖的檢查。來不及就留原件，等下一個已核准安全窗。超出週末請回報，由 Assistant 重核日期及時段。

先由 Assistant 在開發機外層代跑共用環境檢查，因 worker 沙箱無法建立鎖檔。檢查回 `status=PASS`，再確認主線來源和控制清單相符，末行為 `CONTROL_SOURCES_SHA_PASS`。

```sh
python3 /home/chenkuichen/.config/jcv-development/shared-context.py check
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/verify-mainline.sh
```

以下六步分開跑。每次 exit 必須為 0、末行 `status=REMOTE_RESULT_RECORDED`，再對下表的 `nativeStatus` 和 `directory` 內的 `stdout.txt`。任何一步缺預期收據就停，保留 `stdout.txt`、`stderr.txt` 和 `transport.json`。`WAIT_WINDOW` 且確認未開始寫入可等下一安全窗重試。收到 `STOP_NEEDS_INSPECTION` 或 `REMOTE_RESULT_UNCERTAIN` 時先核正式現況，依回退條件收斂；別重跑寫入或繼續下一步。

| 順序 | 固定命令 | 末行 `nativeStatus` 與收據內應核對的值 |
| --- | --- | --- |
| inspect | `sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/inspect.sh` | `PREFLIGHT_RECORDED_NOT_DEPLOYED`。現役 JC-93、政策與 helper 指紋相符。 |
| backup | `sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/backup.sh` | `RESTORE_POINT_SAVED_RUNTIME_UNCHANGED`。末行 `newRestorePoint` 是本輪正式備份點，原件同時封存為 `ops34-handoff/restore-point.json`。 |
| stage | `sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/stage.sh` | `STAGED_PINNED_NOT_ACTIVATED`。`current` 仍指 JC-93，`rootGateAddedPaths=[]`。 |
| activate | `sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/activate.sh` | `ACTIVATED_POLICY_PRESERVED`。指向 JC-96，政策和兩個綁定的完整指紋一致。 |
| verify | `sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/verify.sh` | `DEPLOYMENT_VERIFIED_PUBLICATION_NOT_INFERRED`。現役 JC-96，政策、兩個綁定、回退計畫一致。 |
| rollback-check | `sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/rollback-check.sh` | `ROLLBACK_READY_NOT_EXECUTED`。`target`、`previousTarSha256` 都是 JC-93，`removePolicySha256=null`。 |

`backup` 要有本輪 `inspect` 和離線驗證收據。`stage` 起使用備份工具實際生成且已驗證的同一個 restore point，輸入不必抄路徑。原始收據持久保存在 `/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-receipts/`。唯讀交接預留 `restore-point.json` 的固定連結。正式 `backup` 回應確認後才封存原件，並用外層收據指紋核驗。

若收到 `HANDOFF_FINALIZATION_PENDING`，或失去終端回應，先保留原件，再重跑同一步的固定命令。工具會重驗已保存且成功的正式回應，補登該步再重印原收據。末行另帶 `reusedStepReceipt=true`，此時沒有再次送出正式命令。若回 `step_dispatch_unconfirmed`，先由 Assistant 查正式現況，因為原始回應或完成收據不足，工具會拒絕重送。

## 週一自然讀回

第一次驗收是週一 11/23 18:30。場次結束且服務閒置再讀，如 18:44 後有空檔就讀。若 STOP，再依自然排程讀 20:00、22:40 的場次。後一場成功可另記發布，保留前一場的 STOP。先趁該次發布仍指向站台現行發行檔時讀，因站台一旦換版，只能保留該場執行紀錄及未確認原因。下列命令用 OPS-32 的 journal 與 attempt 雙證據。時間區間依序是 11/23 的 `[18:30, 20:00)`、`[20:00, 22:40)`、`[22:40, 11/24 00:00)`。

```sh
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/readback.sh
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/readbackSlot.sh 18:30
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/readbackSlot.sh 20:00
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/readbackSlot.sh 22:40
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/ledger-readback.sh
```

- 同場完整版驗收需要 `NATURAL_PUBLICATION_VERIFIED`、`fullAcceptance=true`、`candidateProgramConfirmed=true`。開啟收據 `directory` 裡的 `stdout.txt`，核對當天的 `releaseId`、S3 `G-CAL-01` 與 `s3SourceResponseBodyUnavailable=false`。當天是否真的出現下載逾時並重試，仍須有該次證據才能確認。
- 有以前收計漲跌幅絕對值大於 10% 的官方除權息案例時，核同次 `G-DATA-05` 通過、`exRightsStatus=VERIFIED_IN_SLOT` 與 `exRightsCases` 的代碼、漲跌和官方原件指紋。若回 `NO_CASE_IN_SLOT`，如實保留正式案例尚未證明。
- 當場市場清單應排除 1589，`universeRemoved1589` 為 2026-11-18 生效的 `delisting`。`delisting1589Source` 可指當場或有原始回報、日誌及市場指紋可核的前序完整版。`stocks` 中 2883 仍缺本季時用上季並標到 12/03，已發布新季時應顯示 2026Q3。6781、2327 都用 2026Q3。
- STOP 末行為 `NATURAL_ATTEMPT_STOP_RECORDED`。照錄 `attempt.reasonCode`、`attempt.stopDetail.code`、`subcase`、`message`、`affectedStockCodes` 和該次 `journalInvocation`。讀到 `NATURAL_ATTEMPT_RECORDED` 先核實收據的 `attempt.status` 和 `publicationReasonCode`。任何未核對或缺件照實記錄。
- 帳本末行需 `LEDGER_DAILY_RECORDED`，原始收據 `adoptionRetryFailed=false`，附 `generatedAt`、`asOfDate` 和 `reportSha256`。這是啟用後首份日報的重試結果，週末日報可以先取到。若 `LEDGER_ADOPTION_RETRY_STILL_FAILED`，保留原 `issues`。整份失敗或僅有備援原件時回 `LEDGER_ADOPTION_RETRY_UNCONFIRMED`，不補填 false。

## 回退

如需回退，由 Assistant 在獲准的安全窗先執行同一條 `rollback-check.sh` 確認 JC-93、備份 tar 和政策，再執行 `rollback.sh`。遇到部分部署失敗且 verify 尚未通過時，使用固定的 `rollback-check.sh recovery` 檢查同一備份點，再依核准回退。完整部署的六步仍須逐步核對。

```sh
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/rollback-check.sh recovery
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops34-handoff/rollback.sh
```

回退末行需 `REMOTE_RESULT_RECORDED`／`ROLLED_BACK_POLICY_PRESERVED`。核原件 `target` 回到 JC-93、`siteUnchanged=true`、政策指紋仍一致。已發布的站台內容、正式資料和帳本保留。

專案檢查用 `python3 -B scripts/check.py`。worker 以離線驗證及 dry-run 核過封包、固定來源和命令組裝，正式 restore point、正式操作、網站自然發布、除權息實例與帳本要等外層收據。
