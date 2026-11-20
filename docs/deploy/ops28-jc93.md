# OPS-28 部署 JC-93

11/20 本人核准部署修正永冠-KY 下市判斷的候選包，Assistant 外層執行正式命令。新版允許下市日等於基準日。回退會恢復 JC-84 的程式與原本的接收清單。

## 封包與控制來源

| 項目 | 固定值 |
| --- | --- |
| JC-93 tar | `1185d3fdcc27581c97f7ac44b45ba51314a2a899f102d158137ef5d1fec61afa` |
| JC-93 manifest | `985e99192c4ef0e360d4f66f9f31f44feb0fa2ff1380926ba9011ae2bfd9fbf0`，1,415 個 payload 檔案 |
| 來源 | `a08f985ecc0e6804f4fd360342c4299da32de6f1` |
| JC-84 回退 tar | `c6095094c303c293b3cbd0862ac691198bba1b1aa6b257c6a9dbcc85dbff801f` |
| 財報沿用政策 | `fdcff67986f2cb9cfe1f2d78e894b20421af586628cf7fc2f1be0fd47e662d64` |

參照 jcv-courses 主線 `0127edf` 的 `docs/specs/imap/2026-11-20-next-deploy-candidate.md`。新舊 tar 檔案集合相同。兩支市場程式和 `source-metadata/package.json` 更新，另有封包自己的 manifest 更新。27 條需要既有接收例外的路徑與指紋沿用 JC-84。正式 `imap-admin` 的檔案指紋沿用 `d1e7cd0b…`，stage 只把 JC-93 的整包指紋加進 `approved-bundles.json`。

## 固定順序

每步須核對 exit、末行的 `nativeStatus` 和 `directory` 指向的原始收據。`WAIT_WINDOW` 等下一個核准時段。其餘停止或不確定結果先保存原件並核對實況。寫入從台北時間每小時 `:14–:26` 或 `:44–:56` 開始，遠端仍會檢查 publisher 時段、timer、執行狀態與鎖。11/20 18:20 是部署工具的當日截止，回退使用同一安全開始時段。

| 步驟 | 預期末行內容 |
| --- | --- |
| `inspect` | `REMOTE_RESULT_RECORDED`／`PREFLIGHT_RECORDED_NOT_DEPLOYED`。現役為 JC-84、政策及 helper 指紋對得上。 |
| `offline-jc93.py` | `OFFLINE_JC93_PASS_NOT_DEPLOYED`。P4 清單 27 條，新增 0 條。匯出的現役 helper 接受全包，修改任何一條例外的 bytes 都拒收。 |
| `backup` | `REMOTE_RESULT_RECORDED`／`RESTORE_POINT_SAVED_RUNTIME_UNCHANGED`。取得新 `point`。 |
| `stage` | `REMOTE_RESULT_RECORDED`／`STAGED_PINNED_NOT_ACTIVATED`。`current` 是 JC-84，`rootGateAddedPaths` 為空。 |
| `activate` | `REMOTE_RESULT_RECORDED`／`ACTIVATED_POLICY_PRESERVED`。政策和兩個綁定指紋吻合。 |
| `verify` | `REMOTE_RESULT_RECORDED`／`DEPLOYMENT_VERIFIED_PUBLICATION_NOT_INFERRED`。`current` 已切到 JC-93。 |
| `rollback-check` | `REMOTE_RESULT_RECORDED`／`ROLLBACK_READY_NOT_EXECUTED`。回退目標與備份 tar 是 JC-84，`removePolicySha256=null`。 |

`commands-jc93.py seal` 產生控制清單。以清單的完整 SHA256 跑 `outer-operate-ops28.py inspect`，將外層收據 `directory` 交給 `offline-jc93.py --inspect-receipt-directory`，兩個入口共用 `--control-manifest` 和 `--expected-control-sha`。`backup` 後用 `commands-jc93.py prepare --receipt backup=<directory>` 列出四步續作命令（stage 到 rollback-check），按表逐條執行。實際回退使用交接目錄的獨立命令，依外層的回退核准執行。

## 自然排程與保全

