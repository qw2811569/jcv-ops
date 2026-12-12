# HA-inbox 待裁清單（ha-pending）部署與使用手冊

**本工具全程唯讀：不修改 `HA-inbox.md`、不新增 launchd 排程、不常駐、不發送通知、不讀取任何憑證或金鑰。**

## HA 每次醒來執行指令

```sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current/ha_pending.py
```

常用旗標：
- `--inbox <路徑>`：改讀指定檔案（預設 `/Volumes/JCV-Projects/tools/handoff/HA-inbox.md`）。
- `--now <ISO 時間>`：固定基準時間（例如 `2026-12-12T12:05:00+08:00`），方便重現與測試。
- `--since <YYYY-MM-DD>`：只檢查該日期（含）之後的請求。
- `--json`：輸出結構化 JSON。
- `--self-test`：只用內建合成樣本做自我檢查（不讀真實 `HA-inbox.md`），結束碼 `0` 表示通過。

---

## 不可變 Release 架構與 CD 契約

`ha-pending` 納管於 repo 根目錄契約 [`deploy/cd.json`](../../deploy/cd.json)：

- **Component ID**：`ha-pending`
- **Runtime 根目錄**：`/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending`
- **Path filters**：`["macmini/ha-pending/**"]`
- **不可變程式目錄**：`/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/releases/<sha>/`（由 `current` symlink 原子切換），僅含：
  - `ha_pending.py`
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
