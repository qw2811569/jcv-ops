# mac-mini 正式環境 Node ＋ Python 跨專案換版 Checklist

**目標**：讓 mac-mini 所有正式服務與排程完全脫離個人開發目錄 `~/.nvm`（避免升級或清理 nvm 一次弄斷全部服務）與 Homebrew Cellar 易變小版號路徑（`/opt/homebrew/Cellar/python@3.14/3.14.5/...`），統一改用穩定正式路徑。

---

## 一、正式工具鏈固定路徑規範

| 工具鏈 | 正式固定路徑 | 取代的舊路徑 | 說明 |
| --- | --- | --- | --- |
| Node 24.13.1 | `/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1/bin/node` | `~/.nvm/versions/node/v24.13.1/bin/node` | 由 `install-node-toolchain.sh --apply` 從既有 nvm 唯讀複製並驗 `node -v` + SHA-256（不另行下載、不改動開發 nvm） |
| Python 3.14（`live-edit`） | `/opt/homebrew/opt/python@3.14/bin/python3.14`（須先配合 `W2-2` 調整 `live-edit/store.py` 與 `config.json`） | `/opt/homebrew/Cellar/python@3.14/3.14.5/Frameworks/Python.framework/Versions/3.14/bin/python3.14` | 現行 `live-edit/store.py` `resolve_interpreter` 會拒絕 symlink（`realpath != value`），且 `deploy.py` 要求 plist 與 `config.json` `server.python` 一致；須先在 `W2-2` 修改 `store.py`／`config.json` 後再切換（或改用 `brew pin python@3.14` 並將 `server.python` 與 plist 同步指到同一已解析實路徑） |
| Python 3.14.11 | `/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14` | `/usr/bin/python3` | `cd_puller.py`、`prod_watch.py`、`macos-backup.py` 排程 |
| 系統維運 Python | `/usr/bin/python3 -I` | — | `mount-jcv-projects.sh` 掛載 SSD 前仍須使用系統 Python |

---

## 二、前置條件（W2-1 先行）

1. 先於 mac-mini 確認 `/Volumes/JCV-Projects` 已掛載且為正常讀寫狀態。
2. 執行 `macmini/toolchains/install-node-toolchain.sh --dry-run` → `--apply` → `--check`，確認輸出 `OK` 且 `node -v` 為 `v24.13.1`。
3. 確認 Python 穩定 symlink 存在且可執行：
   ```sh
   /opt/homebrew/opt/python@3.14/bin/python3.14 --version
   readlink /opt/homebrew/opt/python@3.14
   ```
4. **安全守則**：在以下所有專案全部完成換版且通過各自自然驗收窗前，**嚴禁刪除或清理 `~/.nvm/versions/node/v24.13.1`**。

---

## 三、跨專案逐一換版順序（一次一專案，改前必備份）

> 每次修改任何 `~/Library/LaunchAgents/*.plist` 前，務必先將原檔備份到 `~/Library/Logs/` 對應備份目錄（不放進 git repo），修改後執行 `plutil -lint`，再 `launchctl bootout` / `launchctl bootstrap` 重載並立即做健康檢查。

