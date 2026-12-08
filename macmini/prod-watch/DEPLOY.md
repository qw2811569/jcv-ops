# mac-mini 正式機健康巡檢與 Telegram 告警部署手冊（交 HA）

**本手冊由 HA 在 mac-mini 以一般帳號 `chenkuichen` 執行，全程不動開發機、不新增 launchd 排程、不用 `sudo`。**

## 概述與架構

本巡檢工具直接取代原有 `com.jiucai.mac-disk-watch`（每 900 秒執行一次）的磁碟監看腳本，掛在既有排程上運作，不新增任何 `.plist` 檔：

- **程式與設定**：`macmini/prod-watch/prod_watch.py` 與 `macmini/prod-watch/config.json`（只用 macOS 內建 `/usr/bin/python3 -I` 與標準函式庫，無外部套件）。
- **唯讀巡檢項目**：
  1. **launchd 排程**：檢查 `config.json` 內 25 個正式 JCV 服務（9 個 `keep_alive` 常駐服務＋16 個 `scheduled` 定時排程）的載入狀態、`last exit code`、KeepAlive 存活（`pid` / `state`）與異常重啟次數（`runs` 增量）。常駐服務維持存活但曾有 `-15`（SIGTERM）歷史結束碼不誤報。
  2. **磁碟空間**：依 Herdr 算法計算 `used / (used + avail)`，超過 90% 即告警；另檢查 `/System/Volumes/Data` 低於 20 GiB、15 分鐘驟降 >= 2 GiB、Codex 24 小時增長 >= 1 GiB，以及 `/Volumes/JCV-Projects` 是否已掛載。
  3. **課程網站 Gateway**：探測 `127.0.0.1:18201` 的 5 條唯讀健康路徑（含 `Host: 127.0.0.1:18201` 標頭，對應 `course-site` 預期狀態碼 200／403）。
  4. **IMAP producer 與 backup**：唯讀檢查 `/Volumes/JCV-Projects/runtime/imap-producer/data` 與 `logs/launches` 的最新 run 收據時間（超過 60 小時告警）、排程連續 `STOP`（>= 2 次告警）、`site/status.json` 是否 `stale`（`IMAP_DEADLINE_MISSED`），以及 `tw.jcv.imap-backup` 的 `last exit code`。
- **告警出口與節流**：
  - 主要出口：Telegram Bot API（讀取 `~/.config/jcv/portfolio-dashboard/portfolio-runtime.env` 內的 `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`、`TELEGRAM_ALERT_ENABLED`，**只讀鍵值不印出、不寫入日誌或狀態檔**）。
  - 次要出口：保留本機 `osascript` 桌面通知。
  - 去重與恢復：同一異常事件 **6 小時（21,600 秒）內只通報一次**，恢復正常時補發一次恢復通知；狀態檔寫在 `~/Library/Logs/jiucai-disk-watch/prod-watch-state.json`（權限 `0600`），並與既有 `samples.jsonl`／`latest.json` 相容。

---

## 前置檢查（唯讀，不印密鑰值）

在 mac-mini 終端機執行：

```sh
test "$(id -un)" = chenkuichen && echo USER_OK
/usr/bin/python3 --version
ENV_FILE="$HOME/.config/jcv/portfolio-dashboard/portfolio-runtime.env"
stat -f '%Su %Sp %N' "$ENV_FILE"
grep -E '^(export[[:space:]]+)?(TELEGRAM_ALERT_ENABLED|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID)=' "$ENV_FILE" | cut -d= -f1
plutil -p "$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
```

確認以下條件全部符合再往下：

1. Python 版本為 `3.9` 或以上（macOS 內建 `/usr/bin/python3`）。
2. `portfolio-runtime.env` 擁有者為 `chenkuichen`、權限為 `0600`（`-rw-------`），且只確認上述三個鍵名存在（**禁止印出整份 `.env` 或任何密鑰值**）。
3. `com.jiucai.mac-disk-watch.plist` 目前 `StartInterval` 為 `900`、`ProgramArguments` 指向原 `96b7ddec-copy/scripts/mac-disk-watch.py`。

---

## 換版步驟

### 1. 取得核准版本並佈署到正式 runtime 目錄

假設 `/Volumes/JCV-Projects/app/jcv-ops` 已更新至核准 PR 合併後的 `main` commit：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
DEST=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
COMMIT=$(git -C "$OPS_REPO" rev-parse HEAD)

