# 外接碟每週備份到 Google 雲端硬碟（DEPLOY.md）

本工具把外接碟重要資料與三個 `live-edit` 程式庫打包核對後，放到 Google 雲端硬碟桌面版資料夾，並等待上傳完成。
目前只交付程式與範本，**不要自動安裝排程**；第一次由 HA 在 12/26 手動跑過、確認上傳完成並能還原後，才裝每週日排程。

## 一、安裝程式與正式機設定（先不裝排程）

1. 在 mac-mini 確認 `jcv-ops` 已合併，更新遠端參考並取得 `origin/main` 的 commit SHA（**直接從 commit 匯出檔案，不要從開發工作目錄複製**，避免混入未提交改動）：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
git -C "$OPS_REPO" fetch --quiet origin main &&
COMMIT=$(git -C "$OPS_REPO" rev-parse origin/main) &&
: "${COMMIT:?}" &&
echo "$COMMIT"
```

2. 建立版本目錄、日誌目錄、設定目錄與雲端目的地資料夾（把 `<USER>`、`<ACCOUNT>` 換成實際路徑；**程式不會自動建立目的地資料夾**，少了這一步會在 preflight 拒跑）：

```sh
DEST_DIR="/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups"
: "${COMMIT:?}" "${DEST_DIR:?}" &&
mkdir -p "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT" "$HOME/Library/Logs/jcv-drive-backup" "$HOME/.config/jcv/drive-backup" "$DEST_DIR"
```

3. 從 `$COMMIT` 取出主程式、`compare_live.py` 與設定範本，安裝到版本目錄並切換 `current` 捷徑：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
: "${COMMIT:?}" &&
REL="/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT" &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/drive_backup.py" > "$REL/drive_backup.py" &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/compare_live.py" > "$REL/compare_live.py" &&
chmod 0755 "$REL/drive_backup.py" "$REL/compare_live.py" &&
ln -sfn "$REL" /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/config.example.json" > "$HOME/.config/jcv/drive-backup/config.json" &&
chmod 0600 "$HOME/.config/jcv/drive-backup/config.json"
```

4. 編輯 `$HOME/.config/jcv/drive-backup/config.json`，把 `destination` 改成實際的 Google 雲端硬碟桌面版資料夾路徑，並確認權限維持 `0600`：

```sh
chmod 600 "$HOME/.config/jcv/drive-backup/config.json"
```

5. 先確認空間（程式只在開跑時檢查一次：每週內碟可用 > 20 GiB、外接碟 > 10 GiB）：

```sh
df -h / /Volumes/JCV-Projects
```

- **雲端與內碟空間估算**：乾跑 `TOTAL` 的壓縮前大小就是單次備份上限；雲端方案請抓**單次上限的 10 倍，至少 100 GB**（涵蓋保留 4 份、上傳中 1 份，以及刪掉的舊份在雲端垃圾桶再占 30 天）。寫進雲端資料夾的檔案在移掉本機複本（`dataless`）之前會先占**內碟**，請預留單次上傳量以上的內碟可用空間。

### 只換程式（不碰設定檔）

