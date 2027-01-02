# mac-mini 正式機健康巡檢與 Telegram 告警部署手冊（交 HA）

**本手冊由 HA 在 mac-mini 以一般帳號 `chenkuichen` 執行，全程不動開發機、不新增 launchd 排程、不用 `sudo`、不印任何憑證值。**

## 概述與不可變版型架構（CD-1）

本巡檢工具掛在既有 `com.jiucai.mac-disk-watch`（每 900 秒執行一次）的 `cd-puller/current/pilot-wrapper.sh` 上，先執行 `prod_watch.py`（例行巡檢唯讀；台北 `04:15–05:30` 會搬移滿 14 天的放料暫存），再隔離執行 `cd_puller.py`，不新增任何 `.plist` 檔。

自 CD-1 起，`prod-watch` 採用 **不可變 release 版型＋外部本機設定分離**，納管於 repo 根目錄契約 [`deploy/cd.json`](../../deploy/cd.json)：

- **不可變程式目錄**：`/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/releases/<sha>/`（由 `current` symlink 原子指向現行核准版），僅含：
  - `prod_watch.py`
  - `produce_check.py`（逐集讀取 Podcast 產出）
  - `band_check.py`（唯讀檢查外接碟新段尾巴是否為 0）
  - `feed_offload.py`（放料暫存滿 14 天自動搬到外接碟）
  - `release.py`（`preflight` / `prepare` / `activate` / `verify`，全程僅用 `/usr/bin/python3 -I -B` 標準函式庫）
  - `config.default.json`（該版 repo 預設設定參考檔，唯讀）
  - `SHA256SUMS`（檔案完整性校驗清單）
  - `.jcv-release-manifest.json`（由 `cd_puller.py` 於自動佈署時寫入並封簽進 `SHA256SUMS`）
- **release 外本機設定**：`/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json`
  - 沿用現有位置、留在 `releases/` 外，換版與回退均**不覆寫**本機設定。
  - 若後續 repo 的 `macmini/prod-watch/config.json` 有新增監看項目，HA 可先以 `diff -u /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/config.default.json` 比對後再手動同步。
- **部署契約（`deploy/cd.json`）**：
  - Schema `jcv.cd-contract/v1`，只納管單一元件 `prod-watch`。
  - `required_checks`：`["check", "check-3.9"]`（對應 `main` 實際 check-run）。
  - `path_filters`：`["macmini/prod-watch/**"]`。
  - `blackout_windows`：`[]`（完全沿用 `cd_puller.py` 全域預設禁止窗）。
  - `manual_gate_paths`：`deploy/cd.json`、`macmini/cd-puller/**`、`macmini/mount/**`、`imap-backup/**`、`macmini/toolchains/**`。
- **唯讀巡檢項目**：
  1. **launchd 排程**：檢查 `config.json` 內 31 個正式 JCV 服務（9 個 `keep_alive` 常駐服務＋22 個 `scheduled` 定時排程）的載入狀態、`last exit code`、KeepAlive 存活（`pid` / `state`）與異常重啟次數（`runs` 增量）。常駐服務維持存活但曾有 `-15`（SIGTERM）歷史結束碼不誤報。
  2. **磁碟空間**　`/System/Volumes/Data` 和 `/Volumes/JCV-Projects` 各自檢查 `used / (used + avail)` 達 90%、剩餘空間低於 20 GiB、比上次取樣減少至少 2 GiB。另檢查 Codex 24 小時增長 >= 1 GiB 和外接 SSD 掛載狀態。部署時由 t8 將 `low_gib` 和 `drop_gib` 合併到正式設定的 `jcv-projects` 項目。SSD 低空間通知會提醒 CD 低於 10 GiB 會停。
  3. **課程網站 Gateway**：探測 `127.0.0.1:18201` 的 5 條唯讀健康路徑（含 `Host: 127.0.0.1:18201` 標頭，對應 `course-site` 預期狀態碼 200／403）。
  4. **IMAP producer 與 backup**：唯讀檢查 `/Volumes/JCV-Projects/runtime/imap-producer/data` 與 `logs/launches` 的最新 run 收據時間（超過 60 小時告警）、排程連續 `STOP`（>= 2 次告警）、`site/status.json` 是否 `stale`（`IMAP_DEADLINE_MISSED`），以及 `tw.jcv.imap-backup` 的 `last exit code`。
- **告警出口與節流**：
  - 主要出口：Telegram Bot API（讀取 `~/.config/jcv/portfolio-dashboard/portfolio-runtime.env` 內的 `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`、`TELEGRAM_ALERT_ENABLED`，**只讀鍵值不印出、不寫入日誌或狀態檔**）。
  - 次要出口：保留本機 `osascript` 桌面通知。
  - 去重與恢復：同一異常事件 **6 小時（21,600 秒）內只通報一次**，恢復正常時補發一次恢復通知；狀態檔寫在 `~/Library/Logs/jiucai-disk-watch/prod-watch-state.json`（權限 `0600`），並與既有 `samples.jsonl`／`latest.json` 相容。

---

## 既有正式機停用登入時立即巡檢

登入時 SSD 可能還沒掛好，巡檢會找不到 `current/prod_watch.py`。由 HA 在兩輪巡檢之間單獨執行本節，只把既有 plist 的 `RunAtLoad` 改為 `false`，保留每 900 秒的排程、程式路徑與環境設定。先確認巡檢和換版都已結束。

```sh
(
  set -eu
  LABEL=com.jiucai.mac-disk-watch
  DOMAIN="gui/$(id -u)"
  PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
  launchctl print "$DOMAIN/$LABEL" | grep -Eq '^[[:space:]]*state = (not running|waiting)$' ||
    { echo "請先確認服務已載入且未執行"; exit 1; }
  BACKUPS="$HOME/Library/Logs/jiucai-disk-watch/plist-backups"
  mkdir -p "$BACKUPS"
  SAVE=$(mktemp -d "$BACKUPS/pre-runatload.XXXXXX")
  cp -p "$PLIST" "$SAVE/$LABEL.plist"
  echo "備份 $SAVE/$LABEL.plist"
  test "$(plutil -extract StartInterval raw "$PLIST")" = 900
  plutil -replace RunAtLoad -bool false "$PLIST"
  plutil -lint "$PLIST"
  if ! launchctl bootout "$DOMAIN/$LABEL"; then
    if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
      echo "原服務仍載入，請先排查 bootout 失敗原因"
      exit 1
    fi
  fi
  launchctl bootstrap "$DOMAIN" "$PLIST"
  plutil -extract RunAtLoad raw "$PLIST"
  plutil -extract StartInterval raw "$PLIST"
  launchctl print "$DOMAIN/$LABEL" | grep -E 'state =|runs =|run interval =|properties ='
)
```

讀回應依序為 `false`、`900`。確認服務已載入，沒有 `runatload` 屬性。等下一輪排程後確認 `~/Library/Logs/jiucai-disk-watch/latest.json` 已更新、`last exit code = 0`。若套用失敗，用 `cp -p` 將上方印出的備份還原至原 plist，通過 `plutil -lint` 後，已載入的服務先 `bootout`，再 `bootstrap` 並讀回。

---

## 前置唯讀檢查（不印密鑰值）

在 mac-mini 一般帳號 `chenkuichen` 終端機執行：

```sh
test "$(id -un)" = chenkuichen && echo USER_OK
/usr/bin/python3 --version
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
ENV_FILE="$HOME/.config/jcv/portfolio-dashboard/portfolio-runtime.env"
stat -f '%Su %Sp %N' "$ENV_FILE"
grep -E '^(export[[:space:]]+)?(TELEGRAM_ALERT_ENABLED|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID)=' "$ENV_FILE" | cut -d= -f1
ls -la "$RUNTIME_ROOT/config.json" /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/pilot-wrapper.sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/validate_contract.py \
  "$OPS_REPO/deploy/cd.json" \
  --registry /Volumes/JCV-Projects/runtime/_cd/registry.json \
  --check-fs --json
plutil -p "$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
```

確認全部符合再往下：
1. `/usr/bin/python3` 為 `3.9` 或以上。
2. `portfolio-runtime.env` 擁有者為 `chenkuichen`、權限 `0600`，且只核對三個鍵名存在（**禁止印出 `.env` 內容或任何密鑰值**）。
3. `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json` 與 `cd-puller/current/pilot-wrapper.sh` 存在。
4. `validate_contract.py` 回傳 `"ok": true, "errors": []`。
5. `com.jiucai.mac-disk-watch.plist` 目前 `ProgramArguments` 指向 `cd-puller/current/pilot-wrapper.sh` 且 `CD_DRY_RUN` 為 `"1"`。

---

## 階段一：第一次切換至不可變版型（HA 一次性手動操作）

> **注意**：本階段保持 `CD_DRY_RUN=1` 與 `registry.json` 的 `enabled=false`。
> 首次手動建置目錄故意命名為 `releases/bootstrap-<short_sha>`（而非 40 碼 `<sha>`），原因是讓後續階段二首次開啟 `jcv-ops` 自動 CD 時，`cd_puller.py` 不會因 `releases/<40-hex>` 已存在而回報 `RELEASE_EXISTS_REFUSED`，而是能自然建立首個正式 `releases/<40-hex>`、寫入 `state.json` 並驗證完整自動換版鏈路。

假設 `/Volumes/JCV-Projects/app/jcv-ops` 已更新至核准 PR 合併後的 `main` commit：

### 1. 離線測試與建立不可變 `bootstrap` release＋切換 `current`

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
COMMIT=$(git -C "$OPS_REPO" rev-parse HEAD)
SHORT_SHA=$(git -C "$OPS_REPO" rev-parse --short=12 HEAD)
BOOT_DIR="$RUNTIME_ROOT/releases/bootstrap-$SHORT_SHA"

git -C "$OPS_REPO" branch --contains "$COMMIT" | grep -q 'main' && echo ON_MAIN

# 1. 先跑離線單測
/usr/bin/python3 -I -B "$OPS_REPO/macmini/prod-watch/test_prod_watch.py" -v
/usr/bin/python3 -I -B "$OPS_REPO/macmini/prod-watch/test_release_cd.py" -v

