# mac-mini SSD 掛載腳本收編與 `_toolchains` 建置部署手冊（交 HA）

**本手冊由 HA 在 mac-mini 以一般帳號 `chenkuichen` 執行，全程不動開發機、不新增 launchd 排程、不用 `sudo`。**

---

## 一、概述與安全界線

1. **SSD 掛載腳本必須安裝在內碟正式路徑**：
   - 安裝路徑：`~/.local/libexec/jcv/mount-jcv-projects.sh`（權限 `0755`），由既有 `local.jcv.mount-projects.plist`（`RunAtLoad = true`）執行。
   - **禁止放進 `/Volumes/JCV-Projects/`**：該腳本負責掛載 `JCV-Projects.sparsebundle`，放進 SSD 會造成開機雞生蛋循環依賴。
   - **告警與狀態**：主告警通道為 Telegram Bot API（只讀 `~/.config/jcv/portfolio-dashboard/portfolio-runtime.env` 鍵名，6 小時去重並支援 `[恢復]` 通知），次要通道保留 `/usr/bin/osascript`，並於 `~/Library/Logs/jcv-mount/mount-state.json`（`0600`）與 stdout 同步記錄 `/Volumes/jcv-imap-recovery` 掛載狀態（加密卷維持人工掛載，不因此回傳非零）。
2. **`_toolchains` 統一建置於 SSD 正式路徑**：
   - 目標路徑：`/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1`（由 `macmini/toolchains/install-node-toolchain.sh --apply` 從既有 `~/.nvm/versions/node/v24.13.1` 唯讀複製並鎖定 `a-w`、寫入 `.toolchain-manifest.json` 驗 `node -v`＋SHA-256）。
   - 本階段只建置正式 Node 工具鏈與完成驗證，**不立即修改各專案 plist 或刪除 `~/.nvm`**；後續跨專案換版請逐一依 [`../toolchains/CHECKLIST.md`](../toolchains/CHECKLIST.md) 執行。

---

## 二、前置檢查（唯讀，不印密鑰值）

在 mac-mini 終端機執行：

```sh
test "$(id -un)" = chenkuichen && echo USER_OK
mount | grep -E ' /Volumes/(JCV-Projects|JCV-Archive|jcv-imap-recovery) ' || true
ENV_FILE="$HOME/.config/jcv/portfolio-dashboard/portfolio-runtime.env"
stat -f '%Su %Sp %N' "$ENV_FILE"
grep -E '^(export[[:space:]]+)?(TELEGRAM_ALERT_ENABLED|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID)=' "$ENV_FILE" | cut -d= -f1
plutil -p "$HOME/Library/LaunchAgents/local.jcv.mount-projects.plist"
ls -la "$HOME/jcv-jobs/mount-jcv-projects.sh"
"$HOME/.nvm/versions/node/v24.13.1/bin/node" -v
/opt/homebrew/opt/python@3.14/bin/python3.14 --version
```

確認以下條件全部符合再往下：
1. `/Volumes/JCV-Projects` 目前已正常掛載（避免寫入未掛載的內碟同名空目錄）。
2. `portfolio-runtime.env` 擁有者為 `chenkuichen`、權限為 `0600`（`-rw-------`），且確認三個 Telegram 鍵名存在（**禁止印出整份 `.env` 或任何密鑰值**）。
3. `local.jcv.mount-projects.plist` 目前 `ProgramArguments` 指向 `~/jcv-jobs/mount-jcv-projects.sh`。
4. `~/.nvm/versions/node/v24.13.1/bin/node -v` 回傳 `v24.13.1`。

---

## 三、備份（換版前必做）

備份原 plist 至 repo 與 `LaunchAgents` 以外的位置，並**保留原 `~/jcv-jobs/mount-jcv-projects.sh` 不刪除**：

```sh
PLIST="$HOME/Library/LaunchAgents/local.jcv.mount-projects.plist"
BACKUP_DIR="$HOME/Library/Logs/jcv-mount/plist-backups"
mkdir -p "$BACKUP_DIR"
cp -p "$PLIST" "$BACKUP_DIR/local.jcv.mount-projects.plist.pre-w2-1"
ls -la "$BACKUP_DIR/local.jcv.mount-projects.plist.pre-w2-1"
```

---

## 四、換版步驟

