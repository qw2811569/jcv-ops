# mac-mini 正式化換版與 MacBook 退役手冊（JO-2）

> 本手冊供 **HA** 在確認本人核准後執行。本任務僅交付程式碼、盤點與手冊，**未觸碰 mac-mini 正式機，也未修改或停止 MacBook 任何排程**。

---

## 一、排程掛載評估與新增排程決策（請 HA 轉陳本人決定）

1. **為何不能直接掛在 mac-mini 既有產品排程上**：
   - `jcv-podcast-drive-feed`、`jcv-podcast-blocked-data-mirror`、`jcv-podcast-weekly-market` 及 `local.jcv.podcast.*` 均受 `SHA256SUMS`、`vm-runtime-manifest.json` 與 inode pin 封條保護，擅自改動或掛載跨專案工具會觸發 `RELEASE_FILE_MISMATCH` / `SOURCE_PIN_MISMATCH` 拒跑。
   - `tw.jcv.imap*` 與 `tw.jcv.course-site.*` 屬業務專責常駐／定時工作，不適合混入跨專案監控或長耗時 ASR。
2. **建議方案（最小新增數：2 個 LaunchAgent；或合併監控為 1 個新 + 1 個掛載）**：
   - **必新增 `local.jcv.auto-transcript`（每 1800 秒，`RunAtLoad=false`，`Nice=15`，`LowPriorityIO=true`）**：單次轉錄需 15–35 分鐘，不可與任何 15 分鐘監控或磁碟檢查同行程執行，必須獨立排程。
   - **監控建議二擇一**：
     - **方案 A（推薦，獨立清晰）**：新增 **1 個**合併排程 `local.jcv.ops-monitor`（每 900 秒執行 `macmini/jobs/ops-monitor/run.sh`，依序以獨立錯誤隔離跑完 `main-ci-red` 與 `deploy-drift`），不另拆兩支 plist。
     - **方案 B（零新增監控 plist）**：若後續任務已將 `com.jiucai.mac-disk-watch`（現為每 900 秒，暫居 `96b7ddec-copy`）收編進 `jcv-ops`，可在該排程 wrapper 末尾串接 `macmini/jobs/ops-monitor/run.sh`，即可少一張監控 plist。

---

## 二、mac-mini 上線前檢查（Pre-flight）

請 HA 在 mac-mini 逐項確認（**切勿印出任何憑證內容**）：

1. **正式 runtime 目錄與程式碼**：
   - 確認 `/Volumes/JCV-Projects/runtime` 已掛載。
   - 將本次 PR 合併後的 `jcv-ops` 檢出（或更新）到正式目錄 `/Volumes/JCV-Projects/runtime/jcv-ops`（僅部署已審查 `main` commit，不用 `~/app`）。
   - 建立運行狀態與日誌目錄（`0700`）：
     ```bash
     mkdir -p /Volumes/JCV-Projects/runtime/jcv-ops/state/{ops-monitor,main-ci-red,deploy-drift,auto-transcript}
     mkdir -p /Volumes/JCV-Projects/runtime/jcv-ops/logs
     chmod 700 /Volumes/JCV-Projects/runtime/jcv-ops/state
     ```
2. **正式告警與 GitHub 只讀憑證（`0600`）**：
   - 參考 `macmini/jobs/alert-env.example`，在 mac-mini 建立 `~/.config/jcv-ops/`（`chmod 700`）與 `~/.config/jcv-ops/alert.env`（`chmod 600`）。
   - 填入鍵：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`；若 mac-mini 尚無 `gh auth login` 只讀權限，另填只讀 `GITHUB_TOKEN`。
3. **驗證 `local.jcv.pd-api` 健康端點**：
   - 在 mac-mini 執行 `curl -fsS http://127.0.0.1:3000/healthz` 確認有回傳 `gitCommit`（40 碼 hex）。若實際埠號非 `3000`，在 plist 的 `DEPLOY_DRIFT_TARGET_URL` 調整為實際本機網址。
4. **確認 `auto-transcript` 依賴工具**：
   - 確認 `~/.cache/huggingface` symlink 正常解開且內含 `faster-whisper large-v3` 模型快取。
   - 確認既有 `/Users/chenkuichen/.whisper-venv/bin/python` 同時可 import `faster_whisper`（1.2.1）與 Python `opencc` 模組（mac-mini 無須安裝 `/opt/homebrew/bin/opencc` CLI 或任何新套件，範本 `JCV_WHISPER_PYTHON` 已預設為該路徑）：
     ```bash
     /Users/chenkuichen/.whisper-venv/bin/python -c "import faster_whisper, opencc; print('OK')"
     ```
   - 確認 `~/.nvm/versions/node/v24.13.1/bin/node` 存在；確認 `JCV_PODCAST_RUNTIME_DIR`（範本預設 `/Volumes/JCV-Projects/runtime/jcv-podcast/podcast`，若正式根使用 `formal-N` / `current` 佈局請一併調整 plist 的 `JCV_PODCAST_RUNTIME_DIR`）存在，並確認兩份 plist 範本中的 `/Users/chenkuichen` 與 mac-mini 實際 `$HOME` 一致。
   - 確認 `~/.config/jcv/podcast-drive/oauth.json` 為 `0600`、所在目錄為 `0700`（不讀取內容）。