| 順序 | 專案 / 群組 | 需更新的 plist / 程式碼 / 設定檔 | 換版內容 | 避開時段 / 特殊限制 | 驗收方式 |
| --- | --- | --- | --- | --- | --- |
| 1 | **基礎工具鏈（W2-1）** | `/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1` | 執行 `install-node-toolchain.sh --apply` 與 `--check` | 無（不影響現役服務） | `install-node-toolchain.sh --check` exit 0、`node -v` = `v24.13.1` |
| 2 | **Portfolio Dashboard（PD-1）** | `local.jcv.pd-api.plist`、`com.portfolio.local-server.plist` | Node 執行檔改為 `/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1/bin/node`（並移除對 nvm `PATH` 依賴） | 避開本人手動盤中查帳時段 | `launchctl print` 確認存活、HTTP 健康端點與前端 3002 回 200 |
| 3 | **Live-Edit Ops-App（W2-2）** | `live-edit/store.py`、`config.json`（`server.python`／`adapter_env`）、`com.jcv.live-edit.{mcp,router}.plist` | **前置必要條件**：先於 `W2-2` 修改 `live-edit/store.py`（調整 `resolve_interpreter` 的 symlink 政策或採用 `brew pin` 穩定實路徑，並新增 `adapter_env` 白名單轉傳 `LIVE_EDIT_NODE`／`JCV_COURSE_SITE_CONFIG`／`PLAYWRIGHT_BROWSERS_PATH`）及更新 `config.json` 的 `server.python`；再以 `deploy.py render-launchd` 重產兩份 plist，避免直接改 plist 被 `deploy.py check-config`／`check-plists` 或 `resolve_interpreter` 拒啟 | 避開開課時段與編輯操作中 | `deploy.py check-config`、`deploy.py check-plists`、`deploy.py smoke-mcp`、`deploy.py funnel-status` 通過 |
| 4 | **課程站 Course Site（W2-2）** | `tw.jcv.course-site.{gateway,game-929,game-929-v2,pen-game,presenter-sync}.plist`、`live-edit/runtime.json`、`site-install.json` | 5 份 plist `ProgramArguments[0]` 與 `runtime.json` Node 改為 `_toolchains/node-v24.13.1/bin/node`（同步將 `--config` 遷離開發目錄至 `runtime/live-edit/course-site/etc/site-install.json`） | 避開現場開課與教學直播時段 | 5 支服務 `state = running`、`site-tool.mjs health` 21/21 全綠、`prod_watch.py --check` HTTP 探針全綠 |
| 5 | **自媒體 Live-Edit（W2-3）** | `self-media/live-edit/adapter.py`（`NODE_CANDIDATES`）及對應設定 `LIVE_EDIT_NODE` | 優先讀取 `LIVE_EDIT_NODE` 與 `/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1/bin/node`，不再把 nvm 放第一順位 | 無（非定時排程） | `adapter.py --selfcheck` `"ok": true`、6 target 驗收通過 |
| 6 | **產業地圖 IMAP（W2-3 / W2-9）** | `tw.jcv.imap.{producer,producer-watchdog,ledger-close}.plist` | 3 支 plist `ProgramArguments[0]` 改為 `_toolchains/node-v24.13.1/bin/node`（建議隨 W2-9 統一 release 時一次對齊） | **避開平日 15:00–23:00 與 00:05 `ledger-close`、整點 :05/:35 watchdog 窗** | `production-macos.mjs check-config` OK、自然排程與 00:05 `ledger-close` `last exit code = 0` |
| 7 | **Podcast（W2-5 / W2-6）** | `formal-N/host-runtime-bin/jcv-podcast-lane.sh`、`formal-N/deploy/drive-candidate-runtime.production.json`、`formal-N/podcast/tools/post-close-trigger.sh`、`jcv-podcast-drive-feed` 對應 plist／installer | Node 改指 `_toolchains/node-v24.13.1/bin/node`；改動 `formal-N` 後須同步重封 `vm-runtime-manifest.json` 與 `mac-pins` | **嚴格避開週三／週五放料與錄音製作窗**（建議週四上午非錄音窗一次重封 manifest） | `--verify-only` 全 lane 通過、`install-drive-feed.py --dry-run` 通過、6 條 `local.jcv.podcast.*` 與 `jcv-podcast-drive-feed` 自然跑過 exit 0 |

---

## 四、全部完成後的唯讀總驗收

所有專案皆換版並通過自然驗收窗後，在 mac-mini 執行以下唯讀掃描確認零殘留：

```sh
grep -rn '/.nvm/' "$HOME/Library/LaunchAgents/" || echo "ZERO_NVM_IN_PLISTS"
grep -rn '/Cellar/python@' "$HOME/Library/LaunchAgents/" || echo "ZERO_CELLAR_MINOR_IN_PLISTS"
for f in "$HOME/Library/LaunchAgents/"*.plist; do plutil -lint "$f"; done
bash /Volumes/JCV-Projects/app/jcv-ops/macmini/toolchains/install-node-toolchain.sh --check
/usr/bin/python3 -I /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/prod_watch.py --config /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json --check
```

預期：
1. `ZERO_NVM_IN_PLISTS` 與 `ZERO_CELLAR_MINOR_IN_PLISTS` 皆印出（無任何正式 plist 仍指向 nvm 或 `Cellar/python@3.14/3.14.5`）。
2. 所有 `.plist` `plutil -lint` 均回傳 `OK`。
3. `install-node-toolchain.sh --check` 回傳 `OK`（`v24.13.1` + SHA-256 一致）。
4. `prod_watch.py --check` 回傳 `"ok": true`。

### 換 Python 3.14 版本或路徑後的權限實跑（必須本人在螢幕前）

- 換過 Python 3.14 的版本或路徑以後，macOS 會把它當成一支新的程式，讀外接碟和讀 Google 雲端硬碟的「允許」視窗都會各再跳一次，而且只有坐在 mac-mini 螢幕前（或操作遠端畫面）的本人能按。
- 還沒按「允許」之前，排程會讀不到或一直卡著等；半夜沒有人按，那一天的備份或檢查就會失敗。
- 因此每次換完 Python 3.14，都要趁本人在螢幕前，把下面三支排程各用排程身分實跑一次，全部跑過才算換完（在終端機直接跑得過不算）：
  - `local.jcv.prod-watch-bands`（外接碟）
  - `local.jcv.drive-backup-pd-daily`（Google 雲端硬碟）
  - `local.jcv.drive-backup`（Google 雲端硬碟）
- 排程身分的實跑與收據檢查方式見 [`macmini/replay-gate/README.md`](../replay-gate/README.md)。

---

## 五、回退原則

- 任一專案換版後若啟動失敗或健康檢查異常：立即以該專案備份的舊 `.plist` 覆回、`plutil -lint`、`launchctl bootout` + `bootstrap`，即可在 1 分鐘內切回原路徑（保留舊 nvm 期間皆可秒級回退）。
- 只有在本節全部總驗收連續數日穩定後，才可視需要清理開發機或正式機上的舊 nvm 快取；清理後仍應執行 `install-node-toolchain.sh --check`（不依賴來源目錄存在，僅依 `.toolchain-manifest.json` 驗 SHA-256 與 `node -v`）確認正式工具鏈完整。