# 2. preflight -> prepare -> activate -> CD 健康檢查（不改寫外部 config.json）
/usr/bin/python3 -I -B "$OPS_REPO/macmini/prod-watch/release.py" preflight \
  --source-dir "$OPS_REPO" --runtime-root "$RUNTIME_ROOT"

/usr/bin/python3 -I -B "$OPS_REPO/macmini/prod-watch/release.py" prepare \
  --source-dir "$OPS_REPO" --release-dir "$BOOT_DIR" --sha "$COMMIT"

/usr/bin/python3 -I -B "$BOOT_DIR/release.py" activate \
  --target "$BOOT_DIR" --link "$RUNTIME_ROOT/current"

/usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" \
  --config "$RUNTIME_ROOT/config.json" --check  # 只驗格式
```

兩組測試應全綠。`--check`（**只驗格式**）成功時退出碼為 `0`，JSON 會顯示 `"mode": "health"`、`"ok": true`，並在 `skipped` 列出略過的項目。它只驗證程式啟動、設定檔讀取與格式，以及 `state_dir` 存取；**不會抓出缺欄位等讓正式巡檢當掉的設定錯誤**。程式會在該目錄試寫一個隨即刪除的暫存檔。首次執行若目錄尚未建立，改在上一層試寫。設定或目錄檢查失敗時退出碼為 `1`。

**凡修改設定檔，一律用 `--check-only` 驗證**（可加 `--fail-on-issue`），確認 `telegram.env_exists` 與 `telegram.credentials_present` 均為 `true`，並確認 `produce_check.error` 不存在，再查看 `disk`、`launchd`、`http`、`imap`。這會執行完整唯讀巡檢，不會寫入狀態或發送通知。每 900 秒的例行巡檢照舊。

掛載與工具鏈手冊的 `prod-watch/prod_watch.py --check` 指向 CD 接管前的舊程式。驗收新版的掛載、服務與 HTTP 探針時，請改用以下指令。新版 `--check` 的 `ok` 只代表啟動檢查通過，搭配 `--fail-on-issue` 會回傳用法錯誤。

```sh
/usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" --config "$RUNTIME_ROOT/config.json" --check-only --fail-on-issue
```

### 2. 備份 plist 並將 `PROD_WATCH_SCRIPT` 指向 `current/prod_watch.py`

雖然新版 `pilot-wrapper.sh` 會自動偵測 `prod-watch/current/prod_watch.py`，但線上 `cd-puller` 目前仍在 `08bae60`（其 `pilot-wrapper.sh` 預設路徑為舊扁平路徑）。在 `com.jiucai.mac-disk-watch.plist` 的 `EnvironmentVariables` 顯式設定 `PROD_WATCH_SCRIPT` 與 `PROD_WATCH_CONFIG` 後，無需重佈 `cd-puller` 即可立刻改跑 `current/prod_watch.py`：

```sh
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
BACKUP_DIR="$HOME/Library/Logs/jiucai-disk-watch/plist-backups"
mkdir -p "$BACKUP_DIR"
cp -p "$PLIST" "$BACKUP_DIR/com.jiucai.mac-disk-watch.plist.pre-cd1-prod-watch"

/usr/bin/python3 -I - "$PLIST" <<'PY'
import plistlib
import sys
from pathlib import Path

plist_path = Path(sys.argv[1])
with plist_path.open("rb") as f:
    data = plistlib.load(f)
env = dict(data.get("EnvironmentVariables") or {})
env["PROD_WATCH_SCRIPT"] = "/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/prod_watch.py"
env["PROD_WATCH_CONFIG"] = "/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json"
env.setdefault("CD_DRY_RUN", "1")
env.setdefault("CD_BUDGET_SEC", "240")
data["EnvironmentVariables"] = env
with plist_path.open("wb") as f:
    plistlib.dump(data, f, sort_keys=True)
PY
plutil -lint "$PLIST"
```

重新載入排程並確認：

```sh
UID_NUM=$(id -u)
launchctl bootout "gui/$UID_NUM/com.jiucai.mac-disk-watch"
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
launchctl print "gui/$UID_NUM/com.jiucai.mac-disk-watch" | grep -E 'state =|runs =|last exit code =|program ='
```

### 3. 階段一自然驗收點

- 保留原 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/prod_watch.py` 暫不刪除，作為緊急層級 B 回退目標。
- 觀察至少 2 輪 900 秒排程：`launchctl print` 的 `last exit code = 0`，`~/Library/Logs/jiucai-disk-watch/latest.json` 與 `prod-watch-state.json` 正常更新，且 `/Volumes/JCV-Projects/runtime/_cd/logs/cd-puller.log` 維持穩定 dry-run。

---

## 階段二：48 小時 `--dry-run` 結束後啟用 `jcv-ops` 自動 CD（由 HA 執行）

**前置條件**：須先確認 CD-0 48 小時觀察（至 2026-12-11 09:10）全數符合 [`macmini/cd-puller/DEPLOY.md`](../cd-puller/DEPLOY.md) 第五節通過標準，並經本人核准。

### 1. 備份 `registry.json` 並僅啟用 `qw2811569/jcv-ops`

計算並釘選 `deploy/cd.json` 的 SHA-256，只把 `qw2811569/jcv-ops` 的 `enabled` 改為 `true`（其餘 4 個 repo 維持 `enabled: false`）：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
REGISTRY=/Volumes/JCV-Projects/runtime/_cd/registry.json
CONTRACT_SHA256=$(shasum -a 256 "$OPS_REPO/deploy/cd.json" | awk '{print $1}')
echo "CONTRACT_SHA256=$CONTRACT_SHA256"

cp -p "$REGISTRY" "${REGISTRY}.pre-cd1.$(date -u +%Y%m%dT%H%M%SZ)"

/usr/bin/python3 -I - "$REGISTRY" "$CONTRACT_SHA256" <<'PY'
import json
import sys
from pathlib import Path

reg_path = Path(sys.argv[1])
sha256_hex = sys.argv[2]
doc = json.loads(reg_path.read_text(encoding="utf-8"))
found = False
for entry in doc.get("repos", []):
    if entry.get("repo") == "qw2811569/jcv-ops":
        entry["enabled"] = True
        entry["approved_contract_sha256"] = sha256_hex
        found = True
    else:
        entry["enabled"] = False
if not found:
    raise SystemExit("qw2811569/jcv-ops not found in registry")
tmp = reg_path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
tmp.replace(reg_path)
PY
```

### 2. 手動單次 `--dry-run` 演練

```sh
/usr/bin/python3 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py run \
  --registry /Volumes/JCV-Projects/runtime/_cd/registry.json --dry-run
```

預期（於非禁止窗時段）：輸出 `"ok": true`、`"status": "WOULD_DEPLOY"`、`"component": "prod-watch"`（若正好在禁止窗內則回報 `"status": "WAIT_WINDOW"`）。

### 3. 關閉 `CD_DRY_RUN` 正式接通自動換版（於非禁止窗時段執行）

```sh
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
/usr/bin/python3 -I - "$PLIST" <<'PY'
import plistlib
import sys
from pathlib import Path

plist_path = Path(sys.argv[1])
with plist_path.open("rb") as f:
    data = plistlib.load(f)
env = dict(data.get("EnvironmentVariables") or {})
env["CD_DRY_RUN"] = "0"
data["EnvironmentVariables"] = env
with plist_path.open("wb") as f:
    plistlib.dump(data, f, sort_keys=True)
PY
plutil -lint "$PLIST"

UID_NUM=$(id -u)
launchctl bootout "gui/$UID_NUM/com.jiucai.mac-disk-watch"
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
```

### 4. 階段二自然驗收點

1. 首輪非禁止窗排程跑完後，檢查：
   ```sh
   readlink /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current
   /usr/bin/python3 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py status \
     --registry /Volumes/JCV-Projects/runtime/_cd/registry.json
   ```
   預期：`current` 由 `bootstrap-<short>` 切換為 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/releases/<40-hex>`；`state.json` 記錄 `current_sha`；手機收到 `[CD 成功] qw2811569/jcv-ops / prod-watch` 通知。
2. 下一輪 900 秒排程無新 commit 時，`/Volumes/JCV-Projects/runtime/_cd/logs/cd-puller.log` 回報 `"status": "NO_CHANGE"` 且 `"api_calls": 0`。

---

## 12/17 健康檢查逾時後恢復 CD（由 HA 執行）

換版和回退時的舊 `--check` 都超過 60 秒。雖然 `current` 已指回 `01378d7`，CD 仍記錄 `ROLLBACK_FAILED`、暫停 `prod-watch` 並封鎖 `31ef333`。等修正合併到 `main` 且新 SHA 的 CI 通過後，由 HA 在 mac-mini 執行以下指令，只解除這個元件的暫停。舊 SHA 保持封鎖。

```sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py unpause --component prod-watch
```

確認回傳 `"component": "prod-watch"`、`"paused": false`。下一輪可部署時，依上節查驗 `current` 指向新 SHA，並確認該版收據為 `DEPLOYED`。

首次換版請由 HA 盯收據。若換版失敗，CD 會在退回的舊版再跑一次 `--check`，仍可能超過 60 秒。若再次出現 `ROLLBACK_FAILED`，先用 `readlink` 核對 `current`，尚未切回時再依下節層級 A 手動回退。

---

## 回退步驟

### 層級 A：暫停自動 CD／切回上一版 release（保留不可變版型）

1. 先將 `registry.json` 的 `qw2811569/jcv-ops` 改回 `"enabled": false`，或執行 `launchctl bootout "gui/$(id -u)/local.jcv.cd-puller"` 暫停獨立 CD 排程（方案 B 的 `local.jcv.cd-puller.plist` 直接執行 `cd_puller.py`，不再讀取 `CD_DRY_RUN`）。
2. 若需退回前一版（例如 `releases/bootstrap-<short>` 或前版 40 碼 `<prev_sha>`）：
   ```sh
   RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
   TARGET="$RUNTIME_ROOT/releases/<prev_sha_or_bootstrap>"
   /usr/bin/python3 -I -B "$TARGET/release.py" activate --target "$TARGET" --link "$RUNTIME_ROOT/current"
   /usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" --config "$RUNTIME_ROOT/config.json" --check  # 只驗格式
   /usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" --config "$RUNTIME_ROOT/config.json" --check-only
   ```