---

## 三、換版步驟（部署到 mac-mini）

### 階段 A：啟用 `local.jcv.ops-monitor`（接手 `main-ci-red` ＋ `deploy-drift`）

1. 先從 MacBook `~/jcv-jobs/monitor/main-ci-red.state` 確認最後已通知過的 `RED`/`NIGHT` 紀錄（避免重複發舊通知），或讓新版首次建立乾淨狀態。
2. 複製範本並確認權限：
   ```bash
   cp /Volumes/JCV-Projects/runtime/jcv-ops/macmini/jobs/ops-monitor/local.jcv.ops-monitor.plist.template \
      ~/Library/LaunchAgents/local.jcv.ops-monitor.plist
   plutil -lint ~/Library/LaunchAgents/local.jcv.ops-monitor.plist
   ```
3. **手動單次試跑驗證**（必跑，確認 Telegram 與 GitHub/healthz 通暢）：
   ```bash
   /bin/bash /Volumes/JCV-Projects/runtime/jcv-ops/macmini/jobs/ops-monitor/run.sh
   ```
   檢查輸出皆為 `OK`/`GREEN`/`NONE`（非 `CHECK_FAILED`），且 `/Volumes/JCV-Projects/runtime/jcv-ops/state/*/state.json` 已產生。
4. 載入排程：
   ```bash
   launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/local.jcv.ops-monitor.plist
   launchctl print "gui/$(id -u)/local.jcv.ops-monitor" | head -n 30
   ```
5. 觀察 **2 輪以上自然排程（30 分鐘）** 正常回傳 exit `0` 後，再依第四節卸載 MacBook 上的 `local.jcv.deploy-drift` 與 `local.jcv.main-ci-red`。

### 階段 B：啟用 `local.jcv.auto-transcript`

1. **初始化 `state-last-ep`（防止歷史集數全量重跑）**：
   讀取 MacBook 目前 `~/jcv-jobs/transcripts/state-last-ep`（目前為 `78`），寫入 mac-mini：
   ```bash
   printf '%s\n' 78 > /Volumes/JCV-Projects/runtime/jcv-ops/state/auto-transcript/state-last-ep
   ```
   *(若在切換前 MacBook 又跑完 EP79，請改填最新完成集數)*。
2. 複製 plist 範本並檢查格式（`JCV_WHISPER_PYTHON` 已預設 `/Users/chenkuichen/.whisper-venv/bin/python`）：
   ```bash
   cp /Volumes/JCV-Projects/runtime/jcv-ops/macmini/jobs/auto-transcript/local.jcv.auto-transcript.plist.template \
      ~/Library/LaunchAgents/local.jcv.auto-transcript.plist
   # 本庫公開，收件匣資料夾 ID 不寫進範本；沒設定時程式會直接報錯停下
   plutil -replace EnvironmentVariables.JCV_DRIVE_INBOX_ID -string '<收件匣資料夾 ID>' \
      ~/Library/LaunchAgents/local.jcv.auto-transcript.plist
   plutil -lint ~/Library/LaunchAgents/local.jcv.auto-transcript.plist
   ```
3. **單機記憶體與離線模型實測（建議在非錄音日執行）**：
   - 先空跑一次確認 RSS 比對不重複處理（應安靜 exit `0`）：
     ```bash
     /bin/bash /Volumes/JCV-Projects/runtime/jcv-ops/macmini/jobs/auto-transcript/run.sh
     ```
   - 再單獨執行 `asr_worker.py` 對單一舊集 MP3 寫到 `/tmp/asr-bench/ep78.asr-raw.json`，實測 `faster-whisper large-v3 int8` 耗時與峰值 RSS（`vmmap`/`ps -o rss`），確認 16 GB 記憶體壓力維持綠燈（此測試完全隔離，不會碰正式 `podcast` 目錄、`state-last-ep` 或 Google Drive）：
     ```bash
     mkdir -p /tmp/asr-bench
     HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 \
       /Users/chenkuichen/.whisper-venv/bin/python -B /Volumes/JCV-Projects/runtime/jcv-ops/macmini/jobs/auto-transcript/asr_worker.py \
       <測試用單集.mp3> /tmp/asr-bench/ep78.asr-raw.json --model large-v3 --device cpu --compute-type int8 --cpu-threads 4
     ```
4. **先停用 MacBook 舊排程、重同步最新 `state-last-ep`，再載入 mac-mini**：
   - 先在 MacBook 執行第四節 `local.jcv.auto-transcript` 的 `bootout` 步驟（避免兩邊同時跑重複轉錄）。
   - 若距離步驟 1 期間 MacBook 又跑完新集數，將 MacBook `~/jcv-jobs/transcripts/state-last-ep` 的最新數字重新同步到 mac-mini `/Volumes/JCV-Projects/runtime/jcv-ops/state/auto-transcript/state-last-ep`。
   - 再於 mac-mini 載入：
     ```bash
     launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/local.jcv.auto-transcript.plist
     ```