12/26 之後要升級 `drive_backup.py`（含 `compare_live.py`）時，**只執行下面這段，不要重跑上面第 3 步**，免得用範本蓋掉正式的 `config.json` 或 `pd-daily.json`（含實際目的地與調過的 `upload_timeout_sec`）：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
git -C "$OPS_REPO" fetch --quiet origin main &&
COMMIT=$(git -C "$OPS_REPO" rev-parse origin/main) &&
: "${COMMIT:?}" &&
REL="/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$COMMIT" &&
mkdir -p "$REL" &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/drive_backup.py" > "$REL/drive_backup.py" &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/compare_live.py" > "$REL/compare_live.py" &&
chmod 0755 "$REL/drive_backup.py" "$REL/compare_live.py" &&
ln -sfn "$REL" /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current &&
readlink /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current
```

## 二、第一次手動跑與上傳實測清單（12/26 由 HA 執行）

1. 確認目前不是週三或週五 13:00 到 22:00（台北時間）。
2. 先跑乾跑，核對每包檔數與大小，不寫任何檔案：

```sh
/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/config.json" --dry-run
```

（備註：`tools/briefs` 已獨立為 `briefs` 包，只收文字／程式檔並排除 `*proof*`、`*minimal*`、`*replay*`、`*rehearsal*`、`worktree*`，`briefs` 設 `max_file_mib: 20`、`prod-records` 設 `max_file_mib: 64` 且排除 `*.mp3`、`*.wav`、`*.m4a`、`*.mp4`；超過上限的檔案記在 `skipped_large`，符合常見憑證格式的文字檔記在 `skipped_secrets` 且不寫入內容，二進位檔不掃並計入 `not_scanned`。**乾跑後 `skipped_large` 必須是 `0` 才裝排程**，不是 `0` 就逐個決定排除或調高上限；並請一併檢查 `prod-records`、`live-state` 的 `[excluded]` 清單有沒有不該排除的（固定規則會排除檔名含 `oauth` 的做單，這是已知的）。硬排除規則與設定檔 `exclude` 命中的路徑會列在該包 `.manifest.json` 的 `excluded`；**有設 `include` 的包（如 `briefs`），副檔名不在清單裡的檔是直接跳過、不會寫進 `excluded`**。有設 `must_include` 的包（如 `pd-data` 要求 `holdings.json`），清單裡任何一個檔沒收到都會讓整包失敗並標明原因（不存在／被排除／像憑證／太大／途中消失）。備份途中消失的來源檔案或子資料夾會記在該包 manifest 與收據的 `vanished`，乾跑也會印出 `vanished=N`；`paths` 列的來源本身是捷徑、途中不見、被換成新資料夾，或遇到權限錯誤仍照舊整包失敗。）

3. 確認本次要使用的 Google 雲端硬碟桌面版資料夾路徑正確且已登入。
4. 確認清單無誤後，執行第一次正式手動備份（每次執行建立獨立資料夾 `YYYY-MM-DD-HHMMSS/`；失敗時改名為 `YYYY-MM-DD-HHMMSS-FAILED`，待下一次全部成功且 `keep_backups` 不是 `null` 後自動清理）：

```sh
/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/config.json"
```

（若某包因正常清理導致檔數或位元組比上次成功少超過 20%，程式會拒絕並列出前後數字；有設 `"shrink_check": "bytes"` 的包只比位元組。確認無誤後才加 `--accept-shrink <包名>` 重跑。）

5. 實測觀察 Google 雲端硬碟剛複製完（上傳中）與傳完時的差異（**之前因唯讀原則未實測寫入**）：
   - 剛複製完、尚未傳完時，查並記錄 `xattr -p com.google.drivefs.item-id#S <檔案>` 是否缺漏或回傳暫存前綴（如 `local-...`）。
   - 剛複製完、尚未傳完時，查並記錄 `fileproviderctl evaluate <檔案>` 是否出現 `isUploaded = 0` 或 `isUploading = 1`。
   - 等雲端傳完後，再查並記錄一次確認 `com.google.drivefs.item-id#S` 為正式 ID，且 `isUploaded = 1`、`isUploading = 0`、`hasUnresolvedConflicts = 0`。
   - 如果實測發現 Google 雲端硬碟桌面版的狀態欄位與預期不同，先記下來回報修正，再啟用每週排程。
6. 檢查收據是否寫入且 `"ok": true`、每包 `"uploaded": true`：

```sh
cat "$HOME/Library/Logs/jcv-drive-backup/last.json"
```

（提醒：**第一次跑，以及加減一包之後的第一次**，沒有相同包名組合的前一次收據可以自動比對，請人工核對每包檔數。目前共 **10 包**，**檔數、大小以當天乾跑為準，記在當次的安裝單**。兩個空間算法：乾跑 `TOTAL` 的壓縮前大小就是單次上限；雲端空間抓單次上限的 10 倍，至少 100 GB。）