### 層級 B：退回 CD-1 前扁平版型（還原 plist 與舊路徑）

> **注意**：若已啟用獨立 `local.jcv.cd-puller`，請先執行 `launchctl bootout "gui/$(id -u)/local.jcv.cd-puller"`（並依 `cd-puller/DEPLOY.md` 第六節 **e** 將 plist 移至備份夾），避免退回扁平路徑後獨立 puller 仍在背景切換 `current`。

```sh
UID_NUM=$(id -u)
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
BACKUP="$HOME/Library/Logs/jiucai-disk-watch/plist-backups/com.jiucai.mac-disk-watch.plist.pre-cd1-prod-watch"

cp -p "$BACKUP" "$PLIST"
plutil -lint "$PLIST"
launchctl bootout "gui/$UID_NUM/com.jiucai.mac-disk-watch"
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
launchctl print "gui/$UID_NUM/com.jiucai.mac-disk-watch" | grep -E 'state =|last exit code =|program ='
```

（若亦需退出方案 B 獨立排程或移除試點 wrapper 並保留 `current/prod_watch.py`，請依 [`macmini/cd-puller/DEPLOY.md`](../cd-puller/DEPLOY.md) 第六節 **e**／**b** 與第七節處理，**切勿**還原指向舊扁平路徑的 `.pre-cd-puller` 備份。）

---

## 排除清單與設定維護

`config.json` 依據 `PRODUCTION-INVENTORY.json` 收錄 31 個現役正式 JCV 排程；以下項目刻意排除（詳見 `config.json` 的 `excluded_notes`）：

- `com.jcv.intraday.watch-2344`：未載入（`loaded=false`）且指向舊內碟 `~/app/test`。
- `local.jcv.podcast-weekly-market`：與正式版 `jcv-podcast-weekly-market` 重疊的舊排程。
- `com.q002.mcp-bridge`：待確認是否列為正式服務的 `INTERNAL_APP`。
- 第三方代理（Adobe、GoogleUpdater）。

後續若停用或新增正式排程，請先經 `jcv-ops` 的 PR 審核更新 `macmini/prod-watch/config.json`；待程式碼經 CD 切換後，由 HA 比對 `current/config.default.json` 並更新 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json`，改完一律執行 `--check-only` 驗證（`--check` 只驗格式，不會抓出缺欄位等正式跑當掉的問題），無需改動 launchd plist。

> **備註**：此變更僅用於驗證 Shepherdr `agy-remote` 端到端流程（JO-8），不影響任何既有部署步驟與排程設定。

---

## 內碟整潔巡檢（hygiene）設定更新與退回

JO-26 換版後，若舊版上輪逾時，CD 切換後第一次正常巡檢（每 15 分鐘一次，記為 T）就從頭補掃，不等滿 6 小時。能在預算內掃完就於 T 該輪補完，否則每 15 分鐘續掃。以測試的 60 萬檔、每秒 4,000 次檔案 stat、每輪 60 秒且無其他負載計，最遲在 T＋30 分鐘啟動的第三輪補完。若每次續掃都有待處理的成長監看，兩者平分 repo 掃描後的剩餘時間。實機耗時依負載而定，以 `last_complete_at_utc` 確認。

暫存結果反映各項目受檢時的狀態。首次逾時有進度時 HA 註明下輪續掃，連續逾時會列出異常、根目錄和次數。連續六輪逾時且游標都沒前進，改等下次例行巡檢再試。讀取錯誤會隨進度保留，整趟有錯就不更新完成時間。

### 家目錄排除與掃描逾時

內建略過 `~/Desktop`、`~/Documents`、`~/Downloads`，以及 `~/Library` 下的 `CloudStorage`、`Mobile Documents`、`Containers`、`Group Containers`、`Mail`、`Messages`。不必改正式設定。要增加排除路徑，可在 `hygiene` 加上 `"scan_deny": ["~/Library/Extra"]`，接受絕對路徑或 `~/` 開頭的路徑。空陣列仍保留內建清單。比對時忽略大小寫，也辨識 `/System/Volumes/Data` 別名，以及 macOS 的 `/tmp`、`/var`、`/etc` 與 `/private` 下對應的路徑。

- `repo_roots`、`temp_roots`、`growth_watch`、`auto_clean`（含預看）及快取取樣在讀取前排除。若清理候選包含排除路徑，保留整個候選。IMAP 收據來源命中時跳過收據檢查。跳過只記在各項的 `skipped_paths`，不計錯誤、不發告警。排程摘要另以 `cache_skipped_paths` 和 `imap_skipped_paths` 列出快取與收據排除紀錄。
- 各項目錄掃描分開用同一版 Python 的子程序執行。repo、暫存與成長正常共用原有 `hygiene.max_seconds`（預設 60 秒）。只有 repo 或暫存子程序硬逾時才為後續項目重開同樣長度的預算，並記下 `last_path`。清理另用 `auto_clean.max_seconds`（預設 20 秒），快取及 IMAP 各有 60、120 秒。每個子程序另留 2 秒回傳結果，超時送 SIGKILL，最多再等 0.25 秒。磁碟可用空間與施工終端仍會巡檢。
- IMAP 首次巡檢會讀取判斷所需的 attempt，沿用原本按整組取最多 8,192 個檔案的限制。排程把時間與判斷欄位存入 `state_dir/imap-attempts-v1.json`。每輪重列檔案，依裝置、inode、大小、mtime 和 ctime 核對，只重讀新增、變動或沒有可用摘要的檔案。快取遺失或無法解析時會重建。`--check-only` 不寫入。掃描失敗時，排程輸出和 `latest.json` 的 `imap.error` 會記錄原因。
- 一般逾時沿用游標。硬逾時保留上次存好的進度。repo 和暫存記 `incomplete`，成長記 `pending` 並在下次巡檢重試。成長掃描連續兩次失敗會告警，把卡住的目錄列入 `deferred`，先量其他目錄，暫不採用受影響的上層合計。同一次排程累計六次失敗後，暫停該輪剩餘的成長掃描。下次例行掃描重設重試次數，包含先前延後的目錄。快取逾時會告警，保留已量完的項目。清理硬逾時會報錯，下次巡檢略過上次卡住的候選或規則一次。若已開始實刪，既有冷卻仍生效，該輪可能只完成部分刪除且沒有完整收據。

### 行為與安全邊界

1. **無設定不動作（向後相容）**：`config.json` 未包含 `hygiene` 區塊（或設為 `null`／`"enabled": false`）時，兩條檢查完全略過，輸出與狀態檔行為與既有版本完全相同。換版時因為外部 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json` 不被覆寫，**需由 HA 手動合併設定才會啟用**。
2. **純唯讀、絕不刪檔**：只看目錄／檔名與 `lstat`（不跟隨 symlink、不跨檔案系統、不讀檔案內容），任何情況都不會修改或刪除任何檔案。
3. **告警 1（內碟 repo / runtime）**：掃描 `repo_roots`（預設 `~/app` 深度 2、`~` 深度 2），真實目錄內含 `.git`、`node_modules`、`.venv`、或 `package.json` 即命中並停止往該分支下探。`repo_allow` 內的前綴會在進入 `scandir` 前剪枝（避免觸發受系統保護目錄權限錯誤）；**為避免 macOS LaunchAgent 觸發 TCC 權限阻擋，預設 `repo_allow` 已排除 `~/Desktop`、`~/Documents`、`~/Downloads`、`~/Movies`、`~/Music`、`~/Pictures`，因此若將 repo 或 runtime 放在上述個人資料夾中，本巡檢不會發現**。`repo_known` 在 `until`（含當日 UTC）前只列於 report 不告警，**到期後（`> until`）自動恢復告警**。
4. **告警 2（任務結束未清暫存 — 近似判斷）**：巡檢**不查詢 Herdr 票狀態**，而是以第一層項目含所有子孫的「最新 `mtime` 超過 `min_idle_hours`」作為任務已結束的**近似判斷**，並搭配真實配置量（`st_blocks * 512`，同項目內硬連結只計一次）達 `min_mib` 才告警。每個 root 僅出一則 issue（彙整總大小與前 5 大項目）。
5. **執行成本與失敗處理**：兩條檢查合計每 `interval_hours`（預設 `6` 小時）才實際走訪一次（設定內容變更時會立即重掃），期間沿用 `state_dir/hygiene-state.json`（獨立於 `prod-watch-state.json`，原子寫入 `0600`）。單次掃描總時間上限為 `max_seconds`（預設 `60` 秒）；若超時、遇權限不足或中途消失檔案，report 會標記 `"incomplete": true`、將本輪新命中的項目併入上次完整掃描的 issues 而不誤發「已復原」；若超過 `2 * interval_hours` 仍未完整掃描成功，會加發 `hygiene:scan_stale` 告警（附帶首筆失敗原因）。`--check-only` 每次即時掃描，不寫狀態檔。`--check` 完全略過整潔掃描、成長監看和自動清理。
6. **獨立 24 小時告警節流（`hygiene.throttle_seconds`）**：所有 `key` 以 `hygiene:` 開頭的整潔告警預設套用獨立的 **`86400` 秒（24 小時）** 節流（磁碟、launchd、HTTP、IMAP 仍維持 `alerting.throttle_seconds = 21600` 即 6 小時不變）。每個 `key` 最近一次通知成功時間額外保存在 `hygiene-state.json` 的 `last_notified_by_key`（不改動 `prod-watch-state.json` 的 schema），因此**即使該項目中途消失後於 24 小時內再次出現，也不會重複發出告警**；且在 24 小時冷卻期間因節流而**未曾發出告警**的重複出現項目，後續消失時亦**不會**另外發送「已復原」通知（避免只收到復原卻沒看到告警）。只有真實送出通知成功時才會記錄時間；發送失敗會依既有規則於下一輪重試；`--check`、`--check-only` 和 `--no-notify` 都不會記錄通知時間。

