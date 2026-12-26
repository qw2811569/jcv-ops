# Podcast 重播收據安裝閘門（replay_gate.py）

只讀的安裝前檢查工具。每次安裝 Podcast 新版（`formal-root` 或 `drive-feed`）的第一步都呼叫它，確認「拿同一批真檔、對比正式機現行版、重跑通過」的收據齊全有效，才允許繼續安裝。任何檔案都不寫入、不修改正式機狀態、不讀環境變數跳過。

## 安裝包怎麼叫

```bash
/usr/bin/python3 -I -B /Volumes/JCV-Projects/tools/replay-gate/replay_gate.py \
  --target formal-root \
  --baseline <現行版 40 碼 SHA> \
  --release <新版 40 碼 SHA> || exit 2
```

`drive-feed` 把 `--target` 換成 `drive-feed`。一律用 `-I -B`：`-I` 會忽略 `PYTHON*` 環境變數，避免像 `PYTHONINSPECT` 或外部 `PYTHONPATH` 影響結束碼或載入路徑。

- **安裝包必須用 `… || exit` 接，不可以只看有沒有印字**；否則閘門擋下時腳本可能繼續往下跑。
- **rollback 不可以叫它**：退回上一版是緊急止血路徑，不看重播收據。
- **沒有跳過的開關**：不接受 skip 旗標或環境變數。
- 另外四個選填參數 `--receipts`、`--repo`、`--formal-root`、`--feed-plist` 只給隔離演練用；只要有覆寫預設值，最後一行輸出會加上 `overrides=...`。

預設路徑：
- `--receipts /Volumes/JCV-Projects/tools/replay-receipts`
- `--repo /Volumes/JCV-Projects/app/jcv-podcast`
- `--formal-root /Volumes/JCV-Projects/runtime/jcv-podcast`
- `--feed-plist ~/Library/LaunchAgents/jcv-podcast-drive-feed.plist`

## 三種結果各要做什麼

1. **`GATE_OK ...`**（結束碼 `0`）：檢查全部通過（含版本確認、收據雜湊、真檔雜湊、集數與比對數量、差異理由、`expectations` 正確答案、`result=pass` 與時間），並輸出 `differences=<筆數> expectations=<筆數>`。安裝包可以繼續。
2. **`GATE_NOT_NEEDED ...`**（結束碼 `0`）：`baseline` 到 `release` 之間只改了 `docs/`、`.github/` 或最上層 `README.md`、`AGENTS.md`、`CLAUDE.md`、`INDEX.md`（空的 diff 不算，會擋下）。不用收據，安裝包可以繼續。
   - 注意：`podcast/` 底下的 `.md` 是寫稿端規則，**仍須收據**。
3. **`GATE_STOP <代碼> <原因>`**（結束碼 `2`）：立即停止安裝，不要動正式機。照最後一行的說明處理：收據缺失、壞掉、比錯對象、數量不足、差異沒寫理由、或 `expectations` 缺漏／重複／有任一條 `ok` 不是 JSON 的 `true`（不看 `result`）找 t11；正式機現行版對不上、git 問題或設定檔異常找 t8。

## 怎麼更新正在用的那份

1. PR 合併進 `main` 後，將 `macmini/replay-gate/replay_gate.py` 複製到 `/Volumes/JCV-Projects/tools/replay-gate/replay_gate.py`。
2. 計算並記錄新的 SHA-256 檢查碼，交給 t11 更新安裝包的 `SHA256SUMS`。
3. 以隔離假收據演練一次兩個 target，確認行為符合預期。

## 裝新排程前的 launchd 試跑閘門（launchd_gate.py）

終端機本來就有 macOS 隱私權限（TCC），但 `launchd` 排程沒有，曾經發生終端機測試通過、換成排程卻被系統擋下 `deny(1) file-read-data`（甚至程式接住錯誤而結束碼仍是 0）。`launchd_gate.py` 只用標準函式庫（Python 3.9／3.14 相容），不支援 LaunchDaemon，也不讀 TCC 資料庫、不改系統權限、不自動按「允許」。

### 兩個子指令怎麼用

```bash
# 1. 試跑並留下收據（暫時換 Label、拿掉週期與常駐鍵、RunAtLoad=true、輸出導到暫存，跑完必卸載）
/usr/bin/python3 -I -B macmini/replay-gate/launchd_gate.py try \
  --plist <要裝的 plist> \
  --receipts <收據資料夾> \
  [--program <替代的程式檔>] \
  [--extra <參數>]... \
  [--timeout 120]

# 2. 安裝前只讀檢查（沒有跳過的旗標或環境變數）
/usr/bin/python3 -I -B macmini/replay-gate/launchd_gate.py check \
  --plist <要裝的 plist> \
  --receipts <收據資料夾> \
  [--max-age-days 7] || exit 2
```

收據位置：`<收據資料夾>/<Label>/<指紋>.json`，只記環境變數**名稱**不記值；輸出最後 20 行與被擋紀錄裡疑似憑證或環境變數敏感值的整行換成 `（略）`。用過 `--program` 的收據，只有當該程式檔 SHA-256 與 plist 指的檔案完全一致時才能通過 `check`。

### 什麼時候要跑

- 裝新的 launchd 排程、換直譯器、或程式開始讀新的位置：安裝包第一步執行 `launchd_gate.py check … || exit 2`。
- **退回（rollback）不跑**這道檢查。
- **自動換版的元件（prod-watch、ha-pending）沒有安裝包，這道檢查擋不到。** PR 讓它們去讀新的磁碟或資料夾時，由 t8 在合併前用 `try --program <工作樹的檔>` 跑一次，收據貼進單子。

### 三種結果各做什麼

1. **通過**：`try` 印出 `TRY_OK ...`（結束碼 `0`），`check` 印出 `GATE_OK ...`（結束碼 `0`）。表示該排程以 launchd 身分跑完、結束碼為 0、已確認卸載，且系統紀錄沒有對應直譯器的 `System Policy: ... deny(`。可以繼續安裝。
2. **逾時**：`try` 印出「可能在等本人按『允許』，請到 mac-mini 螢幕前看」，卸掉暫時排程後結束碼 `2`。請到螢幕前確認是否跳出系統權限對話框，處理完再重跑 `try`。
3. **擋下或失敗**：`check` 印出 `GATE_STOP <代碼> <白話原因>`（結束碼 `2`），立刻停止安裝、不要動正式機；`try` 印出 `TRY_FAIL ...`（結束碼 `2`）。若卸載失敗，輸出會直接列出暫時排程名稱與手動貼上執行的 `launchctl bootout gui/<uid>/<暫時 Label>` 指令，請先卸掉再排查。

### 它抓不到什麼

- `system_denied` 是用直譯器名稱比對系統紀錄（例如 `Python`），同一段時間別支同直譯器程式被擋也會算進來（寧可多擋）。若 `TRY_FAIL` 印出的「被擋紀錄」不是你的程式會讀的位置，可能是同時在跑的別支，等一分鐘再跑一次 `try`。
- 自動換版、沒有安裝包的元件（如 `prod-watch`、`ha-pending`）需靠 t8 合併前手動 `try --program`。
- `--extra`（例如 `--check-only`）跳過沒走到的程式碼路徑或資料夾。
- 試跑通過之後才被撤銷或變更的 TCC 權限（或 macOS 升級後的行為改變）。
- `LaunchDaemon`（本工具只支援 `gui/<uid>` 下的 `LaunchAgent`）。