| 包名 | 內容說明 |
| --- | --- |
| strategy-brain | 策略大腦資料（`runtime/strategy-brain`） |
| podcast | Podcast 資料（`runtime/jcv-podcast/podcast`） |
| tools-records | 交接紀錄與研究紀錄（`tools/handoff`、`tools/research-step1`、`tools/WORKFLOW.md`） |
| briefs | 施工單文字／程式檔（`tools/briefs`，`max_file_mib: 20`） |
| pd-data | PD 正式資料與稽核紀錄（`runtime/portfolio-dashboard/data`、`logs` 排除 `*.log`） |
| market-data | 行情資料（`runtime/market-data`） |
| imap | IMAP 資料與帳本（`runtime/imap-producer/data`，含 `prediction-ledger`） |
| live-edit | 三個 `live-edit` Git 程式庫 bundle |
| prod-records | 正式操作與收件紀錄（`tools/prod-requests`、`tools/HA-inbox`，排除影音壓縮圖片、`max_file_mib: 64`） |
| live-state | `live-edit` 課程狀態／核可圖資與 Podcast 執行設定（8 條路徑） |

7. 用獨立小測試（另一個 `Label`、另一個目的地、另一個收據、獨立 log，且移除排程時間）驗證排程環境讀得到外接碟、也寫得進雲端硬碟。

> **macOS 權限提醒**：
> - 由 launchd 啟動的 `python3.14` 第一次存取 Google 雲端硬碟資料夾時，螢幕會跳出「允許」視窗，要本人在 mac-mini 螢幕前（或遠端畫面）按「允許」。
> - 沒有人按的話，12/26 實測視窗約 3 到 14 分鐘就會被系統中斷，錯誤為 `InterruptedError: [Errno 4] Interrupted system call`。這是**等不到人**，不是被拒絕；重跑一次就會再跳。
> - **以後換 Python 版本或換 Python 路徑時，可能會再跳一次。** 半夜 03:30 沒有人按，那天的備份就會失敗；換完 Python 後，要趁本人在的時候先照本步驟（步驟 7）跑一次排程小測試，看到 `"ok": true` 才算換完。
> - 若先前誤按「不允許」，請到「系統設定 → 隱私權與安全性 → 檔案與檔案夾」重新打開權限。

步驟 7a：建立 `jcv-backups-smoke` 資料夾（把 `<USER>`、`<ACCOUNT>` 換成實際路徑）並寫入小測試設定檔（權限 `0600`）：

```sh
SMOKE_DEST="/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups-smoke"
: "${SMOKE_DEST:?}" &&
mkdir -p "$SMOKE_DEST" &&
cat > "$HOME/.config/jcv/drive-backup/smoke-config.json" <<'JSON' &&
{
  "destination": "/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups-smoke",
  "staging_dir": "/Volumes/JCV-Projects/cache/drive-backup-smoke",
  "receipt_path": "~/Library/Logs/jcv-drive-backup/smoke-last.json",
  "internal_disk_path": "/",
  "external_disk_path": "/Volumes/JCV-Projects",
  "min_internal_gib": 20,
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

步驟 7b：從 `current` 指到的版本取出 plist 成獨立測試副本，修改 `Label`、`--config`、獨立 log，並移除 `StartCalendarInterval`（避免忘記卸載時每週多跑一次，且避免與正式 log 混在一起），檢查格式後載入觸發：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
CUR=$(readlink /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current)
COMMIT=$(basename "$CUR")
: "${CUR:?}" "${COMMIT:?}" &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/local.jcv.drive-backup.plist" > "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" &&
/usr/bin/python3 -I - "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" "$HOME/.config/jcv/drive-backup/smoke-config.json" "$HOME/Library/Logs/jcv-drive-backup" <<'PY' &&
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
plutil -lint "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" &&
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" &&
launchctl kickstart -k "gui/$(id -u)/local.jcv.drive-backup-smoke"
```

