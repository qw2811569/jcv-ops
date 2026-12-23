# 外接碟每週備份到 Google 雲端硬碟（DEPLOY.md）

本工具把外接碟重要資料與三個 `live-edit` 程式庫打包核對後，放到 Google 雲端硬碟桌面版資料夾，並等待上傳完成。
目前只交付程式與範本，**不要自動安裝排程**；第一次由 HA 在 12/26 手動跑過、確認上傳完成並能還原後，才裝每週日排程。

## 一、安裝程式與正式機設定（先不裝排程）

1. 在 mac-mini 確認 `jcv-ops` 已合併，更新遠端參考並取得 `origin/main` 的 commit SHA（**直接從 commit 匯出檔案，不要從開發工作目錄複製**，避免混入未提交改動）：
   ```sh
   OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
   git -C "$OPS_REPO" fetch --quiet origin main
   COMMIT=$(git -C "$OPS_REPO" rev-parse origin/main)
   echo "$COMMIT"
   ```
2. 建立版本目錄、日誌目錄、設定目錄與雲端目的地資料夾（把 `<USER>`、`<ACCOUNT>` 換成實際路徑；**程式不會自動建立目的地資料夾**，少了這一步會在 preflight 拒跑）：
   ```sh
   mkdir -p "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT" "$HOME/Library/Logs/jcv-drive-backup" "$HOME/.config/jcv/drive-backup"
   mkdir -p "/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups"
   ```
3. 從 `$COMMIT` 取出主程式與設定範本，安裝到版本目錄並切換 `current` 捷徑：
   ```sh
   git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/drive_backup.py" > "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT/drive_backup.py"
   chmod 0755 "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT/drive_backup.py"
   ln -sfn "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT" /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current
   git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/config.example.json" > "$HOME/.config/jcv/drive-backup/config.json"
   chmod 0600 "$HOME/.config/jcv/drive-backup/config.json"
   ```
4. 編輯 `$HOME/.config/jcv/drive-backup/config.json`，把 `destination` 改成實際的 Google 雲端硬碟桌面版資料夾路徑，並確認權限維持 `0600`：
   `chmod 600 "$HOME/.config/jcv/drive-backup/config.json"`
5. 先確認空間（程式只在開跑時檢查一次：內碟可用 > 15 GiB、外接碟 > 10 GiB）：
   `df -h / /Volumes/JCV-Projects`
   - **雲端與內碟空間估算**：每週保留 4 份＋1 份上傳中，刪掉的舊份還會在雲端垃圾桶占 30 天（約 4–5 份），雲端方案建議抓單次壓縮前上限（約 10.7 GiB）的 10 倍、至少 100 GB。寫進雲端資料夾的檔案在移掉本機複本（`dataless`）之前會先占**內碟**，請預留單次上傳量以上的內碟可用空間。

## 二、第一次手動跑與上傳實測清單（12/26 由 HA 執行）

1. 確認目前不是週三或週五 13:00 到 22:00（台北時間）。
2. 先跑乾跑，核對每包檔數與大小，不寫任何檔案：
   `/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/config.json" --dry-run`
   （備註：`tools/briefs` 已獨立為 `briefs` 包，只收文字／程式檔並排除 `*proof*`、`*minimal*`、`*replay*`、`*rehearsal*`、`worktree*`，且設 `max_file_mib: 20`；超過上限的檔案記在 `skipped_large`，符合常見憑證格式的文字檔記在 `skipped_secrets` 且不寫入內容，二進位檔不掃並計入 `not_scanned`。硬排除規則與設定檔 `exclude` 命中的路徑會列在該包 `.manifest.json` 的 `excluded`；**有設 `include` 的包（如 `briefs`），副檔名不在清單裡的檔是直接跳過、不會寫進 `excluded`**。備份途中消失的來源檔案或子資料夾會記在該包 manifest 與收據的 `vanished`，不會讓整次失敗；`paths` 列的來源本身不見或遇到權限錯誤仍照舊失敗。）