---

## 四、退役與 MacBook 清理步驟（`bootout` ＋備份，勿刪除歷史資料）

確認本人核准且對應替代排程已在 mac-mini 驗收通過後，在 **MacBook** 依序執行：

### 1. 立即退役的失效排程（`local.jcv-archive-sync`、`com.chen.portfolio-autosave`）

```bash
mkdir -p ~/jcv-archive/retired-launchagents-20261208

# 退役 1：local.jcv-archive-sync（對已停機 jcv-code-dev 每晚失敗 exit 75）
cp -a ~/Library/LaunchAgents/local.jcv-archive-sync.plist ~/jcv-archive/retired-launchagents-20261208/
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/local.jcv-archive-sync.plist
rm ~/Library/LaunchAgents/local.jcv-archive-sync.plist

# 退役 2：com.chen.portfolio-autosave（~/APP/test 過舊且與 main ruleset 衝突，持續 exit 1）
cp -a ~/Library/LaunchAgents/com.chen.portfolio-autosave.plist ~/jcv-archive/retired-launchagents-20261208/
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/com.chen.portfolio-autosave.plist
rm ~/Library/LaunchAgents/com.chen.portfolio-autosave.plist
```

> **注意**：`~/jcv-archive/` 封存資料與 `~/APP/test/` 目錄**原封保留不刪除**。

### 2. mac-mini 驗收通過後停用的 MacBook 已遷移排程

```bash
# 確認 mac-mini ops-monitor 連續 2 輪正常後：
cp -a ~/Library/LaunchAgents/local.jcv.deploy-drift.plist ~/jcv-archive/retired-launchagents-20261208/
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/local.jcv.deploy-drift.plist
rm ~/Library/LaunchAgents/local.jcv.deploy-drift.plist

cp -a ~/Library/LaunchAgents/local.jcv.main-ci-red.plist ~/jcv-archive/retired-launchagents-20261208/
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/local.jcv.main-ci-red.plist
rm ~/Library/LaunchAgents/local.jcv.main-ci-red.plist

# 確認 mac-mini auto-transcript 上線前：
cp -a ~/Library/LaunchAgents/local.jcv.auto-transcript.plist ~/jcv-archive/retired-launchagents-20261208/
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/local.jcv.auto-transcript.plist
rm ~/Library/LaunchAgents/local.jcv.auto-transcript.plist
```

**絕對不要碰**：`local.ai-automation.plist`（n8n）與 `io.lima-vm.autostart.jcv-mac-ci.plist`（CI）。

---

## 五、回退步驟（Rollback）

1. **mac-mini 新排程異常時**：
   ```bash
   launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/local.jcv.ops-monitor.plist
   # 或
   launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/local.jcv.auto-transcript.plist
   ```
2. **需要臨時恢復 MacBook 舊排程時**（從備份目錄還原 plist 並載回）：
   ```bash
   cp -a ~/jcv-archive/retired-launchagents-20261208/<目標>.plist ~/Library/LaunchAgents/
   launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/<目標>.plist
   ```
3. **`auto-transcript` 單集失敗時**：程式不會推進 `state-last-ep`，修好問題後下一輪會自動重試同一集，或先檢視 `/Volumes/JCV-Projects/runtime/jcv-podcast/podcast/ep<N>/` 是否殘留半成品再重跑。

---

## 六、自然驗收點

1. **`ops-monitor`（`main-ci-red` ＋ `deploy-drift`）**：
   - mac-mini 上線後連續 2 輪（30 分鐘）自然排程 exit `0`，`ops-monitor.log` 顯示 `OK deployed=...` 及五庫 `GREEN`/`NONE`。
   - 受控測試一次告警（例如暫時指向無效 healthz 跑滿 4 次或測一次發送），手機 Telegram 實收結構化通知且 `alerts.jsonl` 留紀錄，恢復後收到恢復通知。
2. **`auto-transcript`**：
   - 在 **MacBook 關機或離線** 的情況下，Firstory 上架下一集新節目（EP79+）後，mac-mini 自動完成下載、離線 `faster-whisper` 轉錄、`build-transcript.mjs` + `select-prior-transcript.mjs` 與 Drive API 上傳，Google Drive Inbox 出現 4 個對應檔案且 `state-last-ep` 推進至新集數。
   - 週三／週五 13:00–22:00 期間觸發的 tick 正確印出 `SKIP_RECORDING_WINDOW` 不啟動 ASR。
3. **MacBook 退役清潔度**：
   - `launchctl list | grep -E 'jcv-archive-sync|portfolio-autosave|deploy-drift|main-ci-red|auto-transcript'` 全部清空。
   - `local.ai-automation` 與 `io.lima-vm.autostart.jcv-mac-ci` 維持原狀正常運行。