步驟 7c：查看測試收據（若遲遲沒有收據且 `smoke.err.log` 是空的，多半是在等本人按權限視窗），確認 `"ok": true` 且 `"uploaded": true` 後卸載並刪除測試檔案：

```sh
cat "$HOME/Library/Logs/jcv-drive-backup/smoke-last.json"
```

```sh
SMOKE_DEST="/Users/<USER>/Library/CloudStorage/GoogleDrive-<ACCOUNT>/我的雲端硬碟/jcv-backups-smoke"
: "${SMOKE_DEST:?}" &&
launchctl bootout "gui/$(id -u)/local.jcv.drive-backup-smoke"
rm -f "$HOME/Library/LaunchAgents/local.jcv.drive-backup-smoke.plist" "$HOME/.config/jcv/drive-backup/smoke-config.json" "$HOME/Library/Logs/jcv-drive-backup/smoke-last.json" "$HOME/Library/Logs/jcv-drive-backup/smoke.log" "$HOME/Library/Logs/jcv-drive-backup/smoke.err.log"
rm -rf "${SMOKE_DEST:?}" /Volumes/JCV-Projects/cache/drive-backup-smoke
```

8. 把**每一包**都從雲端硬碟下載回來（**先移掉本機複本、確認 `dataless` 後再讀**，否則讀到的是本機快取而非雲端；做法見「四、還原步驟」），解開並逐檔比對 `.manifest.json`（含三個 `.bundle` 各自的 `git clone` 還原驗證）。

## 備份行為說明

- **空資料夾不保留**：打包只收檔案與符號連結，還原後不會出現空的子目錄。
- **硬連結會還原成兩份**：同一 inode 的硬連結會各自存成獨立檔案，還原後成為兩份。
- **還原方式**：使用 `tar -xzf` 解開 `tar.gz`。
- **`git bundle` 範圍**：`live-edit` 包收的是三個程式庫的完整 Git 歷史，**不套用**檔名排除規則與憑證內容掃描。
- **`vanished` 欄位**：打包途中消失的來源檔案或子資料夾會記在該包 manifest 與收據的 `vanished` 清單，不影響整次成功；但 `paths` 列的來源本身不見或目錄編號改變會整包失敗。

## 三、安裝每週日 09:00 自動排程（bootstrap 須在 kickstart 之前）