假設 `/Volumes/JCV-Projects/app/jcv-ops` 已更新至核准 PR 合併後的 `main` commit：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
COMMIT=$(git -C "$OPS_REPO" rev-parse HEAD)
git -C "$OPS_REPO" branch --contains "$COMMIT" | grep -q 'main' && echo ON_MAIN
```

### Part A：收編 SSD 掛載腳本至內碟正式路徑

1. 先執行離線隔離單元測試（全部使用 mock 與 `127.0.0.1` 假 server）：
   ```sh
   /usr/bin/python3 -B "$OPS_REPO/macmini/mount/test_mount.py" -v
   ```
2. 安裝到內碟正式路徑並寫入 `.release-commit`：
   ```sh
   MOUNT_DEST="$HOME/.local/libexec/jcv"
   mkdir -p "$MOUNT_DEST" && chmod 0755 "$MOUNT_DEST"
   install -m 0755 "$OPS_REPO/macmini/mount/mount-jcv-projects.sh" "$MOUNT_DEST/mount-jcv-projects.sh"
   printf '%s\n' "$COMMIT" > "$MOUNT_DEST/.release-commit"
   ```
3. 先在已掛載狀態執行 `--dry-run` 唯讀驗證：
   ```sh
   /bin/bash "$MOUNT_DEST/mount-jcv-projects.sh" --dry-run
   ```
   預期：exit `0`，輸出 JSON 顯示 `jcv_projects.mounted: true`、`jcv_imap_recovery.mounted` 真實狀態，以及 `telegram.env_exists: true`、`telegram.credentials_present: true`。
4. 更新 `local.jcv.mount-projects.plist` 的 `ProgramArguments` 並執行 `plutil -lint`：
   ```sh
   /usr/bin/python3 -I - "$HOME/Library/LaunchAgents/local.jcv.mount-projects.plist" "$MOUNT_DEST/mount-jcv-projects.sh" <<'PY'
   import plistlib
   import sys
   from pathlib import Path

   plist_path = Path(sys.argv[1])
   script_path = sys.argv[2]
   with plist_path.open("rb") as f:
       data = plistlib.load(f)
   data["ProgramArguments"] = ["/bin/bash", script_path]
   with plist_path.open("wb") as f:
       plistlib.dump(data, f, sort_keys=True)
   PY
   plutil -lint "$HOME/Library/LaunchAgents/local.jcv.mount-projects.plist"
   ```
5. 重新載入排程（此時 `/Volumes/JCV-Projects` 已掛載，`RunAtLoad` 執行會立即檢查到已掛載並 exit `0`，不會中斷任何 SSD 服務）：
   ```sh
   UID_NUM=$(id -u)
   launchctl bootout "gui/$UID_NUM/local.jcv.mount-projects"
   launchctl bootstrap "gui/$UID_NUM" "$HOME/Library/LaunchAgents/local.jcv.mount-projects.plist"
   launchctl print "gui/$UID_NUM/local.jcv.mount-projects" | grep -E 'state =|runs =|last exit code =|program ='
   ```

### Part B：建置 `/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1`

1. 先執行離線單元測試與 `--dry-run` 預檢：
   ```sh
   /usr/bin/python3 -B "$OPS_REPO/macmini/toolchains/test_toolchains.py" -v
   /bin/bash "$OPS_REPO/macmini/toolchains/install-node-toolchain.sh" --dry-run
   ```
   預期：`test_toolchains.py` 全部 `OK`；`--dry-run` 輸出 `WOULD_INSTALL`（或若已存在則為 `ALREADY_INSTALLED`）。
2. 執行冪等建置並立即回讀驗收：
   ```sh
   /bin/bash "$OPS_REPO/macmini/toolchains/install-node-toolchain.sh" --apply
   /bin/bash "$OPS_REPO/macmini/toolchains/install-node-toolchain.sh" --check
   /Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1/bin/node -v
   ```
   預期：輸出 `INSTALLED:`（重跑 `--apply` 為 `ALREADY_INSTALLED:`）、`--check` 輸出 `OK: path=/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1 version=v24.13.1 sha256=...`、`node -v` 回傳 `v24.13.1`。
3. 後續跨專案換版（PD、live-edit、課程、自媒體、IMAP、Podcast）請依 [`../toolchains/CHECKLIST.md`](../toolchains/CHECKLIST.md) 逐一進行；在所有專案完成換版並過自然驗收窗前，**保留 `~/.nvm/versions/node/v24.13.1` 不刪**。

---

## 五、健康驗證與自然驗收窗

### 1. 立即驗證（換版當下）

```sh
plutil -lint "$HOME/Library/LaunchAgents/local.jcv.mount-projects.plist"
/bin/bash "$HOME/.local/libexec/jcv/mount-jcv-projects.sh"
ls -la "$HOME/Library/Logs/jcv-mount/mount-state.json"
cat "$HOME/Library/Logs/jcv-mount/mount-state.json"
/bin/bash "$OPS_REPO/macmini/toolchains/install-node-toolchain.sh" --check
/usr/bin/python3 -I /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/prod_watch.py --config /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json --check
```

確認：
1. `mount-jcv-projects.sh` exit `0`，印出 `already mounted (/Volumes/JCV-Projects)` 與 `jcv-imap-recovery` 實際掛載狀態。
2. `mount-state.json` 權限為 `0600`（`-rw-------`），包含 `volumes.jcv_imap_recovery.mounted` 狀態且不含任何密鑰值。
3. `install-node-toolchain.sh --check` 回傳 `OK`；`prod_watch.py --check` 回傳 `"ok": true`。

### 加密卷告警與手動掛回後的確認

既有安裝由 HA 依第四節 Part A 步驟 1–3 手動更新內碟腳本。確認排程已指向新腳本後，再依第五節執行一次正常檢查。`--dry-run` 不會更新狀態。

若加密卷未掛，`active_issues` 會出現 `imap_recovery_unmounted`。同一次開機持續未掛只提醒一次，Telegram 未送達會在下次檢查重試。腳本用 `kern.bootsessionuuid` 識別新開機，讀不到時沿用上次去重狀態。

**本人用密碼掛回後**，請 HA 確認 SSD 已掛且掛載腳本已結束，再讓既有 LaunchAgent 重讀狀態。登入時的檢查不會自動得知後來手動掛回的結果。`imap-recovery-mount` 報 `stale` 時也用這個步驟刷新。

```sh
launchctl kickstart "gui/$(id -u)/local.jcv.mount-projects"
```

等這輪結束後，依本節讀回 `mount-state.json`，確認 `updated_at_utc` 已更新、`volumes.jcv_imap_recovery.mounted` 為 `true`，且 `active_issues` 已清除該項。先前已通知的異常會發一次恢復通知。

### 2. 受控失敗告警驗證（選用，使用暫存 state dir 不污染正式狀態）

```sh
TMP_STATE=$(mktemp -d /tmp/jcv-mount-alert-test-XXXXXX)
JCV_MOUNT_STATE_DIR="$TMP_STATE" \
JCV_PROJECTS_BUNDLE="/Volumes/T7 Shield/NONEXISTENT.sparsebundle" \
JCV_PROJECTS_MOUNT="/Volumes/JCV-Projects-NONEXISTENT" \
JCV_MOUNT_MAX_ATTEMPTS=1 \
JCV_MOUNT_SLEEP_SECONDS=0 \
/bin/bash "$HOME/.local/libexec/jcv/mount-jcv-projects.sh" || echo "EXPECTED_FAIL=$?"