3. 確認本次要使用的 Google 雲端硬碟桌面版資料夾路徑正確且已登入。
4. 確認清單無誤後，執行第一次正式手動備份（每次執行建立獨立資料夾 `YYYY-MM-DD-HHMMSS/`；失敗時改名為 `YYYY-MM-DD-HHMMSS-FAILED`，待下一次全部成功且 `keep_backups` 不是 `null` 後自動清理）：
   `/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/config.json"`
   （若某包因正常清理導致檔數或位元組比上次成功少超過 20%，程式會拒絕並列出前後數字；有設 `"shrink_check": "bytes"` 的包只比位元組。確認無誤後才加 `--accept-shrink <包名>` 重跑。）
5. 實測觀察 Google 雲端硬碟剛複製完（上傳中）與傳完時的差異（**之前因唯讀原則未實測寫入**）：
   - 剛複製完、尚未傳完時，查並記錄 `xattr -p com.google.drivefs.item-id#S <檔案>` 是否缺漏或回傳暫存前綴（如 `local-...`）。
   - 剛複製完、尚未傳完時，查並記錄 `fileproviderctl evaluate <檔案>` 是否出現 `isUploaded = 0` 或 `isUploading = 1`。
   - 等雲端傳完後，再查並記錄一次確認 `com.google.drivefs.item-id#S` 為正式 ID，且 `isUploaded = 1`、`isUploading = 0`、`hasUnresolvedConflicts = 0`。
   - 如果實測發現 Google 雲端硬碟桌面版的狀態欄位與預期不同，先記下來回報修正，再啟用每週排程。
6. 檢查收據是否寫入且 `"ok": true`、每包 `"uploaded": true`：
   `cat "$HOME/Library/Logs/jcv-drive-backup/last.json"`
   （提醒：**第一次跑，以及加減一包之後的第一次**，沒有相同包名組合的前一次收據可以自動比對，請人工核對每包檔數；參考值見下方 12/23 基準表。**12.98 GiB 不是上傳量**：其中 3.68 GiB 是 `live-edit` 的工作目錄大小，實際上傳的是三個 Git bundle，合計約 1.44 GiB，所以未壓縮上傳上限約 10.7 GiB。）

   | 包名 | 檔數（12/23 參考） | 約計大小 |
   | --- | ---: | ---: |
   | strategy-brain | 102 | 1.79 MiB |
   | podcast | 48,210 | 5.95 GiB |
   | tools-records | 337 | 35.16 MiB |
   | briefs | 10,916 | 302.92 MiB |
   | pd-data | 24,586（會隨估值預熱跳動） | 238.02 MiB |
   | market-data | 2,575 | 137.13 MiB |
   | imap | 9,878 | 2.66 GiB |
   | live-edit | 3 | 3.68 GiB（working trees；bundle 約 1.44 GiB） |
   | TOTAL | 96,607 | 12.98 GiB（上傳上限約 10.7 GiB） |

