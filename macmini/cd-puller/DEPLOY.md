# mac-mini 拉取式 CD 通用部署器操作卡（CD-0）

> **工單範圍聲明**：第一～五節為 **CD-0**（通用引擎、契約驗證與歷史試點／觀察操作卡），**第六節為已核准的方案 B 獨立 `local.jcv.cd-puller.plist` 安裝步驟**。全手冊嚴格遵守不動開發區、不用 `sudo`、不印任何憑證內容。CD-1～CD-5（五個 repo 的 `deploy/cd.json` 導入）為後續獨立工單。
>
> **卡號對應（HA 2026-12-09 22:0x 裁示）**：CD-1 `jcv-ops`、CD-2 `jcv-courses-v2`、CD-4 `jcv-podcast`、CD-5 `portfolio-dashboard`。**CD-3 `jcv-self-media` 註銷**：自媒體沒有正式執行物，研究層成果是交判斷包給課程 P4，沒有可換版的東西；registry 中 `qw2811569/jcv-self-media` 永久 `enabled=false`，不補 `deploy/cd.json`。各庫契約由該庫助理施工，jcv-ops 負責驗收與開啟 registry。

---

## 一、元件與目錄佈局

正式部署到 mac-mini 時，程式碼與運行資料分離如下（全部在 `/Volumes/JCV-Projects/runtime/`，不碰 `~/app` 或 `/Volumes/JCV-Projects/app/` 開發區）：

- **不可變程式目錄**：`/Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/releases/<sha>/`（`current` symlink 指向現行核准版），只含：
  - `cd_puller.py`
  - `validate_contract.py`
  - `cd-contract.v1.schema.json`
  - `pilot-wrapper.sh`
- **CD 控制狀態目錄**（`0700`）：`/Volumes/JCV-Projects/runtime/_cd/`
  - `registry.json`：五庫白名單（固定 HTTPS URL、正式分支、`allowed_runtime_roots`）
  - `mirrors/<owner>__<repo>.git`：唯讀 bare mirror（禁用 shallow / grafts / replace refs）
  - `state.json`（`0600`）：各 repo 已完成 SHA、ETag 快取、封鎖 SHA，以及各元件現行/前版 SHA、連敗次數與熔斷狀態
  - `cd.lock`（`0600`）：全域互斥鎖，五庫共用、每輪最多只切換一個元件
  - `receipts/`（`0700` 內含 `0600` JSON）：每次換版、回退、熔斷與人工閘門收據
  - `maintenance/`：換版中 5 分鐘短效維護標記
  - `logs/`：`cd-puller.log`

---

## 二、上線前唯讀檢查（不印密鑰值）

在 mac-mini 一般帳號 `chenkuichen` 終端機執行：

```sh
test "$(id -un)" = chenkuichen && echo USER_OK
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
test -x "$PY" && "$PY" --version
df -h /Volumes/JCV-Projects
ENV_FILE="$HOME/.config/jcv/portfolio-dashboard/portfolio-runtime.env"
stat -f '%Su %Sp %N' "$ENV_FILE"
grep -E '^(export[[:space:]]+)?(TELEGRAM_ALERT_ENABLED|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID)=' "$ENV_FILE" | cut -d= -f1
```

確認全部符合：
1. `"$PY" --version` 顯示 `Python 3.14.11`。`cd_puller.py` 與 `validate_contract.py` 只用標準函式庫，仍相容 3.9。
2. `/Volumes/JCV-Projects` 已掛載且可用空間 `>= 10 GiB`（低於 `10 GiB` 時 `cd_puller.py` 會直接拒跑）。
3. `portfolio-runtime.env` 權限為 `0600` 且三個鍵名存在（**禁止印出 `.env` 內容或任何密鑰值**）。
4. 若納管私人 repo（如 `qw2811569/jcv-ops`），另確認 `~/.config/jcv-ops/alert.env` 為 `0600` 且含唯讀 `GITHUB_TOKEN` 鍵名（不印值）。

---

## 三、部署 `cd-puller` 引擎與初始化 `_cd`（需本人核准後由 HA 執行）

假設 `/Volumes/JCV-Projects/app/jcv-ops` 已更新至審查合併後的 `main` commit：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
COMMIT=$(git -C "$OPS_REPO" rev-parse HEAD)
REL_DIR="/Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/releases/$COMMIT"
CUR_LINK="/Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current"

