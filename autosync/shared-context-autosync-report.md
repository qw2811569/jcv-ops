# 共用頁自動同步正式機

已部署開發機 user timer；正式機只接收非秘密共用資料，不安裝同步 timer。`refresh`、`refresh-ci` 或升版後 `render` 成功後，下一輪偵測 SHA 變動並同步。故障不改開發 refresh 的結果；告警記在原協調檔，無須再升版就會重試。最終 revision／SHA 與原生讀回見本文末段及 `final-validation.json`。

## 選擇與範圍

採每分鐘 user timer，沒有把遠端網路呼叫嵌進 refresh transaction。這能同時涵蓋兩種 refresh、人工升版 render 與網路恢復，停用也只需停開發機新 timer。取捨是非同步：一般最多約一分鐘排隊，再加實際傳輸時間；refresh 本身 PASS 不代表正式已同步，必須看同步 PASS 的 revision／SHA。網路、開發機與既有 operator 必須可用，並非硬性延遲 SLA。

- 權威：`/home/chenkuichen/.config/jcv-development`；開工 check PASS revision 34，live metadata 為 jcv-code-dev／serious-courage-498515-g0／8145180930410995598。
- 正式：每次執行先驗 native metadata jcv-dev／jcv-dev-joyce-20260605／6713727124463636319，再降權 uid 1001。
- 既有通道沿 phase2b、phase3b、phase4d 的 authenticated Bridge operator terminal。只在開發端讀原來的 Bridge URL／token／dashboard PIN，以原來的 Bearer＋cookie 登入；沒有把 credentials 塞進 source、封包、收據或正式機。
- 新增開發機 `jcv-shared-context-autosync.{timer,service}`；timer 每次結束後 60 秒再試，user linger 原已啟用。正式機沒有新增 unit。
- 自動傳輸只有 `state.json`、`AI_CONTEXT.md`、`shared-context.py`，以及目前 `validate_state()`／`validate_dedicated_ci()` 實際讀取的 58 份非秘密收據。開工封包共 61 檔；後續更換主收據，檔數相同。不是把整個 profile 或 `.config` 複製過去。
- profile 收據限 `evidence/`；外部收據限 P1 `.tmp/ci-vm-git-cache/*.json`、`.tmp/runner21-stop/*.json` 的必要來源。新增來源超出白名單就 fail closed，須先確認非秘密與授權再調整。新 validator 增加依賴卻未納入封包時，正式候選 check 失敗，不會提升。
- 本輪不改任何 repo tracked 檔，不操作 P1／P2／P4 服務、不改 P3 服務／timer／config／manifest，不寫 Notion、不發 Telegram、不叫模型，不改 SSH key／IAM／防火牆。

## 切換與失敗語意

1. 開發端持原 shared-context lock，以真正 `checked()` 固定 state、工具、閱讀頁及必要收據，逐份核 SHA；白名單與秘密資料掃描在送出前執行。
2. 同一既有 operator 分段傳輸壓縮封包，每段都有 session close／exit0 收據。全包在正式端解碼驗 SHA，所有路徑拒絕 symlink／穿越與範圍外寫入。
3. 正式端持原 shared-context lock，先對所有收據完成預檢。已有同 SHA 的保留；已有不同 SHA 的立即 `RECEIPT_CONFLICT`、不覆寫；錯誤會記協調檔 WARNING 並每分鐘重試，衝突原件仍需 owner 判斷，重試本身不會蓋過。
4. 缺少的收據先在同目錄寫臨時檔、fsync，再以 exclusive hardlink 發布；不會留下可被誤認為完整收據的半截檔。這些不可變新增收據可保留，當時 live state／page／tool 完全不動。
5. 同一 filesystem 建完整候選 directory；host-local 原件只在正式機 hardlink 保存，不傳回開發端。新核心檔獨立 inode，逐份 SHA 與候選 `checked()` 通過，fsync 後才用 `renameat2(RENAME_EXCHANGE)` 單次交換目錄。
6. 新舊世代 hardlink 同一把 `.shared-context.lock`，既有 check／compose／refresh 仍在同一鎖上序列化。持鎖期間直接執行相同的 `checked()`，避免子程序再取得同一鎖而 deadlock；解鎖後另跑真正 CLI `check` 並比 revision／SHA。
7. 切換後驗證失敗立即原子交換回舊世代。程序若在交換前中斷，live 是完整舊版；交換後中斷，live 是已先驗過的完整新版。傳輸結果不明就保持待重試，不假稱仍一定是舊版。
8. 開發端重查來源 fingerprint；若同步期間權威又前進，保持 PENDING_RETRY，下一輪追最新，不報舊版完成。拒絕降 revision 或同 revision 換 state SHA。