7. 用獨立小測試（另一個 `Label`、另一個目的地、另一個收據、獨立 log，且移除排程時間）驗證排程環境讀得到外接碟、也寫得進雲端硬碟。
   > **macOS 權限提醒**：由 launchd 啟動的 `python3.14` 第一次存取 Google 雲端硬碟資料夾時，螢幕會跳出權限視窗並**一直卡住等待**，不會自己逾時結束。請本人站在 mac-mini 螢幕前（或遠端畫面）按「允許」後再繼續。
   **依序執行**：
   1. 建立 `jcv-backups-smoke` 資料夾（把 `<USER>`、`<ACCOUNT>` 換成實際路徑）：
      `mkdir -p "/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups-smoke"`
   2. 寫入小測試設定檔 `$HOME/.config/jcv/drive-backup/smoke-config.json`（權限 `0600`）：
      ```sh
      cat > "$HOME/.config/jcv/drive-backup/smoke-config.json" <<'JSON'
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
      JSON
      chmod 600 "$HOME/.config/jcv/drive-backup/smoke-config.json"
      ```
   3. 從已核准的 `$COMMIT` 取出 plist 成獨立測試副本，並修改 `Label`、`--config`、獨立 log，以及移除 `StartCalendarInterval`（避免忘記卸載時每週多跑一次，且避免與正式 log 混在一起）：
      ```sh
      git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/local.jcv.drive-backup.plist" > "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist"
      /usr/bin/python3 -I - "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" "$HOME/.config/jcv/drive-backup/smoke-config.json" "$HOME/Library/Logs/jcv-drive-backup" <<'PY'
      import plistlib, sys
      from pathlib import Path
      p = Path(sys.argv[1])
      data = plistlib.loads(p.read_bytes())
      data["Label"] = "local.jcv.drive-backup-smoke"
      args = list(data["ProgramArguments"])
      args[args.index("--config") + 1] = sys.argv[2]
      data["ProgramArguments"] = args
      data["StandardOutPath"] = f"{sys.argv[3]}/smoke.log"
      data["StandardErrorPath"] = f"{sys.argv[3]}/smoke.err.log"
      data.pop("StartCalendarInterval", None)
      p.write_bytes(plistlib.dumps(data))
      PY
      ```
   4. 檢查副本格式：
      `plutil -lint "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist"`
   5. 載入並手動觸發測試排程一次：
      ```sh
      launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist"
      launchctl kickstart -k "gui/$(id -u)/local.jcv.drive-backup-smoke"
      ```
   6. 查看測試收據，確認 `"ok": true` 且 `"uploaded": true`（若遲遲沒有收據且 `smoke.err.log` 是空的，多半是在等本人按權限視窗）：
      `cat "$HOME/Library/Logs/jcv-drive-backup/smoke-last.json"`
   7. 卸載測試排程並刪除測試檔案：
      ```sh
      launchctl bootout "gui/$(id -u)/local.jcv.drive-backup-smoke"
      rm -f "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" "$HOME/.config/jcv/drive-backup/smoke-config.json" "$HOME/Library/Logs/jcv-drive-backup/smoke-last.json" "$HOME/Library/Logs/jcv-drive-backup/smoke.log" "$HOME/Library/Logs/jcv-drive-backup/smoke.err.log"
      rm -rf "/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups-smoke" /Volumes/JCV-Projects/cache/drive-backup-smoke
      ```
8. 把**每一包**都從雲端硬碟下載回來（**先移掉本機複本、確認 `dataless` 後再讀**，否則讀到的是本機快取而非雲端；做法見「四、還原步驟」），解開並逐檔比對 `.manifest.json`（含三個 `.bundle` 各自的 `git clone` 還原驗證）。

## 備份行為說明

- **空資料夾不保留**：打包只收檔案與符號連結，還原後不會出現空的子目錄。
- **硬連結會還原成兩份**：同一 inode 的硬連結會各自存成獨立檔案，還原後成為兩份。
- **還原方式**：使用 `tar -xzf` 解開 `tar.gz`。
- **`git bundle` 範圍**：`live-edit` 包收的是三個程式庫的完整 Git 歷史，**不套用**檔名排除規則與憑證內容掃描。
- **`vanished` 欄位**：打包途中消失的來源檔案或子資料夾會記在該包 manifest 與收據的 `vanished` 清單，不影響整次成功。

## 三、安裝每週日 09:00 自動排程（bootstrap 須在 kickstart 之前）

1. 從 `$COMMIT` 取出 plist 到使用者排程目錄並檢查格式：
   ```sh
   git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/local.jcv.drive-backup.plist" > "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist"
   plutil -lint "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist"
   ```
2. 載入排程並確認已載入（之後每週日 09:00 會自動執行）：
   ```sh
   launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist"
   launchctl print "gui/$(id -u)/local.jcv.drive-backup" | head -n 20
   ```

## 四、還原步驟

1. 先把要驗證的備份檔從本機移掉，確認變成 `dataless`（只讀雲端，不讀本機快取；本機這版 `fileproviderctl` 沒有移除下載的指令）：
   ```sh
   BACKUP_DIR="<雲端目的地>/<日期>"
   cat > /tmp/evict.js <<'EOF'
   ObjC.import("Foundation");
   function run(argv) {
     return argv.map(p => $.NSFileManager.defaultManager.evictUbiquitousItemAtURLError($.NSURL.fileURLWithPath(p), null) ? "evicted" : "failed").join("\n");
   }
   EOF
   find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -print0 | xargs -0 osascript -l JavaScript /tmp/evict.js | sort | uniq -c
   sleep 5
   find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -exec stat -f '%Sf %z' {} \;
   rm -f /tmp/evict.js
   ```
   若回 `failed` 或沒看到 `dataless`，改用 Finder 打開該資料夾、右鍵 →「移除下載項目」，再確認每個檔都帶 `dataless`。