# 1. 先跑離線單測
/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B "$OPS_REPO/macmini/cd-puller/test_cd_puller.py" -v

# 2. 寫入不可變 release 目錄並原子切換 current symlink
mkdir -p "$REL_DIR" /Volumes/JCV-Projects/runtime/_cd/logs
chmod 700 /Volumes/JCV-Projects/runtime/_cd
install -m 0755 "$OPS_REPO/macmini/cd-puller/cd_puller.py" "$REL_DIR/cd_puller.py"
install -m 0755 "$OPS_REPO/macmini/cd-puller/validate_contract.py" "$REL_DIR/validate_contract.py"
install -m 0644 "$OPS_REPO/macmini/cd-puller/cd-contract.v1.schema.json" "$REL_DIR/cd-contract.v1.schema.json"
install -m 0755 "$OPS_REPO/macmini/cd-puller/pilot-wrapper.sh" "$REL_DIR/pilot-wrapper.sh"
/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I "$REL_DIR/cd_puller.py" atomic-link --target "$REL_DIR" --link "$CUR_LINK"

# 3. 初始化 registry.json（所有 repo 預設 enabled=false，待 CD-1、CD-2、CD-4、CD-5 逐一開啟；CD-3 self-media 已註銷、永久關閉）
install -m 0644 "$OPS_REPO/macmini/cd-puller/registry.example.json" /Volumes/JCV-Projects/runtime/_cd/registry.json
```

---

## 四、試點排程掛載（歷史方案 A：零新增 plist，掛在 `com.jiucai.mac-disk-watch`）

> **歷史紀錄**：本節為 CD-0 試點期間之方案 A，已於 2026-12-11 由本人核准改採獨立 LaunchAgent 方案 B；正式安裝與切換步驟請見第六節。

試點階段**不新增 `.plist`**，透過 `pilot-wrapper.sh` 接在既有 `com.jiucai.mac-disk-watch`（每 900 秒一次）上：

- **執行順序**：先跑唯讀的 `prod_watch.py`（送出巡檢告警），再以獨立子行程跑 `cd_puller.py run --budget-sec 240`。
- **錯誤隔離**：`cd_puller.py` 任何非零結束碼只記錄 stderr，**絕不覆寫或影響 `prod_watch.py` 的結束碼**。

### 1. 備份並更新 `com.jiucai.mac-disk-watch.plist`（先開啟 `CD_DRY_RUN=1`）

```sh
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
BACKUP_DIR="$HOME/Library/Logs/jiucai-disk-watch/plist-backups"
mkdir -p "$BACKUP_DIR"
cp -p "$PLIST" "$BACKUP_DIR/com.jiucai.mac-disk-watch.plist.pre-cd-puller"

/usr/bin/python3 -I - "$PLIST" <<'PY'
import plistlib
import sys
from pathlib import Path

plist_path = Path(sys.argv[1])
with plist_path.open("rb") as f:
    data = plistlib.load(f)
data["ProgramArguments"] = [
    "/bin/bash",
    "/Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/pilot-wrapper.sh",
]
env = dict(data.get("EnvironmentVariables") or {})
env["CD_DRY_RUN"] = "1"
env["CD_BUDGET_SEC"] = "240"
data["EnvironmentVariables"] = env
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

### 2. 立即單次驗證

```sh
/usr/bin/python3 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py run \
  --registry /Volumes/JCV-Projects/runtime/_cd/registry.json --dry-run
```

---

## 五、mac-mini 48 小時 `--dry-run` 觀察程序

在進入 CD-1（正式開啟自動換版）前，必須維持 `CD_DRY_RUN=1` 在試點排程連續觀察 **48 小時（約 192 輪 900 秒 tick）**：