### 正式機啟用／更新步驟（由 HA 執行）

> 請先確認 `current` 已切換至包含 `hygiene` 功能的 release，且與開發端核對過 `repo_allow`（預設已含常見 TCC 個人資料夾與已知 CLI 工具目錄；若本機另有受保護或第三方目錄，請一併核對）。

```sh
RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
CFG="$RUNTIME_ROOT/config.json"
DEFAULT_CFG="$RUNTIME_ROOT/current/config.default.json"

# 1. 比對外部正式設定與新版預設設定
diff -u "$CFG" "$DEFAULT_CFG" || true

# 2. 備份正式 config.json（放在 runtime 目錄外或帶時間戳）
cp -p "$CFG" "$CFG.pre-hygiene.$(date -u +%Y%m%dT%H%M%SZ)"

# 3. 僅從 current/config.default.json 複製 hygiene 區塊寫入外部 config.json（原子替換並保留原權限，不動其他欄位）
/usr/bin/python3 -I - "$CFG" "$DEFAULT_CFG" <<'PY'
import json
import shutil
import sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
def_path = Path(sys.argv[2])
cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
default_cfg = json.loads(def_path.read_text(encoding="utf-8"))
if "hygiene" not in default_cfg:
    raise SystemExit("config.default.json has no hygiene block")
cfg["hygiene"] = default_cfg["hygiene"]
tmp = cfg_path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
shutil.copymode(str(cfg_path), str(tmp))
tmp.replace(cfg_path)
PY

# 4. 以唯讀 --check-only 驗證掃描耗時、errors 與報表內容（零寫入、不送通知）
/usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" \
  --config "$CFG" --check-only
```

驗收重點：
- `hygiene.incomplete` 為 `false`、`hygiene.error_count` 為 `0`、`hygiene.elapsed_seconds` 遠小於 `60`。
- `hygiene.repos.known` 正確列出 `~/app/jcv-podcast`（`until: 2026-12-19`、`expired: false`），且 `hygiene.repos.unexpected` 無已知第三方工具誤報。
- 等候下一輪 900 秒 LaunchAgent 排程執行完畢後，檢查 `~/Library/Logs/jiucai-disk-watch/hygiene-state.json`（權限 `0600`）內的 `"last_status"` 確實為 `"complete"` 且 `"last_errors"` 為 `[]`（確認 LaunchAgent 背景執行權限與 Terminal 一致、未觸發 macOS TCC 阻擋），並確認 `prod-watch-state.json` 格式維持不變。

### 退回方式（停用 hygiene 或還原設定）

1. **僅停用整潔告警（保留新版程式）**：還原 `.pre-hygiene.*` 備份或移除外部 `config.json` 的 `hygiene` 區塊即可立即完全關閉（不需重開 LaunchAgent）。**注意**：若停用當下仍有進行中的 `hygiene:*` 告警，下一輪排程會視為已清除並發出一則 `[恢復]` 通知（實際目錄並未清除）：
   ```sh
   RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
   CFG="$RUNTIME_ROOT/config.json"
   cp -p "$CFG.pre-hygiene.<TIMESTAMP>" "$CFG"
   # 可選：清除暫存狀態檔
   rm -f "$HOME/Library/Logs/jiucai-disk-watch/hygiene-state.json"
   /usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" --config "$CFG" --check-only
   ```
2. **連同程式退回上一版 release**：依本手冊「回退步驟 → 層級 A」執行 `release.py activate` 切回上一版 release 即可。

---

## JO-15 自動清與成長告警

`hygiene.auto_clean` 每 900 秒檢查 `disk.volumes` 中的 `data`。可用空間低於 15 GiB 才照設定順序清，每清一項就用 `statvfs` 重量。達到 22 GiB 或用完 `auto_clean.max_seconds` 即停止。自動清預設有獨立的 20 秒預算。同一規則實際清理後至少等一小時，每輪實際清理都會送資訊通知。預設 `dry_run: true`，只找候選並記收據。設 `enabled: false` 可停用自動清。

| 規則 | 閒置門檻 | 可重新產生的內容 |
| --- | ---: | --- |
| `npm-old` | 24 小時 | 分批清 `~/.npm/_cacache/content-v2/sha512/` 下的雜湊前綴目錄，安裝時會重新下載。`index-v5` 與 `tmp` 保留。 |
| `pip-old` | 24 小時 | `~/Library/Caches/pip` 的 pip 套件與下載快取，安裝時會重新下載或建置。 |
| `node-gyp-old` | 24 小時 | `~/Library/Caches/node-gyp` 的 Node 標頭與工具快取，原生模組重建時會重新取得。 |
| `homebrew-old` | 24 小時 | `~/Library/Caches/Homebrew` 的下載快取，安裝或升級時會重新下載。 |
| `bun-old` | 24 小時 | `~/.bun/install/cache` 的 Bun 套件快取，安裝時會重新下載。 |
| `lima-old` | 0 小時 | `~/Library/Caches/lima.pre-jo15-*` 是 JO-15a 改名留下的快取，所需快取可重新建立。 |
| `home-cache-ticket-tmp` | 24 小時 | `~/.cache` 內符合 `include` 的票務測試暫存，重跑各票測試會重建。 |
| `claude-scratch` | 48 小時 | `/private/tmp/claude-501/s` 的 CLI 工作暫存，由 CLI 建立。 |

一般規則只選第一層項目，`stale_children` 另套用 `include`。省略 `mtime_depth` 時，閒置時間取候選與整個子樹的最新 mtime。JO-15a 上線後，npm、pip、node-gyp、Homebrew、Bun 的上述舊快取位置停止寫入，所以這五條用 `mtime_depth: 1`，只以候選本身及其第一層子項目的 mtime 判定閒置。所有候選仍須完成擁有者、檔案系統與分配量檢查，逾時就跳過。

規則根目錄與上層路徑拒絕連結。規則根目錄與觸發磁碟的 `st_dev` 不同時整條跳過，因此內碟清理不包含 `/Volumes/JCV-Projects/app/.worktrees`。候選連結只解除連結。收據在 `~/Library/Logs/jiucai-disk-watch/auto-clean.jsonl`（0600），記實測剩餘空間、各規則項目數與估計分配量，以及最多五個候選路徑。輪詢輸出會記錄跳過原因與錯誤。

`hygiene.growth_watch` 每 6 小時啟動一輪，在設定的 `roots` 與 `depth` 下量資料夾。以分配區塊計算，強制排除 `AUTO_CLEAN_DENY`，也排除 `ignore` 與有效清理規則涵蓋的子樹。上層資料夾的增量也排除這些子樹。Claude 桌面 App 的成長量可查既有 `sample_caches`。各第一層資料夾的待掃進度和最近 7 天的樣本存在 `hygiene-state.json`，逾時在下一次巡檢續掃。新版排除範圍啟用時重新建立成長基準。24 小時內增加至少 1 GiB 時走既有告警節流，同一分支只報最深的命中資料夾。設 `growth_watch.enabled: false` 可單獨停用。

### 正式機更新（由 HA 手動執行）

先確認 JO-15a 已上線，工具快取已導向 SSD，才可啟用實際清理。用新版程式與新版預設設定預看。此模式略過剩餘空間門檻，仍核對規則與觸發磁碟的檔案系統。JSON 內有候選路徑、分配位元組、掃描錯誤與逾時狀態。

```sh
cd /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
/usr/bin/python3 -I -B current/prod_watch.py --auto-clean-plan --config current/config.default.json
cp -p config.json "config.json.pre-jo15.$(date +%Y%m%d%H%M%S)"
```

把 `current/config.default.json` 的 `hygiene.auto_clean` 和 `hygiene.growth_watch` 手動合進正式 `config.json` 的 `hygiene`，先保留 `dry_run: true`。以 `diff -u <備份檔> config.json` 讀回，確認只加入這兩段，再用正式設定預看。

```sh
/usr/bin/python3 -I -B current/prod_watch.py --auto-clean-plan --config config.json
```

確認正式設定的 `--auto-clean-plan` 結果為 `"timed_out": false`。若為 `true`，維持 `dry_run: true`，直到預看能在預算內完成。等至少一輪觸發門檻的 dry run，讓 t8 讀回 `auto-clean.jsonl` 中標為 `"dry_run": true` 的新收據，核對規則、候選與跳過原因。t8 確認後才把 `dry_run` 改成 `false`，再用 `diff` 讀回。尚未產生 dry-run 收據時維持原設定。

要退回預看，把 `dry_run` 改回 `true`。要立即停用自動清，把 `auto_clean.enabled` 改為 `false`。要退回 JO-15 之前的設定，從備份還原這兩段，保留其他正式設定的後續變更，再用 `diff` 與 `--check-only` 讀回。

---

## JO-53 外接碟自動清（`hygiene.auto_clean_extra`）

`hygiene.auto_clean_extra` 為選填陣列，每一項格式與 `hygiene.auto_clean` 相同，多一個 `name`。沒有這個鍵時，既有 `auto_clean` 的行為、狀態檔、收據檔與告警鍵完全不變。每一組各呼叫一次現有的 `_auto_clean`，各用自己的狀態檔（`auto-clean-state-<name>.json`）與收據檔，告警鍵帶群組後綴（`hygiene:auto_clean:<name>`、`hygiene:auto_clean_insufficient:<name>`、`hygiene:auto_clean_error:<name>`、`hygiene:auto_clean_config_error:<name>`），一組失敗不影響其他組。

`AUTO_CLEAN_ALLOW` 僅新增兩個外接碟路徑，不放寬到整個 `cache`：
- `/Volumes/JCV-Projects/cache/codebase-memory-mcp`
- `/Volumes/JCV-Projects/cache/tmp`