2. 建一個乾淨的還原暫存目錄（避免覆蓋現役資料）：
   ```sh
   RESTORE_DIR=/Volumes/JCV-Projects/tmp/restore-check
   mkdir -p "$RESTORE_DIR"
   ```
3. 解開某一包 `tar.gz`（把 `<包名>` 換成要還原的）：
   `tar -xzf "$BACKUP_DIR/<包名>.tar.gz" -C "$RESTORE_DIR"`
4. 用 Python 對照 `<包名>.manifest.json` 逐檔核對大小、SHA-256 與符號連結目標（確認跟清單完全一致）。
5. 驗證 `live-edit` 的某一個 Git 程式庫 bundle（**`git bundle verify` 必須在 Git repo 裡執行**，否則會回結束碼 1「需要版本庫驗證套件包」）：
   ```sh
   git init --bare "$RESTORE_DIR/verify-repo.git"
   git -C "$RESTORE_DIR/verify-repo.git" bundle verify "$BACKUP_DIR/<bundle檔名>.bundle"
   ```
6. 從 bundle 還原出新的程式庫副本：
   `git clone "$BACKUP_DIR/<bundle檔名>.bundle" "$RESTORE_DIR/<repo名稱>"`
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
5. **若不打算再跑，收據檔也要移走或改名**，否則 `ops_prod_check.py` 會在 8 天後持續報「超過 8 天未成功備份」；移走後才會回到「不適用（尚未安裝）」：
   `mv "$HOME/Library/Logs/jcv-drive-backup/last.json" "$HOME/Library/Logs/jcv-drive-backup/last.json.stopped-$(date +%F)"`

## 六、PD 每天 03:30

保留最近 60 份（兩個月），滿了通知（第 61 份起巡檢告警），**程式不自動刪除任何舊備份或 `-FAILED` 資料夾**。每天和每週使用不同的目的地、暫存、收據與 log，避免每週成功時清掉每天留下的 `-FAILED`、也避免兩份互清暫存。

### 1. 前提檢查

- 每週那份已經手動跑過第一次，且確認上傳與還原都成功。沒有就停。
- 確認 `/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current` 已更新到含 JO-57 改動的版本（支援 `keep_backups: null`、`notify_over_backups`、`shrink_check`、`vanished`）。
- 檢查內碟與外接碟剩餘空間（低於設定的下限會拒跑）：
  `df -h / /Volumes/JCV-Projects`

### 2. 安裝設定檔（0600）與建立目的地資料夾

目的地**從每週那份 `config.json` 取同一層、換成 `jcv-backups-pd-daily`，不要手打**；裝完立刻讀回兩份設定，確認目的地、暫存、收據三個路徑都不同：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
COMMIT=$(git -C "$OPS_REPO" rev-parse origin/main)
CONF="$HOME/.config/jcv/drive-backup"
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14

git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/config.pd-daily.example.json" > /tmp/pd-daily.example.json
"$PY" -I - "$CONF/config.json" /tmp/pd-daily.example.json "$CONF/pd-daily.json" <<'PY'
import json, os, sys
from pathlib import Path

