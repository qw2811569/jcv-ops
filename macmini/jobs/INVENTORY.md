# MacBook 正式工作盤點與遷移評估（JO-2）

> 盤點日期：2026-12-08（MacBook 現場唯讀讀取 `~/Library/LaunchAgents/*.plist`、對應腳本與 log，未修改或停止任何 MacBook 排程，未讀取或記錄任何憑證值）。

## 一、總覽表

| LaunchAgent Label | 現況 / 最近 Exit | 排程頻率 | 判定 | 目標 / 處置 | 對應正式版程式 |
| --- | --- | --- | --- | --- | --- |
| `local.jcv.auto-transcript` | loaded / exit `0`（EP78 @ 12/4） | 每 1800 秒（30 分） | **搬去 mac-mini** | 以 `faster-whisper large-v3 (int8)` + `drive_upload.py` 在 mac-mini 單機執行 | `macmini/jobs/auto-transcript/` |
| `local.jcv.deploy-drift` | loaded / exit `0`（但內部 `CHECK_FAILED down=440`） | 每 1800 秒（30 分），`RunAtLoad` | **搬去 mac-mini** | 改查 mac-mini `local.jcv.pd-api` `/healthz`，併入 `ops-monitor` | `macmini/jobs/deploy-drift/` |
| `local.jcv.main-ci-red` | loaded / exit `0` | 每 900 秒（15 分），`RunAtLoad` | **搬去 mac-mini** | 改用 Telegram 正式告警，併入 `ops-monitor` | `macmini/jobs/main-ci-red/` |
| `local.jcv-archive-sync` | loaded / **exit `75`**（自 11/26 起每晚失敗） | 每日 03:30 | **退役** | 目標 `jcv-code-dev` 已停機；`bootout` + 備份 plist，保留 `~/jcv-archive/` | 見 `DEPLOY.md` |
| `com.chen.portfolio-autosave` | loaded / **exit `1`**（每 30 分失敗） | 每 1800 秒（30 分），`RunAtLoad` | **退役** | 開發目錄 `~/APP/test` 過舊（落後 3799 commit）、`.husky` 失敗且與 `main` ruleset 衝突 | 見 `DEPLOY.md` |

### 明確排除（本次不動）

- `local.ai-automation`（Colima `ai-automation` / n8n）：屬 QOP-28 整合端負責，本次不盤點、不修改、不停止。
- `io.lima-vm.autostart.jcv-mac-ci`（Lima CI VM / GitHub Actions runner）：屬另案 CI 遷移任務，本次不修改、不停止。

---

## 二、逐支詳細盤點

### 1. `local.jcv.auto-transcript`（搬去 mac-mini）

- **Plist**：`~/Library/LaunchAgents/local.jcv.auto-transcript.plist`
  - `ProgramArguments`：`/bin/zsh /Users/chenkuichen/jcv-jobs/transcripts/auto.sh`
  - `StartInterval`：`1800`，`RunAtLoad`：`false`
  - `EnvironmentVariables` 鍵名：`HOME`、`PATH`
  - 日誌：`~/jcv-jobs/transcripts/logs/auto.log`