從 `current` 指到的版本取出 plist、檢查格式，通過才載入並讀回（之後每週日 09:00 會自動執行）：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
CUR=$(readlink /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current)
COMMIT=$(basename "$CUR")
: "${CUR:?}" "${COMMIT:?}" &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/local.jcv.drive-backup.plist" > "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist" &&
plutil -lint "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist" &&
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist" &&
launchctl print "gui/$(id -u)/local.jcv.drive-backup" | head -n 20
```

## 四、還原步驟

1. 先把要驗證的備份檔從本機移掉，確認變成 `dataless`（只讀雲端，不讀本機快取；本機這版 `fileproviderctl` 沒有移除下載的指令）：

```sh
BACKUP_DIR="<雲端目的地>/<日期>"
: "${BACKUP_DIR:?}" &&
cat > /tmp/evict.js <<'EOF' &&
ObjC.import("Foundation");
function run(argv) {
  return argv.map(p => $.NSFileManager.defaultManager.evictUbiquitousItemAtURLError($.NSURL.fileURLWithPath(p), null) ? "evicted" : "failed").join("\n");
}
EOF
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -print0 | xargs -0 osascript -l JavaScript /tmp/evict.js | sort | uniq -c &&
sleep 5 &&
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -exec stat -f '%Sf %z' {} \;
rm -f /tmp/evict.js
```

若回 `failed` 或沒看到 `dataless`，改用 Finder 打開該資料夾、右鍵 →「移除下載項目」，再確認每個檔都帶 `dataless`。

2. 建一個乾淨的還原暫存目錄（避免覆蓋現役資料），解開某一包 `tar.gz`（把 `<包名>` 換成要還原的）：

```sh
RESTORE_DIR=/Volumes/JCV-Projects/tmp/restore-check
BACKUP_DIR="<雲端目的地>/<日期>"
PKG="<包名>"
: "${RESTORE_DIR:?}" "${BACKUP_DIR:?}" "${PKG:?}" &&
mkdir -p "$RESTORE_DIR" &&
tar -xzf "$BACKUP_DIR/$PKG.tar.gz" -C "$RESTORE_DIR"
```

3. 用 Python 對照 `<包名>.manifest.json` 逐檔核對大小、SHA-256 與符號連結目標（確認跟清單完全一致）。
4. 驗證 `live-edit` 的某一個 Git 程式庫 bundle（**`git bundle verify` 必須在 Git repo 裡執行**，否則會回結束碼 1「需要版本庫驗證套件包」），並從 bundle 還原副本：

```sh
RESTORE_DIR=/Volumes/JCV-Projects/tmp/restore-check
BACKUP_DIR="<雲端目的地>/<日期>"
BUNDLE="<bundle檔名>.bundle"
REPO_NAME="<repo名稱>"
: "${RESTORE_DIR:?}" "${BACKUP_DIR:?}" "${BUNDLE:?}" "${REPO_NAME:?}" &&
git init --bare "$RESTORE_DIR/verify-repo.git" &&
git -C "$RESTORE_DIR/verify-repo.git" bundle verify "$BACKUP_DIR/$BUNDLE" &&
git clone "$BACKUP_DIR/$BUNDLE" "$RESTORE_DIR/$REPO_NAME"
```

5. 人工比對還原內容無誤後，再把需要救回的檔案搬回正式位置，最後刪掉暫存目錄：

```sh
RESTORE_DIR=/Volumes/JCV-Projects/tmp/restore-check
: "${RESTORE_DIR:?}" &&
rm -rf "${RESTORE_DIR:?}"
```

## 五、退回與停用

1. 停用並卸載每週日排程、移除排程檔：

```sh
launchctl bootout "gui/$(id -u)/local.jcv.drive-backup"
rm -f "$HOME/Library/LaunchAgents/local.jcv.drive-backup.plist"
```

2. 若只是程式版本有問題，把 `current` 捷徑指回前一個已驗證的版本目錄：

```sh
OLD_SHA="<舊SHA>"
: "${OLD_SHA:?}" &&
ln -sfn "/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/releases/$OLD_SHA" /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current
```

3. 雲端硬碟裡既有的 `<日期>/` 備份資料夾一律保留，確認安全前不要刪除。
4. **若不打算再跑，收據檔也要移走或改名**，否則 `ops_prod_check.py` 會在 8 天後持續報「超過 8 天未成功備份」；移走後才會回到「不適用（尚未安裝）」：

```sh
mv "$HOME/Library/Logs/jcv-drive-backup/last.json" "$HOME/Library/Logs/jcv-drive-backup/last.json.stopped-$(date +%F)"
```

## 六、PD 每天 03:30

**全部保留，超過 60 份才通知（第 61 份起巡檢告警），程式不自動刪除任何舊備份或 `-FAILED` 資料夾。** 每天和每週使用不同的目的地、暫存、收據與 log，避免每週成功時清掉每天留下的 `-FAILED`、也避免兩份互清暫存。

### 1. 前提檢查

- 每週那份已經手動跑過第一次，且確認上傳與還原都成功。沒有就停。
- 確認 `/Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current` 已更新到含 JO-57 改動的版本（含 `drive_backup.py` 與 `compare_live.py`）。若還沒更新，請先照第一節的「**只換程式（不碰設定檔）**」升級，不要重跑覆蓋 `config.json`。
- 檢查內碟與外接碟剩餘空間（每天這份門檻為 `min_internal_gib: 3`、`min_external_gib: 2`，低於會拒跑）：

```sh
df -h / /Volumes/JCV-Projects
```

### 2. 安裝設定檔（0600）與建立目的地資料夾

範本從 `current` 指到的版本取出（確保與目前執行的程式一致）。目的地**從每週那份 `config.json` 取同一層、換成 `jcv-backups-pd-daily`，不要手打**；寫入成功後立刻讀回兩份設定，把兩份的 `destination` 與 `staging_dir` 四個路徑兩兩比對（不可相同或互為上下層，大小寫不敏感），並確認 `receipt_path` 不同：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
CUR=$(readlink /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current)
COMMIT=$(basename "$CUR")
CONF="$HOME/.config/jcv/drive-backup"
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
: "${CUR:?}" "${COMMIT:?}" "${CONF:?}" &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/config.pd-daily.example.json" > /tmp/pd-daily.example.json &&
"$PY" -I - "$CONF/config.json" /tmp/pd-daily.example.json "$CONF/pd-daily.json" <<'PY' &&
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
"$PY" -I - "$CONF/config.json" "$CONF/pd-daily.json" <<'PY'
import json, os, sys

w = json.load(open(sys.argv[1], encoding="utf-8"))
d = json.load(open(sys.argv[2], encoding="utf-8"))
def norm(p):
    return os.path.realpath(os.path.expanduser(p)).casefold()
def overlaps(a, b):
    try:
        common = os.path.commonpath([a, b])
    except ValueError:
        return False
    return common == a or common == b
four = [
    ("weekly.destination", norm(w["destination"])),
    ("weekly.staging_dir", norm(w["staging_dir"])),
    ("daily.destination", norm(d["destination"])),
    ("daily.staging_dir", norm(d["staging_dir"])),
]
for i in range(len(four)):
    for j in range(i + 1, len(four)):
        assert not overlaps(four[i][1], four[j][1]), f"{four[i][0]} overlaps {four[j][0]}"
assert norm(w["receipt_path"]) != norm(d["receipt_path"]), "receipt_path collides"
print("all 4 dest/staging paths and receipt_path are distinct OK")
PY
rm -f /tmp/pd-daily.example.json
```