1. **前置確認（第 0 小時）**：
   - 確認 `/Volumes/JCV-Projects/runtime/_cd/registry.json` 狀態與目標一致：
     - 若全部 repo 為 `enabled: false`（`registry.example.json` 預設），每輪輸出應為 `ok: true`、`api_calls: 0`、`repos: []`。
     - 若已針對某個測試目標設為 `enabled: true` 且啟用 `--dry-run`，因 `--dry-run` 不寫入 `state.json`，若無既有 `state.json`，每輪會探測遠端與 CI 並輸出 `WOULD_DEPLOY`／`WAIT_WINDOW`／`WAIT_CI`／`NO_MATCHING_COMPONENTS`（僅在已有 `state.json` 且 `last_completed_sha == remote_sha` 時才回報 `NO_CHANGE` 且 `api_calls: 0`）。
   - 確認 `com.jiucai.mac-disk-watch` 在 15 分鐘後開始產出 `/Volumes/JCV-Projects/runtime/_cd/logs/cd-puller.log`，且 `prod_watch` 的 `latest.json`／`prod-watch-state.json` 仍正常更新。
2. **第 24 小時與第 48 小時核對項目**：
   ```sh
   # 1. 排程運行計數與結束碼（應穩定遞增且 last exit code = 0）
   launchctl print "gui/$(id -u)/com.jiucai.mac-disk-watch" | grep -E 'state =|runs =|last exit code ='

   # 2. 統計最近 192 筆 dry-run 紀錄，確認無錯誤、無誤切換
   tail -n 200 /Volumes/JCV-Projects/runtime/_cd/logs/cd-puller.log

   # 3. 確認禁止窗與 dry-run 計畫輸出（例如 WAIT_WINDOW、WOULD_DEPLOY、NO_CHANGE、NO_MATCHING_COMPONENTS）
   grep -E 'WAIT_WINDOW|NO_CHANGE|NO_MATCHING_COMPONENTS|WOULD_DEPLOY|ERROR|FAILED' /Volumes/JCV-Projects/runtime/_cd/logs/cd-puller.log | tail -n 50

   # 4. 確認無人觸動線上目錄或 state.json
   ls -la /Volumes/JCV-Projects/runtime/_cd/
   ```
3. **48 小時通過標準（缺一不可）**：
   - 連續 48 小時（>= 190 輪）`com.jiucai.mac-disk-watch` 的 `last exit code = 0`，`prod_watch.py` 巡檢無中斷、無延遲告警。
   - 無新 commit（`enabled: true` 且已有 `state.json` 的 `last_completed_sha == remote_sha`）或 `enabled: false` 時 `api_calls = 0`（`NO_CHANGE`）；有新 commit 但未命中元件路徑時應回報 `NO_MATCHING_COMPONENTS`；沒有任何非預期的 Telegram 告警或誤報。
   - 落在禁止窗與 `budget_sec` 邊界內的 tick（當目標元件進入演練評估時）正確輸出 `WAIT_WINDOW`。
   - 任何 runtime `current` symlink、launchd plist 與 `state.json` 在 `--dry-run` 期間維持 **零異動**。

---

## 六、正式排程：獨立 `local.jcv.cd-puller.plist`（已核准的方案 B）

本節為**已核准的方案 B**（本人於 2026-12-11 核准），使用本目錄的 [`local.jcv.cd-puller.plist`](local.jcv.cd-puller.plist) 作為五庫共用的獨立 LaunchAgent，使 `com.jiucai.mac-disk-watch` 專責唯讀巡檢、`local.jcv.cd-puller` 專責拉取式 CD，並已將 `local.jcv.cd-puller` 納進 `macmini/prod-watch/config.json` 的 `scheduled` 監看清單。

在 mac-mini 一般帳號 `chenkuichen` 終端機依序執行以下步驟：

### a. 備份 `com.jiucai.mac-disk-watch.plist`

```sh
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
BACKUP_DIR="$HOME/Library/Logs/jiucai-disk-watch/plist-backups"
BACKUP="$BACKUP_DIR/com.jiucai.mac-disk-watch.plist.pre-independent-cd-puller"
mkdir -p "$BACKUP_DIR"
[ -e "$BACKUP" ] || cp -p "$PLIST" "$BACKUP"
```

### b. 改寫 `com.jiucai.mac-disk-watch.plist` 為純跑 `current/prod_watch.py` 並移除 `EnvironmentVariables`

> **重要**：**不可直接還原 `.pre-cd-puller` 備份**，因為它指向舊的扁平路徑 `prod-watch/prod_watch.py`，而 CD 換版切的是 `current`，直接還原會導致換版不會生效。請直接執行下方腳本改寫 `ProgramArguments` 並移除整個 `EnvironmentVariables`：