- **呼叫腳本與動作**：
  1. `~/jcv-jobs/transcripts/auto.sh`：輪詢 Firstory RSS（`https://feed.firstory.me/rss/user/cmmlxzdca1gpj01y9fau407u4`），比較 `~/jcv-jobs/transcripts/state-last-ep`（目前內容為 `78`）。
  2. 有新集數時，呼叫 VoiceStudio venv 的 Python 執行 `~/jcv-jobs/transcripts/backfill.py`：下載 MP3 → `/usr/bin/afconvert` 轉 16kHz mono WAV → `mlx_whisper`（`mlx-community/whisper-large-v3-mlx`）轉錄 → `/opt/homebrew/bin/opencc -c s2twp.json` 轉台灣繁體 → 寫出 `epNN.txt`、`epNN.segments.json`、`epNN.meta.json`。
  3. 呼叫 `~/jcv-jobs/transcripts/format_for_claude.py`：切除前 3 分鐘內出現「歡迎收聽」之前的 Firstory 動態廣告、套用幻覺防護（`\ufffd` 或連續 10 次以上單字重複改寫為 `〔此處辨識不清〕`），輸出 `for-claude/EP<N>-逐字稿-ASR草稿.txt`、`.segments.json`、`ep<N>.srt`。
  4. `rsync -a` 到 `mac-mini:/Volumes/JCV-Projects/tools/prod-requests/out/transcripts-backfill/`，再透過 `ssh mac-mini` 進入**舊開發路徑** `~/app/jcv-podcast/podcast`（並重複下載一次 MP3 到 `~/jcv-jobs/published-audio/`），寫入 `published.mp3` / `published-asr.srt` / `published-audio-source.json` 後，執行 `tools/build-transcript.mjs`（`--check` + 正式寫入）與 `tools/select-prior-transcript.mjs`。
  5. 以 `rclone copyto ... --drive-root-folder-id 1yA7vujHM3gEFxxR0d3P0OROc8j9doVuJ --ignore-existing` 上傳 4 個檔案到 Google Drive Inbox（`EP<N>-逐字稿-ASR草稿.txt`、`EP<N>-逐字稿-正式ASR初稿.md`、`EP<N>-transcript-authority.json`、`EP<N>-transcript-selection*.json`）。
- **讀寫路徑**：
  - 讀：`~/jcv-jobs/transcripts/state-last-ep`、VoiceStudio `.venv`、Firstory RSS 與音檔 URL
  - 寫（MacBook）：`~/jcv-jobs/transcripts/out/`、`~/jcv-jobs/transcripts/logs/auto.log`、`~/jcv-jobs/transcripts/state-last-ep`
  - 寫（mac-mini 遠端）：`/Volumes/JCV-Projects/tools/prod-requests/out/transcripts-backfill/`、`~/jcv-jobs/published-audio/`、`~/app/jcv-podcast/podcast/ep<N>/`、Google Drive Folder `1yA7vujHM3gEFxxR0d3P0OROc8j9doVuJ`
- **使用憑證（只列檔名與鍵名）**：
  - MacBook SSH 金鑰：`~/.ssh/`（登入 `mac-mini`）
  - mac-mini `rclone` 設定：`~/.config/rclone/rclone.conf`（remote `gdrive:` 之 `client_id`、`client_secret`、`token`）
  - 遷移後改用：mac-mini 既有 `~/.config/jcv/podcast-drive/oauth.json`（鍵名：`client_id`、`client_secret`、`refresh_token`、`token_uri`、`scope`）
- **輸出對象**：`jcv-podcast` 產線（`ep<N>` 前集逐字稿回看授權與產物）與 Google Drive Inbox（供後續節目腳本／人工作業取用）。
- **現場實況**：最近完成 EP77（2026-12-02，1782.8s 音檔耗時 247.4s）與 EP78（2026-12-04，1755.1s 音檔耗時 214.3s）；一旦 MacBook 關機，新集數就會停止產出，且現行流程在 mac-mini 仍誤寫 `~/app/jcv-podcast/` 開發目錄。

---

### 2. `local.jcv.deploy-drift`（搬去 mac-mini）

- **Plist**：`~/Library/LaunchAgents/local.jcv.deploy-drift.plist`
  - `ProgramArguments`：`/bin/zsh /Users/chenkuichen/jcv-jobs/monitor/deploy-drift.sh`
  - `StartInterval`：`1800`，`RunAtLoad`：`true`
  - 日誌：`~/jcv-jobs/logs/deploy-drift.log`
- **呼叫腳本與動作**：
  - `~/jcv-jobs/monitor/deploy-drift.sh`：每 30 分鐘抓取 `https://34-80-207-76.sslip.io/release-manifest.json`（`targetSha`）並呼叫 `gh api repos/qw2811569/portfolio-dashboard/commits/main --jq .sha`，比對是否一致。落後超過 `GRACE=3600` 秒（60 分鐘）且距離上次提醒超過 `REPEAT=21600` 秒（6 小時）時發送警報。
