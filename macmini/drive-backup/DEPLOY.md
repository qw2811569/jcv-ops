# 外接碟每週備份到 Google 雲端硬碟（DEPLOY.md）

本工具把外接碟重要資料與三個 `live-edit` 程式庫打包核對後，放到 Google 雲端硬碟桌面版資料夾，並等待上傳完成。
目前只交付程式與範本，**不要自動安裝排程**；第一次由 HA 在 12/26 手動跑過、確認上傳完成並能還原後，才裝每週日排程。

## 一、安裝程式與正式機設定（先不裝排程）

1. 在 mac-mini 確認 `jcv-ops` 已合併並更新到最新 `main`。
2. 設定要安裝的版本目錄：
   `OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops`
3. 取得 commit SHA：
   `COMMIT=$(git -C "$OPS_REPO" rev-parse HEAD)`
4. 建立版本目錄與日誌目錄：
   `mkdir -p "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT" "$HOME/Library/Logs/jcv-drive-backup" "$HOME/.config/jcv/drive-backup"`
5. 複製主程式到版本目錄：
   `install -m 0755 "$OPS_REPO/macmini/drive-backup/drive_backup.py" "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT/drive_backup.py"`
6. 切換 `current` 捷徑到新版本：
   `ln -sfn "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT" /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current`
7. 複製設定範本到正式機私有設定目錄（不進 repo）：
   `install -m 0600 "$OPS_REPO/macmini/drive-backup/config.example.json" "$HOME/.config/jcv/drive-backup/config.json"`
8. 編輯 `$HOME/.config/jcv/drive-backup/config.json`，把 `destination` 改成實際的 Google 雲端硬碟桌面版資料夾路徑。
9. 確認設定檔權限為 `0600`：
   `chmod 600 "$HOME/.config/jcv/drive-backup/config.json"`
10. 先確認內碟可用空間超過 15 GiB、外接碟超過 10 GiB：
    `df -h / /Volumes/JCV-Projects`

## 二、第一次手動跑與上傳實測清單（12/26 由 HA 執行）

1. 確認目前不是週三或週五 13:00 到 22:00（台北時間）。
2. 先跑乾跑，核對每包檔數與大小，不寫任何檔案：
   `/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/config.json" --dry-run`
   （備註：`tools/briefs` 已獨立為 `briefs` 包，只收文字／程式檔並排除 `*proof*`、`*minimal*`、`*replay*`、`*rehearsal*`、`worktree*`，且設 `max_file_mib: 20`；超過上限的檔案記在 `skipped_large`，符合常見憑證格式的文字檔記在 `skipped_secrets` 且不寫入內容，二進位檔不掃並計入 `not_scanned`，所有排除路徑完整列在該包 `.manifest.json` 的 `excluded`。）
3. 確認本次要使用的 Google 雲端硬碟桌面版資料夾路徑正確且已登入。
4. 確認清單無誤後，執行第一次正式手動備份（每次執行建立獨立資料夾 `YYYY-MM-DD-HHMMSS/`；失敗時改名為 `YYYY-MM-DD-HHMMSS-FAILED`，待下一次全部成功後自動清理）：
   `/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/config.json"`
   （若某包因正常清理導致檔數或位元組比上次成功少超過 20%，程式會拒絕並列出前後數字；確認無誤後才加 `--accept-shrink <包名>` 重跑。）
5. 實測觀察 Google 雲端硬碟剛複製完（上傳中）與傳完時的差異（**之前因唯讀原則未實測寫入**）：
   - 剛複製完、尚未傳完時，查並記錄 `xattr -p com.google.drivefs.item-id#S <檔案>` 是否缺漏或回傳暫存前綴（如 `local-...`）。
   - 剛複製完、尚未傳完時，查並記錄 `fileproviderctl evaluate <檔案>` 是否出現 `isUploaded = 0` 或 `isUploading = 1`。
   - 等雲端傳完後，再查並記錄一次確認 `com.google.drivefs.item-id#S` 為正式 ID，且 `isUploaded = 1`、`isUploading = 0`、`hasUnresolvedConflicts = 0`。
   - 如果實測發現 Google 雲端硬碟桌面版的狀態欄位與預期不同，先記下來回報修正，再啟用每週排程。
6. 檢查收據是否寫入且 `"ok": true`、每包 `"uploaded": true`：
   `cat "$HOME/Library/Logs/jcv-drive-backup/last.json"`
   （提醒：**第一次跑，以及加減一包之後的第一次**，沒有相同包名組合的前一次收據可以自動比對，請人工核對每包檔數；參考值見下方 12/23 基準表。）

   | 包名 | 檔數（12/23 參考） | 約計大小 |
   | --- | ---: | ---: |
   | strategy-brain | 102 | 1.79 MiB |
   | podcast | 48,210 | 5.95 GiB |
   | tools-records | 337 | 35.16 MiB |
   | briefs | 10,916 | 302.92 MiB |
   | pd-data | 24,586 | 238.02 MiB |
   | market-data | 2,575 | 137.13 MiB |
   | imap | 9,878 | 2.66 GiB |
   | live-edit | 3 | 3.68 GiB（working trees） |
   | TOTAL | 96,607 | 12.98 GiB |