```sh
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I - "$PLIST" <<'PY'
import plistlib
import sys
from pathlib import Path

plist_path = Path(sys.argv[1])
with plist_path.open("rb") as f:
    data = plistlib.load(f)
data["ProgramArguments"] = [
    "/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14",
    "-I",
    "/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/prod_watch.py",
    "--config",
    "/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json",
]
data.pop("EnvironmentVariables", None)
with plist_path.open("wb") as f:
    plistlib.dump(data, f, sort_keys=True)
PY
```

### c. 驗證並重載 `com.jiucai.mac-disk-watch`

```sh
UID_NUM=$(id -u)
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
plutil -lint "$PLIST"
launchctl bootout "gui/$UID_NUM/com.jiucai.mac-disk-watch"
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
launchctl print "gui/$UID_NUM/com.jiucai.mac-disk-watch" | grep -E 'state =|runs =|last exit code =|program ='
```

### d. 安裝並載入 `local.jcv.cd-puller.plist`

> **提醒**：
> 1. `local.jcv.cd-puller.plist` **不含 `--dry-run` 旗標**；載入後只要 `/Volumes/JCV-Projects/runtime/_cd/registry.json` 中有 repo 設為 `enabled: true`，就會進入正式換版。載入前請先核對 `registry.json` 啟用清單並手動跑一次 `--dry-run` 確認。
> 2. `RunAtLoad` 為 `false`，因此第一輪會在載入後約 **120 秒**才觸發。排程每 **120 秒（2 分鐘）**跑一次，單輪 `--budget-sec` 上限為 **1200 秒**（元件自己的 `budget_sec` 照舊是該元件的上限）。

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
CD_PLIST="$HOME/Library/LaunchAgents/local.jcv.cd-puller.plist"
UID_NUM=$(id -u)

# 1. 載入前先確認 registry 啟用清單與單次 dry-run
/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py status \
  --registry /Volumes/JCV-Projects/runtime/_cd/registry.json
/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py run \
  --registry /Volumes/JCV-Projects/runtime/_cd/registry.json --dry-run

# 2. 安裝並載入獨立排程
mkdir -p /Volumes/JCV-Projects/runtime/_cd/logs /Volumes/JCV-Projects/runtime/_cd/npm-cache
install -m 0644 "$OPS_REPO/macmini/cd-puller/local.jcv.cd-puller.plist" "$CD_PLIST"
plutil -lint "$CD_PLIST"
launchctl bootstrap "gui/$UID_NUM" "$CD_PLIST"
launchctl print "gui/$UID_NUM/local.jcv.cd-puller" | grep -E 'state =|runs =|last exit code =|program ='
```

完成載入確認 `local.jcv.cd-puller` 已存在於 launchd 後，再比對 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json` 與 `current/config.default.json`，將 `local.jcv.cd-puller` 同步納入本機 `prod-watch/config.json` 的 `launchd.services`（須在 `bootstrap` 之後才同步，避免提前觸發 `not_loaded` 告警）。

### e. 退回步驟

若先前已將 `local.jcv.cd-puller` 納入本機 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json`，請先將該筆監看項目自本機 `config.json` 移除（避免退回卸載後 `prod_watch` 誤報 `not_loaded`）；接著卸載 `local.jcv.cd-puller` 並將 plist 移入備份資料夾（**不刪除**）；需要時再把 `com.jiucai.mac-disk-watch.plist` 還原成 `.pre-independent-cd-puller` 備份並重載：

```sh
UID_NUM=$(id -u)
BACKUP_DIR="$HOME/Library/Logs/jiucai-disk-watch/plist-backups"
CD_PLIST="$HOME/Library/LaunchAgents/local.jcv.cd-puller.plist"
mkdir -p "$BACKUP_DIR"
launchctl bootout "gui/$UID_NUM/local.jcv.cd-puller"
mv "$CD_PLIST" "$BACKUP_DIR/local.jcv.cd-puller.plist.disabled.$(date -u +%Y%m%dT%H%M%SZ)"