- **讀寫路徑**：
  - 讀：遠端 manifest URL、GitHub API、狀態檔 `~/jcv-jobs/monitor/deploy-drift.state`
  - 寫：`~/jcv-jobs/monitor/deploy-drift.state`、`~/jcv-jobs/logs/deploy-drift.log`
- **使用憑證（只列檔名與鍵名）**：
  - GitHub CLI 登入：`~/.config/gh/hosts.yml`（鍵名：`oauth_token`）或環境變數 `GITHUB_TOKEN` / `GH_TOKEN`
  - 遷移後新增正式告警設定：`~/.config/jcv-ops/alert.env`（`0600`，鍵名：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`、選用只讀 `GITHUB_TOKEN`）
- **輸出對象**：原為本機 `osascript` 桌面通知 ＋ `hc send` 給 Herdr `Home / Assistant`（`claude-code`）；正式版改為寫入 `<state_dir>/alerts.jsonl` ＋ Telegram Bot 推播。
- **關鍵現場發現**：
  - 原腳本指向**已停機的 GCP VM** `https://34-80-207-76.sslip.io/release-manifest.json`！
  - `~/jcv-jobs/monitor/deploy-drift.state` 目前為 `down=440`，`deploy-drift.log` 自 11 月底至 `2026-12-08 21:58:06` 每次皆印 `curl: (28) Connection timed out`，且原腳本寫 `(( fails == 4 ))` 只在第 4 次失敗叫一次，之後連續 9 天完全靜默。
  - mac-mini 上線中且同為正式機的 `local.jcv.pd-api`（`scripts/vercel-api-server.mjs`）已提供 `GET http://127.0.0.1:3000/healthz`（回傳 JSON `gitCommit`），正式版改監控該端點（並支援 `DEPLOY_DRIFT_MANIFEST_FILE` 備援）且修正為失敗超過門檻後每 `repeat` 秒持續提醒、恢復時通知。

---

### 3. `local.jcv.main-ci-red`（搬去 mac-mini）

- **Plist**：`~/Library/LaunchAgents/local.jcv.main-ci-red.plist`
  - `ProgramArguments`：`/bin/zsh /Users/chenkuichen/jcv-jobs/monitor/main-ci-red.sh`
  - `StartInterval`：`900`，`RunAtLoad`：`true`
  - 日誌：`~/jcv-jobs/logs/main-ci-red.log`
- **呼叫腳本與動作**：
  - `~/jcv-jobs/monitor/main-ci-red.sh`：每 15 分鐘透過 `gh api` 檢查 `qw2811569/{portfolio-dashboard,jcv-podcast,jcv-courses,jcv-self-media,jcv-ops}` 五個 repo 預設分支最新 commit 的 `push`/`workflow_dispatch` workflow 結果（區分 `RED`/`PENDING`/`NONE`/`GREEN`，同一 commit 只報一次，轉綠時報一次恢復），並額外檢查各 repo 預設分支最新一次 `completed` 的 `schedule`（夜跑）執行是否失敗。（2026-12-09 更新：課程正本換成公開庫 `qw2811569/jcv-courses-v2`，mac-mini 正式版 `macmini/jobs/main-ci-red/main_ci_red.py` 改監控 `jcv-courses-v2`；舊私有庫 `jcv-courses` Actions 已停用，僅保留 `imap-backup` 推送 `data/imap-daily`。）
- **讀寫路徑**：
  - 讀：GitHub API、`~/jcv-jobs/monitor/main-ci-red.state`
  - 寫：`~/jcv-jobs/monitor/main-ci-red.state`、`~/jcv-jobs/logs/main-ci-red.log`