預設外接碟設定（`name: "jcv-projects"`，`dry_run: true`，可用低於 `45.0 GiB` 觸發、達到 `70.0 GiB` 停，收據 `~/Library/Logs/jiucai-disk-watch/auto-clean-jcv-projects.jsonl`）：

| 規則 | 種類 | 路徑 | 閒置門檻 | 說明 |
| --- | --- | --- | ---: | --- |
| `cbm-old` | `stale_children` | `/Volumes/JCV-Projects/cache/codebase-memory-mcp` | 168 小時 | `include` 為 `[!_]*.db`、`[!_]*.db-*`、`[!_]*.db.stage.*`，清 7 天未動的索引與 stage 檔，保留 `_config.db`（內含 `auto_watch = false`）。 |
| `worker-tmp-old` | `cache_children` | `/Volumes/JCV-Projects/cache/tmp` | 72 小時 | 清閒置滿 3 天的施工暫存子項目。 |

### 正式機加入與退回（由 HA 手動執行）

1. 先用新版程式對 `current/config.default.json` 做唯讀預看（輸出位於 JSON 的 `extra` 欄位）：
   ```sh
   cd /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
   /usr/bin/python3 -I -B current/prod_watch.py --auto-clean-plan --config current/config.default.json
   ```
2. 備份正式 `config.json`，僅把 `hygiene.auto_clean_extra` 合併進正式 `config.json` 的 `hygiene`（保留 `dry_run: true`），以 `diff -u` 與 `--check-only` 讀回，並確認預看 `extra[0].timed_out` 為 `false`、候選不含 `_config.db`。
3. 至少看過一輪觸發門檻的 dry-run 收據 `auto-clean-jcv-projects.jsonl` 後，再由 HA 把該項 `dry_run` 改為 `false`。
4. 退回方式：把該項 `dry_run` 改回 `true`（只預看不刪）、設 `enabled: false`（停用外接碟自動清），或移除 `hygiene.auto_clean_extra` 鍵。

## 施工終端卡住偵測（worker_stuck）設定更新與退回

### 行為與安全邊界

1. **無設定不動作（向後相容）**：`config.json` 未包含 `worker_stuck` 區塊（或設為 `null`／`"enabled": false`）時完全略過，輸出、Telegram 與狀態檔行為與既有版本完全相同。換版時外部 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json` 不被覆寫，**需由 HA 手動併入 `worker_stuck` 區塊才會啟用**。
2. **不自動喚醒 `herdr-core`**：macOS 上直接呼叫 `hc ls` 或 `hc server status` 若 core 未啟動會自動拉起 core，因此 `prod_watch.py` 會先對 `herdr-core` Unix socket 做唯讀連線探測；未執行時視為本輪無終端可查，絕不主動啟動或重啟 core。
3. **純唯讀＋動詞白名單＋AI 主控驗證**：
   - 子程序僅允許呼叫 `hc ls --json`、`hc get <address> --json`、`hc send <address> <text>`、`hc server status --json`；**禁止** `--force`、`hc keys`、`hc interrupt`、`hc kill` 等操作。
   - 只監控有 `parent` 且自己或上層有 `herdr.task` 標籤的施工／審查終端（主控本身不計）；預設 `min_minutes = 15`、`repeat_hours = 24`、`kinds = ["permission", "question"]`（亦包含沒有 `kind` 者；`auth` 與 agy `Approve plan` 只列於 `ignored` 不通知）。
   - 沿 `parent` 往上最多 5 層（含循環防護）找到第一個無 `herdr.task` 標籤且同時符合下列白名單條件的主控終端，才以 `hc send` 通知：
     - `state=live`，且 `status` 非 `null`、`status.app`（及若有提供的 `agent`）為 AI 助理（`claude-code`、`codex`、`antigravity`）。
     - `foreground` 為包含非空 `name` 與全字串 `argv` 的物件，且符合三種已知形狀之一：(1) `name` 為 `claude`、`codex` 或 `agy`；(2) `name` 為 `X.Y.Z` 版本號且 `argv[0]` 檔名為 `claude`；(3) `name` 為 shell 且 `argv` 剛好兩個元素 `[shell, 絕對路徑]`（不帶任何選項、無換行）。其他前景（含互動 `zsh -l`、`-c`、`--rcfile`、`ssh`、`tmux`、`python` 或缺少 `foreground`）一律不合格。
     - 若合格主控當下 `status.state` 為 `blocked` 或 `error`，不呼叫 `hc send`，於 `HA-inbox.md` 寫明主控也停住，待下輪主控恢復為 `idle`／`working`／`done` 時補送；若找不到合格主控則**絕不呼叫 `hc send`**，於 `HA-inbox.md` 寫明「找不到主控」。
   - 通知文字嚴格不放終端畫面內容、待執行指令、反引號或 `status.msg`，且位址／標籤均經白名單檢查。
4. **告警分流與失敗隔離**：
   - 卡住事件只送合格主控終端（逾時 90 秒）與 `HA-inbox.md`（使用 `O_APPEND|O_NOFOLLOW`、不加 `O_CREAT`，檔尾缺換行先補齊，台北時間格式），**不進 Telegram、不進 `issues`**。
   - 先送完既有 disk／launchd／http／imap／hygiene 的 Telegram 與桌面通知，再執行 `hc send`，確保不被 `hc send`（最多約 60～90 秒）拖住；偵測階段上限為 **30 秒**（`hc` 卡住時其他告警最多延遲 30 秒），單次 `worker_stuck` 總預算為 **180 秒**。
   - 狀態獨立存於 `state_dir/worker-stuck-state.json`（`0600` 原子寫入，寫不進去則暫停送出並出 `worker_stuck:state_error`）；`hc` 連續 4 輪失敗才出 `worker_stuck:check_failed` 走既有 Telegram 告警與復原；單次巡檢總預算 180 秒。

### 正式機啟用／更新步驟（由 HA 執行）

> 請先確認 `current` 已切換至包含 `worker_stuck` 功能的 release，且 `/Volumes/JCV-Projects/tools/handoff/HA-inbox.md` 已存在為一般檔案。

```sh
RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
CFG="$RUNTIME_ROOT/config.json"
DEFAULT_CFG="$RUNTIME_ROOT/current/config.default.json"

# 1. 比對外部正式設定與新版預設設定
diff -u "$CFG" "$DEFAULT_CFG" || true

# 2. 備份正式 config.json
cp -p "$CFG" "$CFG.pre-worker-stuck.$(date -u +%Y%m%dT%H%M%SZ)"

# 3. 僅從 current/config.default.json 併入 worker_stuck 區塊（原子替換並保留原權限，不動其他欄位）
/usr/bin/python3 -I - "$CFG" "$DEFAULT_CFG" <<'PY'
import json
import shutil
import sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
def_path = Path(sys.argv[2])
cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
default_cfg = json.loads(def_path.read_text(encoding="utf-8"))
if "worker_stuck" not in default_cfg:
    raise SystemExit("config.default.json has no worker_stuck block")
cfg["worker_stuck"] = default_cfg["worker_stuck"]
tmp = cfg_path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
shutil.copymode(str(cfg_path), str(tmp))
tmp.replace(cfg_path)
PY

# 4. 以唯讀 --check-only 驗證（零寫入、不送任何終端訊息、不寫 HA-inbox）
/usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" \
  --config "$CFG" --check-only