# 需要時再還原 com.jiucai.mac-disk-watch.plist 至獨立化前狀態並重載：
PLIST="$HOME/Library/LaunchAgents/com.jiucai.mac-disk-watch.plist"
cp -p "$BACKUP_DIR/com.jiucai.mac-disk-watch.plist.pre-independent-cd-puller" "$PLIST"
plutil -lint "$PLIST"
launchctl bootout "gui/$UID_NUM/com.jiucai.mac-disk-watch"
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
```

### f. 注意事項（首輪自動換版無前版 SHA）

某元件**第一次**自動換版時，`state.json` 還沒有前版 SHA；那一輪若 `activate` 或 `healthcheck` 失敗，引擎會回報 `ROLLBACK_FAILED`（無前版可回退）並暫停該元件，`current` 會留在壞版。所以首輪換版要有人看著，失敗就照 [`macmini/prod-watch/DEPLOY.md`](../prod-watch/DEPLOY.md) 回退層級 A 手動切回 `releases/bootstrap-*`。自第二次換版起，因 `state.json` 已有前版 SHA，才會自動退回。

---

## 七、日常維運與緊急處置

- **禁止時段規則**：`DEFAULT_GLOBAL_BLACKOUT_WINDOWS` 只留一條：**每天 22:20–00:20（夜間結算，跨午夜）**（保留名稱與非空 tuple 型別供外部安裝程式檢查）。平日 15:00–23:00、00:00–00:15、週三週五 13:00–22:00、每小時兩段皆已移除，改由各庫 `deploy/cd.json` 頂層與元件層的 `blackout_windows` 自行宣告。`evaluate_blackout` 演算法不變。
- **「正在忙」結束碼 75（`WAIT_BUSY`）與「要人看過才裝」結束碼 76（`WAIT_HUMAN`）約定**：
  - `preflight`、`prepare_release` 任一步回結束碼 `75`：代表現在有排程在忙、等一下再試。引擎不將該版寫入 `blocked_shas`、不計連敗次數、不發失敗通知，清掉這次建立的 `release_dir`（若存在且非捷徑），回報 `WAIT_BUSY`（`detail` 附該步最後一行輸出，照舊遮掉憑證），下一輪重試。
  - `preflight`、`prepare_release` 任一步回結束碼 `76`：代表要人看過才裝。不封鎖、不計連敗、清掉 `release_dir`、下一輪重試，狀態叫 `WAIT_HUMAN`，同一版**立即通知一次**（寫明最後一行輸出在等什麼）；人處理完讓那一步回 `0` 就自動接著裝。`activate` 回 `76` 照舊算失敗。
  - `activate` 回 `75`：若沒有前一版，照失敗流程走；若有前一版且 `current` 尚未切到新版，先用前一版跑一次 `healthcheck`，過了就當成忙（清掉新 `release_dir`、不計失敗），沒過或 `current` 已切過去就照退回流程走。
  - 其他非 0 結束碼照舊算失敗。
- **清舊版紀錄與預覽**：收據在刪舊版前會多記一欄 `releases_before_prune`（當時全部 release 名稱）；`run --dry-run` 遇到 `WOULD_DEPLOY` 時會多印 `would_prune`（裝完會刪掉哪些舊版，前一版與這次要裝的不會在裡面）。
- **逐項認 PR 檢查與裝好後追看主線**：
  - 主線某項必要檢查還在跑或尚未出現（且這一版主線從未紅過）時，若 `GET /repos/{repo}/commits/{sha}/pulls` 找得到**剛好一張**已合併 PR、`merge_commit_sha` 等於這個版本、`base.ref` 等於登記分支，且本機鏡像 `git rev-parse <sha>^{tree}` 跟 `GET /repos/{repo}/git/commits/{head_sha}` 的 `tree.sha` 完全相同，就改認該 PR head 上同名檢查的最新結果（僅認 `success`）。主線已跑完的檢查一律以主線為準，主線紅就是紅（`CI_FAILED` 照舊）；**同一版主線只要紅過一次，之後即使重跑中也不再借 PR，只等主線自己綠**。
  - **新鮮度與節流（成功和失敗都算一次，含 304 與無快取）**：
    - 主線 `check-runs`：每 **5 分鐘**最多查一次（2 分鐘排程實際每 6 分鐘查一次 = 每小時 10 次）。最近一次查詢失敗或超過 5 分鐘未成功，舊結果不得用來放行；節流跳過的那幾輪不會清除 `github_wait_tracker`，保留原本的「連不上 GitHub」計時與通知。
    - PR 查詢：`/pulls` 回空或尚未合併時，可能是 GitHub 慢半拍，合併後 **15 分鐘內**照每 5 分鐘重查，過了才定案不認；tree 不同、分支不對、有兩張 PR 則當場定案。tree 與 PR metadata 成功後只查一次並記在 `state.json`。
    - PR head `check-runs`：每 **10 分鐘**最多查一次（含 ETag／304；失敗也計次並立即取消舊綠燈的放行資格）。
    - 每輪紀錄的 `api_calls` 包含失敗與 304 請求。最忙情境（4 條分支啟用、2 條同時活動、每小時 30 輪，304 照算一次）：兩條 PR 都在跑 **36 次/小時**、兩條持續 403 **20 次/小時**、兩條等禁止時段 **20 次/小時**、兩條持續 `WAIT_BUSY` **20 次/小時**，全部低於 40 次。
  - **裝好後追看主線**：用 PR 結果裝好的版本，之後繼續追看主線必要檢查（最多每 5 分鐘一次），直到**主線全部跑完（綠或紅）**、分支出現新版本或滿 24 小時。若主線之後變紅，送一則 `CI_FAILED` 通知（文字寫「這版已經先裝好了，沒有自動退回」），**不自動退回、不封鎖**，裝前與裝後分開去重；第一次看到紅就寫入 `pending_notifications`，即使分支換新版本或重跑轉綠也補送到成功。滿 24 小時仍未跑完則停止追看並記在紀錄裡，不發通知。
  - **來源與錯誤隔離**：每輪紀錄與收據多選填欄位 `ci_source`（`main` 或 `pr:<編號>`）及 `ci_pr_checks`（列出改認 PR 的檢查名）；「裝好了」通知內容不變。GitHub API 回傳欄位型別錯誤（如 `total_count: null` 或非整數 `id`）只讓該筆等待，不中斷同輪其他庫。
  - **憑證遮罩與截斷**：`Bearer` 緊接中文（如 `使用Bearer …`）、加單／雙引號的 `Bearer`、`Authorization:` 單行遮蔽（不吃掉下一行錯誤）；未加引號的 `Bearer` 只吃 ASCII 可見字元（保留後接的中文標點與錯誤原文，如 `Bearer abc.def，資料庫連線失敗`）。長度截斷不會切在 `[REDACTED]` 中間或留下不完整的敏感前綴，連續遮罩／截斷結果不變、不變長。
  - **相容性**：舊版 `state.json` 可直接沿用；退回上一版引擎時，上一版可直接讀懂新的 `state.json`（新欄位皆為選填）。
- **主線檢查沒過與久等通知**：
  - GitHub 檢查沒過不再寫進 `blocked_shas`，依上述 5 分鐘節流重看；同一版重跑變綠後照常往下裝。同一版的「檢查沒過」只通知一次。
  - 同一版連續 `WAIT_CI` 或 `WAIT_BUSY` 滿 **60 分鐘**（扣除禁止時段裡的時間）會通知一次，寫明目前在等什麼；換新的一版就重新計時。
- **白話通知格式**：
  - 通知第一行寫庫名（來自 `registry.json` 的 `display_name`，沒有就退回 repo 名）和結果，例如：
    - `看板 裝好了`
    - `看板 沒裝成，已自動退回前一版，現在照舊能用`
    - `看板 連兩次沒裝成，已自動退回前一版並先停，等人看`
    - `Podcast 主線檢查沒過，這版沒裝`
    - `看板 這版等超過 60 分鐘還沒裝`
  - 接著列出這次改了什麼（前一版到這一版主線上的 commit 標題，最多 5 行，超過顯示「還有 N 筆」；每行最多 80 字、去除控制字元並遮掉憑證；讀不到時寫「這次改了什麼：讀不到」，不會因此讓換版失敗）。
  - 退回／失敗／停掉／要人看／檢查沒過會寫原因；換版失敗、退回或停掉時，若那一步有輸出，會在原因後面附上最後一行輸出（遮掉憑證、去掉控制字元、最多 200 字）；沒有輸出就維持原樣。原因太長時仍保留「記錄存不進去」提醒。停掉會保留 `unpause` 指令；最後一行放短版號和前一版短版號。`natural_acceptance` 只留在收據 JSON，不放通知。
- **同一個庫追多條分支（選填 `id`）**：
  - `registry.json` 每筆項目可加選填的 `id`（格式 `^[a-z0-9][a-z0-9-]{0,63}$`，不會跟 `owner/name` 撞名）。引擎的狀態鑰匙為：有 `id` 用 `id`，沒有就用 `repo`。
  - 規則：鑰匙不可重複；同一個 `repo`＋`release_branch` 不可重複；同一個 `repo` 出現兩筆以上時，最多一筆可以不寫 `id`。
  - 兩條分支各自獨立追蹤 `state["repos"]`、元件擁有者、待送通知與各種「只通知一次」記號；收據會多記一欄 `registry_id`（只有寫了 `id` 才有），每輪紀錄 `repos[]` 的 `repo` 仍寫真實庫名、有 `id` 的多一欄 `id`。
  - 契約檔 `deploy/cd.json` 的 `repo`、GitHub API、`git_url`、指令範本 `{repo}` 照舊用真的 `owner/name`；bare mirror 也照舊共用一份 `mirrors/<owner>__<repo>.git`（抓取 ref 本來就按分支名分開存）。
  - `adopt`、`approve-contract`、`approve-gate` 的 `--repo` **只認鑰匙**。若該庫每一筆都有 `id` 卻傳了 `owner/name`，會直接拒絕並列出可用的 `id`，不會自己猜。
  - **退回舊引擎的順序（重要）**：舊引擎看到 `registry.json` 裡同一個 `repo` 出現兩筆會整支拒跑。退回舊引擎前，**必須先把有 `id` 的那一筆從 `/Volumes/JCV-Projects/runtime/_cd/registry.json` 拿掉**（確認每個 `repo` 最多一筆），**再**把 `current` 切回舊引擎。
- **首次登記（`adopt` 子指令）**：
  取代手改 `state.json`。不加 `--apply` 只印預計會改什麼；全部安全檢查通過才會備份並寫入：
  ```sh
  # 先預覽（不改 state.json）
  /Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py adopt \
    --repo <owner/name 或 id> --component <component_id> --sha <40_hex_sha> \
    --only-component --registry /Volumes/JCV-Projects/runtime/_cd/registry.json

  # 確認無誤後加上 --apply（寫入前會把 state.json 備份成 state.json.pre-adopt.<UTC時間>，權限 0600）
  /Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py adopt \
    --repo <owner/name 或 id> --component <component_id> --sha <40_hex_sha> \
    --only-component --apply --registry /Volumes/JCV-Projects/runtime/_cd/registry.json
  ```
  - 必須成立：repo 在 registry 且 `enabled` 為 `false`；拿得到 `cd.lock`；`current` 是捷徑且指到 `allowed_runtime_roots` 內真實存在的 `.../releases/<sha>`（該資料夾與其上層皆非捷徑）；元件未登記（同一版回「已經登記」不改、不同版拒絕、被別庫用掉拒絕）。
  - 只有加 `--only-component`（單元件庫）時才同時寫入 `repos[R].last_completed_sha = S`；多元件庫省略 `--only-component`（或必要時加 `--runtime-root` 指定路徑），只寫 `components[C].current_sha = S`。
  - 登記完成且確認無誤後，再將 `registry.json` 該庫的 `enabled` 改回 `true`。
- **手動切版前先停換版程式（重要）**：
  需要人工切換任何元件的 `current` symlink 時，**先停換版程式**（`launchctl bootout gui/$(id -u)/local.jcv.cd-puller`），切完、核對完再 `launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/local.jcv.cd-puller.plist"` 裝回來；**只能切到收據寫過 `DEPLOYED` 的版本**（不要切到打包到一半被砍、從來沒裝成功過的版本），避免與引擎清理半成品競態。