既有正式 profile 原件保存在 `~/.config/jcv-development-autosync-generation-<uuid>/`；未自動清除。既有檔案以 hardlink 保存，新核心檔與新增收據才增加資料量。舊世代仍是歷史資料，不應自行拿來降回全機環境事實。

## 驗證證據

所有下列檔案位於本報告同目錄；它們是本輪證據，不是另一份環境權威。

| 證據 | 結果 |
|---|---|
| `tests-final.log` | 15 tests PASS；包含真正工具的 fixture refresh、收據衝突、封包損壞、symlink、範圍外路徑、降版、候選失敗、原子發布競爭、交換後 rollback、交換後以 os._exit() 直接中斷程序、相同 revision 重試、來源再次前進、秘密值拒絕 |
| 首次 `attempts/*/transport.json` | 正式 revision 34 真同步，61 檔、0 份新收據，CLI check PASS；每 session close／exit0 |
| `refresh-install.json` | 開發真正 refresh 到 revision 35，exit0／PASS |
| `outage-witness.json` | 2026-10-16(Fri) 03:08:26 +0800，由自然 timer 執行模擬 operator unavailable，PENDING_RETRY；該模擬未對正式送請求，協調檔已有 WARNING |
| `formal-before-retry.json` | 故障期間正式真的 CLI check PASS revision 34；開發維持成功的 revision 35，沒有半同步 profile |
| `retry-witness.json`、`timer-witness.log` | 移除開發臨時故障 drop-in 後，2026-10-16(Fri) 03:09:27 自然重試，03:09:32 PASS revision 35／SHA `3cdbdf863da3037333669433d0eeff9d636c6def8a82fe5eea33efb54d42b58a`；無須新 refresh，WARNING 後有解除紀錄 |
| `refresh-final.json` | 封存 native receipt 後再以標準 refresh 升 revision 36，交由原 timer 自然同步；最終讀回見文末 |
| `formal-before-final-refresh.json`、`formal-final.json`、`final-validation.json` | 最終兩端 CLI check／revision／SHA；正式十 timer、十 instance 的狀態／InvocationID、installed units、config／manifest 前後比較 |

故障注入只在開發新增的 autosync service 暫時替換 ExecStart，測過即移除，正式端不做破壞性演練。原子交換與故障後回復在開發端獨立臨時 profile 實際執行；沒有對正式 P3 狀態注入錯誤。上述 PASS 不代表今日 P3 製作、通知、模型登入、其他服務或雲端環境已重新驗收。

## 日常操作

```bash
python3 ~/.config/jcv-development/shared-context.py check
cat ~/.config/jcv-development/autosync/status.json
systemctl --user status jcv-shared-context-autosync.timer
journalctl --user -u jcv-shared-context-autosync.service --no-pager -n 30
```

`status.json` 是傳輸完成收據；操作正式機前仍照既有規則核對當下權威與正式 `check` 的 revision／SHA。要立即追版可執行下列命令，仍走同一把 sync lock、同一 operator，沒有額外服務操作：

```bash
python3 -B ~/.config/jcv-development/autosync/sync.py --force
```

沒有新變動且最近一次完整同步 PASS 時，每分鐘只檢查本地完整來源 fingerprint，不重建正式世代；這是變更鏡像機制，不是每分鐘對正式做完整漂移稽核。任何變動／失敗狀態都會再次嘗試。

## staging 開機時補同步

staging 不在自動目標內，不自動開機、登入或寫入。本輪只驗匯出非秘密 kit，沒有接觸 staging。

1. owner 依另案授權開機，重新核 live metadata；讀當下權威、跑 check，不沿用本輪 kit 的 revision。
2. 在開發機產生新的 kit（輸出目錄必須不存在）：

```bash
python3 -B ~/.config/jcv-development/autosync/export-staging.py --output ~/.cache/staging-context-<本次唯一名稱>
```