7. 用獨立小測試（另一個 `Label`、另一個目的地、另一個收據）驗證排程環境讀得到外接碟、也寫得進雲端硬碟，**依序執行**：
   1. 建立 `jcv-backups-smoke` 資料夾（把 `<USER>`、`<ACCOUNT>` 換成實際路徑）：
      `mkdir -p "/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups-smoke"`
   2. 寫入小測試設定檔 `$HOME/.config/jcv/drive-backup/smoke-config.json`（權限 `0600`）：
      ```json
      {
        "destination": "/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups-smoke",
        "staging_dir": "/Volumes/JCV-Projects/cache/drive-backup-smoke",
        "receipt_path": "~/Library/Logs/jcv-drive-backup/smoke-last.json",
        "internal_disk_path": "/",
        "external_disk_path": "/Volumes/JCV-Projects",
        "min_internal_gib": 15,
        "min_external_gib": 10,
        "keep_backups": 4,
        "upload_timeout_sec": 600,
        "upload_poll_sec": 5,
        "packages": [
          {
            "name": "smoke",
            "base": "/Volumes/JCV-Projects",
            "paths": ["tools/WORKFLOW.md"],
            "exclude": []
          }
        ]
      }
      ```
      `chmod 600 "$HOME/.config/jcv/drive-backup/smoke-config.json"`
   3. 複製 plist 成獨立測試副本（避免與正式排程撞名）：
      `cp /Volumes/JCV-Projects/app/jcv-ops/macmini/drive-backup/local.jcv.drive-backup.plist "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist"`
   4. 修改副本裡的 `Label` 與 `--config`：
      `/usr/bin/python3 -I - "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" "$HOME/.config/jcv/drive-backup/smoke-config.json" <<'PY'`
      ```python
      import plistlib, sys
      from pathlib import Path
      p = Path(sys.argv[1])
      data = plistlib.loads(p.read_bytes())
      data["Label"] = "local.jcv.drive-backup-smoke"
      args = list(data["ProgramArguments"])
      args[args.index("--config") + 1] = sys.argv[2]
      data["ProgramArguments"] = args
      p.write_bytes(plistlib.dumps(data))
      ```
      `PY`
   5. 檢查副本格式：
      `plutil -lint "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist"`
   6. 載入測試排程：
      `launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist"`
   7. 手動觸發測試排程一次：
      `launchctl kickstart -k "gui/$(id -u)/local.jcv.drive-backup-smoke"`
   8. 查看測試收據，確認 `"ok": true` 且 `"uploaded": true`：
      `cat "$HOME/Library/Logs/jcv-drive-backup/smoke-last.json"`
   9. 卸載測試排程：
      `launchctl bootout "gui/$(id -u)/local.jcv.drive-backup-smoke"`
   10. 刪除測試副本、小測試設定與測試資料夾：
       `rm -f "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" "$HOME/.config/jcv/drive-backup/smoke-config.json" "$HOME/Library/Logs/jcv-drive-backup/smoke-last.json" && rm -rf "/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups-smoke"`
8. 把**每一包**都從雲端硬碟下載回來，解開並逐檔比對 `.manifest.json`（含三個 `.bundle` 各自的 `git clone` 還原驗證）。

## 備份行為說明

- **空資料夾不保留**：打包只收檔案與符號連結，還原後不會出現空的子目錄。
- **硬連結會還原成兩份**：同一 inode 的硬連結會各自存成獨立檔案，還原後成為兩份。
- **還原方式**：使用 `tar -xzf` 解開 `tar.gz`。
- **`git bundle` 範圍**：`live-edit` 包收的是三個程式庫的完整 Git 歷史，**不套用**檔名排除規則與憑證內容掃描。

## 三、安裝每週日 09:00 自動排程（bootstrap 須在 kickstart 之前）

1. 複製 plist 到使用者排程目錄：
   `cp /Volumes/JCV-Projects/app/jcv-ops/macmini/drive-backup/local.jcv.drive-backup.plist "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist"`
2. 檢查 plist 格式是否正確：
   `plutil -lint "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist"`
3. 載入排程：
   `launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist"`
4. 確認排程已載入（之後每週日 09:00 會自動執行）：
   `launchctl print "gui/$(id -u)/local.jcv.drive-backup" | head -n 20`

## 四、還原步驟

1. 建一個乾淨的還原暫存目錄（避免覆蓋現役資料）：
   `RESTORE_DIR=/Volumes/JCV-Projects/tmp/restore-check`
2. 建立目錄：
   `mkdir -p "$RESTORE_DIR"`
3. 解開某一包 `tar.gz`（把 `<日期>` 和 `<包名>` 換成要還原的）：
   `tar -xzf "<雲端目的地>/<日期>/<包名>.tar.gz" -C "$RESTORE_DIR"`
4. 用 Python 對照 `<包名>.manifest.json` 逐檔核對大小、SHA-256 與符號連結目標（確認跟清單完全一致）。
5. 還原 `live-edit` 的某一個 Git 程式庫（先確認 bundle 完整）：
   `git bundle verify "<雲端目的地>/<日期>/<bundle檔名>.bundle"`
6. 從 bundle 還原出新的程式庫副本：
   `git clone "<雲端目的地>/<日期>/<bundle檔名>.bundle" "$RESTORE_DIR/<repo名稱>"`
7. 人工比對還原內容無誤後，再把需要救回的檔案搬回正式位置。
8. 還原演練完成後刪掉暫存目錄：
   `rm -rf "$RESTORE_DIR"`

## 五、退回與停用

1. 先停用並卸載每週日排程：
   `launchctl bootout "gui/$(id -u)/local.jcv.drive-backup"`
2. 移除排程檔：
   `rm -f "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist"`
3. 若只是程式版本有問題，把 `current` 捷徑指回前一個已驗證的版本目錄：
   `ln -sfn "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/<舊SHA>" /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current`
4. 雲端硬碟裡既有的 `<日期>/` 備份資料夾一律保留，確認安全前不要刪除。
5. 若要檢查巡檢狀態，`ops_prod_check.py` 在排程移除且無收據時會顯示「不適用」，不會誤報異常。