### 3. 乾跑，核對檔數

乾跑**只列檔名和大小，不讀內容，憑證掃描要真的跑才看得到**。PD 估值預熱會讓 `data/` 檔數在約 24,600 到 43,000 之間跳動，請**跟當天重新數的檔數比，不要寫固定參考值**：

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
CONF="$HOME/.config/jcv/drive-backup"
"$PY" -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$CONF/pd-daily.json" --dry-run > /tmp/pd-daily-dry.txt &&
grep -E '^(PACKAGE|TOTAL)' /tmp/pd-daily-dry.txt &&
echo "當天 data/ 檔案數：" && find /Volumes/JCV-Projects/runtime/portfolio-dashboard/data \( -type f -o -type l \) | wc -l &&
echo "當天 logs/ 非 .log 檔案數：" && find /Volumes/JCV-Projects/runtime/portfolio-dashboard/logs \( -type f -o -type l \) ! -name '*.log' | wc -l
rm -f /tmp/pd-daily-dry.txt
```

### 4. 手動跑第一次並檢查收據

掃到像憑證的檔會被安靜略過，整份照樣算 `ok: true`，所以**一定要確認 `skipped_secrets` 和 `skipped_large` 都是空的**；同時記下開跑前時間並確認收據是這次寫出來的（避免撞到禁止時段或鎖忙而誤讀舊收據）：

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
BEFORE_TS=$(date +%s)
"$PY" -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/pd-daily.json" &&
"$PY" -I - "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json" "$BEFORE_TS" <<'PY'
import json, sys
from datetime import datetime
d = json.load(open(sys.argv[1], encoding="utf-8"))
before_ts = int(sys.argv[2])
started_ts = datetime.fromisoformat(d["started_at"].replace("Z", "+00:00")).timestamp()
pkg = d["packages"][0]
print("ok:", d["ok"], "uploaded:", pkg["uploaded"], "backup_count:", d.get("backup_count"), "over_limit:", d.get("over_limit"))
print("skipped_secrets:", len(pkg["skipped_secrets"]), "skipped_large:", len(pkg["skipped_large"]), "vanished:", len(pkg.get("vanished", [])))
assert started_ts >= before_ts - 2, "receipt is stale (not from this run)"
assert d["ok"] is True and pkg["uploaded"] is True and (d.get("backup_count") or 0) >= 1
assert pkg["skipped_secrets"] == [] and pkg["skipped_large"] == []
PY
```