- **使用憑證（只列檔名與鍵名）**：
  - GitHub 只讀驗證：`~/.config/gh/hosts.yml`（鍵名：`oauth_token`）或 `~/.config/jcv-ops/alert.env`（鍵名：`GITHUB_TOKEN`）
  - 遷移後告警：`~/.config/jcv-ops/alert.env`（鍵名：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`）
- **輸出對象**：原為 `osascript` ＋ `hc send` 給 Herdr `Home / Assistant`；正式版改為寫入 `<state_dir>/alerts.jsonl` ＋ Telegram Bot 推播。
- **現場實況**：運作正常（最新 22:04 全綠或 `NONE`），但跑在 MacBook 上且依賴開發端 Herdr 視窗通知，筆電關機即失明。

---

### 4. `local.jcv-archive-sync`（退役）

- **Plist**：`~/Library/LaunchAgents/local.jcv-archive-sync.plist`
  - `ProgramArguments`：`/bin/bash /Users/chenkuichen/jcv-archive/daily-sync.sh`
  - `StartCalendarInterval`：每日 `03:30`，`LowPriorityIO`：`true`，`Nice`：`10`
  - 日誌：`~/jcv-archive/logs/launchd.log`
- **呼叫腳本與動作**：
  - `~/jcv-archive/daily-sync.sh` 取得進程群組鎖後等待 `SYNC_HOST=jcv-code-dev`（最多重試 `12 x 300s = 1h`，失敗回 `exit 75`），成功才呼叫 `~/jcv-archive/sync-dev-data.sh`（透過 `rsync` ＋ `sync-mnt-data-tar.sh` 備份 `jcv-code-dev` 的 home / app / `.local` / `/mnt/data` 到 `~/jcv-archive/jcv-code-dev/`）。
- **讀寫路徑**：
  - 讀：`jcv-code-dev`（已停機）、`~/jcv-archive/{home-filter.args,rsync-excludes.txt,.mnt-data-last-sync}`
  - 寫：`~/jcv-archive/jcv-code-dev/`、`~/jcv-archive/logs/`、`~/jcv-archive/.daily-sync.lock`
- **使用憑證（只列檔名與鍵名）**：`~/.ssh/`（SSH `jcv-code-dev`）
- **輸出對象**：純本機封存目錄 `~/jcv-archive/`。
- **現場實況與退役理由**：`~/jcv-archive/logs/launchd.log` 顯示最後一次成功為 `2026-11-24 05:57:39`，`2026-11-25` `exit=1`，自 `2026-11-26` 至 `2026-12-08` 連續 13 晚都在等待 1 小時後回傳 `exit=75 dev unreachable after 12 tries`。因 `jcv-code-dev` 已永久停機，該排程應立即 `bootout` 退役；歷史封存資料 `~/jcv-archive/` 原封保留不刪除。

---

### 5. `com.chen.portfolio-autosave`（退役）

- **Plist**：`~/Library/LaunchAgents/com.chen.portfolio-autosave.plist`
  - `ProgramArguments`：`/bin/bash /Users/chenkuichen/APP/test/auto-commit.sh`
  - `StartInterval`：`1800`，`RunAtLoad`：`true`
  - `EnvironmentVariables` 鍵名：`PATH`、`HOME`
  - 日誌：`~/Library/Logs/portfolio-autosave.log`、`~/Library/Logs/portfolio-autosave-error.log`
- **呼叫腳本與動作**：
  - `~/APP/test/auto-commit.sh`：在 `~/APP/test` 偵測任何 git 變更（包含 untracked 檔），執行 `git add -A && git commit -m "auto: 自動儲存 ..." && git push origin main`。
- **讀寫路徑**：
  - 讀寫：`~/APP/test/`（舊大小寫目錄）、`~/Library/Logs/portfolio-autosave.log`
- **使用憑證（只列檔名與鍵名）**：`~/APP/test` git remote origin 對應憑證（`~/.config/gh/hosts.yml` 或 SSH key）
- **輸出對象**：`~/APP/test` 本機 git 與 GitHub `origin/main`（目標）。
- **現場實況與退役理由**：
  - `~/Library/Logs/portfolio-autosave.log`（已累積 11,167 行，2026-11-21 至 2026-12-08 21:56）顯示每 30 分鐘都卡在 `.husky/pre-commit` 的 `env: node: Bad CPU type in executable (code 126)` 並以 `exit 1` 失敗；即使 commit 成功也會被 GitHub `main` 分支保護 ruleset 擋下直推。
  - `git -C ~/APP/test status` 顯示該 repo 處於舊開發複本狀態（`main...origin/main [落後 3799]`，工作區含大量 `.anythingllm-storage/` 與 `orchestrator-bundle/` 變更），持續 `git add -A` 有誤把未整理或開發暫存資料提交的風險。應立即 `bootout` 退役（不刪除 `~/APP/test` 目錄）。

---

## 三、mac-mini（16GB）執行 `auto-transcript` 可行性評估

| 評估項目 | 現況 / 規格 | 評估結論 |
| --- | --- | --- |
| **硬體與模型快取** | mac-mini 16 GB 統一記憶體；`~/.cache/huggingface` 已快取 `faster-whisper large-v3`（指向外接 SSD 之 symlink） | **可行**，不需要重新下載模型，且可設 `HF_HUB_OFFLINE=1` / `TRANSFORMERS_OFFLINE=1` 全離線推論 |
| **記憶體預算** | `faster-whisper large-v3` 以 `device="cpu"`、`compute_type="int8"`、`cpu_threads=4` 執行，峰值 RSS 約 1.5–2.8 GB；mac-mini 常駐 Node/Python 服務合計約 2–3.5 GB | 剩餘餘裕足夠，**不會觸發 OOM**（對照基準：`macmini/README.md` 已規範 16 GB 單組 ASR 可行但不可與重型 build/瀏覽器併跑） |
| **推論耗時與觸發頻率** | 30 分鐘節目以 CPU `int8`（4 執行緒）推論約需 15–35 分鐘；Firstory 一週僅上架 2 集（多在錄音後隔日或當晚） | 低頻非同步背景工作，不影響即時 HTTP 服務；**不應**與 15 分鐘監控排程共用同一支 runner，須獨立 `StartInterval=1800` |
| **資源與時段防護** | 新版程式內建：<br>1. `fcntl.flock` 單實例鎖，避免上一集未跑完重疊啟動<br>2. **錄音／製作窗防護**：週三／週五 `13:00–22:00`（`Asia/Taipei`）直接跳過（對齊 `formal-N/podcast/tools/run-postrecord-transcript.py`）<br>3. LaunchAgent 設 `Nice=15` 與 `LowPriorityIO=true`<br>4. 限制 `OMP_NUM_THREADS=4`、`MKL_NUM_THREADS=4` | 可保護錄音日 `drive-feed`、`postclose` 等主線與即時 API（`pd-api`、`course-site`）不被搶佔 CPU/IO |
| **與 `formal-N` 既有關聯** | `jcv-podcast` 正式根內另有未載入的 `run-postrecord-transcript.py`（接 Notion）與 `run-postrecord-drive.py`（接 `codex_apps`） | 本次遷移的 `macmini/jobs/auto-transcript/` 專責接替 MacBook `auto.sh`（產出 `ep<N>` `published-asr` + `select-prior-transcript` +純 Drive API 上傳至 Inbox，**不依賴 `codex_apps` 也不碰 Notion**），直到後續 `jcv-podcast` 專案整合 |
| **切換前必測（列入 `Not proven`）** | mac-mini 已有 `/Users/chenkuichen/.whisper-venv/bin/python`（含 `faster-whisper 1.2.1` 與 Python `opencc` 模組，無需 `/opt/homebrew/bin/opencc` CLI）；尚未於該實機跑單集基準測試 | `DEPLOY.md` 已列入 HA 上線前單集基準測試，確認實際耗時與峰值 RSS 後再 `bootout` MacBook 舊排程 |