```

驗收重點：
- `worker_stuck.incomplete` 為 `false`、`worker_stuck.error_count` 為 `0`、`worker_stuck.core_running` 與實際狀態相符。
- 等候下一輪 900 秒 LaunchAgent 執行後，確認 `~/Library/Logs/jiucai-disk-watch/worker-stuck-state.json` 權限為 `0600`，且 `prod-watch-state.json` schema 維持不變。

### 退回方式（停用 worker_stuck 或還原設定）

1. **僅停用卡住偵測（保留新版程式）**：移除外部 `config.json` 的 `worker_stuck` 區塊（或還原 `.pre-worker-stuck.*` 備份）即可立即停用，無需重開 LaunchAgent：
   ```sh
   RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
   CFG="$RUNTIME_ROOT/config.json"
   /usr/bin/python3 -I - "$CFG" <<'PY'
   import json
   import shutil
   import sys
   from pathlib import Path

   cfg_path = Path(sys.argv[1])
   cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
   cfg.pop("worker_stuck", None)
   tmp = cfg_path.with_suffix(".json.tmp")
   tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
   shutil.copymode(str(cfg_path), str(tmp))
   tmp.replace(cfg_path)
   PY
   rm -f "$HOME/Library/Logs/jiucai-disk-watch/worker-stuck-state.json"
   /usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" --config "$CFG" --check-only
   ```
2. **連同程式退回上一版 release**：依本手冊「回退步驟 → 層級 A」執行 `release.py activate` 切回上一版 release 即可。

## Podcast 逐集驗收

第 10 項按 22:05 判定；`final_deadline` 同為 22:05，只供參考（名單改由寫稿端選、21:10 收稿關門後才發行，失敗會每 5 分鐘重試至 21:45、外層上限 50 分鐘，最晚約 22:00 寫好）。第 14 項預設照算、暫停通知。JP-70 安裝後，由 t8 在外部設定把 `produce_check.preflight_enabled` 設為布林值 `true` 才啟用通知。最新完整稿收件後 15 分鐘到期，`checked_draft.revision` 接受資料夾名 `"r3"` 或整數 `3` 等兩種寫法。

靜默期間不消耗通知。開啟後第一輪會彙報 EP83 起仍未解決的預檢缺件、遲到及已連續兩輪的收件核對錯誤，可能包含安裝前的集數。基準期 EP77–82 仍不通知。

每輪在獨立子程序檢查 EP77 起到台北明天的實際產出，上限 60 秒加 2 秒回傳時間。正式根唯讀。外部設定未指定 `produce_check` 時預設啟用。期限表見 `produce_check.py` 的 `ITEMS`。`produce_check.deadlines` 採相對播出日的「日數 HH:MM」，可覆寫 `10`、`10_final`、`11`、`13`、`19`、`19_wed`、`19_fri`、`20`。若外部設定曾複製舊版預設值，換版時須核對並移除過時的覆寫。第 11 項看前一個週五所有非停播集數資料夾裡的 `research-mainline-shadow-settlement.json`，由週五選股排程結算後寫入，時間用 `settled_at`，期限 19:15；同一天兩集時每一集都要結算完成。前一週是 `MISSED_ISSUANCE`（沒有名單）時顯示不適用，因為那份記錄是週六漏發流程寫的，不能證明週五有結算。

- 第 19、20 項「放料」獨立讀取內碟 `~/.local/state/jcv-podcast/drive-feed/`（不放寬原本 Podcast 正式根檢查；可用 `produce_check.drive_feed_root` 覆寫），檔名依播出日：週三 `state/YYYY-MM-DD-wed.json`（期限 17:00）、週五 `state/YYYY-MM-DD-fri-1.json`（17:00）與 `state/YYYY-MM-DD-fri-2.json`（19:45）。`status`、`upload.status` 皆為 `DONE`、`upload.verified_files` 非空、且 `preparation.episode` 相符才算送到；送達時間優先取 `runs/` 底下不跟隨捷徑的 `upload.readback_path` 內 `checked_at`（UTC 轉台北），讀不到則退回 state 檔修改時間。不查 17:20 研究主線放料；休市週五照查不關掉；不把檔案內容、Drive ID 或清單寫進通知、紀錄或測試。
- 登記表 `status` 為 `cancelled` 的集數整集不查。週三、週五 12:00 起登記表若完全沒有當天播出日（含 `cancelled`），會通知「今天沒有登記集數；停播請登記成 cancelled，並保留 air_date」。
- 內容門檻只擋空殼與標題檔（第 6、7 項不加內容門檻）；第 2 項採用 `late-start` 時 `captured_at` 須晚於播出日 13:30；第 9 項依 `preview-complete.json` 核對該集資料夾內的 `json`、`md` 實檔大小與 SHA。跨集同項 SHA 相同（第 6 項等共用／自有身分項除外）或 `.md` 首行寫別集集號均判缺件，不用日期猜舊檔。
- 內容寫的時間比現在晚超過 5 分鐘會判缺件並註明「內容寫的時間在未來，不能當證據」；檔案或資料夾打不開（非找不到之 `OSError`）會顯示「檔案打不開，先查權限或外接碟」且連續兩輪才報；較舊收件記錄損壞但後面有完整版時改用後面那版。
- `state_dir/grid.json` 以 `episodes.epN.cells` 儲存各項，路徑見報告的 `produce_check.path`。時間優先用產出內容，其次用 mtime。第 12 項看首份完整收稿。第 13 項的收件紀錄每輪重寫，驗過大小與 SHA 後用 `card-data.json` 的 mtime。第 14 項核對最新完整稿，版號、稿件 SHA 或收件期限改變就重新判定。收件紀錄每輪重寫，所以不比對預檢當時記下的收件紀錄 SHA。
- 每集每格保留第一次在期限內合格的時間和 SHA，未到期仍顯示 `not_due`。改寫後在 `current` 列現檔資料。每輪重驗現檔，檔案遺失或已不合格仍報缺。基準期沒有準時證據、只剩過期的 mtime 或定稿時間時，列為 `undefined`，原因為「有檔案，時間無法確認」。有明確產出時間的遲到仍列為 `late`。
- `produce-state.json` 保存首次驗到的產出證據、通知基準線、已送狀態及報過的期限（`sent_deadlines`）。補上後再缺連續兩輪才重報；改期後若新期限已過仍缺會重報（第 14 項以外，只改同一天的鐘點不算改期），舊狀態檔缺 `sent_deadlines` 會自動回填不重發。若先試寫狀態檔寫不進去，改在看門狗狀態夾（`~/Library/Logs/jcv-prod-watch-deadman/`）寫入外部記號並每天只送一則「通知紀錄存不進去，今天先不逐項通知」；兩邊都寫不進去則不送、僅留 `state_error`。副本 `produce-state-backup.json` 與主檔取最新有效版本，單檔損壞時保留損壞檔、沿用另一份，仍會驗收並依錯誤種類和集號通知。EP82 以前含 EP82 不送舊缺口。缺件補上時只通知一次，超過 Telegram 長度的完整行留待下一輪。`--no-notify` 不消耗通知，`--check-only` 不寫檔。
- 驗收器逾時或出錯時，第一輪就記入 `grid.json` 的 `errors`；若現有 `grid.json` 為一般檔案、格式正確、`episodes` 非空且 `checked_at` 距現在 0 至 45 分鐘內，會保留原本的 `episodes` 與 `checked_at`（不更新 `checked_at`），僅將 `errors` 換成該輪錯誤並記錄 `last_attempt_at`，否則寫入空表，且不影響通知判定與計數。`checker_streaks` 按錯誤種類和集號計數，同一項連續兩輪才通知，計數最多記到 2。`--no-notify` 照常計數，`--check-only` 不留計數。只有 `sent` 已記錄發送成功的錯誤才會通知恢復，舊檔沒有計數也適用。

---

## 巡檢看門狗（deadman）安裝、讀回與退回（JO-60）

> **注意**：`local.jcv.prod-watch-deadman` 是新的常駐排程，**本人 2026-12-26 同意安裝**。`ops_prod_check.py` 的 `manual-installs` 已將 `deadman` 列為選裝元件（`deadman.py` 與 plist 皆不存在時顯示不適用）。

### 行為與隔離界線

- 安裝在內碟 `$HOME/.local/libexec/jcv/deadman.py`（權限 `0755`），由 `/usr/bin/python3 -I -B` 每 900 秒執行（`RunAtLoad = true`）。
- **不 import `prod_watch.py` 或 `produce_check.py`，也不讀外接碟 `/Volumes/JCV-Projects`**，避免主巡檢壞掉或外接碟卸載時跟著失效。
- 讀取 `~/Library/Logs/jiucai-disk-watch/latest.json` 的 `at_utc`：檔案不存在、損壞、時間在未來超過 5 分鐘、或超過 45 分鐘未更新時發一則 Telegram；恢復時發一則「巡檢恢復」。同一次停擺只發一則，送失敗下一輪補送。**例外**：狀態檔寫不進去時不送恢復通知；停擺且不在開機／睡醒 20 分鐘內時，訊息附註「（狀態檔寫不進去，可能是內碟滿了）」，若為超時未更新（`stale`）會在剛超過門檻的 20 分鐘內（距最後一次巡檢超過 45 分鐘且不超過 65 分鐘）提醒（排程間隔約 900–909 秒，最多可能收到兩則），並於每天台北時間 09:00–09:14 那輪再提醒一次；若檔案不存在、損壞或時間在未來，則照舊僅在台北時間 09:00–09:14 那輪提醒（該輪送失敗或落在開機／睡醒 20 分鐘內則順延至隔天）；排查請看 `deadman.log` 的 `state_error: STATE_WRITE_FAILED`。
- 剛開機（`kern.boottime`）或剛睡醒（`kern.waketime`）20 分鐘內不發。Telegram 憑證沿用 `~/.config/jcv/portfolio-dashboard/portfolio-runtime.env`，錯誤訊息與狀態檔不帶 token 或 chat id。狀態檔存於 `~/Library/Logs/jcv-prod-watch-deadman/state.json`（權限 `0600`，寫暫存再改名）。

### 安裝步驟

依序執行以下四步（直接貼入互動式 zsh 即可，指令塊內不含 `#` 註解）：

0. 從自動換版完成的 commit 取檔（讀取 `prod-watch/current` 指到的 `<SHA>`，不讀工作資料夾當下的 HEAD），取出 `deadman.py`、`test_deadman.py`、`local.jcv.prod-watch-deadman.plist` 到暫存資料夾（結束時自動刪除）。
1. 跑離線測試（只用本機假伺服器，不碰正式機）。
2. 安裝到內碟 `$HOME/.local/libexec/jcv/deadman.py` 並先做唯讀檢查。
3. 產生並驗證 plist，再載入排程。

```sh
(
  set -eu
  OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
  DEST="$HOME/.local/libexec/jcv"
  LOG_DIR="$HOME/Library/Logs/jcv-prod-watch-deadman"
  PLIST="$HOME/Library/LaunchAgents/local.jcv.prod-watch-deadman.plist"

  CUR=$(readlink /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current)
  SHA=$(basename "$CUR")
  : "${SHA:?找不到 prod-watch/current 指向的 commit SHA}"
  git -C "$OPS_REPO" cat-file -e "${SHA}^{commit}" 2>/dev/null || git -C "$OPS_REPO" fetch --quiet origin main
  git -C "$OPS_REPO" rev-parse --verify "${SHA}^{commit}" >/dev/null
  echo "SOURCE_SHA=$SHA"
  STAGE=$(mktemp -d /private/tmp/deadman-install.XXXXXX)
  trap 'chmod -R u+w "$STAGE" 2>/dev/null || true; rm -rf "$STAGE"' EXIT
  git -C "$OPS_REPO" show "$SHA:macmini/prod-watch/deadman.py" > "$STAGE/deadman.py"
  git -C "$OPS_REPO" show "$SHA:macmini/prod-watch/test_deadman.py" > "$STAGE/test_deadman.py"
  git -C "$OPS_REPO" show "$SHA:macmini/prod-watch/local.jcv.prod-watch-deadman.plist" > "$STAGE/local.jcv.prod-watch-deadman.plist"

  TMPDIR="$STAGE" /usr/bin/python3 -I -B "$STAGE/test_deadman.py" -v

  mkdir -p "$DEST" "$LOG_DIR" "$(dirname "$PLIST")"
  chmod 0755 "$DEST"
  chmod 0700 "$LOG_DIR"
  install -m 0755 "$STAGE/deadman.py" "$DEST/deadman.py"
  /usr/bin/python3 -I -B "$DEST/deadman.py" --check-only

  sed "s|__HOME__|$HOME|g" "$STAGE/local.jcv.prod-watch-deadman.plist" > "$PLIST"
  plutil -lint "$PLIST"
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
)
```

### 讀回驗證