git -C "$OPS_REPO" branch --contains "$COMMIT" | grep -q 'main' && echo ON_MAIN
mkdir -p "$DEST" && chmod 0755 "$DEST"
install -m 0755 "$OPS_REPO/macmini/prod-watch/prod_watch.py" "$DEST/prod_watch.py"
install -m 0644 "$OPS_REPO/macmini/prod-watch/config.json" "$DEST/config.json"
printf '%s\n' "$COMMIT" > "$DEST/.release-commit"
```

先用獨立隔離模式跑一次離線單元測試與唯讀巡檢（不寫狀態、不發通知）：

```sh
/usr/bin/python3 -I "$OPS_REPO/macmini/prod-watch/test_prod_watch.py" -v
/usr/bin/python3 -I "$DEST/prod_watch.py" --config "$DEST/config.json" --check
```

預期：單元測試全部 `OK`；`--check` 輸出 JSON，確認 `telegram.env_exists` 與 `telegram.credentials_present` 為 `true`，`disk`、`launchd`、`http`、`imap` 均符合實機狀態。

### 2. 備份原 plist 並切換 `ProgramArguments`

備份現有 plist（保留於 repo 與 LaunchAgents 外）：

```sh
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
BACKUP_DIR="$HOME/Library/Logs/jiucai-disk-watch/plist-backups"
mkdir -p "$BACKUP_DIR"
cp -p "$PLIST" "$BACKUP_DIR/com.jiucai.mac-disk-watch.plist.pre-prod-watch"
```

改寫 `ProgramArguments`（維持 `StartInterval = 900` 與其他欄位不變）：

```sh
/usr/bin/python3 -I - "$PLIST" "$DEST" <<'PY'
import plistlib
import sys
from pathlib import Path

plist_path = Path(sys.argv[1])
dest = sys.argv[2]
with plist_path.open("rb") as f:
    data = plistlib.load(f)
data["ProgramArguments"] = [
    "/usr/bin/python3",
    "-I",
    f"{dest}/prod_watch.py",
    "--config",
    f"{dest}/config.json",
]
data["StartInterval"] = 900
with plist_path.open("wb") as f:
    plistlib.dump(data, f, sort_keys=True)
PY
plutil -lint "$PLIST"
```

重新載入排程：

```sh
UID_NUM=$(id -u)
launchctl bootout "gui/$UID_NUM/com.jiucai.mac-disk-watch"
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
launchctl print "gui/$UID_NUM/com.jiucai.mac-disk-watch" | grep -E 'state =|runs =|last exit code =|program ='
```

---

## 自然驗收點

1. **立即寫入狀態驗證（不發通知）**：
   ```sh
   /usr/bin/python3 -I "$DEST/prod_watch.py" --config "$DEST/config.json" --no-notify
   ls -la "$HOME/Library/Logs/jiucai-disk-watch/prod-watch-state.json"
   ```
   確認結束碼為 `0`，`prod-watch-state.json` 已產生且權限為 `0600`（`-rw-------`），且 `samples.jsonl` 正常附加新紀錄。
2. **自然排程驗收（至少觀察 2 輪 900 秒＝約 30 分鐘）**：
   ```sh
   launchctl print "gui/$(id -u)/com.jiucai.mac-disk-watch" | grep -E 'state =|runs =|last exit code ='
   ```
   預期：`runs` 至少遞增 2 次且 `last exit code = 0`；`~/Library/Logs/jiucai-disk-watch/latest.json` 與 `prod-watch-state.json` 的更新時間隨排程推進，且無重複告警洗版。
3. **（選用）受控手機告警驗證**：
   如需確認手機實收，可複製一份暫存 `config.json`（只把 `http_checks` 的 port 暫改為未監聽埠如 `18299`、使用獨立 `state_dir`）單次執行後再刪除暫存檔，確認手機 Telegram 收到 `[告警]`，正常排程下次執行時無異常不會誤報。

---

## 回退步驟

若新巡檢出現異常或誤報洗版，執行以下步驟立刻退回原 `mac-disk-watch.py`（保留 `samples.jsonl` 不刪）：

```sh
UID_NUM=$(id -u)
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
BACKUP="$HOME/Library/Logs/jiucai-disk-watch/plist-backups/com.jiucai.mac-disk-watch.plist.pre-prod-watch"

cp -p "$BACKUP" "$PLIST"
plutil -lint "$PLIST"
launchctl bootout "gui/$UID_NUM/com.jiucai.mac-disk-watch"
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
launchctl print "gui/$UID_NUM/com.jiucai.mac-disk-watch" | grep -E 'state =|last exit code =|program ='
```

---

## 排除清單與設定維護

`config.json` 依據 `PRODUCTION-INVENTORY.json` 收錄 25 個現役正式 JCV 排程；以下項目刻意排除（詳見 `config.json` 的 `excluded_notes`）：

- `com.jcv.intraday.watch-2344`：未載入（`loaded=false`）且指向舊內碟 `~/app/test`。
- `local.jcv.podcast-weekly-market`：與正式版 `jcv-podcast-weekly-market` 重疊的舊排程。
- `com.q002.mcp-bridge`：待確認是否列為正式服務的 `INTERNAL_APP`。
- 第三方代理（Adobe、GoogleUpdater）。

後續若停用或新增正式排程，請先經 `jcv-ops` 的 PR 審核更新 `macmini/prod-watch/config.json`，再依換版步驟佈署到 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json`，無需改動 launchd plist。