### 5. 還原演練

**d. 不可以解到正式資料夾**，做完務必刪掉暫存目錄。

#### 5a. 備份完成後馬上用 `compare_live.py` 跟正式資料夾逐檔比對（只印數字）

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
DEST=$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["destination"])' "$HOME/.config/jcv/drive-backup/pd-daily.json")
RUN=$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_dir"])' "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json")
: "${DEST:?}" "${RUN:?}" &&
"$PY" -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/compare_live.py --manifest "$DEST/$RUN/pd-data.manifest.json" --receipt "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json" --base /Volumes/JCV-Projects
```

- 怎麼看結果：最後一行要印 `PASS`（結束碼 `0`）。若印 `FAIL: 原因`（結束碼 `1`），會分開列出原因（收據未成功／`uploaded` 不是 `true`／來源不存在／走訪出錯／關鍵類消失／`same == 0`／`skipped_large`／`skipped_secrets`／`vanished_still_live`／`vanished_critical`／`missing_before_start`／`mismatch_before_start`／某關鍵類 `live=0`／「關鍵類有新檔或改過，再備份一次再比」）。
- 若 `new_after_start` 不是 `0`，加 `--show-paths` 再跑一次看一眼，確認都是剛產出的檔才算過。平常不加 `--show-paths` 只印數字。

#### 5b. 移除本機複本，確認 3 個檔都變 `dataless`

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
DEST=$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["destination"])' "$HOME/.config/jcv/drive-backup/pd-daily.json")
RUN=$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_dir"])' "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json")
: "${DEST:?}" "${RUN:?}" &&
BACKUP_DIR="$DEST/$RUN" &&
cat > /tmp/evict.js <<'EOF' &&
ObjC.import("Foundation");
function run(argv) {
  return argv.map(p => $.NSFileManager.defaultManager.evictUbiquitousItemAtURLError($.NSURL.fileURLWithPath(p), null) ? "evicted" : "failed").join("\n");
}
EOF
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -print0 | xargs -0 osascript -l JavaScript /tmp/evict.js | sort | uniq -c &&
sleep 5 &&
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -exec stat -f '%Sf %z' {} \;
rm -f /tmp/evict.js
```

剛寫進去的檔本機還留著一份，不移掉的話讀到的是本機那份、不是雲端那份。若回 `failed` 或沒看到 3 個 `dataless`，改用 Finder 右鍵 →「移除下載項目」，確認 3 個都是 `dataless` 再往下。

#### 5c. 跑 `verify_restore.py`

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
DEST=$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["destination"])' "$HOME/.config/jcv/drive-backup/pd-daily.json")
RUN=$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_dir"])' "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json")
: "${DEST:?}" "${RUN:?}" &&
BACKUP_DIR="$DEST/$RUN" &&
WORK_DIR=/private/tmp/pd-daily-restore-verify &&
mkdir -m 700 -p "$WORK_DIR" &&
"$PY" -I -B /Volumes/JCV-Projects/tools/drive-backup/verify_restore.py --backup-dir "$BACKUP_DIR" --work-dir "$WORK_DIR" --receipt "$WORK_DIR/verify-receipt.json" --require-dataless
```

預期：`VERIFY OK`、`from_cloud=2/2`、`issues=0`。

#### 5d. 清理還原暫存（絕不解到正式資料夾）

```sh
WORK_DIR=/private/tmp/pd-daily-restore-verify
: "${WORK_DIR:?}" &&
rm -rf "${WORK_DIR:?}"
```

### 6. 安裝每天 03:30 排程並讀回時間

plist 同樣從 `current` 指到的版本取出，`plutil -lint` 通過才執行 `launchctl bootstrap`：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
CUR=$(readlink /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current)
COMMIT=$(basename "$CUR")
: "${CUR:?}" "${COMMIT:?}" &&
git -C "$OPS_REPO" show "$COMMIT:macmini/drive-backup/local.jcv.drive-backup-pd-daily.plist" > "$HOME/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist" &&
plutil -lint "$HOME/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist" &&
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist" &&
launchctl print "gui/$(id -u)/local.jcv.drive-backup-pd-daily" | grep -E '^\s*(state|program|runs) =|"(Weekday|Hour|Minute)"'
```

