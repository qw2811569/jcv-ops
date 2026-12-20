# HA-inbox 待裁清單（ha-pending）部署與使用手冊

**本工具本身唯讀。** 每次執行會依設定檔呼叫各 repo 的唯讀檢查程式。各 repo 負責依 `jcv.prod-check/v1` 保證其程式只讀取資料，不讀印憑證、不發通知、不改服務狀態。本工具不修改 `HA-inbox.md`，不新增排程，也不常駐。

## HA 每次醒來執行指令

```sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current/ha_pending.py
```

常用旗標：
- `--inbox <路徑>`：改讀指定檔案（預設 `/Volumes/JCV-Projects/tools/handoff/HA-inbox.md`）。
- `--now <ISO 時間>`：固定基準時間（例如 `2026-12-12T12:05:00+08:00`），方便重現與測試。
- `--since <YYYY-MM-DD>`：只檢查該日期（含）之後的請求。
- `--json`：輸出結構化 JSON。
- `--prod-checks <路徑>` 指定正式機檢查設定檔。只使用可信任的設定檔，內容決定會執行哪些程式。
- `--no-prod-checks` 完全略過正式機檢查，不讀設定、不執行指令，JSON 也省略 `prod_checks`。
- `--self-test` 只用內建合成樣本，不讀真實 inbox 或檢查設定，不啟動外部程式。結束碼 `0` 表示通過。

## 正式機異常

t8 維護 `/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/prod-checks.json`。設定放在 release 外，換版或回退時會保留。初次設定可從 [五個 repo 的範例](prod-checks.example.json) 複製，所有檢查預設停用。

```json
{
  "schema": "jcv.ha-pending.prod-checks/v1",
  "repos": [
    {"repo": "demo", "argv": ["/usr/bin/python3", "-I", "-B", "/example/current/check.py"]},
    {"repo": "other", "argv": null}
  ]
}
```

- 新增時，在 `repos` 陣列加一筆。名稱不可重複，須與檢查輸出的 `repo` 相同。啟用時填入該 repo 提供的 `argv`，執行檔用絕對路徑，各參數分開寫。程式應指向正式版 `current`，不要使用開發目錄或夾帶憑證。
- 停用單一 repo 時將 `argv` 改回 `null`。報告會列為「尚未提供檢查」。設定檔缺漏、格式錯誤或清單為空會顯示「正式機檢查設定讀不到」，計一項異常。
- 按設定順序執行，不經 shell。工作目錄為 `/`，標準輸入接 `/dev/null`。只傳入 `HOME`、`PATH=/usr/bin:/bin:/usr/sbin:/sbin`、`TZ=Asia/Taipei`、`LANG=en_US.UTF-8`。
- 每支最多 60 秒，整批共用 300 秒。逾時會終止整個程序群組。總時間耗盡後，剩餘指令標示「未執行（總時間用完）」，計入檢查失敗。
- 每支 stdout 只接受一個 UTF-8 JSON 物件，上限 64 KiB。非零結束碼、超量、空的 `items` 或不合契約會列為檢查失敗。stderr 遮罩後只取末尾 200 字，原因和項目說明各限 200 字。超長診斷若截斷一行，該行殘段一律遮罩。

工具成功讀取 inbox 後才會執行檢查。inbox 不存在時仍以結束碼 `2` 返回。正式機異常或檢查失敗不改變原有結束碼，HA 仍可讀取待裁清單。

文字報告先列異常項目，再列檢查失敗和未提供的 repo。全部正常時只顯示一行。日期不適用時以 `—` 表示。JSON 的 `prod_checks.repos` 依設定順序保留各 repo 的 `status`、完整 `items`、`total`、`abnormal` 和 `reason`。設定錯誤見 `prod_checks.error`。

---

## jcv-ops 正式機唯讀檢查

HA 每小時呼叫的 argv 如下。檢查只讀本機檔案，不連網、不發通知。

```sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current/ops_prod_check.py
```

stdout 回傳一個 `jcv.prod-check/v1` JSON。檢查完成回傳 0，異常看各項的 `status`。
自媒體的正式機檢查從 `/Volumes/JCV-Projects/runtime/jcv-ops/state/macbook-monitors/deploy-drift.json` 讀取 `macbook_versions.rk.current`（小寫 40 碼 SHA，無法取得時為 `null`）和 `received_at`（回報接收時間）。不傳送連結路徑。
`prod-watch` 涵蓋巡檢與告警流程，無法確認 Telegram 實際送達。
`transcripts` 只比對已有 `published.mp3` 的最大集數和該集文字檔。逐字稿流程可能先產生文字再寫入音檔。
若 MacBook 排程停了，新集音檔也可能沒有寫入，本項即使顯示 `ok` 也只能證明上一集有逐字稿或仍在寬限期。
`imap-backup` 依最後一個 `runId` 判斷。執行中尚未寫入 `RUN_OK` 時也會告警，不含 `runId` 的 `FAILED` 只歸到尚未成功的最後一輪，不會改寫先前的成功結果。