JCV_MOUNT_STATE_DIR="$TMP_STATE" \
/bin/bash "$HOME/.local/libexec/jcv/mount-jcv-projects.sh"
rm -rf "$TMP_STATE"
```

預期：第一次手機 Telegram 收到 `[告警]`（含 `bundle_not_found` 與 `jcv-imap-recovery` 狀態）；第二次因為真實 `/Volumes/JCV-Projects` 已掛載，收到一則 `[恢復]` 通知。

### 3. 重開機後自動掛載自然驗收（擇維護窗進行）

- **施工時段避讓**：避開週三／週五 Podcast 放料與錄音製作窗、平日 15:00–23:00 及 00:05 IMAP 窗。
- 重開機並登入帳號後，執行以下唯讀驗收：
  ```sh
  mount | grep -E ' /Volumes/(JCV-Projects|JCV-Archive|jcv-imap-recovery) '
  launchctl print "gui/$(id -u)/local.jcv.mount-projects" | grep -E 'state =|runs =|last exit code =|program ='
  cat "$HOME/Library/Logs/jcv-mount/mount-state.json"
  /usr/bin/python3 -I /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/prod_watch.py --config /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json --check
  ```
- **通過標準**：
  1. `/Volumes/JCV-Projects`（及存在的 `/Volumes/JCV-Archive`）自動掛載完成。
  2. `local.jcv.mount-projects` 的 `last exit code = 0`，`mount-state.json` 如實記錄 `/Volumes/jcv-imap-recovery` 掛載狀態。
  3. 20+ 個依賴 SSD 的 `KeepAlive` 與定時服務無需人工介入全部恢復存活，`prod_watch.py --check` 通過（若 `/Volumes/jcv-imap-recovery` 為加密人工掛載卷，依既定流程手動解鎖掛載以確保 17:05 / 23:20 `tw.jcv.imap-backup` 正常）。

---

## 六、秒級回退步驟

### 掛載腳本回退
若新掛載腳本有任何異常：

```sh
UID_NUM=$(id -u)
PLIST="$HOME/Library/LaunchAgents/local.jcv.mount-projects.plist"
BACKUP="$HOME/Library/Logs/jcv-mount/plist-backups/local.jcv.mount-projects.plist.pre-w2-1"

cp -p "$BACKUP" "$PLIST"
plutil -lint "$PLIST"
launchctl bootout "gui/$UID_NUM/local.jcv.mount-projects"
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
```

若當下 `/Volumes/JCV-Projects` 尚未掛載，先手動掛上磁碟再檢查各 `KeepAlive` 服務：

```sh
/usr/bin/hdiutil attach -nobrowse "/Volumes/T7 Shield/JCV-Projects.sparsebundle"
```

### `_toolchains` 回退
- 在各專案尚未修改 plist 前，所有服務仍使用原 Node 路徑，不影響任何線上服務。
- 若須移除剛建置的 `/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1`，先確認無任何 plist 或程式引用它，再解除唯讀並移除：
  ```sh
  TARGET=/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1
  chmod -R u+w "$TARGET"
  rm -rf "$TARGET"
  ```