weekly_cfg = json.load(open(sys.argv[1], encoding="utf-8"))
daily_cfg = json.load(open(sys.argv[2], encoding="utf-8"))
daily_dest = str(Path(weekly_cfg["destination"]).parent / "jcv-backups-pd-daily")
daily_cfg["destination"] = daily_dest
Path(daily_dest).mkdir(parents=True, exist_ok=True)
with os.fdopen(os.open(sys.argv[3], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
    json.dump(daily_cfg, f, ensure_ascii=False, indent=2)
    f.write("\n")
print("wrote pd-daily.json ok")
PY
rm -f /tmp/pd-daily.example.json

# 讀回兩份設定，三個路徑都必須不同才往下
"$PY" -I - "$CONF/config.json" "$CONF/pd-daily.json" <<'PY'
import json, os, sys

w = json.load(open(sys.argv[1], encoding="utf-8"))
d = json.load(open(sys.argv[2], encoding="utf-8"))
for key in ("destination", "staging_dir", "receipt_path"):
    wp = os.path.realpath(os.path.expanduser(w[key]))
    dp = os.path.realpath(os.path.expanduser(d[key]))
    assert wp != dp, f"{key} collides between weekly and pd-daily"
    print(f"distinct OK: {key}")
PY
```

### 3. 乾跑，核對檔數

乾跑**只列檔名和大小，不讀內容，憑證掃描要真的跑才看得到**。PD 估值預熱會讓 `data/` 檔數在約 24,600 到 43,000 之間跳動，請**跟當天重新數的檔數比，不要寫固定參考值**：

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
CONF="$HOME/.config/jcv/drive-backup"
"$PY" -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$CONF/pd-daily.json" --dry-run > /tmp/pd-daily-dry.txt
grep -E '^(PACKAGE|TOTAL)' /tmp/pd-daily-dry.txt
echo "當天 data/ 檔案數：" && find /Volumes/JCV-Projects/runtime/portfolio-dashboard/data \( -type f -o -type l \) | wc -l
echo "當天 logs/ 非 .log 檔案數：" && find /Volumes/JCV-Projects/runtime/portfolio-dashboard/logs \( -type f -o -type l \) ! -name '*.log' | wc -l
rm -f /tmp/pd-daily-dry.txt
```

### 4. 手動跑第一次並檢查收據

掃到像憑證的檔會被安靜略過，整份照樣算 `ok: true`，所以**一定要確認 `skipped_secrets` 和 `skipped_large` 都是空的**：

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
"$PY" -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/pd-daily.json"
"$PY" -I - "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
pkg = d["packages"][0]
print("ok:", d["ok"], "uploaded:", pkg["uploaded"], "backup_count:", d.get("backup_count"), "over_limit:", d.get("over_limit"))
print("skipped_secrets:", len(pkg["skipped_secrets"]), "skipped_large:", len(pkg["skipped_large"]), "vanished:", len(pkg.get("vanished", [])))
assert d["ok"] is True and pkg["uploaded"] is True and d.get("backup_count") == 1
assert pkg["skipped_secrets"] == [] and pkg["skipped_large"] == []
PY
```

### 5. 還原演練

**d. 不可以解到正式資料夾**，做完務必刪掉暫存目錄。

#### 5a. 先移除本機複本，確認 3 個檔都變 `dataless`

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
DEST=$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["destination"])' "$HOME/.config/jcv/drive-backup/pd-daily.json")
RUN=$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_dir"])' "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json")
BACKUP_DIR="$DEST/$RUN"
cat > /tmp/evict.js <<'EOF'
ObjC.import("Foundation");
function run(argv) {
  return argv.map(p => $.NSFileManager.defaultManager.evictUbiquitousItemAtURLError($.NSURL.fileURLWithPath(p), null) ? "evicted" : "failed").join("\n");
}
EOF
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -print0 | xargs -0 osascript -l JavaScript /tmp/evict.js | sort | uniq -c
sleep 5
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -exec stat -f '%Sf %z' {} \;
rm -f /tmp/evict.js
```

剛寫進去的檔本機還留著一份，不移掉的話讀到的是本機那份、不是雲端那份。若回 `failed` 或沒看到 3 個 `dataless`，改用 Finder 右鍵 →「移除下載項目」，確認 3 個都是 `dataless` 再往下。

#### 5b. 跑 `verify_restore.py`

```sh
WORK_DIR=/private/tmp/pd-daily-restore-verify
mkdir -m 700 -p "$WORK_DIR"
"$PY" -I -B /Volumes/JCV-Projects/tools/drive-backup/verify_restore.py \
  --backup-dir "$BACKUP_DIR" \
  --work-dir "$WORK_DIR" \
  --receipt "$WORK_DIR/verify-receipt.json" \
  --require-dataless
```

預期：`VERIFY OK`、`from_cloud=2/2`、`issues=0`。

#### 5c. 以正式資料夾現在的檔案清單為準逐檔比對（只印數字）

分成四類（另加一項「開始前就存在且內容不同」作檢查），最後一類 `missing_from_backup_before_start`（`*.log` 除外）一定要是 `0`，並個別列出 17 類不可重抓資料的數字：

```sh
"$PY" -I - "$BACKUP_DIR/pd-data.manifest.json" "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json" /Volumes/JCV-Projects <<'PY'
import fnmatch, hashlib, json, os, stat, sys
from datetime import datetime
from pathlib import Path

manifest_path, receipt_path, base_dir = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
started_ts = datetime.fromisoformat(receipt["started_at"].replace("Z", "+00:00")).timestamp()

backed = {}
for e in manifest["entries"]:
    backed[e["path"]] = e

def file_sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

HARD_EXCLUDES = (
    "*.env", "*.env.*", ".env*", "*oauth*", "*credential*", "*.pem", "*.key", "keys",
    "*token*.json", "*token*.txt", "*token*.env", "token", ".token*",
    "*secret*.json", "*secret*.txt", "*secret*.env", "*secret*.yaml", "*secret*.yml",
    "secret", ".secret*", ".podcast-local.json", "trial-1", "answer-side-notes",
    "node_modules", ".cache", ".tmp", "._*", ".DS_Store", "*.log",
)

def is_excluded(rel_parts):
    joined = "/".join(rel_parts).lower()
    for pat in HARD_EXCLUDES:
        pl = pat.lower()
        if ("/" in pl and fnmatch.fnmatchcase(joined, pl)) or any(fnmatch.fnmatchcase(part.lower(), pl) for part in rel_parts):
            return True
    return False

CRITICAL_ITEMS = (
    "holdings.json",
    "holdings-backup",
    "portfolio-snapshots",
    "holdings-evidence",
    "analysis-history",
    "persistent-state-backup",
    "shared-knowledge",
    "strategy-brain.json",
    "events.json",
    "research",
    "tracked-stocks",
    "tdcc-large-holder",
    "news-feed",
    "target-prices",
    "analyst-reports",
    "daily-events",
    "snapshot",
)
DATA_PREFIX = "runtime/portfolio-dashboard/data/"
critical_live = {c: 0 for c in CRITICAL_ITEMS}
critical_backed = {c: 0 for c in CRITICAL_ITEMS}

def match_critical(rel_str: str):
    if not rel_str.startswith(DATA_PREFIX):
        return None
    sub = rel_str[len(DATA_PREFIX):]
    top = sub.split("/", 1)[0]
    if top in critical_live:
        return top
    if top.startswith("analysis-history"):
        return "analysis-history"
    if top.startswith("research"):
        return "research"
    return None

for rel_str in backed:
    cat = match_critical(rel_str)
    if cat is not None:
        critical_backed[cat] += 1

live_paths = set()
same = 0
modified_or_new_after_start = 0
missing_from_backup_before_start = 0
mismatch_before_start = 0

for rel_root in ("runtime/portfolio-dashboard/data", "runtime/portfolio-dashboard/logs"):
    root_path = base_dir / rel_root
    if not root_path.exists():
        continue
    for cur, dirs, files in os.walk(root_path, followlinks=False):
        rrel = Path(cur).relative_to(base_dir).parts
        dirs[:] = [d for d in sorted(dirs) if not is_excluded(rrel + (d,)) and not os.path.islink(os.path.join(cur, d))]
        for fn in sorted(files):
            parts = rrel + (fn,)
            if is_excluded(parts):
                continue
            rel_str = "/".join(parts)
            fp = base_dir / rel_str
            try:
                st = fp.lstat()
            except FileNotFoundError:
                continue
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                continue
            live_paths.add(rel_str)
            cat = match_critical(rel_str)
            if cat is not None:
                critical_live[cat] += 1
            after_start = st.st_mtime >= started_ts
            entry = backed.get(rel_str)
            if entry is None:
                if after_start:
                    modified_or_new_after_start += 1
                else:
                    missing_from_backup_before_start += 1
                continue
            if stat.S_ISLNK(st.st_mode):
                ok = entry.get("type") == "symlink" and os.readlink(fp) == entry.get("linkname")
            else:
                ok = entry.get("type") == "file" and st.st_size == entry.get("size") and file_sha256(fp) == entry.get("sha256")
            if ok:
                same += 1
            elif after_start:
                modified_or_new_after_start += 1
            else:
                mismatch_before_start += 1

in_backup_only = len(set(backed) - live_paths)
print(f"same={same}")
print(f"modified_or_new_after_start={modified_or_new_after_start}")
print(f"in_backup_only={in_backup_only}")
print(f"missing_from_backup_before_start={missing_from_backup_before_start}")
print(f"mismatch_before_start={mismatch_before_start}")
for c in CRITICAL_ITEMS:
    print(f"critical {c}: live={critical_live[c]} backed={critical_backed[c]}")
sys.exit(0 if missing_from_backup_before_start == 0 and mismatch_before_start == 0 else 1)
PY
```

#### 5d. 清理還原暫存（絕不解到正式資料夾）

```sh
rm -rf /private/tmp/pd-daily-restore-verify
```

### 6. 安裝每天 03:30 排程並讀回時間

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
COMMIT=$(git -C "$OPS_REPO" rev-parse origin/main)
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/local.jcv.drive-backup-pd-daily.plist" > "$HOME/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist"
plutil -lint "$HOME/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist"
launchctl print "gui/$(id -u)/local.jcv.drive-backup-pd-daily" | grep -E '^\s*(state|program|runs) =|"(Weekday|Hour|Minute)"'
```

預期：`Hour = 3`、`Minute = 30`、沒有 `Weekday`。第二天 03:30 之後讀回 `$HOME/Library/Logs/jcv-drive-backup/pd-daily.json`，確認時間是新的且 `ok: true`。

### 7. 平常怎麼用

- **PD 換版前**：03:30 那份到晚上已經舊了 16 小時以上，請先用同一個指令手動多跑一次（**週三、週五 13:00–22:00 會拒跑，要提早**），並把這一份抓回來驗過再動手。
- **超過 60 份通知（第 61 份起）**：程式不會自己刪舊備份。由本人決定要刪哪幾份後手動刪除；`-FAILED` 資料夾程式也不會刪、不算進份數，清舊備份時一起看。刪掉的檔會在雲端垃圾桶再占 30 天；巡檢要等隔天 03:30 那次跑完才會恢復正常。
- **失敗訊息是 `shrunk >20% in bytes`**：巡檢寫「最近一次備份失敗：pd-data」時，先看收據的 `error`。若是 `shrunk >20% in bytes`，先問 PD 那邊是不是清過大檔（目前有一個檔就占全部大小的四成），確定正常後才手動加 `--accept-shrink pd-data` 跑一次；不處理的話每天都會失敗。
- **真的要救資料時**：停 PD 的服務和排程 → 現在的 `data/` 改名留著 → 還原的放進去、權限改回 `0700` → 啟動 → 跑健康檢查（細節由 t8 跟 asst-pd 補）。

### 8. 退回

```sh
launchctl bootout "gui/$(id -u)/local.jcv.drive-backup-pd-daily"
rm -f "$HOME/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist"
rm -f "$HOME/.config/jcv/drive-backup/pd-daily.json"
# 退回後要讓巡檢回到「不適用（尚未安裝）」，收據檔也要移走，否則會一直報過期
mv "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json" "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json.stopped-$(date +%F)"
```

已經上傳的雲端備份資料夾留著，不要刪。

### 9. 對現有巡檢的影響

裝好之後，`ops_prod_check.py` 的 `prod-schedule-paths` 與 `manual-installs`（JO-56）都不受影響：新 plist 只指向 `runtime/` 與 `~/.config/`，每天與每週共用同一支 `current/drive_backup.py`，且 plist 與設定檔本來就不列入人工安裝比對。