`readbackFull` 選部署後第一個平日的 18:30 場次。驗同一 attempt 的開始／結束、systemd journal、站台發行檔和正式市場摘要。該次發行清單也必須記有 JC-93 兩支市場程式的正確指紋。驗收需要 1589 下市日 2026-11-18，2883 的上一季標籤沿用至 12/03，6781／2327 為 2026Q3。若場次 STOP，照錄 `reasonCode`、`code`、`subcase`、`message`，當場程式歸屬記為未知。

### OPS-32 指定完整版場次

Assistant 先在開發機外層執行共用環境檢查。worker 的沙箱無法寫入檢查所需的鎖檔。

```sh
python3 /home/chenkuichen/.config/jcv-development/shared-context.py check
```

Herdr 合併且 `/home/chenkuichen/app/jcv-ops` 更新到該提交後，在該場次結束且服務閒置時執行。避開 watchdog 每小時 `:05`、`:35` 前後八分鐘，以及 publisher 的 `15:10`、`15:40`、`16:10`、`16:40`、`18:30`、`20:00`、`22:40`。以下時間皆為台北時間。

```sh
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops28-handoff/readbackSlot.sh 20:00
sh /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops28-handoff/readbackSlot.sh 22:40
```

`readbackSlot.sh` 也接受 `18:30`。三個場次以 OPS-28 啟用收據的台北日期起算，依序查 `[18:30, 20:00)`、`[20:00, 22:40)`、`[22:40, 翌日 00:00)`。收據的 `slotFrom` 及 `slotThroughExclusive` 用 UTC。不指定時段時，腳本直接跑原本的 `readbackFull.sh`。

工具先從該時段的 journal 找嘗試編號，只開這些編號的開始與結束檔。兩份紀錄的編號、狀態、完整時刻及時區都要對得上，結束回報也要和 journal 相同，才會採用時間判定場次。缺檔、缺欄位、互相矛盾或找不到同場日誌時，會回 `READBACK_INCOMPLETE` 並保留原因。

有同場且與 journal 內容相符的嘗試紀錄時，末行應有 `status=REMOTE_RESULT_RECORDED`、`slotLocal` 為指定場次、`mutationStarted=false`，以及 `nativeStatus=NATURAL_ATTEMPT_STOP_RECORDED`（該場 STOP）或 `NATURAL_ATTEMPT_RECORDED`（其他結果）。開啟末行 `directory` 指向的 `stdout.txt`，取 `attempt.attemptId`、`attempt.stopDetail` 和 `journalInvocation` 給 P4。原件和外層指紋留在持久 `ops28-receipts/`。`WAIT_WINDOW` 到安全窗再查。沒有同場嘗試或日誌對不上時，保留該次收據。指定場次的讀回用來確認自然執行結果，站台發行驗收仍走 `readbackFull.sh`。

固定腳本釘住 `ops32-readback-control.manifest` 的 SHA256 `0e7039bc5bfbb7bb514cec5fdf73f316fe2239370372014b906a2efba4aaa0b7`。它沿用 OPS-28 清單的來源路徑與指紋，另納入 `readback-slot-ops28.py`。用原控制清單的 SHA 就能核對原部署、回退與預設讀回的封存檔。

自然讀回從排程結束後開始。若 publisher、watchdog 或帳本的關聯服務仍在執行，讀回會回 `WAIT_WINDOW`。`ledger-readback` 同時核對正常日報和 `runs/ledger-failures/` 裡的備援原件，按時間查部署後第一份證據。若該次只有整份日報失敗，重試結果記為未知並保留原件指紋。

每次正式回應直接存開發機保全區 `ops28-receipts/`，包括失敗的原件。`commands-jc93.py publish-handoff` 封存 `ops28-handoff/`，內有 restore point、控制清單、原件與五個指向 jcv-ops 主線的固定命令。11:49 原始部署使用 `7b699cc…`，封存時以 `--deployment-control-manifest` 傳入該版清單，部署收據按當時的程式重核，讀回和主線命令按修正後清單驗證。合併並更新主線後可用裡面的核對命令重算來源指紋。

由 v4 更新交接時使用 `--supersede-v4`。工具先核對舊交接的檔案與指紋，再保存在 `ops28-handoff-v4/`，原路徑切到新清單。

專案檢查用 `python3 -B scripts/check.py`。sandbox 的 shared-context 鎖無法寫入，同一輪由 Assistant 代跑 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`。11:01 外層回報 PASS，revision 139，state SHA256 `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`。每個正式 transport 收據也記錄當下的 check 結果。