預期會看到（沒有 `"Weekday"`）：

```text
"Hour" => 3
"Minute" => 30
```

第二天 03:30 之後讀回 `$HOME/Library/Logs/jcv-drive-backup/pd-daily.json`，確認時間是新的且 `ok: true`。

### 7. 平常怎麼用

- **PD 換版前**：03:30 那份到晚上已經舊了 16 小時以上，請先用下面指令手動多跑一次（**週三、週五 13:00–22:00 會拒跑，要提早**），確認收據時間晚於開跑前再跑 5a–5d 驗過才動手：

```sh
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
BEFORE_TS=$(date +%s)
"$PY" -I -B /Volumes/JCV-Projects/runtime/jcv-ops/drive-backup/current/drive_backup.py --config "$HOME/.config/jcv/drive-backup/pd-daily.json" &&
"$PY" -I - "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json" "$BEFORE_TS" <<'PY'
import json, sys
from datetime import datetime
d = json.load(open(sys.argv[1], encoding="utf-8"))
before_ts = int(sys.argv[2])
started_ts = datetime.fromisoformat(d["started_at"].replace("Z", "+00:00")).timestamp()
assert started_ts >= before_ts - 2, "receipt is stale (not from this run)"
assert d["ok"] is True and d["packages"][0]["uploaded"] is True
print("fresh pd-daily backup OK:", d["run_dir"], "count=", d.get("backup_count"))
PY
```

- **超過 60 份通知（第 61 份起）**：程式不會自己刪舊備份。由本人決定要刪哪幾份後手動刪除；`-FAILED` 資料夾程式也不會刪、不算進份數，清舊備份時一起看。刪掉的檔會在雲端垃圾桶再占 30 天；巡檢要等隔天 03:30 那次跑完才會恢復正常。
- **失敗訊息是 `shrunk >20% in bytes`**：巡檢寫「最近一次備份失敗：pd-data」時，先看收據的 `error`。若是 `shrunk >20% in bytes`，先問 PD 那邊是不是清過大檔（目前有一個檔就占全部大小的四成），確定正常後才手動加 `--accept-shrink pd-data` 跑一次；不處理的話每天都會失敗。
- **真的要救資料時**：停 PD 的服務和排程 → 現在的 `data/` 改名留著 → 還原的放進去、權限改回 `0700` → 啟動 → 跑健康檢查（細節由 t8 跟 asst-pd 補）。

### 8. 退回

```sh
launchctl bootout "gui/$(id -u)/local.jcv.drive-backup-pd-daily"
rm -f "$HOME/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist"
rm -f "$HOME/.config/jcv/drive-backup/pd-daily.json"
mv "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json" "$HOME/Library/Logs/jcv-drive-backup/pd-daily.json.stopped-$(date +%F)"
```

最後一行把收據檔移走，巡檢才會回到「不適用（尚未安裝）」，否則會一直報過期。已經上傳的雲端備份資料夾留著，不要刪。

### 9. 對現有巡檢的影響

裝好之後，`ops_prod_check.py` 的 `prod-schedule-paths` 與 `manual-installs`（JO-56）都不受影響：新 plist 只指向 `runtime/` 與 `~/.config/`，每天與每週共用同一支 `current/drive_backup.py`，且 plist、設定檔與 `compare_live.py` 都不列入人工安裝比對。