- **怎麼先關掉一個庫**：
  把 `/Volumes/JCV-Projects/runtime/_cd/registry.json` 中該庫的 `"enabled"` 改成 `false`。下一輪（最多 2 分鐘內）就會跳過該庫，不用停整支 `local.jcv.cd-puller`。
- **暫存目錄改放內碟（逐庫設定：`staging_root`／`staging_min_free_gib`）**：
  - **怎麼開**：只在 `registry.json` 的**個別 repo 項目內**（與 `enabled` 同層，**不支援頂層設定**）加選填欄位 `"staging_root"`（乾淨絕對路徑，例如 `/Users/<account>/.cache/jcv-cd-staging`）與選填 `"staging_min_free_gib"`（預設 `15`，單位 GiB）。正式機僅給看板（`portfolio-dashboard`）使用。Podcast 兩支腳本（`feed_release.py`、`replay_gate.py`）會從原始碼位置往上找 `mirrors`，所以 Podcast 兩條線不能開這個設定（設定檢查碰到 `jcv-podcast` 寫了 `staging_root` 會直接擋掉並說明原因）。
  - **安全檢查與退回**：每次要裝之前會檢查目標不是捷徑、是本帳號擁有的資料夾、權限為 `0700`（不存在時自動建立為 `0700`，既有資料夾不會自動改權限），且所在磁碟可用空間大於 `staging_min_free_gib`（預設 `15` GiB）。任一項不成立就退回使用 `<cd_root>/staging`，在該輪輸出寫 `staging_fallback` 原因，不擋換版、不送通知。正式版資料夾與 `.old-release` 永遠留在外接碟／`<cd_root>/staging`。
  - **怎麼開、關、換位置**：開、關或換 `staging_root` 之前，先停引擎，確認 `_cd/tx/` 沒有這個 repo 的紀錄、新舊兩個暫存位置都是空的，再改 `registry.json`（`_cd/tx/` 仍會記錄 `staging_root`，但引擎只認 `<cd_root>/staging` 與該 repo 目前設定的位置，不再另外記錄上一次放哪）。