```sh
plutil -p "$HOME/Library/LaunchAgents/local.jcv.prod-watch-deadman.plist"
launchctl print "gui/$(id -u)/local.jcv.prod-watch-deadman" | grep -E 'state =|runs =|last exit code =|run interval ='
ls -la "$HOME/.local/libexec/jcv/deadman.py" "$HOME/Library/Logs/jcv-prod-watch-deadman/state.json"
```

確認：`last exit code = 0`、`state.json` 權限 `-rw-------`（`0600`）、`deadman.py` 與 repo `main` 一致（`ops_prod_check.py` 的 `manual-installs` 會比對）。

### 退回步驟（卸載並移走兩個檔）

```sh
UID_NUM=$(id -u)
LABEL=local.jcv.prod-watch-deadman
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SCRIPT="$HOME/.local/libexec/jcv/deadman.py"
BACKUP="$HOME/Library/Logs/jcv-prod-watch-deadman/rollback-$(date -u +%Y%m%dT%H%M%SZ)"

mkdir -p "$BACKUP"
launchctl bootout "gui/$UID_NUM/$LABEL" || true
test -e "$PLIST" && mv "$PLIST" "$BACKUP/"
test -e "$SCRIPT" && mv "$SCRIPT" "$BACKUP/"
launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 && echo "STILL_LOADED" || echo "UNLOADED_OK"
ls -la "$PLIST" "$SCRIPT" 2>&1 || true
```

確認：印出 `UNLOADED_OK`，兩個原路徑皆不存在；`ops_prod_check.py` 的 `manual-installs` 回到 `deadman 不適用（尚未安裝）`。

## 外接碟新段尾巴檢查（JO-65 / JO-70 / JO-72 / JO-76）

- 巡檢本身使用系統內建 `/usr/bin/python3`，讀取真正的外接碟 `/Volumes/T7 Shield` 時會被 macOS `sandboxd` 直接拒絕且不跳允許視窗。自 JO-70 起，改由獨立排程 `local.jcv.prod-watch-bands` 使用正式機 Python 3.14 執行 `prod_watch.py --bands-only`，每天台北時間 `07:10`、`07:40`、`12:10`（`RunAtLoad = false`，同一天查成後直接結束不重掃）。
- 平常的 `prod-watch` 巡檢**不再掃外接碟**，只唯讀讀取 `state_dir/bands.json` 放進報告的 `band_check` 欄位。`bands.json` 若有手動補查留下的 `manual_day` 記號，平常巡檢原樣保留；排程在 `manual_day` 等於當天時仍會實際自動掃描一次，成功後拿掉 `manual_day`（沒查成則原樣留著）。
- 每個 bundle 各自限時 90 秒唯讀檢查 `bands/` 裡滿 8 MiB、改過滿 30 分鐘的 `[0-9a-f]+` 段：檢查對象包含不在 `seen` 的新段、修改時間晚於 `checked_at` 的 `seen` 段，以及 `recheck` 清單裡的段（就算修改時間沒變也會再查一次）。讀最後 256 KiB 前先丟記憶體快取。
- 自 JO-76 起，**判成「壞」要同時符合三個條件**：
  1. 段尾連續 0 達 4 KiB。
  2. 連續 0 的長度（以整個 4 KiB 的格子計算，跟讀取的 256 KiB 相同；256 KiB 全部是 0 也算符合）是 16 KiB 的倍數。
  3. 下一段（段名為十六進位加 1、小寫、不補零，例如 `ff` 的下一段是 `100`）的前 4 KiB 不全是 0；讀下一段同樣跳過快取。下一段不存在、讀不到、或不到 4 KiB 時當成符合（寧可叫）。
- 不在 `seen` 的段符合全部三個條件就直接算壞；在 `seen` 的段只有在**不在 `zero`** 時才算壞，在 `zero` 裡的仍算正常。原本在 `zero` 的段若後來改成尾巴不是 0，就從 `zero` 移除。
- 只符合第一個條件（尾巴連續 0 達 4 KiB，但不是 16 KiB 倍數或下一段前 4 KiB 全 0）的稱為「**自然空位**」：算查過（進 `seen`）、不通知、不進 `bad`，也不進 `zero`（這樣之後若真的寫壞仍抓得到）。每個 bundle 摘要多一欄 `natural_count`（這一輪新看到的自然空位段數），通知文字不變。
- 狀態記在 `state_dir/bands.json`（不進 `active_issues`、不發恢復、不影響主巡檢 `ok`），schema 維持 `jcv.prod-watch-bands/v2` 不變；每個 bundle 的選填欄位：
  - `zero`：尾巴本來就是 0、而且算正常的段名清單（舊有已知清單照舊，自然空位不放進 `zero`）。
  - `checked_at`：上次**全部判完**（沒有逾時、沒有「沒判到」）的那次掃描開始時間減 30 分鐘（epoch 秒，數字），與 `day` 同一次存檔；沒判完或逾時則保留舊值，下次再查同一批。
  - `recheck`：這一輪因新長出來或又被寫過而查、結果沒壞的段名清單。下一個日期那一輪除了照舊要查的以外，也會把 `recheck` 裡的段再查一次（就算修改時間沒變），用來抓寫完一段時間後才變成 0 的段；只有真的查到結果、沒壞且期間沒再被寫過才拿掉（列資料夾沒看到或跳過沒判的段會留在 `recheck` 等下一天，不算沒查成也不多叫），又被寫過的留到再下一天。同一天的 `07:10`、`07:40`、`12:10` 不重複查也不會提前把 `recheck` 用掉；若那一輪沒查成（逾時、讀不到），`recheck` 會保留。
  - `natural_count`：上一輪完成時新看到的自然空位段數（非負整數）。
- **升級與退回**：缺少 `zero` 或 `checked_at`（新裝、剛升級或欄位型別不對）時，不會把整份 `bands.json` 當成壞掉重建，原本的 `seen`、`bad`、`told` 全部保留；該次會用不進快取的讀法（6 條執行緒、不逐段丟快取）讀一次所有滿的 `seen` 段尾巴把符合三個條件的段記進 `zero`，這一次只記、不叫（同一輪裡不在 `seen` 的新段仍照原本規則判壞並通知）。舊的 `bands.json` 沒有 `recheck` 或 `natural_count` 可直接使用，不觸發重建、不多叫；型別不對的 `recheck` 當成空清單、型別不對的 `natural_count` 當成 `0`。只有整個狀態檔損壞時才會改名成 `bands.<時間>.bad` 並重建基準。**退回舊版不用改 `bands.json`**，舊版會忽略這些選填欄位。
- `--bands-only` 當天全部查成且無寫入／通知錯誤回 `0`，否則回 `1`。
- 通知有三種：建立基準（或紀錄壞掉重建基準）、壞段（「有 N 段尾巴變成 0」，只報一次，送出失敗下輪補送）、台北 `12:00` 後當天仍沒查成（包含 `day` 是今天但 `manual_day` 也是今天而自動還沒查成，每天最多一次）。
- 收到壞段通知：**先不要刪原件**，叫 t8 查出是哪個檔再決定處置。
- 要關閉或改路徑：在外部 `config.json` 設 `"band_check": {"bundles": []}`（或自訂路徑陣列）。

### 第一次建 `zero` 的前後各做一次（新裝、從舊格式升級、欄位壞掉重建都算）

寫壞的段和本來就是 0 的段內容一樣，如果剛好在建立 `zero` 那段時間內寫壞、下一輪重試時會被收進 `zero` 而沒人知道，程式本身分不出來，只能跟建立前的紀錄比。

- **前**：新版上線（或觸發 `zero` 重建）之前，從有外接碟權限的終端機執行下列指令，用這個 repo 的 `band_check.py` 的 `scan_baseline()` 對兩個 bundle 各讀一次，把建立時間 `created_at` 和 `zero` 清單存到 `state_dir` 以外的 JSON 檔（唯讀外接碟，不寫 `bands.json`）。`CHECKER` 填已審查過的新版那份：還沒合併就填任務 worktree 裡的，合併後才用主 checkout 的；`OUT` 填一個重開機不會清掉的資料夾路徑。若回報有 `unchecked`（沒判到），請重跑直到全部判完。

```sh
CHECKER="/填已審查新版/macmini/prod-watch/band_check.py"
OUT="/填一個重開機不會清掉的資料夾/bands-zero-before.json"
/usr/bin/python3 -I -B - "$CHECKER" "$OUT" <<'PY'
import json, runpy, sys, time
from pathlib import Path

mod = runpy.run_path(sys.argv[1])
if "scan_baseline" not in mod:
    raise SystemExit("這份 band_check.py 是舊版，沒有 scan_baseline，換成新版的路徑")
out_path = Path(sys.argv[2])
bpaths = sys.argv[3:] or list(mod["DEFAULT_BUNDLES"])
created_at = time.time()
bundles = {}
for bpath in bpaths:
    res = mod["scan_baseline"](bpath)
    if res["unchecked"]:
        raise SystemExit(f"{bpath} 有 {len(res['unchecked'])} 段沒判到，請重跑：{res['unchecked'][0]}")
    bundles[bpath] = res["zero"]
out_path.parent.mkdir(parents=True, exist_ok=True)
tmp = out_path.with_suffix(out_path.suffix + ".tmp")
tmp.write_text(
    json.dumps({"created_at": created_at, "bundles": bundles}, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8",
)
tmp.replace(out_path)
for bpath, zeros in sorted(bundles.items()):
    print(bpath, "zero=", len(zeros))
PY
```

- **後**：等排程自己跑完、`bands.json` 已經寫入 `zero` 之後，執行下列指令算「`bands.json` 的 `zero` 減掉前面那份」。`BEFORE` 填跟前面相同的路徑。腳本會先確認前一份和 `bands.json` 的 bundle 集合一致且都是非空字串清單，並確認每個 bundle 的 `day` 是今天（Asia/Taipei）且 `checked_at` 加 1800 秒晚於前一份的 `created_at`；任何一項不符合就會停下來請你等排程跑完。差集要是空的；不是空的會完整印出每一段，請把那幾段當成寫壞處理：**先不要刪原件**，叫 t8 查是哪個檔。
  - 注意：前後兩份之間，如果原本有內容的段後來正常被清空，也會出現在差集裡；所以差集代表「要查」，不是「一定壞」。

