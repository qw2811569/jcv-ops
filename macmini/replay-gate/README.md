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