`imap-recovery-mount` 每次檢查 `/Volumes/jcv-imap-recovery`。該路徑是目錄且 `st_dev` 與 `/Volumes` 不同時回報 `ok`，否則回報 `log_error`，提示本人用密碼掛上。測試可用 `--paths` 的 `volumes` 替換 `/Volumes`。`mount_state` 保留相容性，巡檢不再讀取狀態檔。

**離線測試警告**　`--paths` 未指定的鍵會讀取正式路徑。測試時務必傳入涵蓋 `PATHS` 全部鍵的 JSON 物件或 JSON 檔案。
可用 `--now` 固定 ISO 時間，省略時區時採台北時間。

## 不可變 Release 架構與 CD 契約

`ha-pending` 納管於 repo 根目錄契約 [`deploy/cd.json`](../../deploy/cd.json)：

- **Component ID**：`ha-pending`
- **Runtime 根目錄**：`/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending`
- **Path filters**：`["macmini/ha-pending/**"]`
- **不可變程式目錄**：`/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/releases/<sha>/`（由 `current` symlink 原子切換），僅含：
  - `ha_pending.py`
  - `ops_prod_check.py`
  - `ops_prod_versions.py`（唯讀版本查詢）
  - `ops_heartbeat.py`（只供 MacBook 透過 SSH 寫回報）與 `monitor_summary.py`（摘要遮罩）
  - `release.py`（`preflight` / `prepare` / `activate` / `verify`，僅用 `/usr/bin/python3 -I -B` 標準函式庫）
  - `SHA256SUMS`
- **Healthcheck**：`/usr/bin/python3 -I -B {current_link}/ha_pending.py --self-test`（只測內建樣本，不碰真實 `HA-inbox.md`）
- **人工放行說明**：`deploy/cd.json` 屬於 `manual_gate_paths`，PR 合併後由主控（t8）在 mac-mini 執行 `cd_puller.py approve-contract` 放行並建立 runtime 目錄。

---

## 初次部署／手動操作步驟（備案，交 t8 / HA）

> **注意**：`ha-pending` 不在 `manual_gate_paths` 內。正常路徑是由 t8 在 mac-mini 執行 `cd_puller.py approve-contract` 放行 `deploy/cd.json` 後，由 `local.jcv.cd-puller` 自動完成首次佈署與後續換版。**以下手動 `bootstrap` 步驟僅於 CD 停用或失敗時作為備案使用；CD 啟用中請勿手動執行，避免與 CD 重疊。**

確認 `jcv-ops` 已合併至最新 `main` 後：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending
COMMIT=$(git -C "$OPS_REPO" rev-parse HEAD)
SHORT_SHA=$(git -C "$OPS_REPO" rev-parse --short=12 HEAD)
BOOT_DIR="$RUNTIME_ROOT/releases/bootstrap-$SHORT_SHA"

mkdir -p "$RUNTIME_ROOT/releases"

# 1. 離線單元測試與自我檢查
/usr/bin/python3 -I -B "$OPS_REPO/macmini/ha-pending/ha_pending.py" --self-test
/usr/bin/python3 -I -B "$OPS_REPO/macmini/ha-pending/test_ha_pending.py" -v

# 2. preflight -> prepare -> activate -> healthcheck
/usr/bin/python3 -I -B "$OPS_REPO/macmini/ha-pending/release.py" preflight \
  --source-dir "$OPS_REPO" --runtime-root "$RUNTIME_ROOT"

/usr/bin/python3 -I -B "$OPS_REPO/macmini/ha-pending/release.py" prepare \
  --source-dir "$OPS_REPO" --release-dir "$BOOT_DIR" --sha "$COMMIT"

/usr/bin/python3 -I -B "$BOOT_DIR/release.py" activate \
  --target "$BOOT_DIR" --link "$RUNTIME_ROOT/current"

/usr/bin/python3 -I -B "$RUNTIME_ROOT/current/ha_pending.py" --self-test
```

## 回退

若需回退至前一版 release `<prev_release_dir>`：

```sh
/usr/bin/python3 -I -B "<prev_release_dir>/release.py" activate \
  --target "<prev_release_dir>" \
  --link /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current
```

## Podcast 產出

啟用 jcv-podcast 的 argv 時，另讀 `~/Library/Logs/jiucai-disk-watch/grid.json`。超過 45 分鐘、資料損壞或檢查器失敗時列為讀取異常。排程與產出分列，逐集項目以 `grid-epN-項次` 辨識。只計 `ok` 為正常，`missing`、`late` 為異常，`not_due`、`undefined` 為待判定。沒有異常但仍待判定的 repo 顯示 `pending`。不適用的格子只保留在 grid。