3. 沿 staging 既有且已授權的 operator／檔案通道，把該目錄內 `bundle.json`、`apply-staging.py` 傳到 staging 私有暫存目錄，不傳任何登入資訊、不新增通道。
4. 在 staging 以現有 chenkuichen 帳號執行 `python3 -B <私有暫存目錄>/apply-staging.py`。腳本核對封包內 staging 的 name／project／instanceId，只用同一原子 receiver 寫非秘密 profile 與必要收據；不啟停服務。入口缺失、metadata 不符或收據異 SHA 均中止，交 owner 處理。
5. 兩端各跑 `python3 ~/.config/jcv-development/shared-context.py check`，revision／SHA 必須相同；權威已前進就重匯出新版再補。完成原本測試／驗收後依原規則關機，不以補同步授權其他 staging 工作。

`staging-kit-20261016/` 是 revision 36 的匯出演練，狀態 EXPORTED_NOT_APPLIED，未在 staging 執行。

## 回退

停止這個機制只需在開發機：

```bash
systemctl --user disable --now jcv-shared-context-autosync.timer
```

若 oneshot 正執行，等它自然結束並核收據；不要 kill 正在交換的程序。停止 timer 不回退已成功 refresh 的資料，正式完整 profile 可繼續使用。故障 drop-in 已移除。

要撤回 renderer 新規則，先公告，再以 `before-install/shared-context.py` 原件恢復工具，使用「當下最新」native facts 收據記錄撤回，標準 refresh 到新 revision；沿既有人工同步方式核兩端一致。不要把 `before-install/state.json`／舊正式世代整包覆蓋回去，避免抹掉其他 owner 後續 facts。世代交換的真回復已在 fixture 測過；正式本輪未執行降版回退。

## 出處與限制

原同步方法：P3 `podcast/review/formal-cutover-2026-10-15/{phase2b-a-report,phase3b-report,phase4d-report}.md`、`phase3b-remote-exec.mjs`、`phase4d-sync.py`。工具原件直接核讀；codebase-memory coverage 回報設定檔在 repo 外，未拿 repo graph 宣稱涵蓋此工具。

本次沿用 native receipt 既有雲端 snapshot 時間，沒有把製作自動同步收據冒充重新查驗 VM 規格／帳單／服務。本機程式與收據存穩定 config；repo 只另交付未追蹤的報告副本。

## 最終原生讀回

2026-10-16(Fri) 03:19:00 +0800：兩端 CLI check 均 PASS，revision **36**，state SHA256 **`d6815c2ef120692baf0abe729e91d223bc95b47d4af5adc636c59ca186fd2633`**。最終 native refresh 的自然同步完成時間為 2026-10-16(Fri) 03:12:40 +0800；之後無變更的 timer 自然輪持續 success。

`final-validation.json` 的 12 項檢查全通過；正式十 timer／十 instance 的狀態及 InvocationID、installed units／config／manifest 與 revision 35 的同步前封條完全相同，P3 開發 tracked 檔與本輪基線亦逐 SHA 相同。未修改其他 repo tracked 檔；P1/P2/P4 服務不在執行命令中。

實作與證據 canonical：`/home/chenkuichen/.config/jcv-development/autosync/`。本 repo 交付兩份未追蹤報告副本。最新 facts 仍只以共用 AI_CONTEXT.md 為準。


## 2026-10-29 Codex-12：常駐頁拆分

常駐頁 105,160 → 5,976 字元；revision 112／SHA `30282ad7f806c41bc5d6f57b41941749a137724c96a725de0b6dff4fce561d7f`。兩拆頁 CI_ACCEPTANCE.md、HISTORY.md 受 state hash 與 check 驗證，跟三 core 同世代原子替換；本次封包 60 檔。最新 CI 暫存原件已原樣搬到 profile evidence，舊 allowlist 告警解除。正式獨立 CLI check 與權威相符，autosync 2026-10-29(Thu) 22:58:50 +0800 PASS。以上數字取代前文歷史的三個可變核心／61 檔快照；既有 receipt 不覆寫與原子切換語意保留。完整原件：`/home/chenkuichen/.config/jcv-development/maintenance/shared-context-slim-20261029/report.md`、`/home/chenkuichen/.config/jcv-development/maintenance/shared-context-slim-20261029/final-acceptance.json`。