- **各 repo CI 驗證 `deploy/cd.json`**：
  ```sh
  /Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/validate_contract.py deploy/cd.json --json
  ```
- **查詢狀態與收據**：
  ```sh
  /Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py status \
    --registry /Volumes/JCV-Projects/runtime/_cd/registry.json
  ls -lt /Volumes/JCV-Projects/runtime/_cd/receipts/ | head -n 10
  ```
- 切換前耗盡時間預算仍計入連敗，但不封鎖該 SHA，下一輪會重試同一版。若已熔斷，先用 `unpause` 解除。
- **解除熔斷**（修好問題後）：
  ```sh
  /Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py unpause \
    --component <component_id> --registry /Volumes/JCV-Projects/runtime/_cd/registry.json
  ```
- **核准修改後的 `deploy/cd.json`**。先核對合併後的契約和 SHA-256。若舊指紋存在 state，使用下列指令。若 `registry.json` 固定了舊的 `approved_contract_sha256`，需由維運人員依核准結果更新 registry，否則會收到 `PINNED_IN_REGISTRY`。若同時改到人工閘門路徑，還要執行下一步的 `approve-gate`。
  ```sh
  /Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py approve-contract \
    --repo <owner/name 或 id> --sha256 <64_hex_sha256> --registry /Volumes/JCV-Projects/runtime/_cd/registry.json
  ```