```sh
BEFORE="/填一個重開機不會清掉的資料夾/bands-zero-before.json"
BANDS="$HOME/Library/Logs/jiucai-disk-watch/bands.json"
/usr/bin/python3 -I -B - "$BEFORE" "$BANDS" <<'PY'
from datetime import datetime, timedelta, timezone
import json, math, sys
from pathlib import Path

before_doc = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
after_doc = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
if not isinstance(before_doc, dict) or not isinstance(after_doc, dict):
    raise SystemExit("輸入 JSON 格式不對")
created_at = before_doc.get("created_at")
if not (isinstance(created_at, (int, float)) and not isinstance(created_at, bool) and math.isfinite(created_at)):
    raise SystemExit("前一份缺少有效的 created_at，請重跑「前」步驟")
before = before_doc.get("bundles")
after = after_doc.get("bundles")
if (
    not isinstance(before, dict)
    or not before
    or not all(isinstance(k, str) and isinstance(v, list) and all(isinstance(x, str) for x in v) for k, v in before.items())
):
    raise SystemExit("前一份的 bundles 不是有效的非空字串清單，請重跑「前」步驟")
if not isinstance(after, dict) or set(before.keys()) != set(after.keys()):
    raise SystemExit("前一份與 bands.json 的 bundle 集合不一致，請確認後再比")
taipei = timezone(timedelta(hours=8))
today = datetime.now(taipei).date().isoformat()
extra_total = 0
for bpath, prev_zeros in sorted(before.items()):
    entry = after.get(bpath)
    if not isinstance(entry, dict) or not isinstance(entry.get("zero"), list) or not all(isinstance(x, str) for x in entry["zero"]):
        raise SystemExit(f"{bpath} 在 bands.json 還沒有完整的 zero 清單，請等排程跑完再比")
    if entry.get("day") != today:
        raise SystemExit(f"{bpath} 的 day 不是今天（{entry.get('day')}），請等排程跑完再比")
    checked_at = entry.get("checked_at")
    if not (isinstance(checked_at, (int, float)) and not isinstance(checked_at, bool) and math.isfinite(checked_at)):
        raise SystemExit(f"{bpath} 在 bands.json 還沒有有效的 checked_at，請等排程跑完再比")
    if checked_at + 1800 <= created_at:
        raise SystemExit(f"{bpath} 的 checked_at 還早於前一份建立時間，請等排程跑完再比")
    added = sorted(set(entry["zero"]) - set(prev_zeros))
    extra_total += len(added)
    print(bpath, "added=", len(added), added)
if extra_total:
    raise SystemExit(f"差集共 {extra_total} 段，請不要刪原件，叫 t8 查是哪個檔")
print("DIFF_EMPTY_OK")
PY
```

### 步驟一：載入並馬上叫一次（本人答「裝」後才執行）

> **注意**：JO-70 合併上線後、這支排程裝好之前，平常的巡檢不會再掃外接碟，也不會發「今天還沒查成」，所以**合併要跟安裝排在同一天**。

確認 `prod-watch/current` 已更新至包含 `--bands-only` 的已上線版本後，從 `prod-watch/current` 指到的 commit SHA 取出 plist 範本（不讀 `origin/main` 或工作目錄當下的 HEAD，避免 main 比上線版新）、替換 `__HOME__`、檢查格式、載入排程並立即觸發一次：

```sh
(
  set -eu
  OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
  RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
  PLIST="$HOME/Library/LaunchAgents/local.jcv.prod-watch-bands.plist"
  LOG_DIR="$HOME/Library/Logs/jiucai-disk-watch"

  CUR=$(readlink "$RUNTIME_ROOT/current")
  SHA=$(basename "$CUR")
  : "${SHA:?找不到 prod-watch/current 指向的 commit SHA}"
  git -C "$OPS_REPO" cat-file -e "${SHA}^{commit}" 2>/dev/null || git -C "$OPS_REPO" fetch --quiet origin main
  git -C "$OPS_REPO" rev-parse --verify "${SHA}^{commit}" >/dev/null
  echo "SOURCE_SHA=$SHA"
  grep -q -- '--bands-only' "$RUNTIME_ROOT/current/prod_watch.py"
  mkdir -p "$LOG_DIR" "$(dirname "$PLIST")"
  git -C "$OPS_REPO" show "$SHA:macmini/prod-watch/local.jcv.prod-watch-bands.plist" | sed "s|__HOME__|$HOME|g" > "$PLIST"
  plutil -lint "$PLIST"
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  launchctl kickstart -k "gui/$(id -u)/local.jcv.prod-watch-bands"
)
```

### 步驟二：第一次按「允許」

排程第一次由 launchd 以 Python 3.14 存取 `/Volumes/T7 Shield` 時，macOS 螢幕會跳出權限視窗並等待點擊。請本人於 mac-mini 螢幕前（或遠端畫面）按「允許」。

- 若等待點擊期間該輪 90 秒掃描逾時，按完「允許」後可重觸發一次：`launchctl kickstart -k "gui/$(id -u)/local.jcv.prod-watch-bands"`。
- **換 Python 版本會再跳一次允許**：升級或更換 `ProgramArguments[0]` 指向的 Python 3.14 版本後，需再次於 mac-mini 螢幕前按「允許」。

### 步驟三：讀回驗證

```sh
PLIST="$HOME/Library/LaunchAgents/local.jcv.prod-watch-bands.plist"
plutil -p "$PLIST"
launchctl print "gui/$(id -u)/local.jcv.prod-watch-bands" | grep -E 'state =|runs =|last exit code =|"(Hour|Minute)"'
ls -la "$HOME/Library/Logs/jiucai-disk-watch/bands.json" "$HOME/Library/Logs/jiucai-disk-watch/prod-watch-bands.log" "$HOME/Library/Logs/jiucai-disk-watch/prod-watch-bands.err.log"
/usr/bin/python3 -I - "$HOME/Library/Logs/jiucai-disk-watch/bands.json" <<'PY'
import json
import sys
from pathlib import Path

doc = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for path, entry in sorted(doc.get("bundles", {}).items()):
    print(path, "seen=", len(entry.get("seen", [])), "bad=", len(entry.get("bad", [])), "day=", entry.get("day"), "manual_day=", entry.get("manual_day"))
PY
```

確認：`Hour`/`Minute` 為 `7:10`、`7:40`、`12:10`，`last exit code = 0`，`bands.json` 有兩份 bundle 且 `day` 為當天、**沒有 `manual_day`**（`manual_day= None`），`JCV-Projects` 段數約 38,000 段。

### 步驟四：同一天加入巡檢監看名單並 `--check-only` 驗證

在**同一天**將 `local.jcv.prod-watch-bands`（`kind: "scheduled"`、`group: "ops"`、`allowed_exit_codes: [0]`）從 `current/config.default.json` 同步進外部 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json` 的 `launchd.services`（修改前先備份），並以 `--check-only` 驗證：

- **即使前面叫一次沒有成功，也要當天加進監看名單讓失敗時手機會響；或是照下方退回步驟完整卸掉，不可以留著沒人看。**

```sh
RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch
/usr/bin/python3 -I -B "$RUNTIME_ROOT/current/prod_watch.py" --config "$RUNTIME_ROOT/config.json" --check-only
```

### 退回步驟

```sh
UID_NUM=$(id -u)
LABEL=local.jcv.prod-watch-bands
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
BACKUP="$HOME/Library/Logs/jiucai-disk-watch/plist-backups/rollback-bands-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP"
launchctl bootout "gui/$UID_NUM/$LABEL" || true
test -e "$PLIST" && mv "$PLIST" "$BACKUP/"
launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 && echo "STILL_LOADED" || echo "UNLOADED_OK"
```

退回後同步從外部 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json` 移除 `local.jcv.prod-watch-bands` 並以 `--check-only` 驗證；`bands.json` 保留不刪。

### 對 `ops_prod_check.py` 的影響

- `local.jcv.prod-watch-bands.plist` 含 `__HOME__` 替換且由 launchd 載入，依既有規則不列入 `ops_prod_check.py` 的 `MANUAL_INSTALLS`（比照 `local.jcv.prod-watch-deadman.plist` 與 `local.jcv.drive-backup-pd-daily.plist`）。`prod_watch.py` 與 `band_check.py` 已由 CD 自動部署至 `prod-watch/current/`。
- 排程 plist 會自動由 `ops_prod_check.py` 的 `prod-schedule-paths` 檢查是否誤指開發目錄；排程載入與結束碼由 `prod-watch` 的 `launchd.services` 監看。

## 放料暫存自動搬移（JO-64）

- **搬什麼**：每天台北 `04:15–05:30`，將滿 14 天的 `YYYY-MM-DD-*` 輪內 `NN-snapshot.json` 與 `NN-packet/` 抄到 `/Volumes/JCV-Projects/offload/podcast-feed-runs`；隔天用 `band_check.cold()` 兩邊核對 SHA-256 一致才刪內碟。一天最多刪一輪昨日已抄者並再抄下一輪，每次推進一件；小檔與 `ambush-cache/` 不動。
- **收到「核對不對」通知**：已經停下來，沒有再刪（若前次曾部分刪除，部分檔可能已不在內碟）。不要手動刪任何檔案，交由 t8 檢查外接碟與該檔內容；該輪當天跳過，其餘輪次繼續。
- **收到「三天沒搬成」通知**：依原因排查（放料排程是否卡住、外接碟是否掛載、剩餘空間是否低於 40 GiB），或交由 t8 處理。
- **看清單／搬回來**：`python3 -I -B current/feed_offload.py --plan` 唯讀列出待搬輪次與大小；`python3 -I -B current/feed_offload.py --restore <輪>` 核對後還原（內碟已有不同內容會停）。
- **怎麼關**：在外部 `config.json` 加上 `"feed_offload": false`。