- **解除人工閘門／非快轉基線**（人工處理並確認 gated 路徑或強制推送後，將核准基線推進到該 40 碼 SHA）：
  本機鏡像已建立時，合併後可馬上執行 `approve-gate`，不用等下一輪，遇到 `LOCK_BUSY` 就再按一次。
  鏡像缺少指定版本或分支時，會先抓一次登記的分支。核准前會確認 `--sha` 在本機鏡像中，且位於該筆登記的 `refs/remotes/cd/<分支>` 上（最新或祖先）。單筆登記也會檢查，不符就拒絕並列出該庫登記的 `id`，不更動 `state.json`。若鏡像尚未建立或抓完仍沒有該版本，請等下一輪再核准。
  ```sh
  /Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I /Volumes/JCV-Projects/runtime/jcv-ops/cd-puller/current/cd_puller.py approve-gate \
    --repo <owner/name 或 id> --sha <40_hex_sha> --registry /Volumes/JCV-Projects/runtime/_cd/registry.json
  ```
- **緊急退回純 `prod_watch.py`（移除試點 wrapper）**：
  不可直接還原 `.pre-cd-puller` 備份（它會指回舊的扁平路徑 `prod-watch/prod_watch.py`，導致 CD 換版切 `current` 不會生效）；請改依第六節 **b**（並視需要配合 **a** 備份與 **c** `plutil -lint`、`bootout`/`bootstrap` 重載）將 `com.jiucai.mac-disk-watch.plist` 改回直跑 `current/prod_watch.py`。
